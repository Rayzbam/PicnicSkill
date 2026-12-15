from types import SimpleNamespace

import pytest
from ask_sdk_webservice_support.verifier import (
    RequestVerifier,
    VerificationException,
)

from picnic_skill.security import ReplayVerifier, SkillIdVerifier
from picnic_skill.state import StateStore


def envelope(skill_id, request_id="request-1"):
    return SimpleNamespace(
        context=SimpleNamespace(
            system=SimpleNamespace(
                application=SimpleNamespace(application_id=skill_id)
            )
        ),
        request=SimpleNamespace(request_id=request_id),
    )


def test_skill_id_verifier_rejects_other_skill():
    verifier = SkillIdVerifier("expected-skill")

    with pytest.raises(VerificationException):
        verifier.verify({}, "{}", envelope("other-skill"))


def test_signature_verifier_rejects_non_amazon_certificate_url():
    verifier = RequestVerifier()

    with pytest.raises(VerificationException):
        verifier.verify(
            {
                "SignatureCertChainUrl": "http://attacker.example/cert.pem",
                "Signature": "invalid",
            },
            "{}",
            envelope("expected-skill"),
        )


def test_replay_verifier_rejects_duplicate_request_id(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")
    verifier = ReplayVerifier(store)
    request = envelope("expected-skill")

    verifier.verify({}, "{}", request)
    with pytest.raises(VerificationException):
        verifier.verify({}, "{}", request)


def test_alexa_endpoint_rejects_unsigned_request(tmp_path):
    from picnic_skill.config import Settings
    from picnic_skill.web import create_app

    settings = Settings(
        skill_id="expected-skill",
        state_hmac_key=b"test HMAC key with enough bytes for SHA-256",
        state_db_path=tmp_path / "state.sqlite3",
        picnic_session_path=tmp_path / "picnic-session.json",
        home_assistant_url="https://home-assistant.example",
        home_assistant_token="test-token",
        picnic_config_entry_id="test-entry",
    )
    app = create_app(settings=settings, state_store=StateStore(settings.state_db_path))

    response = app.test_client().post(
        "/alexa",
        data='{"request": {"type": "LaunchRequest", "requestId": "request-1"}}',
        content_type="application/json",
    )

    assert response.status_code == 400
    assert response.json == {"error": "request_verification_failed"}
