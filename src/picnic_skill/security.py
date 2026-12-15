from ask_sdk_webservice_support.verifier import (
    AbstractVerifier,
    VerificationException,
)


class SkillIdVerifier(AbstractVerifier):
    def __init__(self, expected_skill_id):
        self.expected_skill_id = expected_skill_id

    def verify(
        self,
        headers,
        serialized_request_env,
        deserialized_request_env,
    ):
        envelope = deserialized_request_env
        application_id = None
        context = getattr(envelope, "context", None)
        system = getattr(context, "system", None)
        application = getattr(system, "application", None)
        if application is not None:
            application_id = getattr(application, "application_id", None)
        if application_id is None:
            session = getattr(envelope, "session", None)
            session_application = getattr(session, "application", None)
            application_id = getattr(
                session_application, "application_id", None
            )
        if application_id != self.expected_skill_id:
            raise VerificationException("Alexa skill ID did not match")


class ReplayVerifier(AbstractVerifier):
    def __init__(self, state_store):
        self.state_store = state_store

    def verify(
        self,
        headers,
        serialized_request_env,
        deserialized_request_env,
    ):
        request = getattr(deserialized_request_env, "request", None)
        request_id = getattr(request, "request_id", None)
        if not isinstance(request_id, str) or not self.state_store.claim_request(
            request_id
        ):
            raise VerificationException("Alexa request was missing or already used")
