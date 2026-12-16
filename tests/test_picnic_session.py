import logging
import os
from types import SimpleNamespace

import pytest
import requests
from python_picnic_api2.models.search import SearchResultItem

from picnic_skill.conversation import PicnicConversation
from picnic_skill.picnic import (
    PicnicGateway,
    PicnicOperationError,
    PicnicProductChanged,
    PicnicProductUnavailable,
    PicnicSession,
    PicnicSessionFile,
    ProductSnapshot,
)
from picnic_skill.state import StateStore


def test_session_file_round_trips_and_restricts_permissions(tmp_path):
    session_file = PicnicSessionFile(tmp_path / "picnic-session.json")
    expected = PicnicSession("rotating-auth-token", "device-id")

    session_file.save(expected)

    assert session_file.load() == expected
    if os.name == "posix":
        assert session_file.path.stat().st_mode & 0o777 == 0o600


def test_gateway_persists_rotated_auth_token(tmp_path):
    session_file = PicnicSessionFile(tmp_path / "picnic-session.json")
    session_file.save(PicnicSession("old-token", "device-id"))

    class FakeSession:
        auth_token = "new-token"

        def request(self, _method, _url, **_kwargs):
            return None

    class FakeClient:
        session = FakeSession()
        device_id = "device-id"

        def search(self, term):
            return type("SearchResult", (), {"items": []})()

    gateway = PicnicGateway(session_file, client_factory=lambda **_kwargs: FakeClient())

    assert gateway.search("lait") == []
    assert session_file.load() == PicnicSession("new-token", "device-id")


def test_gateway_reads_details_for_at_most_three_search_results(tmp_path):
    session_file = PicnicSessionFile(tmp_path / "picnic-session.json")
    session_file.save(PicnicSession("auth-token", "device-id"))

    class FakeSession:
        auth_token = "auth-token"

        def request(self, _method, _url, **_kwargs):
            return None

    class FakeClient:
        session = FakeSession()
        device_id = "device-id"

        def __init__(self):
            self.article_ids = []

        def search(self, term):
            assert term == "lait"
            return SimpleNamespace(
                items=[
                    SimpleNamespace(id="s-first"),
                    SimpleNamespace(id="s-first"),
                    SimpleNamespace(id="s-second"),
                    SimpleNamespace(id="s-third"),
                    SimpleNamespace(id="s-fourth"),
                ]
            )

        def get_article(self, product_id):
            self.article_ids.append(product_id)
            return SimpleNamespace(
                id=product_id,
                name="Lait",
                producer="Marque",
                unit_quantity="1 L",
                price=139,
            )

    client = FakeClient()
    gateway = PicnicGateway(session_file, client_factory=lambda **_kwargs: client)

    products = gateway.search("lait")

    assert products == [
        ProductSnapshot("s-first", "Lait", "Marque", "1 L", 139),
        ProductSnapshot("s-second", "Lait", "Marque", "1 L", 139),
        ProductSnapshot("s-third", "Lait", "Marque", "1 L", 139),
    ]
    assert client.article_ids == ["s-first", "s-second", "s-third"]


@pytest.fixture
def search_gateway(tmp_path):
    session_file = PicnicSessionFile(tmp_path / "picnic-session.json")
    session_file.save(PicnicSession("auth-token", "device-id"))

    class FakeSession:
        auth_token = "auth-token"

        def request(self, _method, _url, **_kwargs):
            return None

    class FakeClient:
        session = FakeSession()
        device_id = "device-id"

        def __init__(self):
            self.results = []
            self.article = None
            self.article_ids = []

        def search(self, _term):
            return SimpleNamespace(items=self.results)

        def get_article(self, product_id):
            self.article_ids.append(product_id)
            return self.article

    client = FakeClient()
    gateway = PicnicGateway(session_file, client_factory=lambda **_kwargs: client)
    return gateway, client


def test_complete_search_result_needs_no_article_call(search_gateway):
    gateway, client = search_gateway
    client.results = [
        SearchResultItem(
            id="s1159235",
            name="Pâturages lait demi-écrémé",
            display_price=479,
            unit_quantity="6 x 50 cl",
            price_ranges=None,
        )
    ]

    assert gateway.search("lait 50cl") == [
        ProductSnapshot(
            "s1159235", "Pâturages lait demi-écrémé", None, "6 x 50 cl", 479
        )
    ]
    assert client.article_ids == []


@pytest.mark.parametrize("total", [0, 449])
def test_cart_total_returns_the_picnic_amount_in_cents(search_gateway, total):
    gateway, client = search_gateway
    client.get_cart = lambda: SimpleNamespace(total_price=total)

    assert gateway.get_cart_total() == total


@pytest.mark.parametrize("total", [None, -1, True, "449"])
def test_invalid_cart_total_is_not_reported_as_a_price(search_gateway, total, caplog):
    gateway, client = search_gateway
    client.get_cart = lambda: SimpleNamespace(total_price=total)

    with pytest.raises(PicnicOperationError):
        gateway.get_cart_total()

    assert "cart total is unavailable or invalid" in caplog.text


def test_cart_total_network_failure_is_reported(search_gateway):
    gateway, client = search_gateway

    def fail():
        raise requests.Timeout("unavailable")

    client.get_cart = fail
    with pytest.raises(PicnicOperationError):
        gateway.get_cart_total()


@pytest.mark.parametrize("incomplete", [False, True])
def test_removed_diagnostics_cannot_log_or_add_calls(
    search_gateway, monkeypatch, caplog, incomplete
):
    gateway, client = search_gateway
    client.results = [
        SearchResultItem(
            id="s1",
            name="Soda",
            display_price=449,
            unit_quantity=None if incomplete else "6 x 33 cl",
            raw={"secret": "private-search-data"},
        )
    ]
    client.article = SimpleNamespace(
        id="s1",
        name="Soda",
        producer=None,
        unit_quantity="6 x 33 cl",
        price=449,
        description="private-article-data",
    )
    monkeypatch.setenv("PICNIC_LOG_SEARCH_RESULTS", "1")
    monkeypatch.setenv("PICNIC_LOG_PRODUCT_DETAILS_ID", "s1")

    with caplog.at_level(logging.WARNING, logger="picnic_skill.picnic"):
        products = gateway.search("soda")

    assert products == [ProductSnapshot("s1", "Soda", None, "6 x 33 cl", 449)]
    assert client.article_ids == (["s1"] if incomplete else [])
    assert "private-search-data" not in caplog.text
    assert "private-article-data" not in caplog.text
    assert not caplog.records


def test_selected_search_result_is_revalidated_before_addition(search_gateway):
    gateway, client = search_gateway
    client.results = [
        SearchResultItem(
            id="s1", name="Marque lait", display_price=139, unit_quantity="1 L"
        )
    ]
    client.article = SimpleNamespace(
        id="s1", name="Marque Lait", producer="Marque", unit_quantity="1 L", price=149
    )
    product = gateway.search("lait")[0]
    assert client.article_ids == []

    with pytest.raises(PicnicProductChanged):
        gateway.verify_current(product)

    assert client.article_ids == ["s1"]


@pytest.mark.parametrize("current_price", [139, 149])
def test_search_result_is_rechecked_before_confirmed_addition(
    tmp_path, search_gateway, current_price
):
    gateway, client = search_gateway
    client.results = [
        SearchResultItem(
            id="s1", name="Marque lait", display_price=139, unit_quantity="1 L"
        )
    ]
    client.article = SimpleNamespace(
        id="s1", name="Marque Lait", producer="Marque",
        unit_quantity="1 L", price=current_price,
    )
    additions = []
    cart_adder = SimpleNamespace(
        add_product=lambda product_id, quantity: additions.append((product_id, quantity))
    )
    conversation = PicnicConversation(
        gateway, cart_adder, StateStore(tmp_path / "state.sqlite3"),
        b"test HMAC key with enough bytes for SHA-256",
    )

    result = conversation.add_product("user", "session", "lait", "1")
    assert "Voulez-vous ajouter ce produit exact" in result.text
    assert client.article_ids == []
    assert additions == []

    result = conversation.confirm("user", "session")
    assert client.article_ids == ["s1"]
    if current_price == 139:
        assert additions == [("s1", 1)]
    else:
        assert additions == []
        assert "prix a changé" in result.text


@pytest.mark.parametrize(
    ("format_value", "price"),
    [(None, 139), ("1 L", None)],
)
def test_missing_previous_price_or_format_cannot_be_revalidated(
    search_gateway, format_value, price
):
    gateway, client = search_gateway
    client.article = SimpleNamespace(
        id="s1", name="Lait", unit_quantity=format_value, price=price
    )

    with pytest.raises(PicnicProductChanged):
        gateway.verify_current(ProductSnapshot("s1", "Lait", None, format_value, price))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", None),
        ("name", ""),
        ("unit_quantity", None),
        ("unit_quantity", ""),
        ("display_price", None),
        ("display_price", True),
        ("display_price", -1),
    ],
)
def test_incomplete_search_result_uses_article_fallback(search_gateway, field, value):
    gateway, client = search_gateway
    result = SimpleNamespace(
        id="s1", name="Lait", display_price=139, unit_quantity="1 L",
        price_ranges=None,
    )
    setattr(result, field, value)
    client.results = [result]
    client.article = SimpleNamespace(
        id="s1", name="Lait", producer="Marque", unit_quantity="1 L", price=139
    )

    assert gateway.search("lait") == [ProductSnapshot("s1", "Lait", "Marque", "1 L", 139)]
    assert client.article_ids == ["s1"]


@pytest.mark.parametrize(
    ("result_id", "price_ranges", "article"),
    [
        (None, None, None),
        ("s1", None, None),
        ("s1", None, SimpleNamespace(id="other")),
        (
            "s1",
            [{"min": 100, "max": 200}],
            SimpleNamespace(id="s1", name="Lait", unit_quantity="1 L", price=139),
        ),
        ("s1", None, SimpleNamespace(id="s1", name="Lait", unit_quantity="1 L", price=None)),
        ("s1", None, SimpleNamespace(id="s1", name="Lait", unit_quantity=None, price=139)),
        (
            "s1",
            None,
            SimpleNamespace(
                id="s1", name="Lait", unit_quantity="1 L", price=139,
                bundle_variant_ids=["s2"],
            ),
        ),
    ],
)
def test_unverifiable_search_result_is_not_offered(
    search_gateway, caplog, result_id, price_ranges, article
):
    gateway, client = search_gateway
    client.results = [
        SimpleNamespace(
            id=result_id, name="Lait", display_price=None, unit_quantity="1 L",
            price_ranges=price_ranges,
        )
    ]
    client.article = article

    assert gateway.search("lait") == []
    assert client.article_ids == ([] if result_id is None else ["s1"])
    assert caplog.records


def test_gateway_can_overfetch_candidates_for_format_filtering(tmp_path):
    session_file = PicnicSessionFile(tmp_path / "picnic-session.json")
    session_file.save(PicnicSession("auth-token", "device-id"))

    class FakeSession:
        auth_token = "auth-token"

        def request(self, _method, _url, **_kwargs):
            return None

    class FakeClient:
        session = FakeSession()
        device_id = "device-id"

        def __init__(self):
            self.article_ids = []

        def search(self, term):
            assert term == "lait"
            return SimpleNamespace(
                items=[
                    SimpleNamespace(id=f"s-{index}")
                    for index in range(12)
                ]
            )

        def get_article(self, product_id):
            self.article_ids.append(product_id)
            return SimpleNamespace(
                id=product_id,
                name="Lait",
                producer="Marque",
                unit_quantity="6 x 50 cl",
                price=509,
            )

    client = FakeClient()
    gateway = PicnicGateway(session_file, client_factory=lambda **_kwargs: client)

    products = gateway.search("lait", max_results=10)

    assert len(products) == 10
    assert client.article_ids == [f"s-{index}" for index in range(10)]


@pytest.mark.parametrize(
    ("name", "brand", "unit_quantity", "price", "changed"),
    [
        ("Nouveau nom", "Marque", "1 L", 139, False),
        ("Lait", "Nouvelle marque", "1 L", 139, False),
        ("Lait", "Marque", "1 L", 149, True),
        ("Lait", "Marque", "2 L", 139, True),
    ],
)
def test_gateway_verifies_price_and_format_but_not_name_or_brand(
    tmp_path, name, brand, unit_quantity, price, changed
):
    session_file = PicnicSessionFile(tmp_path / "picnic-session.json")
    session_file.save(PicnicSession("auth-token", "device-id"))

    class FakeSession:
        auth_token = "auth-token"

        def request(self, _method, _url, **_kwargs):
            return None

    class FakeClient:
        session = FakeSession()
        device_id = "device-id"

        def get_article(self, product_id):
            return SimpleNamespace(
                id=product_id,
                name=name,
                producer=brand,
                unit_quantity=unit_quantity,
                price=price,
            )

    gateway = PicnicGateway(session_file, client_factory=lambda **_kwargs: FakeClient())
    expected = ProductSnapshot("s-first", "Lait", "Marque", "1 L", 139)

    if changed:
        with pytest.raises(PicnicProductChanged):
            gateway.verify_current(expected)
    else:
        assert gateway.verify_current(expected) == ProductSnapshot(
            "s-first", name, brand, unit_quantity, price
        )


def test_gateway_rejects_article_with_unexpected_id():
    client = SimpleNamespace(
        get_article=lambda _product_id: SimpleNamespace(id="different-id")
    )

    with pytest.raises(PicnicProductUnavailable):
        PicnicGateway._read_article(client, "expected-id")
