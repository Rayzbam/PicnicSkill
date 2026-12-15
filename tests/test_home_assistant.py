import pytest

from picnic_skill.home_assistant import (
    HomeAssistantPicnicAdder,
    HomeAssistantServiceError,
)


class FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code


class FakeHttp:
    def __init__(self, response):
        self.response = response
        self.call = None

    def post(self, url, **kwargs):
        self.call = (url, kwargs)
        return self.response


def test_add_uses_home_assistant_service_with_exact_id_and_amount():
    http = FakeHttp(FakeResponse(200))
    adder = HomeAssistantPicnicAdder(
        "https://ha.example",
        "secret-token",
        "entry-123",
        http=http,
    )

    adder.add_product("s987", 3)

    url, options = http.call
    assert url == "https://ha.example/api/services/picnic/add_product"
    assert options["headers"] == {"Authorization": "Bearer secret-token"}
    assert options["json"] == {
        "config_entry_id": "entry-123",
        "product_id": "s987",
        "amount": 3,
    }
    assert options["allow_redirects"] is False


def test_non_success_home_assistant_response_is_not_reported_as_success():
    adder = HomeAssistantPicnicAdder(
        "https://ha.example",
        "secret-token",
        "entry-123",
        http=FakeHttp(FakeResponse(401)),
    )

    with pytest.raises(HomeAssistantServiceError):
        adder.add_product("s987", 1)


@pytest.mark.parametrize(
    "url",
    [
        "http://ha.example",
        "https://user:password@ha.example",
        "https://ha.example/path",
        "https://ha.example/?redirect=elsewhere",
    ],
)
def test_home_assistant_url_must_be_https_origin(url):
    with pytest.raises(ValueError):
        HomeAssistantPicnicAdder(url, "secret-token", "entry-123")
