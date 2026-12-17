from copy import deepcopy

from ask_sdk_core.dispatch_components import AbstractRequestHandler
from ask_sdk_model import Intent, Slot
from ask_sdk_model.dialog import ElicitSlotDirective


def _session_identity(handler_input):
    envelope = handler_input.request_envelope
    session = getattr(envelope, "session", None)
    context = getattr(envelope, "context", None)
    system = getattr(context, "system", None)
    user = getattr(system, "user", None)
    session_user = getattr(session, "user", None)
    user_id = getattr(user, "user_id", None) or getattr(session_user, "user_id", None)
    session_id = getattr(session, "session_id", None)
    return user_id, session_id


def _request_type(handler_input):
    request = handler_input.request_envelope.request
    return (
        getattr(request, "object_type", None)
        or getattr(request, "type", None)
        or request.__class__.__name__
    )


def _intent_name(handler_input):
    request = handler_input.request_envelope.request
    intent = getattr(request, "intent", None)
    return getattr(intent, "name", None)


def _response(handler_input, result, intent=None):
    builder = handler_input.response_builder
    if result.elicit_slot:
        updated_intent = deepcopy(intent)
        if updated_intent is not None:
            if updated_intent.slots is None:
                updated_intent.slots = {}
            slot = (updated_intent.slots or {}).get(result.elicit_slot)
            if slot is None:
                slot = Slot(name=result.elicit_slot)
                updated_intent.slots[result.elicit_slot] = slot
            slot.value = None
            slot.resolutions = None
        directive = ElicitSlotDirective(
            slot_to_elicit=result.elicit_slot,
            updated_intent=updated_intent,
        )
        return (
            builder.speak(result.text)
            .ask(result.text)
            .add_directive(directive)
            .response
        )
    return (
        builder.speak(result.text)
        .set_should_end_session(result.should_end_session)
        .response
    )


class AddProductHandler(AbstractRequestHandler):
    def __init__(self, conversation):
        self.conversation = conversation

    def can_handle(self, handler_input):
        return (
            _request_type(handler_input) == "IntentRequest"
            and _intent_name(handler_input) == "AddProductIntent"
        )

    def handle(self, handler_input):
        request = handler_input.request_envelope.request
        slots = request.intent.slots or {}
        product_slot = slots.get("product")
        quantity_slot = slots.get("quantity")
        product_value = getattr(product_slot, "value", None)
        quantity_value = getattr(quantity_slot, "value", None)
        user_id, session_id = _session_identity(handler_input)
        result = self.conversation.add_product(
            user_id,
            session_id,
            product_value,
            quantity_value,
            getattr(request, "locale", None),
        )
        response_intent = request.intent
        if result.elicit_slot == "choice":
            response_intent = Intent(
                name="ChooseProductIntent",
                slots={
                    "choice": Slot(name="choice"),
                    "quantity": deepcopy(quantity_slot)
                    if quantity_slot is not None
                    else Slot(name="quantity"),
                },
            )
        return _response(handler_input, result, response_intent)


class CartTotalHandler(AbstractRequestHandler):
    def __init__(self, conversation):
        self.conversation = conversation

    def can_handle(self, handler_input):
        return (
            _request_type(handler_input) == "IntentRequest"
            and _intent_name(handler_input) == "CartTotalIntent"
        )

    def handle(self, handler_input):
        return _response(handler_input, self.conversation.cart_total())


class ChooseProductHandler(AbstractRequestHandler):
    def __init__(self, conversation):
        self.conversation = conversation

    def can_handle(self, handler_input):
        return (
            _request_type(handler_input) == "IntentRequest"
            and _intent_name(handler_input) == "ChooseProductIntent"
        )

    def handle(self, handler_input):
        request = handler_input.request_envelope.request
        slots = request.intent.slots or {}
        choice_slot = slots.get("choice")
        quantity_slot = slots.get("quantity")
        choice_value = getattr(choice_slot, "value", None)
        quantity_value = getattr(quantity_slot, "value", None)
        user_id, session_id = _session_identity(handler_input)
        result = self.conversation.choose_product(
            user_id, session_id, choice_value, quantity_value
        )
        return _response(handler_input, result, request.intent)


class YesHandler(AbstractRequestHandler):
    def __init__(self, conversation):
        self.conversation = conversation

    def can_handle(self, handler_input):
        return (
            _request_type(handler_input) == "IntentRequest"
            and _intent_name(handler_input) == "AMAZON.YesIntent"
        )

    def handle(self, handler_input):
        user_id, session_id = _session_identity(handler_input)
        return _response(
            handler_input, self.conversation.confirm(user_id, session_id)
        )


class NoHandler(AbstractRequestHandler):
    def __init__(self, conversation):
        self.conversation = conversation

    def can_handle(self, handler_input):
        return (
            _request_type(handler_input) == "IntentRequest"
            and _intent_name(handler_input) == "AMAZON.NoIntent"
        )

    def handle(self, handler_input):
        user_id, session_id = _session_identity(handler_input)
        result = self.conversation.refuse(user_id, session_id)
        intent = None
        if result.elicit_slot in ("choice", "quantity"):
            intent = Intent(
                name="ChooseProductIntent",
                slots={
                    "choice": Slot(name="choice"),
                    "quantity": Slot(name="quantity"),
                },
            )
        return _response(handler_input, result, intent)


class CancelAdditionHandler(AbstractRequestHandler):
    def __init__(self, conversation):
        self.conversation = conversation

    def can_handle(self, handler_input):
        return (
            _request_type(handler_input) == "IntentRequest"
            and _intent_name(handler_input) == "CancelAdditionIntent"
        )

    def handle(self, handler_input):
        user_id, session_id = _session_identity(handler_input)
        result = self.conversation.cancel_addition(user_id, session_id)
        return _response(handler_input, result)


class CancelHandler(AbstractRequestHandler):
    def __init__(self, conversation):
        self.conversation = conversation

    def can_handle(self, handler_input):
        return (
            _request_type(handler_input) == "IntentRequest"
            and _intent_name(handler_input)
            in ("AMAZON.CancelIntent", "AMAZON.StopIntent")
        )

    def handle(self, handler_input):
        user_id, session_id = _session_identity(handler_input)
        if _intent_name(handler_input) == "AMAZON.CancelIntent":
            result = self.conversation.cancel_addition(user_id, session_id)
        else:
            result = self.conversation.cancel(user_id, session_id)
        return _response(handler_input, result)


class LaunchHandler(AbstractRequestHandler):
    def __init__(self, conversation=None):
        self.conversation = conversation

    def can_handle(self, handler_input):
        return _request_type(handler_input) == "LaunchRequest"

    def handle(self, handler_input):
        if self.conversation is not None:
            self.conversation.refresh_favorites()
        return (
            handler_input.response_builder.speak(
                "Dites, par exemple, ajoute du lait aux courses. "
                "Vous pourrez choisir parmi les résultats."
            )
            .set_should_end_session(False)
            .response
        )


class HelpHandler(AbstractRequestHandler):
    def __init__(self, conversation):
        self.conversation = conversation

    def can_handle(self, handler_input):
        return (
            _request_type(handler_input) == "IntentRequest"
            and _intent_name(handler_input) == "AMAZON.HelpIntent"
        )

    def handle(self, handler_input):
        user_id, session_id = _session_identity(handler_input)
        self.conversation.cancel(user_id, session_id)
        return (
            handler_input.response_builder.speak(
                "Demandez un produit. S'il y a plusieurs résultats, choisissez "
                "un numéro et indiquez la quantité ; après ces deux choix, "
                "j'ajoute l'article directement. Pour un résultat unique, "
                "je vous demande confirmation avant l'ajout. Dites « annule "
                "l'ajout » pour l'annuler sans quitter la skill."
            )
            .set_should_end_session(False)
            .response
        )


class FallbackHandler(AbstractRequestHandler):
    def __init__(self, conversation):
        self.conversation = conversation

    def can_handle(self, handler_input):
        return (
            _request_type(handler_input) == "IntentRequest"
            and _intent_name(handler_input) == "AMAZON.FallbackIntent"
        )

    def handle(self, handler_input):
        user_id, session_id = _session_identity(handler_input)
        self.conversation.cancel(user_id, session_id)
        return (
            handler_input.response_builder.speak(
                "Je n'ai pas compris. Aucune action n'a été effectuée."
            )
            .set_should_end_session(False)
            .response
        )


class UnhandledIntentHandler(AbstractRequestHandler):
    def __init__(self, conversation):
        self.conversation = conversation

    def can_handle(self, handler_input):
        return _request_type(handler_input) == "IntentRequest"

    def handle(self, handler_input):
        user_id, session_id = _session_identity(handler_input)
        self.conversation.cancel(user_id, session_id)
        return (
            handler_input.response_builder.speak(
                "Je ne peux pas traiter cette demande. Aucune action n'a été effectuée."
            )
            .set_should_end_session(False)
            .response
        )


class SessionEndedHandler(AbstractRequestHandler):
    def __init__(self, conversation):
        self.conversation = conversation

    def can_handle(self, handler_input):
        return _request_type(handler_input) == "SessionEndedRequest"

    def handle(self, handler_input):
        user_id, session_id = _session_identity(handler_input)
        self.conversation.cancel(user_id, session_id)
        return handler_input.response_builder.response
