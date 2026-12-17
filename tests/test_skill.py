import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from ask_sdk_core.skill_builder import SkillBuilder
from ask_sdk_model import (
    Intent,
    IntentRequest,
    LaunchRequest,
    RequestEnvelope,
    Session,
    SessionEndedRequest,
    Slot,
    User,
)

from picnic_skill.conversation import ConversationResponse, PicnicConversation
from picnic_skill.picnic import ProductSnapshot
from picnic_skill.state import StateStore
from picnic_skill.skill import (
    AddProductHandler,
    CancelAdditionHandler,
    CancelHandler,
    CartTotalHandler,
    ChooseProductHandler,
    FallbackHandler,
    HelpHandler,
    LaunchHandler,
    NoHandler,
    SessionEndedHandler,
    UnhandledIntentHandler,
    YesHandler,
    _response,
)


class FakeResponseBuilder:
    def __init__(self):
        self.directive = None
        self.response = object()
        self.should_end_session = None

    def speak(self, _text):
        return self

    def ask(self, _text):
        return self

    def add_directive(self, directive):
        self.directive = directive
        return self

    def set_should_end_session(self, should_end_session):
        self.should_end_session = should_end_session
        return self


def test_elicitation_clears_an_invalid_quantity_slot():
    intent = Intent(
        name="AddProductIntent",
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
    intent = Intent(name="AddProductIntent", slots={})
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


def test_add_product_elicits_choice_on_choice_intent():
    class FakeConversation:
        def add_product(self, *_arguments):
            return ConversationResponse(
                "Choisissez un résultat.",
                elicit_slot="choice",
                should_end_session=False,
            )

    builder = FakeResponseBuilder()
    request = SimpleNamespace(
        type="IntentRequest",
        intent=Intent(
            name="AddProductIntent",
            slots={
                "product": Slot(name="product", value="lait"),
                "quantity": Slot(name="quantity", value="2"),
            },
        ),
    )
    handler_input = SimpleNamespace(
        request_envelope=SimpleNamespace(
            request=request,
            session=SimpleNamespace(
                session_id="session", user=SimpleNamespace(user_id="user")
            ),
        ),
        response_builder=builder,
    )

    response = AddProductHandler(FakeConversation()).handle(handler_input)

    assert response is builder.response
    assert builder.directive.slot_to_elicit == "choice"
    assert builder.directive.updated_intent.name == "ChooseProductIntent"
    assert builder.directive.updated_intent.slots["choice"].value is None
    assert builder.directive.updated_intent.slots["quantity"].value == "2"


@pytest.mark.parametrize("slot", ["choice", "quantity"])
def test_refusing_favorite_elicits_slot_on_choice_intent(slot):
    class FakeConversation:
        def refuse(self, *_arguments):
            return ConversationResponse("Continuez.", elicit_slot=slot, should_end_session=False)

    builder = FakeResponseBuilder()
    handler_input = SimpleNamespace(
        request_envelope=SimpleNamespace(
            session=SimpleNamespace(
                session_id="session", user=SimpleNamespace(user_id="user")
            )
        ),
        response_builder=builder,
    )
    NoHandler(FakeConversation()).handle(handler_input)

    assert builder.directive.slot_to_elicit == slot
    assert builder.directive.updated_intent.name == "ChooseProductIntent"
    assert set(builder.directive.updated_intent.slots) == {"choice", "quantity"}


def test_launch_schedules_history_refresh():
    class FakeConversation:
        refreshed = False

        def refresh_favorites(self):
            self.refreshed = True

    conversation = FakeConversation()
    LaunchHandler(conversation).handle(
        SimpleNamespace(response_builder=FakeResponseBuilder())
    )
    assert conversation.refreshed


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
        name="ChooseProductIntent",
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


@pytest.mark.parametrize("slot", ["choice", "quantity"])
def test_quantity_reply_dispatches_direct_addition_of_pending_favorite(tmp_path, slot):
    product = ProductSnapshot("s123", "Lardons", None, "2 x 75 g", 189)
    additions = []
    gateway = SimpleNamespace(
        search=lambda *_args, **_kwargs: [product],
        get_article=lambda _id: product,
    )
    favorites = SimpleNamespace(
        schedule_refresh=lambda: None,
        most_recent=lambda _products: SimpleNamespace(
            product_id=product.product_id, price_cents=None, format=product.format
        ),
    )
    conversation = PicnicConversation(
        gateway,
        SimpleNamespace(add_product=lambda product_id, quantity: additions.append((product_id, quantity))),
        StateStore(tmp_path / "state.sqlite3"),
        b"test HMAC key with enough bytes for SHA-256",
        favorites=favorites,
    )
    conversation.add_product("user", "session", "lardons", None)
    request = IntentRequest(
        locale="fr-FR",
        intent=Intent(name="ChooseProductIntent", slots={slot: Slot(name=slot, value="2")}),
    )
    skill = _build_skill_for_request_tests(conversation)
    response = skill.invoke(
        request_envelope=RequestEnvelope(
            version="1.0",
            session=Session(session_id="session", user=User(user_id="user")),
            request=request,
        ),
        context=None,
    )

    assert "J'en ai ajouté 2 au panier." in response.response.output_speech.ssml
    assert additions == [("s123", 2)]


def _build_skill_for_request_tests(conversation):
    skill_builder = SkillBuilder()
    for handler in (
        AddProductHandler(conversation),
        CartTotalHandler(conversation),
        ChooseProductHandler(conversation),
        YesHandler(conversation),
        NoHandler(conversation),
        CancelAdditionHandler(conversation),
        CancelHandler(conversation),
        LaunchHandler(),
        HelpHandler(conversation),
        FallbackHandler(conversation),
        SessionEndedHandler(conversation),
        UnhandledIntentHandler(conversation),
    ):
        skill_builder.add_request_handler(handler)
    return skill_builder.create()


def test_launch_request_dispatches_with_ask_sdk_model_object():
    request = LaunchRequest(locale="fr-FR")
    envelope = RequestEnvelope(version="1.0", request=request)
    skill = _build_skill_for_request_tests(object())

    response = skill.invoke(request_envelope=envelope, context=None)

    assert response.response.should_end_session is False
    assert "ajoute du lait" in response.response.output_speech.ssml


def test_cart_total_intent_dispatches_and_ends_the_session():
    class FakeConversation:
        def cart_total(self):
            return ConversationResponse("Votre panier coûte 12,34 euros.")

    request = IntentRequest(
        locale="fr-FR", intent=Intent(name="CartTotalIntent", slots={})
    )
    skill = _build_skill_for_request_tests(FakeConversation())

    response = skill.invoke(
        request_envelope=RequestEnvelope(version="1.0", request=request),
        context=None,
    )

    assert "12,34 euros" in response.response.output_speech.ssml
    assert response.response.should_end_session is True


def test_add_product_handler_handles_intent_request_model_object():
    intent_request = IntentRequest(
        locale="fr-FR",
        intent=Intent(name="AddProductIntent", slots={}),
    )
    handler_input = SimpleNamespace(
        request_envelope=SimpleNamespace(request=intent_request)
    )

    assert AddProductHandler(object()).can_handle(handler_input)


def test_add_product_handler_passes_request_locale_to_conversation():
    class FakeConversation:
        def __init__(self):
            self.arguments = None

        def add_product(self, *arguments):
            self.arguments = arguments
            return ConversationResponse("Recherche lancée.")

    conversation = FakeConversation()
    request = IntentRequest(
        locale="fr-FR",
        intent=Intent(
            name="AddProductIntent",
            slots={"product": Slot(name="product", value="lait")},
        ),
    )
    handler_input = SimpleNamespace(
        request_envelope=SimpleNamespace(
            request=request,
            session=Session(
                session_id="session", user=User(user_id="user")
            ),
        ),
        response_builder=FakeResponseBuilder(),
    )

    AddProductHandler(conversation).handle(handler_input)

    assert conversation.arguments == ("user", "session", "lait", None, "fr-FR")


def test_cancel_addition_intent_keeps_the_skill_session_open():
    class FakeConversation:
        def __init__(self):
            self.arguments = None

        def cancel_addition(self, *arguments):
            self.arguments = arguments
            return ConversationResponse(
                "Ajout annulé. Que souhaitez-vous ajouter ?",
                should_end_session=False,
            )

    conversation = FakeConversation()
    request = IntentRequest(
        locale="fr-FR",
        intent=Intent(name="CancelAdditionIntent", slots={}),
    )
    session = Session(session_id="session", user=User(user_id="user"))
    envelope = RequestEnvelope(version="1.0", session=session, request=request)
    skill = _build_skill_for_request_tests(conversation)

    response = skill.invoke(request_envelope=envelope, context=None)

    assert conversation.arguments == ("user", "session")
    assert response.response.should_end_session is False
    assert "Ajout annulé" in response.response.output_speech.ssml


def test_product_elicitation_after_no_results_keeps_the_skill_session_open():
    class FakeConversation:
        def add_product(self, *_arguments):
            return ConversationResponse(
                "Aucun résultat. Essayez un autre nom.",
                elicit_slot="product",
                should_end_session=False,
            )

    request = IntentRequest(
        locale="fr-FR",
        intent=Intent(
            name="AddProductIntent",
            slots={"product": Slot(name="product", value="introuvable")},
        ),
    )
    session = Session(session_id="session", user=User(user_id="user"))
    envelope = RequestEnvelope(version="1.0", session=session, request=request)
    skill = _build_skill_for_request_tests(FakeConversation())

    response = skill.invoke(request_envelope=envelope, context=None)

    assert response.response.should_end_session is False
    assert response.response.directives[0].slot_to_elicit == "product"


def test_builtin_cancel_keeps_the_skill_open_but_stop_still_exits():
    class FakeConversation:
        def cancel_addition(self, *_arguments):
            return ConversationResponse(
                "Ajout annulé. Que souhaitez-vous ajouter ?",
                should_end_session=False,
            )

        def cancel(self, *_arguments):
            return ConversationResponse("Au revoir.")

    conversation = FakeConversation()
    session = Session(session_id="session", user=User(user_id="user"))
    skill = _build_skill_for_request_tests(conversation)

    cancel_request = IntentRequest(
        locale="fr-FR",
        intent=Intent(name="AMAZON.CancelIntent", slots={}),
    )
    cancel_response = skill.invoke(
        request_envelope=RequestEnvelope(
            version="1.0", session=session, request=cancel_request
        ),
        context=None,
    )

    stop_request = IntentRequest(
        locale="fr-FR",
        intent=Intent(name="AMAZON.StopIntent", slots={}),
    )
    stop_response = skill.invoke(
        request_envelope=RequestEnvelope(
            version="1.0", session=session, request=stop_request
        ),
        context=None,
    )

    assert cancel_response.response.should_end_session is False
    assert stop_response.response.should_end_session is True


def test_session_ended_request_dispatches_and_clears_session():
    class FakeConversation:
        def __init__(self):
            self.cancelled = None

        def cancel(self, user_id, session_id):
            self.cancelled = (user_id, session_id)

    conversation = FakeConversation()
    session = Session(
        session_id="session",
        user=User(user_id="user"),
    )
    request = SessionEndedRequest(locale="fr-FR", reason="USER_INITIATED")
    envelope = RequestEnvelope(version="1.0", session=session, request=request)
    skill = _build_skill_for_request_tests(conversation)

    response = skill.invoke(request_envelope=envelope, context=None)

    assert conversation.cancelled == ("user", "session")
    assert response.response.output_speech is None


def test_search_query_utterances_do_not_include_other_slots():
    model_path = Path(__file__).resolve().parents[1] / "models" / "fr-FR-intents.json"
    model = json.loads(model_path.read_text(encoding="utf-8"))["interactionModel"]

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
