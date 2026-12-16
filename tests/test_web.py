from types import SimpleNamespace

import picnic_skill.web as web
from picnic_skill.config import Settings
from picnic_skill.state import StateStore


def test_alexa_endpoint_serializes_and_logs_launch_response(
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

    class FakeWebserviceSkillHandler:
        def __init__(self, **_kwargs):
            pass

        def verify_request_and_dispatch(self, **_kwargs):
            return response_body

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
    app = web.create_app(
        settings=settings,
        gateway=SimpleNamespace(),
        state_store=StateStore(settings.state_db_path),
    )

    with app.test_client() as client:
        with caplog.at_level("WARNING"):
            response = client.post(
                "/alexa",
                json={"request": {"type": "LaunchRequest"}},
            )

    assert response.status_code == 200
    assert response.mimetype == "application/json"
    assert response.json == response_body
    assert "Alexa LaunchResponse:" in caplog.text
