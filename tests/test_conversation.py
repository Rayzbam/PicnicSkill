from dataclasses import replace
from types import SimpleNamespace

import pytest

from picnic_skill.conversation import PicnicConversation
from picnic_skill.home_assistant import HomeAssistantServiceError
from picnic_skill.picnic import (
    PicnicOperationError,
    PicnicProductChanged,
    ProductSnapshot,
)
from picnic_skill.state import StateStore


PRODUCT = ProductSnapshot(
    product_id="s100",
    name="Lait demi-écrémé",
    brand="Marque",
    format="1 L",
    price_cents=149,
)
SECOND_PRODUCT = ProductSnapshot(
    product_id="s200",
    name="Lait entier",
    brand="Autre marque",
    format="1 L",
    price_cents=159,
)
THIRD_PRODUCT = ProductSnapshot(
    product_id="s300",
    name="Lait bio",
    brand="Bio",
    format="1 L",
    price_cents=189,
)
FOURTH_PRODUCT = ProductSnapshot(
    product_id="s400",
    name="Lait sans lactose",
    brand="Autre",
    format="1 L",
    price_cents=199,
)
PACK_50CL_PRODUCT = ProductSnapshot(
    product_id="s500",
    name="Lait demi-écrémé",
    brand="Pâturages",
    format="6 x 50 cl",
    price_cents=509,
)
SINGLE_1L_PRODUCT = ProductSnapshot(
    product_id="s600",
    name="Lait frais demi-écrémé",
    brand="Candia",
    format="1 L",
    price_cents=139,
)
PACK_1L_PRODUCT = ProductSnapshot(
    product_id="s700",
    name="Lait demi-écrémé",
    brand="Pâturages",
    format="6 x 1 L",
    price_cents=619,
)


class FakeGateway:
    def __init__(self, result=PRODUCT, error=None, verification_error=None):
        self.result = result
        self.error = error
        self.verification_error = verification_error
        self.search_terms = []
        self.search_limits = []
        self.article_ids = []
        self.verified_ids = []
        self.additions = []

    def search(self, term, max_results=3):
        self.search_terms.append(term)
        self.search_limits.append(max_results)
        if self.error:
            raise self.error
        if self.result is None:
            return []
        if isinstance(self.result, (list, tuple)):
            return list(self.result)
        return [self.result]

    def get_article(self, product_id):
        self.article_ids.append(product_id)
        products = self.result if isinstance(self.result, (list, tuple)) else [self.result]
        return next(
            (product for product in products if product.product_id == product_id),
            None,
        )

    def verify_current(self, product):
        self.verified_ids.append(product.product_id)
        if self.verification_error:
            raise self.verification_error
        return product


class FakeCartAdder:
    def __init__(self, error=None):
        self.error = error
        self.additions = []

    def add_product(self, product_id, quantity):
        if self.error:
            raise self.error
        self.additions.append((product_id, quantity))


def make_conversation(tmp_path, gateway, now=None, cart_adder=None):
    store = StateStore(tmp_path / "state.sqlite3", now=now)
    return PicnicConversation(
        gateway,
        cart_adder or FakeCartAdder(),
        store,
        b"test HMAC key with enough bytes for SHA-256",
        now=now,
    )


class FakeFavorites:
    def __init__(self, product_id="s200", price=125, format="1 L"):
        self.favorite = SimpleNamespace(
            product_id=product_id, format=format, price_cents=price
        )
        self.refreshes = 0
        self.seen_ids = []

    def schedule_refresh(self):
        self.refreshes += 1

    def most_recent(self, products):
        self.seen_ids = [product.product_id for product in products]
        if self.favorite.product_id in self.seen_ids:
            return self.favorite
        return None


def test_favorite_is_confirmed_once_without_rechecking(tmp_path):
    gateway = FakeGateway([PRODUCT, SECOND_PRODUCT, THIRD_PRODUCT])
    adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=adder)
    conversation.favorites = FakeFavorites()

    result = conversation.add_product("user", "session", "lait", None)
    assert "Lait entier" in result.text
    assert "1,59 euros" in result.text
    assert "1,25 euros" in result.text
    assert result.text.endswith("J'en ajoute un ?")
    assert conversation.favorites.refreshes == 1
    assert adder.additions == []
    assert "Aucun produit exact" in conversation.confirm("user", "other").text

    conversation.confirm("user", "session")
    conversation.confirm("user", "session")
    assert gateway.article_ids == ["s200"]
    assert gateway.verified_ids == []
    assert adder.additions == [("s200", 1)]


@pytest.mark.parametrize("price,format", [(None, "1 L"), (125, None), (125, "2 L")])
def test_uncertain_historical_price_is_not_announced(tmp_path, price, format):
    conversation = make_conversation(tmp_path, FakeGateway([PRODUCT, SECOND_PRODUCT]))
    conversation.favorites = FakeFavorites(price=price, format=format)

    result = conversation.add_product("user", "session", "lait", "2")
    assert "dernier achat" not in result.text
    assert result.text.endswith("J'en ajoute 2 ?")


@pytest.mark.parametrize(
    ("name", "brand", "expected_name"),
    [
        (
            "Monique Ranou Lardons de volaille fumés",
            "Monique Ranou",
            "Monique Ranou Lardons de volaille fumés",
        ),
        (
            "Lardons de volaille fumés",
            "Monique Ranou",
            "Lardons de volaille fumés Monique Ranou",
        ),
        ("Lardons ACME", "Acme", "Lardons ACME"),
        ("Lardons Acmeline", "Acme", "Lardons Acmeline Acme"),
        ("Lardons", None, "Lardons"),
        ("Lardons  Monique   Ranou", "Monique Ranou", "Lardons Monique Ranou"),
    ],
)
def test_recent_purchase_prompt_is_short_and_preserves_product_details(
    tmp_path, name, brand, expected_name
):
    product = replace(PRODUCT, name=name, brand=brand, format="2 x 75 g", price_cents=189)
    gateway = FakeGateway(product)
    adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=adder)
    conversation.favorites = FakeFavorites(
        product_id=product.product_id, price=185, format=product.format
    )

    result = conversation.add_product("user", "session", "lardons", None)

    assert result.text == (
        f"{expected_name}, 2 x 75 g : 1,89 euros, "
        "contre 1,85 euros au dernier achat. J'en ajoute un ?"
    )
    assert result.should_end_session is False
    assert result.elicit_slot is None
    assert adder.additions == []
    conversation.confirm("user", "session")
    assert adder.additions == [(product.product_id, 1)]


@pytest.mark.parametrize("slot", ["choice", "quantity", "add_quantity"])
@pytest.mark.parametrize("quantity", ["1", "2", "20"])
def test_quantity_reply_adds_announced_favorite_once_without_confirmation(
    tmp_path, slot, quantity
):
    gateway = FakeGateway([PRODUCT, SECOND_PRODUCT])
    adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=adder)
    conversation.favorites = FakeFavorites()
    conversation.add_product("user", "session", "lait", None)

    if slot == "add_quantity":
        result = conversation.add_product("user", "session", None, quantity)
    else:
        result = conversation.choose_product(
            "user", "session",
            quantity if slot == "choice" else None,
            quantity if slot == "quantity" else None,
        )

    amount = "un" if quantity == "1" else quantity
    assert result.text == f"J'en ai ajouté {amount} au panier."
    assert adder.additions == [("s200", int(quantity))]
    assert gateway.article_ids == ["s200"]
    assert gateway.verified_ids == []
    conversation.choose_product("user", "session", quantity)
    conversation.confirm("user", "session")
    assert adder.additions == [("s200", int(quantity))]


@pytest.mark.parametrize("initial_quantity", [None, "3"])
def test_bare_quantity_slot_selects_classic_option_without_changing_amount(
    tmp_path, initial_quantity
):
    gateway = FakeGateway([PRODUCT, SECOND_PRODUCT, THIRD_PRODUCT])
    adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=adder)
    conversation.add_product("user", "session", "lait", initial_quantity)

    response = conversation.choose_product("user", "session", None, "2")

    if initial_quantity is None:
        assert response.elicit_slot == "quantity"
        assert "Lait entier" in response.text
        assert adder.additions == []
        conversation.choose_product("user", "session", None, "4")
        assert adder.additions == [("s200", 4)]
    else:
        assert adder.additions == [("s200", 3)]

@pytest.mark.parametrize("quantity", ["0", "21", "-1", "deux", None])
def test_invalid_favorite_quantity_blocks_old_quantity_until_corrected(
    tmp_path, quantity
):
    gateway = FakeGateway(PRODUCT)
    adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=adder)
    conversation.favorites = FakeFavorites(product_id="s100")
    conversation.add_product("user", "session", "lait", None)

    result = conversation.choose_product("user", "session", None, quantity)
    assert result.elicit_slot == "quantity"
    assert "entre 1 et 20" in result.text
    conversation.confirm("user", "session")
    assert adder.additions == []
    result = conversation.choose_product("user", "session", None, "2")
    assert result.text == "J'en ai ajouté 2 au panier."
    assert adder.additions == [("s100", 2)]


@pytest.mark.parametrize("scope", [("user", "other"), ("other", "session")])
def test_quantity_reply_cannot_add_another_sessions_favorite(tmp_path, scope):
    adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, FakeGateway(PRODUCT), cart_adder=adder)
    conversation.favorites = FakeFavorites(product_id="s100")
    conversation.add_product("user", "session", "lait", None)
    conversation.choose_product(*scope, "2")
    assert adder.additions == []
    conversation.confirm("user", "session")
    assert adder.additions == [("s100", 1)]


@pytest.mark.parametrize("action", ["expire", "cancel", "refuse"])
def test_quantity_reply_does_not_add_a_discarded_favorite(tmp_path, action):
    clock = [1000]
    adder = FakeCartAdder()
    conversation = make_conversation(
        tmp_path, FakeGateway(PRODUCT), now=lambda: clock[0], cart_adder=adder
    )
    conversation.favorites = FakeFavorites(product_id="s100")
    conversation.add_product("user", "session", "lait", None)
    if action == "expire":
        clock[0] += 601
    elif action == "cancel":
        conversation.cancel("user", "session")
    else:
        conversation.refuse("user", "session")
    response = conversation.choose_product("user", "session", "2")
    assert "ai ajouté" not in response.text
    assert adder.additions == []


def test_failed_quantity_addition_never_announces_success_or_retries(tmp_path):
    gateway = FakeGateway(PRODUCT)
    adder = FakeCartAdder(error=HomeAssistantServiceError("failed"))
    conversation = make_conversation(tmp_path, gateway, cart_adder=adder)
    conversation.favorites = FakeFavorites(product_id="s100")
    conversation.add_product("user", "session", "lait", None)
    response = conversation.choose_product("user", "session", None, "2")
    assert "ne peux pas confirmer" in response.text
    assert "ai ajouté" not in response.text
    adder.error = None
    conversation.choose_product("user", "session", None, "2")
    conversation.confirm("user", "session")
    assert adder.additions == []


def test_favorite_refusal_offers_classic_three_results_and_preserves_quantity(tmp_path):
    gateway = FakeGateway([PRODUCT, SECOND_PRODUCT, THIRD_PRODUCT])
    adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=adder)
    conversation.favorites = FakeFavorites()
    conversation.add_product("user", "session", "lait", "2")

    refused = conversation.refuse("user", "session")
    assert refused.elicit_slot == "choice"
    assert all(product.name in refused.text for product in (PRODUCT, SECOND_PRODUCT, THIRD_PRODUCT))
    assert adder.additions == []
    conversation.choose_product("user", "session", "1")
    assert adder.additions == [("s100", 2)]
    assert gateway.verified_ids == ["s100"]


@pytest.mark.parametrize("quantity", [None, "3"])
def test_single_favorite_refusal_restores_classic_quantity_flow(tmp_path, quantity):
    gateway = FakeGateway(PRODUCT)
    adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=adder)
    conversation.favorites = FakeFavorites(product_id="s100")
    conversation.add_product("user", "session", "lait", quantity)

    refused = conversation.refuse("user", "session")
    assert adder.additions == []
    if quantity is None:
        assert refused.elicit_slot == "quantity"
        conversation.choose_product("user", "session", None, "1")
    else:
        assert "Voulez-vous ajouter ce produit exact" in refused.text
    conversation.confirm("user", "session")
    assert adder.additions == [("s100", int(quantity or "1"))]
    assert gateway.verified_ids == ["s100"]


def test_invalid_explicit_quantity_never_defaults_to_one_for_favorite(tmp_path):
    gateway = FakeGateway(PRODUCT)
    conversation = make_conversation(tmp_path, gateway)
    conversation.favorites = FakeFavorites(product_id="s100")

    response = conversation.add_product("user", "session", "lait", "21")
    assert response.elicit_slot == "quantity"
    assert gateway.article_ids == []
    assert "Aucun produit exact" in conversation.confirm("user", "session").text


def test_favorite_outside_filtered_format_is_not_selected(tmp_path):
    gateway = FakeGateway([PACK_50CL_PRODUCT, PACK_1L_PRODUCT])
    conversation = make_conversation(tmp_path, gateway)
    conversation.favorites = FakeFavorites(product_id="s500")

    conversation.add_product("user", "session", "lait 6 x 1 l", None)
    assert conversation.favorites.seen_ids == ["s700"]
    assert gateway.article_ids == []


def test_favorite_is_found_beyond_first_three_filtered_results(tmp_path):
    products = [
        replace(PACK_1L_PRODUCT, product_id=f"s{index}", name=f"Lait {index}")
        for index in range(4)
    ]
    gateway = FakeGateway(products)
    conversation = make_conversation(tmp_path, gateway)
    conversation.favorites = FakeFavorites(product_id="s3")

    response = conversation.add_product("user", "session", "lait 6 x 1 l", None)
    assert "Lait 3" in response.text
    assert gateway.article_ids == ["s3"]
    fallback = conversation.refuse("user", "session")
    assert fallback.elicit_slot == "choice"
    assert "Lait 3" not in fallback.text


def test_failed_favorite_lookup_announces_classic_fallback(tmp_path):
    gateway = FakeGateway([PRODUCT, SECOND_PRODUCT])
    adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=adder)
    conversation.favorites = FakeFavorites()

    def fail(_product_id):
        raise PicnicOperationError("unavailable")

    gateway.get_article = fail
    response = conversation.add_product("user", "session", "lait", None)
    assert "ne peux pas vérifier votre achat récent" in response.text
    assert response.elicit_slot == "choice"
    assert adder.additions == []


@pytest.mark.parametrize("current", [
    None, replace(PRODUCT, product_id="wrong"), replace(PRODUCT, price_cents=None),
    replace(PRODUCT, format=None),
])
def test_unverifiable_favorite_never_creates_confirmation(tmp_path, current):
    gateway = FakeGateway(PRODUCT)
    gateway.get_article = lambda _id: current
    adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=adder)
    conversation.favorites = FakeFavorites(product_id="s100")

    response = conversation.add_product("user", "session", "lait", None)
    assert "ne peux pas vérifier votre achat récent" in response.text
    assert response.elicit_slot == "quantity"
    conversation.confirm("user", "session")
    assert adder.additions == []


def test_favorite_expiration_and_cancel_never_add(tmp_path):
    clock = [1000]
    adder = FakeCartAdder()
    conversation = make_conversation(
        tmp_path, FakeGateway(PRODUCT), now=lambda: clock[0], cart_adder=adder
    )
    conversation.favorites = FakeFavorites(product_id="s100")
    conversation.add_product("user", "session", "lait", None)
    clock[0] += 601
    conversation.confirm("user", "session")
    conversation.add_product("user", "session", "lait", None)
    conversation.cancel("user", "session")
    conversation.confirm("user", "session")
    assert adder.additions == []


@pytest.mark.parametrize(
    ("total", "expected"), [(0, "0,00 euros"), (1234, "12,34 euros")]
)
def test_cart_total_is_announced_without_adding_a_product(tmp_path, total, expected):
    gateway = FakeGateway()
    gateway.get_cart_total = lambda: total
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    response = conversation.cart_total()

    assert expected in response.text
    assert response.should_end_session
    assert cart_adder.additions == []


def test_cart_total_failure_is_announced_without_adding_a_product(tmp_path):
    gateway = FakeGateway()
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    def fail():
        raise PicnicOperationError("unavailable")

    gateway.get_cart_total = fail
    response = conversation.cart_total()

    assert "ne peux pas consulter" in response.text
    assert cart_adder.additions == []


def test_success_adds_exact_id_only_after_yes(tmp_path):
    gateway = FakeGateway()
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product("user", "session", "lait", None)
    assert result.elicit_slot == "quantity"
    assert "Lait demi-écrémé" in result.text
    assert "1,49 euros" in result.text
    assert cart_adder.additions == []

    result = conversation.add_product("user", "session", "lait", "2")
    assert "Voulez-vous ajouter ce produit exact" in result.text
    assert "2,98 euros" in result.text
    assert gateway.article_ids == []
    assert cart_adder.additions == []

    result = conversation.confirm("user", "session")
    assert "ajouté à votre panier" in result.text
    assert gateway.verified_ids == ["s100"]
    assert cart_adder.additions == [("s100", 2)]


def test_single_result_uses_quantity_already_given_in_initial_request(tmp_path):
    gateway = FakeGateway()
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product("user", "session", "lait", "3")

    assert "Voulez-vous ajouter ce produit exact" in result.text
    assert "Combien" not in result.text
    assert gateway.article_ids == []
    assert cart_adder.additions == []
    conversation.confirm("user", "session")
    assert cart_adder.additions == [("s100", 3)]


def test_explicit_quantity_phrase_is_stripped_before_picnic_search(tmp_path):
    gateway = FakeGateway()
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product(
        "user", "session", "deux unités de pain", None
    )

    assert gateway.search_terms == ["pain"]
    assert "Pour 2 unités" in result.text
    assert "Voulez-vous ajouter ce produit exact" in result.text
    conversation.confirm("user", "session")
    assert cart_adder.additions == [("s100", 2)]


def test_out_of_range_quantity_phrase_is_stripped_and_reprompted(tmp_path):
    gateway = FakeGateway()
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product(
        "user", "session", "21 unités de pain", None
    )

    assert gateway.search_terms == ["pain"]
    assert result.elicit_slot == "quantity"
    assert "entre 1 et 20" in result.text
    assert gateway.article_ids == []
    assert cart_adder.additions == []


def test_multiple_results_are_limited_to_three_and_selected_exactly(tmp_path):
    gateway = FakeGateway(
        result=[PRODUCT, SECOND_PRODUCT, THIRD_PRODUCT, FOURTH_PRODUCT]
    )
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product("user", "session", "lait", None)
    assert result.elicit_slot == "choice"
    assert "Option 1. Lait demi-écrémé" in result.text
    assert "Option 2. Lait entier" in result.text
    assert "Option 3. Lait bio" in result.text
    assert "Lait sans lactose" not in result.text
    assert gateway.article_ids == []
    assert cart_adder.additions == []

    invalid_choice = conversation.choose_product("user", "session", "4")
    assert invalid_choice.elicit_slot == "choice"
    assert cart_adder.additions == []

    result = conversation.choose_product("user", "session", "2")
    assert result.elicit_slot == "quantity"
    assert "Lait entier" in result.text
    assert gateway.article_ids == []
    assert cart_adder.additions == []

    result = conversation.add_product("user", "session", "lait", "1")
    assert "ajouté à votre panier" in result.text
    assert "Voulez-vous ajouter ce produit exact" not in result.text
    assert gateway.verified_ids == ["s200"]
    assert cart_adder.additions == [("s200", 1)]


def test_multiple_results_keep_initial_quantity_after_product_selection(tmp_path):
    gateway = FakeGateway(result=[PRODUCT, SECOND_PRODUCT, THIRD_PRODUCT])
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product(
        "user", "session", "deux unités de lait", None
    )
    assert result.elicit_slot == "choice"
    assert "Vous avez demandé 2 unités" in result.text
    assert gateway.search_terms == ["lait"]

    result = conversation.choose_product("user", "session", "3")
    assert "ajouté à votre panier" in result.text
    assert "Voulez-vous ajouter ce produit exact" not in result.text
    assert "Combien" not in result.text
    assert gateway.verified_ids == ["s300"]
    assert cart_adder.additions == [("s300", 2)]


def test_quantity_can_be_given_with_product_choice(tmp_path):
    gateway = FakeGateway(result=[PRODUCT, SECOND_PRODUCT])
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)
    conversation.add_product("user", "session", "lait", None)

    result = conversation.choose_product("user", "session", "2", "4")

    assert "ajouté à votre panier" in result.text
    assert "Voulez-vous ajouter ce produit exact" not in result.text
    assert gateway.verified_ids == ["s200"]
    assert cart_adder.additions == [("s200", 4)]


def test_quantity_answered_in_followup_choice_intent_adds_without_confirmation(
    tmp_path,
):
    gateway = FakeGateway(result=[PRODUCT, SECOND_PRODUCT])
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)
    conversation.add_product("user", "session", "lait", None)
    choice = conversation.choose_product("user", "session", "2")
    assert choice.elicit_slot == "quantity"

    result = conversation.choose_product("user", "session", "2", "3")

    assert "ajouté à votre panier" in result.text
    assert "Voulez-vous ajouter ce produit exact" not in result.text
    assert gateway.verified_ids == ["s200"]
    assert cart_adder.additions == [("s200", 3)]


def test_single_utterance_quantity_for_unique_result_still_requires_confirmation(
    tmp_path,
):
    gateway = FakeGateway()
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product(
        "user", "session", "une baguette de pain", None
    )

    assert gateway.search_terms == ["baguette de pain"]
    assert "Pour 1 unité" in result.text
    assert "Voulez-vous ajouter ce produit exact" in result.text
    assert cart_adder.additions == []


def test_pack_search_excludes_single_product_formats_and_keeps_choice_short(
    tmp_path,
):
    gateway = FakeGateway(
        result=[PACK_50CL_PRODUCT, SINGLE_1L_PRODUCT, PACK_1L_PRODUCT]
    )
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product("user", "session", "un pack de lait", None)

    assert gateway.search_terms == ["lait"]
    assert gateway.search_limits == [10]
    assert "Option 1. Lait demi-écrémé" in result.text
    assert "Option 2. Lait demi-écrémé" in result.text
    assert "Candia" not in result.text
    assert result.elicit_slot == "choice"

    result = conversation.choose_product("user", "session", "1")

    assert "ajouté à votre panier" in result.text
    assert "Voulez-vous ajouter ce produit exact" not in result.text
    assert gateway.verified_ids == ["s500"]
    assert cart_adder.additions == [("s500", 1)]


def test_pack_volume_filter_auto_selects_the_only_matching_pack(tmp_path):
    gateway = FakeGateway(
        result=[PACK_50CL_PRODUCT, SINGLE_1L_PRODUCT, PACK_1L_PRODUCT]
    )
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product(
        "user", "session", "un pack de lait 50cl", None
    )

    assert gateway.search_terms == ["lait 50cl"]
    assert "format 6 x 50 cl" in result.text
    assert "Candia" not in result.text
    assert result.elicit_slot is None
    assert "Voulez-vous ajouter ce produit exact" in result.text
    assert cart_adder.additions == []
    conversation.confirm("user", "session")
    assert cart_adder.additions == [("s500", 1)]


def test_spoken_pack_count_and_capacity_match_the_requested_format(tmp_path):
    smaller_pack = ProductSnapshot(
        product_id="s800",
        name="Lait demi-écrémé",
        brand="Pâturages",
        format="3 x 50 cl",
        price_cents=259,
    )
    gateway = FakeGateway(
        result=[PACK_50CL_PRODUCT, smaller_pack, PACK_1L_PRODUCT]
    )
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product("user", "session", "lait 6x50cl", None)

    assert gateway.search_terms == ["lait 50cl"]
    assert "format 6 x 50 cl" in result.text
    assert "format 3 x 50 cl" not in result.text
    assert result.elicit_slot == "quantity"


def test_pack_count_filter_does_not_require_a_content_measure(tmp_path):
    gateway = FakeGateway(
        result=[PACK_50CL_PRODUCT, SINGLE_1L_PRODUCT, PACK_1L_PRODUCT]
    )
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product(
        "user", "session", "un pack de 6 bouteilles de lait", None
    )

    assert gateway.search_terms == ["bouteilles lait"]
    assert "format 6 x 50 cl" in result.text
    assert "format 6 x 1 L" in result.text
    assert "Candia" not in result.text
    assert result.elicit_slot == "choice"
    assert cart_adder.additions == []


def test_spoken_pack_count_word_preserves_container_words_in_search(tmp_path):
    gateway = FakeGateway(
        result=[PACK_50CL_PRODUCT, SINGLE_1L_PRODUCT, PACK_1L_PRODUCT]
    )
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product(
        "user", "session", "un pack de six bouteilles de lait", None
    )

    assert gateway.search_terms == ["bouteilles lait"]
    assert "format 6 x 50 cl" in result.text
    assert "format 6 x 1 L" in result.text
    assert "Candia" not in result.text
    assert result.elicit_slot == "choice"
    assert cart_adder.additions == []


def test_spoken_pack_count_and_measure_filter_results(tmp_path):
    gateway = FakeGateway(result=[PACK_50CL_PRODUCT, PACK_1L_PRODUCT])
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product(
        "user",
        "session",
        "un pack de six bouteille de lait cinquante cl",
        None,
    )

    assert gateway.search_terms == ["bouteille lait 50cl"]
    assert "format 6 x 50 cl" in result.text
    assert "format 6 x 1 L" not in result.text
    assert "Voulez-vous ajouter ce produit exact" in result.text
    assert cart_adder.additions == []


@pytest.mark.parametrize(
    "utterance",
    [
        "ajoute un pack de six lait cinquante cl",
        "pack de six lait cinquante cl",
        "un pack de 6 lait 50cl",
    ],
)
def test_pack_count_before_lait_is_excluded_from_search_and_filters_results(
    tmp_path, utterance
):
    smaller_pack = ProductSnapshot(
        product_id="s800",
        name="Lait demi-écrémé",
        brand="Pâturages",
        format="3 x 50 cl",
        price_cents=259,
    )
    gateway = FakeGateway(result=[PACK_50CL_PRODUCT, smaller_pack, PACK_1L_PRODUCT])
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product("user", "session", utterance, None, "fr-FR")

    assert gateway.search_terms == ["lait 50cl"]
    assert "format 6 x 50 cl" in result.text
    assert "format 3 x 50 cl" not in result.text
    assert "format 6 x 1 L" not in result.text
    assert cart_adder.additions == []


@pytest.mark.parametrize("product_name", ["légumes", "clémentines", "yaourts"])
@pytest.mark.parametrize("prefix", ["un pack de", "pack de"])
def test_pack_count_before_product_is_excluded_and_filters_results(
    tmp_path, product_name, prefix
):
    six_pack = ProductSnapshot("six", product_name, None, "6 x 50 cl", 400)
    three_pack = ProductSnapshot("three", product_name, None, "3 x 50 cl", 200)
    gateway = FakeGateway(result=[six_pack, three_pack])
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product(
        "user", "session", f"{prefix} six {product_name}", None, "fr-FR"
    )

    assert gateway.search_terms == [product_name]
    assert "format 6 x 50 cl" in result.text
    assert "format 3 x 50 cl" not in result.text
    assert cart_adder.additions == []


def test_pack_with_six_litres_keeps_the_measure_not_a_pack_count(tmp_path):
    pack = ProductSnapshot("two", "Lait", None, "2 x 6 L", 400)
    different_measure = ProductSnapshot("six", "Lait", None, "6 x 1 L", 200)
    gateway = FakeGateway(result=[pack, different_measure])
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product(
        "user", "session", "un pack de 6 litres de lait", None, "fr-FR"
    )

    assert gateway.search_terms == ["6l de lait"]
    assert "format 2 x 6 L" in result.text
    assert "format 6 x 1 L" not in result.text
    assert cart_adder.additions == []


def test_full_add_product_utterance_cleans_skill_command_before_search(tmp_path):
    gateway = FakeGateway(result=[PACK_50CL_PRODUCT])
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product(
        "user",
        "session",
        "ajoute un pack de six bouteilles de lait cinquante cl",
        None,
        "fr-FR",
    )

    assert gateway.search_terms == ["bouteilles lait 50cl"]
    assert "format 6 x 50 cl" in result.text
    assert "Voulez-vous ajouter ce produit exact" in result.text
    assert cart_adder.additions == []


def test_pack_count_in_phrase_retains_container_and_measure_in_search(tmp_path):
    gateway = FakeGateway(result=[PACK_50CL_PRODUCT])
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product(
        "user",
        "session",
        "pack de six bouteilles de lait cinquante cl",
        None,
        "fr-FR",
    )

    assert gateway.search_terms == ["bouteilles lait 50cl"]
    assert "format 6 x 50 cl" in result.text
    assert result.elicit_slot == "quantity"
    assert cart_adder.additions == []


@pytest.mark.parametrize(
    ("spoken_measure", "numeric_measure"),
    [
        ("cent", 100),
        ("cent cinquante", 150),
        ("deux cent", 200),
        ("deux cents", 200),
        ("deux cent cinquante", 250),
        ("deux-cent-cinquante", 250),
        ("trois cents", 300),
        ("trois cent cinquante", 350),
        ("quatre cents", 400),
        ("quatre cent cinquante", 450),
        ("cinq cents", 500),
        ("six cents", 600),
        ("sept cents", 700),
        ("huit cents", 800),
    ],
)
def test_spoken_pack_measure_numbers_match_picnic_formats(
    tmp_path, spoken_measure, numeric_measure
):
    product = ProductSnapshot(
        product_id=f"s{numeric_measure}",
        name="Lait demi-écrémé",
        brand="Marque",
        format=f"6 x {numeric_measure} cl",
        price_cents=399,
    )
    gateway = FakeGateway(result=[product])
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product(
        "user",
        "session",
        f"un pack de six bouteilles de lait {spoken_measure} cl",
        None,
    )

    assert gateway.search_terms == [
        f"bouteilles lait {numeric_measure}cl"
    ]
    assert f"format 6 x {numeric_measure} cl" in result.text
    assert "Voulez-vous ajouter ce produit exact" in result.text
    assert cart_adder.additions == []


def test_pack_count_without_a_product_asks_for_product_before_search(tmp_path):
    gateway = FakeGateway(result=[PACK_50CL_PRODUCT])
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product("user", "session", "un pack de 6", None)

    assert result.elicit_slot == "product"
    assert gateway.search_terms == []
    assert cart_adder.additions == []


def test_pack_mass_measure_is_case_insensitive_and_unit_normalized(tmp_path):
    half_kilogram_pack = ProductSnapshot(
        product_id="s900",
        name="Farine",
        brand="Marque",
        format="4 X 0,5 KG",
        price_cents=399,
    )
    single_500_gram_product = ProductSnapshot(
        product_id="s901",
        name="Farine",
        brand="Autre",
        format="500 g",
        price_cents=199,
    )
    gateway = FakeGateway(
        result=[half_kilogram_pack, single_500_gram_product, PACK_50CL_PRODUCT]
    )
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product(
        "user", "session", "un pack de farine 500G", None
    )

    assert gateway.search_terms == ["farine 500g"]
    assert "format 4 X 0,5 KG" in result.text
    assert "Autre" not in result.text
    assert "Pour 1 unité" in result.text
    assert "Voulez-vous ajouter ce produit exact" in result.text


def test_standalone_spoken_mass_is_retained_in_picnic_search(tmp_path):
    minced_meat = ProductSnapshot(
        product_id="s902",
        name="Viande hachée",
        brand="Marque",
        format="500 g",
        price_cents=499,
    )
    gateway = FakeGateway(result=[minced_meat])
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product(
        "user", "session", "viande hachée cinq cents grammes", None, "fr-FR"
    )

    assert gateway.search_terms == ["viande hachée 500g"]
    assert "format 500 g" in result.text
    assert result.elicit_slot == "quantity"
    assert cart_adder.additions == []


def test_spoken_negative_discount_is_normalized_before_picnic_search(tmp_path):
    chicken = ProductSnapshot(
        product_id="s903",
        name="Blanc de poulet",
        brand="Marque",
        format="500 g",
        price_cents=499,
    )
    gateway = FakeGateway(result=[chicken])
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product(
        "user",
        "session",
        "Ajoute blanc de poulet négatif vingt cinq pourcents",
        None,
        "fr-FR",
    )

    assert gateway.search_terms == ["blanc de poulet -25%"]
    assert "Blanc de poulet" in result.text
    assert cart_adder.additions == []


def test_requested_pack_format_with_no_match_adds_nothing(tmp_path):
    gateway = FakeGateway(result=[SINGLE_1L_PRODUCT])
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product("user", "session", "un pack de lait", None)

    assert "aucun produit" in result.text
    assert "format demandé" in result.text
    assert result.elicit_slot == "product"
    assert result.should_end_session is False
    assert cart_adder.additions == []


def test_product_selection_is_bound_to_the_original_session(tmp_path):
    gateway = FakeGateway(result=[PRODUCT, SECOND_PRODUCT])
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)
    conversation.add_product("user", "session-one", "lait", None)

    result = conversation.choose_product("user", "session-two", "1")

    assert "Aucun choix" in result.text
    assert cart_adder.additions == []


def test_no_search_result_and_picnic_error_never_add(tmp_path):
    no_result = FakeGateway(result=None)
    no_result_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, no_result, cart_adder=no_result_adder)
    result = conversation.add_product("user", "session", "introuvable", "1")
    assert "aucun produit" in result.text
    assert result.elicit_slot == "product"
    assert result.should_end_session is False
    assert conversation.confirm("user", "session").text.startswith("Aucun produit")
    assert no_result_adder.additions == []

    failure = FakeGateway(error=PicnicOperationError())
    failure_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, failure, cart_adder=failure_adder)
    result = conversation.add_product("user", "session", "lait", "1")
    assert "Rien n'a été ajouté" in result.text
    assert failure_adder.additions == []


def test_refusal_clears_pending_action_without_cart_mutation(tmp_path):
    gateway = FakeGateway()
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)
    conversation.add_product("user", "session", "lait", "1")

    result = conversation.refuse("user", "session")

    assert "Aucun produit n'a été ajouté" in result.text
    assert conversation.confirm("user", "session").text.startswith("Aucun produit")
    assert cart_adder.additions == []


def test_cancel_addition_clears_pending_action_and_keeps_skill_open(tmp_path):
    gateway = FakeGateway()
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)
    conversation.add_product("user", "session", "lait", "1")

    result = conversation.cancel_addition("user", "session")

    assert "l'ajout en attente est annulé" in result.text
    assert result.should_end_session is False
    assert conversation.confirm("user", "session").text.startswith("Aucun produit")
    assert cart_adder.additions == []


def test_cancel_addition_without_pending_action_keeps_skill_open(tmp_path):
    conversation = make_conversation(
        tmp_path, FakeGateway(), cart_adder=FakeCartAdder()
    )

    result = conversation.cancel_addition("user", "session")

    assert "Aucun ajout n'est en attente" in result.text
    assert result.should_end_session is False


def test_cancel_addition_does_not_claim_to_interrupt_an_in_progress_add(tmp_path):
    conversation = make_conversation(
        tmp_path, FakeGateway(), cart_adder=FakeCartAdder()
    )
    conversation.add_product("user", "session", "lait", "1")
    scope = conversation._scope("user", "session")
    assert conversation.state_store.claim_confirmation(*scope) is not None

    result = conversation.cancel_addition("user", "session")

    assert "déjà commencé et ne peut pas être interrompu" in result.text
    assert result.should_end_session is False


def test_confirmation_from_another_alexa_session_cannot_add(tmp_path):
    gateway = FakeGateway()
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)
    conversation.add_product("user", "session-one", "lait", "1")

    result = conversation.confirm("user", "session-two")

    assert result.text.startswith("Aucun produit")
    assert cart_adder.additions == []


def test_changed_product_is_not_added_after_confirmation(tmp_path):
    gateway = FakeGateway(verification_error=PicnicProductChanged())
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)
    conversation.add_product("user", "session", "lait", "1")

    result = conversation.confirm("user", "session")

    assert "Je n'ai rien ajouté" in result.text
    assert cart_adder.additions == []


def test_home_assistant_error_is_reported_without_repeating_add(tmp_path):
    gateway = FakeGateway()
    cart_adder = FakeCartAdder(error=HomeAssistantServiceError())
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)
    conversation.add_product("user", "session", "lait", "1")

    result = conversation.confirm("user", "session")

    assert "Vérifiez votre panier Picnic" in result.text
    assert cart_adder.additions == []
    assert conversation.confirm("user", "session").text.startswith("Aucun produit")


def test_out_of_range_quantity_keeps_request_in_quantity_stage(tmp_path):
    gateway = FakeGateway()
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product("user", "session", "lait", "21")

    assert result.elicit_slot == "quantity"
    assert "entre 1 et 20" in result.text
    assert cart_adder.additions == []


def test_unreasonably_large_quantity_is_reprompted_without_exception(tmp_path):
    gateway = FakeGateway()
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)

    result = conversation.add_product("user", "session", "lait", "9" * 5000)

    assert result.elicit_slot == "quantity"
    assert cart_adder.additions == []


def test_invalid_new_search_clears_previous_confirmation(tmp_path):
    gateway = FakeGateway()
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)
    conversation.add_product("user", "session", "lait", "1")

    result = conversation.add_product("user", "session", "x" * 121, None)

    assert "trop longue" in result.text
    assert conversation.confirm("user", "session").text.startswith("Aucun produit")
    assert cart_adder.additions == []


def test_new_product_request_without_query_clears_old_confirmation(tmp_path):
    gateway = FakeGateway()
    cart_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, gateway, cart_adder=cart_adder)
    conversation.add_product("user", "session", "lait", "1")

    result = conversation.add_product("user", "session", None, None)

    assert result.elicit_slot == "product"
    assert conversation.confirm("user", "session").text.startswith("Aucun produit")
    assert cart_adder.additions == []
