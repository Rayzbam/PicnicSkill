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


class FakeGateway:
    def __init__(self, result=PRODUCT, error=None, verification_error=None):
        self.result = result
        self.error = error
        self.verification_error = verification_error
        self.lookup_terms = []
        self.article_ids = []
        self.additions = []

    def lookup(self, term):
        self.lookup_terms.append(term)
        if self.error:
            raise self.error
        return self.result

    def get_article(self, product_id):
        self.article_ids.append(product_id)
        return self.result

    def verify_current(self, product):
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


def test_success_searches_first_item_then_adds_exact_id_only_after_yes(tmp_path):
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
    assert gateway.article_ids == ["s100"]
    assert cart_adder.additions == []

    result = conversation.confirm("user", "session")
    assert "ajouté à votre panier" in result.text
    assert cart_adder.additions == [("s100", 2)]


def test_no_search_result_and_picnic_error_never_add(tmp_path):
    no_result = FakeGateway(result=None)
    no_result_adder = FakeCartAdder()
    conversation = make_conversation(tmp_path, no_result, cart_adder=no_result_adder)
    result = conversation.add_product("user", "session", "introuvable", "1")
    assert "aucun produit" in result.text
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
