import json
from pathlib import Path
from types import SimpleNamespace

from ask_sdk_model import Intent, Slot

from picnic_skill.conversation import ConversationResponse
from picnic_skill.skill import ChooseProductHandler, _response


class FakeResponseBuilder:
    def __init__(self):
        self.directive = None
        self.response = object()

    def speak(self, _text):
        return self

    def ask(self, _text):
        return self

    def add_directive(self, directive):
        self.directive = directive
        return self

    def set_should_end_session(self, _should_end_session):
        return self


def test_elicitation_clears_an_invalid_quantity_slot():
    intent = Intent(
        name="AjouterProduit",
        slots={
            "product": Slot(name="product", value="lait"),
            "quantity": Slot(name="quantity", value="21"),
        },
    )
    builder = FakeResponseBuilder()
    handler_input = SimpleNamespace(response_builder=builder)

    response = _response(
        handler_input,
        ConversationResponse(
            "Donnez une quantité valide.",
            elicit_slot="quantity",
            should_end_session=False,
        ),
        intent,
    )

    assert response is builder.response
    assert builder.directive.updated_intent.slots["quantity"].value is None
    assert builder.directive.updated_intent.slots["product"].value == "lait"
    assert intent.slots["quantity"].value == "21"


def test_elicitation_adds_a_missing_slot_to_updated_intent():
    intent = Intent(name="AjouterProduit", slots={})
    builder = FakeResponseBuilder()

    _response(
        SimpleNamespace(response_builder=builder),
        ConversationResponse(
            "Quel produit ?",
            elicit_slot="product",
            should_end_session=False,
        ),
        intent,
    )

    assert builder.directive.updated_intent.slots["product"].name == "product"


def test_choose_product_handler_passes_choice_and_quantity_slots():
    class FakeConversation:
        def __init__(self):
            self.arguments = None

        def choose_product(self, *arguments):
            self.arguments = arguments
            return ConversationResponse("Choix reçu.")

    conversation = FakeConversation()
    handler = ChooseProductHandler(conversation)
    intent = Intent(
        name="ChoisirProduitIntent",
        slots={
            "choice": Slot(name="choice", value="2"),
            "quantity": Slot(name="quantity", value="4"),
        },
    )
    request = SimpleNamespace(type="IntentRequest", intent=intent)
    handler_input = SimpleNamespace(
        request_envelope=SimpleNamespace(
            request=request,
            session=SimpleNamespace(
                session_id="session",
                user=SimpleNamespace(user_id="user"),
            ),
            context=None,
        ),
        response_builder=FakeResponseBuilder(),
    )

    handler.handle(handler_input)

    assert conversation.arguments == ("user", "session", "2", "4")


def test_search_query_utterances_do_not_include_other_slots():
    model_path = Path(__file__).resolve().parents[1] / "models" / "fr-FR-intents.json"
    model = json.loads(model_path.read_text(encoding="utf-8"))

    for intent in model["languageModel"]["intents"]:
        slots = intent.get("slots", [])
        phrase_slots = {
            slot["name"]
            for slot in slots
            if slot["type"] == "AMAZON.SearchQuery"
        }
        other_slots = {
            slot["name"] for slot in slots if slot["name"] not in phrase_slots
        }
        if not phrase_slots:
            continue
        for sample in intent["samples"]:
            assert all(f"{{{slot_name}}}" not in sample for slot_name in other_slots)
