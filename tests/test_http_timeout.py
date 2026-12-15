from picnic_skill.picnic import configure_request_timeout


def test_default_timeout_is_added_without_overriding_explicit_timeouts():
    class FakeSession:
        def request(self, method, url, **kwargs):
            return method, url, kwargs

    session = FakeSession()
    configure_request_timeout(session, timeout=(1, 2))

    _, _, defaults = session.request("GET", "https://picnic.example")
    _, _, explicit = session.request(
        "POST", "https://picnic.example", timeout=(4, 5)
    )

    assert defaults["timeout"] == (1, 2)
    assert explicit["timeout"] == (4, 5)
