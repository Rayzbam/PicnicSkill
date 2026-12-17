import hashlib
import hmac
import re
import time
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import lru_cache

from picnic_skill.picnic import (
    MAX_FILTERED_SEARCH_RESULTS,
    MAX_SEARCH_RESULTS,
    PicnicOperationError,
    PicnicProductChanged,
    PicnicProductUnavailable,
    ProductSnapshot,
)
from picnic_skill.home_assistant import HomeAssistantServiceError
from picnic_skill.locale_parsing import get_locale_parser
from picnic_skill.state import PendingAction, StateStore

_PACK_WORD = re.compile(r"\bpacks?\b", re.IGNORECASE)
_PACK_CONTAINER_WORDS = (
    r"unités?|bouteilles?|canettes?|pots?|boîtes?|sachets?"
)


@dataclass(frozen=True)
class ProductRequestPatterns:
    quantity_prefix: re.Pattern
    pack_quantity_prefix: re.Pattern
    item_quantity_prefix: re.Pattern
    measure_query: re.Pattern
    pack_measure_query: re.Pattern
    pack_count_query: re.Pattern
    pack_count_prefix_query: re.Pattern
    product_format: re.Pattern


@lru_cache(maxsize=None)
def _build_product_request_patterns(number_parser_type):
    number_parser = number_parser_type()
    quantity_token = number_parser.quantity_token_pattern
    unit_pattern = number_parser.unit_pattern
    measure_pattern = number_parser.measure_pattern
    return ProductRequestPatterns(
        quantity_prefix=re.compile(
            rf"^(?P<quantity>{quantity_token})\s+unit(?:é|e)s?\s+de\s+"
            r"(?P<product>.+)$",
            re.IGNORECASE,
        ),
        pack_quantity_prefix=re.compile(
            rf"^(?P<quantity>{quantity_token})\s+packs?\s+(?:de\s+|d['’])"
            r"(?P<product>.+)$",
            re.IGNORECASE,
        ),
        item_quantity_prefix=re.compile(
            rf"^(?P<quantity>{quantity_token})\s+(?P<product>.+)$",
            re.IGNORECASE,
        ),
        measure_query=re.compile(measure_pattern, re.IGNORECASE),
        pack_measure_query=re.compile(
            rf"(?P<count>\d+)\s*[x×]\s*{measure_pattern}", re.IGNORECASE
        ),
        pack_count_query=re.compile(
            rf"\bpacks?\s+de\s+(?P<count>{quantity_token})"
            rf"(?!\s*(?:[x×]|(?:{unit_pattern})\b))"
            rf"(?P<container_phrase>\s+(?:{_PACK_CONTAINER_WORDS})"
            r"\b)?(?:\s+de\b)?",
            re.IGNORECASE,
        ),
        pack_count_prefix_query=re.compile(
            rf"^(?P<count>{quantity_token})(?!\s*(?:[x×]|(?:{unit_pattern})\b))"
            rf"(?P<container_phrase>\s+(?:{_PACK_CONTAINER_WORDS})"
            r"\b)?(?:\s+de\b)?\s*"
            r"(?P<product>.+)$",
            re.IGNORECASE,
        ),
        product_format=re.compile(
            r"^\s*(?:(?P<count>\d+)\s*[x×]\s*)?"
            rf"(?P<amount>\d+(?:[.,]\d+)?)\s*(?P<unit>{unit_pattern})\b",
            re.IGNORECASE,
        ),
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
        favorites=None,
    ):
        self.gateway = gateway
        self.cart_adder = cart_adder
        self.state_store = state_store
        self.hmac_key = hmac_key
        self.now = now or time.time
        self.pending_lifetime_seconds = pending_lifetime_seconds
        self.max_quantity = max_quantity
        self.favorites = favorites

    def refresh_favorites(self):
        if self.favorites is not None:
            self.favorites.schedule_refresh()

    def cart_total(self):
        try:
            total = self.gateway.get_cart_total()
        except PicnicOperationError:
            return ConversationResponse(
                "Je ne peux pas consulter le montant du panier Picnic pour le moment."
            )
        return ConversationResponse(
            f"Le montant actuel de votre panier Picnic est de {self._format_price(total)}."
        )

    def add_product(
        self, user_id, session_id, search_term, quantity_value, locale=None
    ):
        self.refresh_favorites()
        locale_parser = get_locale_parser(locale)
        patterns = _build_product_request_patterns(type(locale_parser))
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
        term = locale_parser.normalize_product_query(term)
        term, phrase_quantity, format_preference = self._extract_product_request(
            term, locale_parser, patterns
        )
        if quantity_value is None:
            quantity_value = phrase_quantity
        pending = self.state_store.get_pending(user_key, session_key)
        if pending is not None and pending.status == "favorite_confirm" and not term:
            return self._handle_favorite_quantity(
                user_key, session_key, pending, quantity_value
            )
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
                if self._matches_product_format(
                    product.format, format_preference, locale_parser, patterns
                )
            ]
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
        favorite = (
            self.favorites.most_recent(products)
            if self.favorites is not None
            else None
        )
        favorite_notice = ""
        if favorite is not None and (quantity is not None or quantity_value is None):
            try:
                current = self.gateway.get_article(favorite.product_id)
            except (PicnicOperationError, PicnicProductUnavailable):
                current = None
            if (
                current is None
                or current.product_id != favorite.product_id
                or current.price_cents is None
                or not current.format
                or (
                    format_preference.is_active
                    and not self._matches_product_format(
                        current.format, format_preference, locale_parser, patterns
                    )
                )
            ):
                favorite_notice = (
                    "Je ne peux pas vérifier votre achat récent. "
                )
            else:
                favorite_quantity = quantity if quantity is not None else 1
                saved = self.state_store.save_favorite_confirmation(
                    user_key, session_key, term, current, favorite_quantity,
                    products[:MAX_SEARCH_RESULTS], quantity, expires_at,
                )
                if not saved:
                    return ConversationResponse(
                        "Un ajout est déjà en cours. Vérifiez votre panier avant de réessayer."
                    )
                name = " ".join(current.name.split())
                if current.brand:
                    brand = " ".join(current.brand.split())
                    if brand and not re.search(
                        rf"(?<!\w){re.escape(brand)}(?!\w)", name, re.IGNORECASE
                    ):
                        name += f" {brand}"
                text = (
                    f"{name}, {current.format} : "
                    f"{self._format_price(current.price_cents)}"
                )
                if (
                    favorite.price_cents is not None
                    and favorite.format is not None
                    and self._normalize(favorite.format) == self._normalize(current.format)
                ):
                    text += (
                        f", contre {self._format_price(favorite.price_cents)} "
                        "au dernier achat"
                    )
                amount = "un" if favorite_quantity == 1 else str(favorite_quantity)
                text += f". J'en ajoute {amount} ?"
                return ConversationResponse(text, should_end_session=False)
        products = products[:MAX_SEARCH_RESULTS]
        if len(products) > 1:
            saved = self.state_store.save_choices(
                user_key,
                session_key,
                term,
                products[:MAX_SEARCH_RESULTS],
                quantity,
                expires_at,
            )
            if not saved:
                return ConversationResponse(
                    "Un ajout est déjà en cours. Vérifiez votre panier avant de réessayer."
                )
            return ConversationResponse(
                favorite_notice + self._choice_prompt(products[:MAX_SEARCH_RESULTS], quantity),
                elicit_slot="choice",
                should_end_session=False,
            )
        product = products[0]
        saved = self.state_store.save_quantity(
            user_key,
            session_key,
            term,
            product,
            quantity,
            expires_at,
        )
        if not saved:
            return ConversationResponse(
                "Un ajout est déjà en cours. Vérifiez votre panier avant de réessayer."
            )
        pending = PendingAction(
            status="quantity",
            search_term=term,
            product=product,
            quantity=quantity,
            expires_at=expires_at,
        )
        response = self._handle_quantity(user_key, session_key, pending, quantity_value)
        if favorite_notice:
            return replace(response, text=favorite_notice + response.text)
        return response

    def choose_product(self, user_id, session_id, choice_value, quantity_value=None):
        scope = self._scope(user_id, session_id)
        if scope is None:
            return ConversationResponse(
                "Je ne peux pas associer ce choix à une session Alexa. Rien n'a été ajouté."
            )
        user_key, session_key = scope
        pending = self.state_store.get_pending(user_key, session_key)
        if pending is not None and pending.status == "favorite_confirm":
            return self._handle_favorite_quantity(
                user_key, session_key, pending,
                quantity_value if quantity_value is not None else choice_value,
            )
        if pending is not None and pending.status in (
            "quantity",
            "quantity_after_choice",
        ):
            return self._handle_quantity(
                user_key, session_key, pending,
                quantity_value if quantity_value is not None else choice_value,
            )
        if pending is None or pending.status != "choose":
            return ConversationResponse(
                "Aucun choix de produit n'est en attente. Recommencez la recherche."
            )
        if choice_value is None:
            choice_value, quantity_value = quantity_value, None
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

    def _handle_favorite_quantity(self, user_key, session_key, pending, value):
        quantity = self._parse_quantity(value)
        if quantity is None:
            if not self.state_store.update_favorite_quantity(
                user_key, session_key, pending.product, None
            ):
                return ConversationResponse(
                    "Cette proposition n'est plus modifiable. Rien n'a été ajouté."
                )
            return ConversationResponse(
                f"Donnez un nombre entre 1 et {self.max_quantity}.",
                elicit_slot="quantity",
                should_end_session=False,
            )
        selected = self.state_store.claim_favorite_quantity(
            user_key, session_key, pending.product, quantity
        )
        if selected is None:
            return ConversationResponse(
                "Cette proposition n'est plus modifiable. Rien n'a été ajouté."
            )
        amount = "un" if quantity == 1 else str(quantity)
        return self._add_claimed_product(
            user_key, session_key, selected,
            success_text=f"J'en ai ajouté {amount} au panier.",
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
        if not self.state_store.save_confirmation(
            user_key,
            session_key,
            pending.search_term,
            pending.product,
            quantity,
            int(self.now()) + self.pending_lifetime_seconds,
        ):
            return ConversationResponse(
                "La demande a expiré. Recommencez la recherche. Rien n'a été ajouté."
            )
        return ConversationResponse(
            self._confirmation_prompt(pending.product, quantity),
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

    def _add_claimed_product(self, user_key, session_key, pending, success_text=None):
        try:
            if pending.status != "favorite_confirm":
                self.gateway.verify_current(pending.product)
            self.cart_adder.add_product(
                pending.product.product_id, pending.quantity
            )
        except PicnicProductChanged:
            self.state_store.complete_addition(user_key, session_key, False)
            return ConversationResponse(
                "Le format ou le prix a changé depuis le récapitulatif. "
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
        return ConversationResponse(
            success_text or "Le produit a été ajouté à votre panier Picnic."
        )

    def refuse(self, user_id, session_id):
        scope = self._scope(user_id, session_id)
        if scope is None:
            return ConversationResponse("D'accord. Aucun produit n'a été ajouté.")
        fallback = self.state_store.decline_favorite(*scope)
        if fallback is not None:
            if fallback.status == "choose":
                return ConversationResponse(
                    self._choice_prompt(fallback.candidates, fallback.quantity),
                    elicit_slot="choice",
                    should_end_session=False,
                )
            return self._handle_quantity(
                *scope, fallback,
                str(fallback.quantity) if fallback.quantity is not None else None,
            )
        return self._discard_pending(*scope)

    def _discard_pending(self, user_key, session_key):
        removed = self.state_store.discard_pending(user_key, session_key)
        if removed:
            return ConversationResponse("D'accord. Aucun produit n'a été ajouté.")
        return ConversationResponse(
            "Aucun produit en attente de confirmation. Rien n'a été ajouté."
        )

    def cancel(self, user_id, session_id):
        scope = self._scope(user_id, session_id)
        if scope is None:
            return ConversationResponse("D'accord. Aucun produit n'a été ajouté.")
        return self._discard_pending(*scope)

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
    def _extract_explicit_quantity(search_term, patterns, locale_parser):
        match = patterns.quantity_prefix.fullmatch(search_term)
        if match is None:
            return search_term, None
        quantity = match.group("quantity").casefold()
        return (
            match.group("product").strip(),
            locale_parser.normalize_quantity(quantity),
        )

    @classmethod
    def _extract_product_request(cls, search_term, locale_parser, patterns):
        quantity = None
        match = patterns.pack_quantity_prefix.fullmatch(search_term)
        pack_requested = match is not None
        if match is not None:
            quantity = locale_parser.normalize_quantity(
                match.group("quantity").casefold()
            )
            term = match.group("product")
        else:
            term, quantity = cls._extract_explicit_quantity(
                search_term, patterns, locale_parser
            )

        count_match = patterns.pack_count_query.search(term)
        requested_pack_count = (
            cls._parse_count(count_match.group("count"), locale_parser)
            if count_match
            else None
        )
        if count_match is not None:
            container_phrase = count_match.group("container_phrase") or ""
            term = (
                term[: count_match.start()]
                + container_phrase
                + term[count_match.end() :]
            )
        elif pack_requested:
            count_match = patterns.pack_count_prefix_query.fullmatch(term)
            if count_match is not None:
                requested_pack_count = cls._parse_count(
                    count_match.group("count"), locale_parser
                )
                container_phrase = count_match.group("container_phrase") or ""
                term = f"{container_phrase} {count_match.group('product')}"
            elif term.strip().isdecimal():
                requested_pack_count = cls._parse_count(
                    term.strip(), locale_parser
                )
                term = ""

        pack_size = patterns.pack_measure_query.search(term)
        pack_count = requested_pack_count
        if pack_size is not None:
            pack_count = cls._parse_count(
                pack_size.group("count"), locale_parser
            )
        measure_match = pack_size or patterns.measure_query.search(term)
        measure = (
            locale_parser.to_base_measure(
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

        if measure_match is not None:
            search_measure = locale_parser.format_measure_for_search(
                measure_match.group("amount"), measure_match.group("unit")
            )
            term = (
                term[: measure_match.start()]
                + search_measure
                + term[measure_match.end() :]
            )
        term = _PACK_WORD.sub(" ", term)
        term = re.sub(
            r"^\s*(?:(?:de|du|des)\s+|d['’]\s*)+",
            "",
            term,
            flags=re.IGNORECASE,
        )
        term = " ".join(term.split()).strip(" ,.;")

        if quantity is None:
            match = patterns.item_quantity_prefix.fullmatch(term)
            if match is not None:
                quantity = locale_parser.normalize_quantity(
                    match.group("quantity").casefold()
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
    def _matches_product_format(
        cls, product_format, preference, locale_parser, patterns
    ):
        if not isinstance(product_format, str):
            return False
        match = patterns.product_format.match(product_format)
        if match is None:
            return False
        pack_count = (
            cls._parse_count(match.group("count"), locale_parser)
            if match.group("count")
            else None
        )
        measure = locale_parser.to_base_measure(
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
    def _parse_count(value, locale_parser):
        try:
            normalized = locale_parser.normalize_quantity(value)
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
