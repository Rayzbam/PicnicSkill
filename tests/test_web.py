from types import SimpleNamespace

import picnic_skill.web as web
from picnic_skill.config import Settings
from picnic_skill.state import StateStore


def create_test_app(monkeypatch, tmp_path, dispatch):
    class FakeWebserviceSkillHandler:
        def __init__(self, **_kwargs):
            pass

        def verify_request_and_dispatch(self, **_kwargs):
            return dispatch()

    monkeypatch.setattr(web, "WebserviceSkillHandler", FakeWebserviceSkillHandler)
    settings = Settings(
        skill_id="expected-skill",
        state_hmac_key=b"test HMAC key with enough bytes for SHA-256",
        state_db_path=tmp_path / "state.sqlite3",
        picnic_session_path=tmp_path / "picnic-session.json",
        home_assistant_url="https://home-assistant.example",
        home_assistant_token="test-token",
        picnic_config_entry_id="test-entry",
    )
    return web.create_app(
        settings=settings,
        gateway=SimpleNamespace(),
        state_store=StateStore(settings.state_db_path),
    )


def test_alexa_endpoint_serializes_and_logs_request_metadata(
    monkeypatch, tmp_path, caplog
):
    response_body = {
        "version": "1.0",
        "sessionAttributes": {},
        "response": {
            "outputSpeech": {
                "type": "SSML",
                "ssml": "<speak>Bonjour.</speak>",
            },
            "shouldEndSession": False,
        },
    }
    app = create_test_app(monkeypatch, tmp_path, lambda: response_body)

    with app.test_client() as client:
        with caplog.at_level("WARNING"):
            launch_response = client.post(
                "/alexa",
                json={"request": {"type": "LaunchRequest"}},
            )
            choice_response = client.post(
                "/alexa",
                json={
                    "request": {
                        "type": "IntentRequest",
                        "intent": {
                            "name": "ChoisirProduitIntent",
                            "slots": {
                                "choice": {"value": "selection-secret"},
                            },
                        },
                    }
                },
            )

    assert launch_response.status_code == 200
    assert launch_response.mimetype == "application/json"
    assert launch_response.json == response_body
    assert choice_response.status_code == 200
    assert choice_response.json == response_body
    assert (
        "Alexa request: type=IntentRequest intent=ChoisirProduitIntent "
        "choice_filled=True"
    ) in caplog.text
    assert "selection-secret" not in caplog.text
    assert "Alexa LaunchResponse:" in caplog.text


def test_unexpected_alexa_error_returns_a_spoken_fallback(
    monkeypatch, tmp_path, caplog
):
    def fail_dispatch():
        raise RuntimeError("do not log exception details")

    app = create_test_app(monkeypatch, tmp_path, fail_dispatch)
    request_body = {
        "request": {
            "type": "IntentRequest",
            "intent": {
                "name": "ChoisirProduitIntent",
                "slots": {"choice": {"value": "1"}},
            },
        }
    }

    with app.test_client() as client:
        with caplog.at_level("ERROR"):
            response = client.post("/alexa", json=request_body)

    assert response.status_code == 200
    assert response.json["response"]["outputSpeech"] == {
        "type": "PlainText",
        "text": "Un problème est survenu. Veuillez réessayer.",
    }
    assert response.json["response"]["shouldEndSession"] is False
    assert "error_type=RuntimeError" in caplog.text
    assert "intent=ChoisirProduitIntent" in caplog.text
    assert "do not log exception details" not in caplog.text


def test_alexa_intent_without_speech_returns_a_spoken_fallback(
    monkeypatch, tmp_path, caplog
):
    app = create_test_app(
        monkeypatch,
        tmp_path,
        lambda: {"version": "1.0", "sessionAttributes": {}, "response": {}},
    )

    with app.test_client() as client:
        with caplog.at_level("ERROR"):
            response = client.post(
                "/alexa",
                json={"request": {"type": "IntentRequest"}},
            )

    assert response.status_code == 200
    assert response.json["response"]["outputSpeech"]["text"] == (
        "Un problème est survenu. Veuillez réessayer."
    )
    assert "Alexa response had no speech" in caplog.text
