import json

from ask_sdk_core.skill_builder import SkillBuilder
from ask_sdk_webservice_support.verifier import VerificationException
from ask_sdk_webservice_support.webservice_handler import WebserviceSkillHandler
from flask import Flask, Response, jsonify, request

from picnic_skill.config import Settings
from picnic_skill.conversation import PicnicConversation
from picnic_skill.favorites import FavoritesService
from picnic_skill.home_assistant import HomeAssistantPicnicAdder
from picnic_skill.picnic import PicnicGateway, PicnicSessionFile
from picnic_skill.security import ReplayVerifier, SkillIdVerifier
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
    YesHandler,
    UnhandledIntentHandler,
)
from picnic_skill.state import StateStore


def _alexa_error_response():
    return {
        "version": "1.0",
        "sessionAttributes": {},
        "response": {
            "outputSpeech": {
                "type": "PlainText",
                "text": "Un problème est survenu. Veuillez réessayer.",
            },
            "shouldEndSession": False,
            "reprompt": {
                "outputSpeech": {
                    "type": "PlainText",
                    "text": "Dites le produit à rechercher ou dites stop.",
                }
            },
        },
    }


def create_app(settings=None, gateway=None, state_store=None):
    settings = settings or Settings.from_env()
    state_store = state_store or StateStore(settings.state_db_path)
    gateway = gateway or PicnicGateway(
        PicnicSessionFile(settings.picnic_session_path), country_code="FR"
    )
    cart_adder = HomeAssistantPicnicAdder(
        settings.home_assistant_url,
        settings.home_assistant_token,
        settings.picnic_config_entry_id,
    )
    conversation = PicnicConversation(
        gateway, cart_adder, state_store, settings.state_hmac_key,
        favorites=FavoritesService(
            gateway,
            settings.state_db_path.with_name("favorites.sqlite3"),
            refresh_days=settings.favorites_refresh_days,
        ),
    )
    skill_builder = SkillBuilder()
    for handler in (
        AddProductHandler(conversation),
        CartTotalHandler(conversation),
        ChooseProductHandler(conversation),
        YesHandler(conversation),
        NoHandler(conversation),
        CancelAdditionHandler(conversation),
        CancelHandler(conversation),
        LaunchHandler(conversation),
        HelpHandler(conversation),
        FallbackHandler(conversation),
        SessionEndedHandler(conversation),
        UnhandledIntentHandler(conversation),
    ):
        skill_builder.add_request_handler(handler)
    skill = skill_builder.create()
    webservice_handler = WebserviceSkillHandler(
        skill=skill,
        verify_signature=True,
        verify_timestamp=True,
        verifiers=[
            SkillIdVerifier(settings.skill_id),
            ReplayVerifier(state_store),
        ],
    )
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 65536

    @app.get("/health")
    def health():
        return jsonify({"status": "ok"})

    @app.post("/alexa")
    def alexa():
        request_type = None
        intent_name = None
        choice_filled = False
        try:
            body = request.get_data(cache=False).decode("utf-8")
            decoded = json.loads(body)
            if not isinstance(decoded, dict):
                return jsonify({"error": "invalid_request"}), 400
            request_payload = decoded.get("request")
            request_type = (
                request_payload.get("type")
                if isinstance(request_payload, dict)
                else None
            )
            intent_payload = (
                request_payload.get("intent")
                if isinstance(request_payload, dict)
                else None
            )
            intent_name = (
                intent_payload.get("name")
                if isinstance(intent_payload, dict)
                else None
            )
            slots_payload = (
                intent_payload.get("slots")
                if isinstance(intent_payload, dict)
                else None
            )
            choice_slot = (
                slots_payload.get("choice")
                if isinstance(slots_payload, dict)
                else None
            )
            choice_filled = (
                isinstance(choice_slot, dict) and bool(choice_slot.get("value"))
            )
            response_body = webservice_handler.verify_request_and_dispatch(
                http_request_headers=request.headers,
                http_request_body=body,
            )
            app.logger.warning(
                "Alexa request: type=%s intent=%s choice_filled=%s",
                request_type,
                intent_name,
                choice_filled,
            )
            if request_type in ("LaunchRequest", "IntentRequest"):
                response_payload = (
                    response_body.get("response")
                    if isinstance(response_body, dict)
                    else None
                )
                output_speech = (
                    response_payload.get("outputSpeech")
                    if isinstance(response_payload, dict)
                    else None
                )
                if not isinstance(output_speech, dict) or not (
                    output_speech.get("text") or output_speech.get("ssml")
                ):
                    app.logger.error(
                        "Alexa response had no speech: type=%s intent=%s",
                        request_type,
                        intent_name,
                    )
                    return jsonify(_alexa_error_response()), 200
            if request_type == "LaunchRequest":
                app.logger.warning("Alexa LaunchResponse: %s", response_body)
            return Response(json.dumps(response_body), mimetype="application/json")
        except UnicodeDecodeError:
            return jsonify({"error": "invalid_request"}), 400
        except json.JSONDecodeError:
            return jsonify({"error": "invalid_request"}), 400
        except VerificationException:
            return jsonify({"error": "request_verification_failed"}), 400
        except Exception as error:
            app.logger.error(
                "Alexa request failed: error_type=%s type=%s intent=%s "
                "choice_filled=%s",
                type(error).__name__,
                request_type,
                intent_name,
                choice_filled,
            )
            return jsonify(_alexa_error_response()), 200

    @app.errorhandler(413)
    def request_too_large(_error):
        if request.path == "/alexa":
            app.logger.error("Alexa request failed: request_too_large")
            return jsonify(_alexa_error_response()), 200
        return jsonify({"error": "request_too_large"}), 413

    return app
