import hashlib
import hmac
import re
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from picnic_skill.picnic import (
    MAX_FILTERED_SEARCH_RESULTS,
    MAX_SEARCH_RESULTS,
    PicnicOperationError,
    PicnicProductChanged,
    PicnicProductUnavailable,
    ProductSnapshot,
)
from picnic_skill.home_assistant import HomeAssistantServiceError
from picnic_skill.state import PendingAction, StateStore

_FRENCH_QUANTITIES = {
    "un": "1",
    "une": "1",
    "deux": "2",
    "trois": "3",
    "quatre": "4",
    "cinq": "5",
    "six": "6",
    "sept": "7",
    "huit": "8",
    "neuf": "9",
    "dix": "10",
    "onze": "11",
    "douze": "12",
    "treize": "13",
    "quatorze": "14",
    "quinze": "15",
    "seize": "16",
    "dix-sept": "17",
    "dix-huit": "18",
    "dix-neuf": "19",
    "vingt": "20",
}
_FRENCH_MEASURE_NUMBERS = {
    **_FRENCH_QUANTITIES,
    "trente": "30",
    "quarante": "40",
    "cinquante": "50",
    "soixante": "60",
    "cent": "100",
    "cent cinquante": "150",
    "deux cent": "200",
    "deux cents": "200",
    "deux cent cinquante": "250",
    "trois cent": "300",
    "trois cents": "300",
    "trois cent cinquante": "350",
    "quatre cent": "400",
    "quatre cents": "400",
    "quatre cent cinquante": "450",
    "cinq cent": "500",
    "cinq cents": "500",
    "six cent": "600",
    "six cents": "600",
    "sept cent": "700",
    "sept cents": "700",
    "huit cent": "800",
    "huit cents": "800",
}
_QUANTITY_TOKEN = (
    r"\d+|un|une|deux|trois|quatre|cinq|six|sept|huit|neuf|dix|onze|douze|"
    r"treize|quatorze|quinze|seize|dix-sept|dix-huit|dix-neuf|vingt"
)
_QUANTITY_PREFIX = re.compile(
    rf"^(?P<quantity>{_QUANTITY_TOKEN})\s+unit(?:é|e)s?\s+de\s+(?P<product>.+)$",
    re.IGNORECASE,
)
_PACK_QUANTITY_PREFIX = re.compile(
    rf"^(?P<quantity>{_QUANTITY_TOKEN})\s+packs?\s+(?:de\s+|d['’])"
    r"(?P<product>.+)$",
    re.IGNORECASE,
)
_ITEM_QUANTITY_PREFIX = re.compile(
    rf"^(?P<quantity>{_QUANTITY_TOKEN})\s+(?P<product>.+)$",
    re.IGNORECASE,
)
_PACK_WORD = re.compile(r"\bpacks?\b", re.IGNORECASE)
_MEASURE_UNIT_PATTERN = (
    r"millilitres?|centilitres?|kilogrammes?|milligrammes?|"
    r"grammes?|ml|cl|kg|mg|l|g"
)
_MEASURE_NUMBER_WORD_PATTERN = "|".join(
    r"(?:\s+|-)".join(re.escape(part) for part in number.split())
    for number in sorted(_FRENCH_MEASURE_NUMBERS, key=len, reverse=True)
)
_MEASURE_PATTERN = (
    rf"(?P<amount>\d+(?:[.,]\d+)?|{_MEASURE_NUMBER_WORD_PATTERN})"
    rf"\s*(?P<unit>{_MEASURE_UNIT_PATTERN})\b"
)
_MEASURE_QUERY = re.compile(_MEASURE_PATTERN, re.IGNORECASE)
_PACK_MEASURE_QUERY = re.compile(
    rf"(?P<count>\d+)\s*[x×]\s*{_MEASURE_PATTERN}", re.IGNORECASE
)
_PACK_CONTAINER_WORDS = (
    r"unités?|bouteilles?|canettes?|pots?|boîtes?|sachets?"
)
_PACK_COUNT_QUERY = re.compile(
    rf"\bpacks?\s+de\s+(?P<count>{_QUANTITY_TOKEN})"
    rf"(?!\s*(?:[x×]|{_MEASURE_UNIT_PATTERN}\b))"
    rf"(?:\s+{_PACK_CONTAINER_WORDS})?(?:\s+de\b)?",
    re.IGNORECASE,
)
_PACK_COUNT_PREFIX_QUERY = re.compile(
    rf"^(?P<count>{_QUANTITY_TOKEN})(?!\s*(?:[x×]|{_MEASURE_UNIT_PATTERN}\b))"
    rf"(?:\s+(?:(?:{_PACK_CONTAINER_WORDS})(?:\s+de)?|de)\s*)?"
    r"(?P<product>.+)$",
    re.IGNORECASE,
)
_PRODUCT_FORMAT = re.compile(
    r"^\s*(?:(?P<count>\d+)\s*[x×]\s*)?"
    rf"(?P<amount>\d+(?:[.,]\d+)?)\s*(?P<unit>{_MEASURE_UNIT_PATTERN})\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ProductFormatPreference:
    pack_requested: bool = False
    pack_count: int | None = None
    measure: tuple[str, Decimal] | None = None

    @property
    def is_active(self):
        return (
            self.pack_requested
            or self.pack_count is not None
            or self.measure is not None
        )


@dataclass(frozen=True)
class ConversationResponse:
    text: str
    elicit_slot: str | None = None
    should_end_session: bool = True


class PicnicConversation:
    def __init__(
        self,
        gateway,
        cart_adder,
        state_store: StateStore,
        hmac_key: bytes,
        now=None,
        pending_lifetime_seconds=600,
        max_quantity=20,
    ):
        self.gateway = gateway
        self.cart_adder = cart_adder
        self.state_store = state_store
        self.hmac_key = hmac_key
        self.now = now or time.time
        self.pending_lifetime_seconds = pending_lifetime_seconds
        self.max_quantity = max_quantity

    def add_product(self, user_id, session_id, search_term, quantity_value):
        scope = self._scope(user_id, session_id)
        if scope is None:
            return ConversationResponse(
                "Je ne peux pas associer cette demande à une session Alexa. Rien n'a été ajouté."
            )
        user_key, session_key = scope
        term = search_term.strip() if isinstance(search_term, str) else ""
        if len(term) > 120:
            self.state_store.discard_pending(user_key, session_key)
            return ConversationResponse(
                "La recherche est trop longue. Rien n'a été ajouté."
            )
        term, phrase_quantity, format_preference = self._extract_product_request(term)
        if quantity_value is None:
            quantity_value = phrase_quantity
        pending = self.state_store.get_pending(user_key, session_key)
        if (
            pending is not None
            and pending.status in ("quantity", "quantity_after_choice")
            and (not term or self._normalize(term) == self._normalize(pending.search_term))
        ):
            return self._handle_quantity(
                user_key, session_key, pending, quantity_value
            )
        self.state_store.discard_pending(user_key, session_key)
        if len(term) > 120:
            return ConversationResponse(
                "La recherche est trop longue. Rien n'a été ajouté."
            )
        if not term:
            return ConversationResponse(
                "Quel produit souhaitez-vous chercher ?",
                elicit_slot="product",
                should_end_session=False,
            )
        try:
            products = self.gateway.search(
                term,
                max_results=(
                    MAX_FILTERED_SEARCH_RESULTS
                    if format_preference.is_active
                    else MAX_SEARCH_RESULTS
                ),
            )
        except PicnicOperationError:
            self.state_store.discard_pending(user_key, session_key)
            return ConversationResponse(
                "Je n'ai pas pu rechercher ce produit auprès de Picnic. Rien n'a été ajouté."
            )
        if not products:
            self.state_store.discard_pending(user_key, session_key)
            return ConversationResponse(
                "Je n'ai trouvé aucun produit correspondant chez Picnic. "
                "Rien n'a été ajouté. Essayez avec un autre nom.",
                elicit_slot="product",
                should_end_session=False,
            )
        if format_preference.is_active:
            products = [
                product
                for product in products
                if self._matches_product_format(product.format, format_preference)
            ][:MAX_SEARCH_RESULTS]
            if not products:
                self.state_store.discard_pending(user_key, session_key)
                return ConversationResponse(
                    "Je n'ai trouvé aucun produit correspondant au format demandé. "
                    "Rien n'a été ajouté. Essayez un autre nom ou un autre format.",
                    elicit_slot="product",
                    should_end_session=False,
                )
        quantity = self._parse_quantity(quantity_value)
        expires_at = int(self.now()) + self.pending_lifetime_seconds
        if len(products) > 1:
            self.state_store.save_choices(
                user_key,
                session_key,
                term,
                products[:MAX_SEARCH_RESULTS],
                quantity,
                expires_at,
            )
            return ConversationResponse(
                self._choice_prompt(products[:MAX_SEARCH_RESULTS], quantity),
                elicit_slot="choice",
                should_end_session=False,
            )
        product = products[0]
        self.state_store.save_quantity(
            user_key,
            session_key,
            term,
            product,
            quantity,
            expires_at,
        )
        pending = PendingAction(
            status="quantity",
            search_term=term,
            product=product,
            quantity=quantity,
            expires_at=expires_at,
        )
        return self._handle_quantity(user_key, session_key, pending, quantity_value)

    def choose_product(self, user_id, session_id, choice_value, quantity_value=None):
        scope = self._scope(user_id, session_id)
        if scope is None:
            return ConversationResponse(
                "Je ne peux pas associer ce choix à une session Alexa. Rien n'a été ajouté."
            )
        user_key, session_key = scope
        pending = self.state_store.get_pending(user_key, session_key)
        if pending is not None and pending.status in (
            "quantity",
            "quantity_after_choice",
        ):
            return self._handle_quantity(
                user_key, session_key, pending, quantity_value
            )
        if pending is None or pending.status != "choose":
            return ConversationResponse(
                "Aucun choix de produit n'est en attente. Recommencez la recherche."
            )
        choice = self._parse_choice(choice_value, len(pending.candidates))
        if choice is None:
            return ConversationResponse(
                f"Dites le numéro du produit, entre 1 et {len(pending.candidates)}.",
                elicit_slot="choice",
                should_end_session=False,
            )
        selected = self.state_store.select_candidate(
            user_key, session_key, choice
        )
        if selected is None:
            return ConversationResponse(
                "Ce choix a expiré. Recommencez la recherche. Rien n'a été ajouté."
            )
        if quantity_value is None and selected.quantity is not None:
            quantity_value = str(selected.quantity)
        return self._handle_quantity(
            user_key, session_key, selected, quantity_value
        )

    def _handle_quantity(self, user_key, session_key, pending, quantity_value):
        quantity = self._parse_quantity(quantity_value)
        if quantity is None and quantity_value is None:
            quantity = pending.quantity
        if quantity is None:
            return ConversationResponse(
                f"{self._describe(pending.product)} Combien en voulez-vous ? "
                f"Donnez un nombre entre 1 et {self.max_quantity}.",
                elicit_slot="quantity",
                should_end_session=False,
            )
        if pending.status == "quantity_after_choice":
            selected = self.state_store.claim_selected_product(
                user_key, session_key, quantity
            )
            if selected is None:
                return ConversationResponse(
                    "Cette sélection a expiré. Recommencez la recherche. "
                    "Rien n'a été ajouté."
                )
            return self._add_claimed_product(user_key, session_key, selected)
        try:
            current = self.gateway.get_article(pending.product.product_id)
        except PicnicOperationError:
            self.state_store.discard_pending(user_key, session_key)
            return ConversationResponse(
                "Je n'ai pas pu vérifier à nouveau ce produit. Rien n'a été ajouté."
            )
        if current is None or current.product_id != pending.product.product_id:
            self.state_store.discard_pending(user_key, session_key)
            return ConversationResponse(
                "Ce produit n'est plus disponible. Rien n'a été ajouté."
            )
        if not self.state_store.save_confirmation(
            user_key,
            session_key,
            pending.search_term,
            current,
            quantity,
            int(self.now()) + self.pending_lifetime_seconds,
        ):
            return ConversationResponse(
                "La demande a expiré. Recommencez la recherche. Rien n'a été ajouté."
            )
        return ConversationResponse(
            self._confirmation_prompt(current, quantity),
            should_end_session=False,
        )

    def confirm(self, user_id, session_id):
        scope = self._scope(user_id, session_id)
        if scope is None:
            return ConversationResponse(
                "Je ne peux pas associer cette confirmation à une session Alexa. Rien n'a été ajouté."
            )
        user_key, session_key = scope
        pending = self.state_store.claim_confirmation(user_key, session_key)
        if pending is None or pending.quantity is None:
            return ConversationResponse(
                "Aucun produit exact n'attend votre confirmation. Rien n'a été ajouté."
            )
        return self._add_claimed_product(user_key, session_key, pending)

    def _add_claimed_product(self, user_key, session_key, pending):
        try:
            self.gateway.verify_current(pending.product)
            self.cart_adder.add_product(
                pending.product.product_id, pending.quantity
            )
        except PicnicProductChanged:
            self.state_store.complete_addition(user_key, session_key, False)
            return ConversationResponse(
                "Le nom, le format ou le prix a changé depuis le récapitulatif. "
                "Je n'ai rien ajouté. Recommencez pour vérifier le produit."
            )
        except PicnicProductUnavailable:
            self.state_store.complete_addition(user_key, session_key, False)
            return ConversationResponse(
                "Ce produit n'est plus disponible. Rien n'a été ajouté."
            )
        except PicnicOperationError:
            self.state_store.complete_addition(user_key, session_key, False)
            return ConversationResponse(
                "Je ne peux pas confirmer le résultat de l'ajout. Vérifiez votre "
                "panier Picnic avant de réessayer."
            )
        except HomeAssistantServiceError:
            self.state_store.complete_addition(user_key, session_key, False)
            return ConversationResponse(
                "Je ne peux pas confirmer le résultat auprès de Home Assistant. "
                "Vérifiez votre panier Picnic avant de réessayer."
            )
        self.state_store.complete_addition(user_key, session_key, True)
        return ConversationResponse("Le produit a été ajouté à votre panier Picnic.")

    def refuse(self, user_id, session_id):
        scope = self._scope(user_id, session_id)
        if scope is None:
            return ConversationResponse("D'accord. Aucun produit n'a été ajouté.")
        removed = self.state_store.discard_pending(*scope)
        if removed:
            return ConversationResponse("D'accord. Aucun produit n'a été ajouté.")
        return ConversationResponse(
            "Aucun produit en attente de confirmation. Rien n'a été ajouté."
        )

    def cancel(self, user_id, session_id):
        return self.refuse(user_id, session_id)

    def cancel_addition(self, user_id, session_id):
        scope = self._scope(user_id, session_id)
        if scope is None:
            return ConversationResponse(
                "Je ne peux pas associer cette annulation à votre session. "
                "Aucun ajout n'a été effectué.",
                should_end_session=False,
            )
        cancellation = self.state_store.cancel_pending(*scope)
        if cancellation == "cancelled":
            return ConversationResponse(
                "D'accord, l'ajout en attente est annulé. "
                "Que souhaitez-vous ajouter ?",
                should_end_session=False,
            )
        if cancellation == "processing":
            return ConversationResponse(
                "L'ajout a déjà commencé et ne peut pas être interrompu. "
                "Vérifiez votre panier Picnic. Que souhaitez-vous faire ensuite ?",
                should_end_session=False,
            )
        return ConversationResponse(
            "Aucun ajout n'est en attente. Que souhaitez-vous ajouter ?",
            should_end_session=False,
        )

    def _parse_quantity(self, value):
        if not isinstance(value, str) or not value.isdecimal():
            return None
        try:
            quantity = int(value)
        except ValueError:
            return None
        if quantity < 1 or quantity > self.max_quantity:
            return None
        return quantity

    @staticmethod
    def _extract_explicit_quantity(search_term):
        match = _QUANTITY_PREFIX.fullmatch(search_term)
        if match is None:
            return search_term, None
        quantity = match.group("quantity").casefold()
        return (
            match.group("product").strip(),
            _FRENCH_QUANTITIES.get(quantity, quantity),
        )

    @classmethod
    def _extract_product_request(cls, search_term):
        quantity = None
        match = _PACK_QUANTITY_PREFIX.fullmatch(search_term)
        pack_requested = match is not None
        if match is not None:
            quantity = _FRENCH_QUANTITIES.get(
                match.group("quantity").casefold(), match.group("quantity")
            )
            term = match.group("product")
        else:
            term, quantity = cls._extract_explicit_quantity(search_term)

        count_match = _PACK_COUNT_QUERY.search(term)
        requested_pack_count = (
            cls._parse_count(count_match.group("count")) if count_match else None
        )
        if count_match is not None:
            term = _PACK_COUNT_QUERY.sub(" ", term, count=1)
        elif pack_requested:
            count_match = _PACK_COUNT_PREFIX_QUERY.fullmatch(term)
            if count_match is not None:
                requested_pack_count = cls._parse_count(count_match.group("count"))
                term = count_match.group("product")
            elif term.strip().isdecimal():
                requested_pack_count = cls._parse_count(term.strip())
                term = ""

        pack_size = _PACK_MEASURE_QUERY.search(term)
        pack_count = requested_pack_count
        if pack_size is not None:
            pack_count = cls._parse_count(pack_size.group("count"))
        measure_match = pack_size or _MEASURE_QUERY.search(term)
        measure = (
            cls._to_base_measure(
                measure_match.group("amount"), measure_match.group("unit")
            )
            if measure_match
            else None
        )
        pack_requested = (
            pack_requested
            or count_match is not None
            or pack_size is not None
            or bool(_PACK_WORD.search(term))
        )

        term = _PACK_MEASURE_QUERY.sub(" ", term)
        term = _MEASURE_QUERY.sub(" ", term)
        term = _PACK_WORD.sub(" ", term)
        term = re.sub(
            r"^\s*(?:(?:de|du|des)\s+|d['’]\s*)+",
            "",
            term,
            flags=re.IGNORECASE,
        )
        term = " ".join(term.split()).strip(" ,.;")

        if quantity is None:
            match = _ITEM_QUANTITY_PREFIX.fullmatch(term)
            if match is not None:
                quantity = _FRENCH_QUANTITIES.get(
                    match.group("quantity").casefold(), match.group("quantity")
                )
                term = match.group("product").strip()

        if term.casefold() in ("un", "une"):
            term = ""

        return (
            term,
            quantity,
            ProductFormatPreference(
                pack_requested=pack_requested,
                pack_count=pack_count,
                measure=measure,
            ),
        )

    @classmethod
    def _matches_product_format(cls, product_format, preference):
        if not isinstance(product_format, str):
            return False
        match = _PRODUCT_FORMAT.match(product_format)
        if match is None:
            return False
        pack_count = (
            cls._parse_count(match.group("count")) if match.group("count") else None
        )
        measure = cls._to_base_measure(
            match.group("amount"), match.group("unit")
        )
        if measure is None:
            return False
        if preference.pack_requested and pack_count is None:
            return False
        if preference.pack_count is not None and pack_count != preference.pack_count:
            return False
        if preference.measure is not None:
            return measure == preference.measure
        return True

    @staticmethod
    def _to_base_measure(amount, unit):
        if len(amount) > 24:
            return None
        normalized_amount = " ".join(amount.casefold().replace("-", " ").split())
        amount = _FRENCH_MEASURE_NUMBERS.get(normalized_amount, amount)
        try:
            value = Decimal(amount.replace(",", "."))
        except InvalidOperation:
            return None
        normalized_unit = unit.casefold()
        units = {
            "ml": ("volume", Decimal("1")),
            "millilitre": ("volume", Decimal("1")),
            "millilitres": ("volume", Decimal("1")),
            "cl": ("volume", Decimal("10")),
            "centilitre": ("volume", Decimal("10")),
            "centilitres": ("volume", Decimal("10")),
            "l": ("volume", Decimal("1000")),
            "litre": ("volume", Decimal("1000")),
            "litres": ("volume", Decimal("1000")),
            "mg": ("mass", Decimal("1")),
            "milligramme": ("mass", Decimal("1")),
            "milligrammes": ("mass", Decimal("1")),
            "g": ("mass", Decimal("1000")),
            "gramme": ("mass", Decimal("1000")),
            "grammes": ("mass", Decimal("1000")),
            "kg": ("mass", Decimal("1000000")),
            "kilogramme": ("mass", Decimal("1000000")),
            "kilogrammes": ("mass", Decimal("1000000")),
        }
        unit_definition = units.get(normalized_unit)
        if unit_definition is None:
            return None
        dimension, multiplier = unit_definition
        return dimension, value * multiplier

    @staticmethod
    def _parse_count(value):
        try:
            normalized = _FRENCH_QUANTITIES.get(value.casefold(), value)
            return int(normalized)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _parse_choice(value, candidate_count):
        if not isinstance(value, str) or not value.isdecimal():
            return None
        try:
            choice = int(value)
        except ValueError:
            return None
        if choice < 1 or choice > candidate_count:
            return None
        return choice

    def _scope(self, user_id, session_id):
        if not isinstance(user_id, str) or not user_id:
            return None
        if not isinstance(session_id, str) or not session_id:
            return None
        user_key = hmac.new(
            self.hmac_key, b"user:" + user_id.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        session_key = hmac.new(
            self.hmac_key, b"session:" + session_id.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return user_key, session_key

    @staticmethod
    def _normalize(value):
        return " ".join(value.casefold().split())

    @classmethod
    def _describe(cls, product: ProductSnapshot):
        details = f"J'ai trouvé {product.name}"
        if product.brand:
            details += f", de la marque {product.brand}"
        if product.format:
            details += f", format {product.format}"
        if product.price_cents is None:
            details += ", prix indisponible"
        else:
            details += f", à {cls._format_price(product.price_cents)} l'unité"
        return details + "."

    @classmethod
    def _confirmation_prompt(cls, product: ProductSnapshot, quantity: int):
        text = f"{cls._describe(product)} Pour {quantity}"
        if quantity > 1:
            text += " unités"
        else:
            text += " unité"
        if product.price_cents is not None:
            text += f", le total indicatif est de {cls._format_price(product.price_cents * quantity)}"
        text += ". Voulez-vous ajouter ce produit exact au panier ? Dites oui ou non."
        return text

    @classmethod
    def _choice_prompt(cls, products, quantity):
        descriptions = []
        for index, product in enumerate(products, start=1):
            details = f"Option {index}. {product.name}"
            if product.brand:
                details += f", marque {product.brand}"
            if product.format:
                details += f", format {product.format}"
            if product.price_cents is None:
                details += ", prix indisponible"
            else:
                details += f", {cls._format_price(product.price_cents)} l'unité"
            descriptions.append(details)
        text = "J'ai trouvé plusieurs produits : " + ". ".join(descriptions) + ". "
        if quantity is not None:
            unit = "unité" if quantity == 1 else "unités"
            text += f"Vous avez demandé {quantity} {unit}. "
        choices = " ou ".join(str(index) for index in range(1, len(products) + 1))
        text += f"Lequel choisissez-vous ? Dites le numéro {choices}."
        return text

    @staticmethod
    def _format_price(price_cents):
        euros, cents = divmod(price_cents, 100)
        return f"{euros},{cents:02d} euros"
