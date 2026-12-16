import json
import logging
import os
from types import SimpleNamespace

import pytest
import requests
from python_picnic_api2.models.search import SearchResultItem

from picnic_skill.conversation import PicnicConversation
from picnic_skill.picnic import (
    PicnicGateway,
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


@pytest.mark.parametrize("enabled", [True, False])
def test_search_diagnostics_are_opt_in_and_limited_to_first_three_results(
    tmp_path, monkeypatch, caplog, enabled
):
    session_file = PicnicSessionFile(tmp_path / "picnic-session.json")
    session_file.save(PicnicSession("auth-token", "device-id"))
    if enabled:
        monkeypatch.setenv("PICNIC_LOG_SEARCH_RESULTS", "1")
    else:
        monkeypatch.delenv("PICNIC_LOG_SEARCH_RESULTS", raising=False)

    class FakeSession:
        auth_token = "auth-token"

        def request(self, _method, _url, **_kwargs):
            return None

    class FakeClient:
        session = FakeSession()
        device_id = "device-id"

        def search(self, _term):
            return SimpleNamespace(
                items=[
                    SimpleNamespace(
                        id=f"s-{index}",
                        name=f"Product {index}",
                        display_price=100 + index,
                        unit_quantity="1 L",
                        decorators=[],
                        tags=[],
                        raw={"search_result": index},
                    )
                    for index in range(4)
                ]
            )

        def get_article(self, product_id):
            return SimpleNamespace(
                id=product_id,
                name=f"Product {product_id}",
                producer="Brand",
                unit_quantity="1 L",
                price=100,
                raw={"article": product_id},
            )

    gateway = PicnicGateway(session_file, client_factory=lambda **_kwargs: FakeClient())

    with caplog.at_level(logging.WARNING, logger="picnic_skill.picnic"):
        gateway.search("product", max_results=10)

    diagnostics = [
        json.loads(
            record.getMessage().removeprefix("PICNIC_SEARCH_DIAGNOSTIC ")
        )
        for record in caplog.records
        if record.getMessage().startswith("PICNIC_SEARCH_DIAGNOSTIC ")
    ]

    if not enabled:
        assert diagnostics == []
        return

    assert len(diagnostics) == 3
    assert [entry["source"] for entry in diagnostics] == [
        "search",
        "search",
        "search",
    ]
    assert [entry["result_index"] for entry in diagnostics] == [1, 2, 3]
    assert all("s-3" not in json.dumps(entry) for entry in diagnostics)
    assert diagnostics[0]["data"]["raw"] == {"search_result": 0}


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


@pytest.mark.parametrize("diagnostic_id", [None, "s-other", "s1"])
def test_product_details_diagnostic_only_logs_the_selected_article(
    search_gateway, monkeypatch, caplog, diagnostic_id
):
    gateway, client = search_gateway
    client.results = [
        SearchResultItem(
            id="s1", name="Soda", display_price=449, unit_quantity="6 x 33 cl"
        ),
        SearchResultItem(
            id="s2", name="Autre soda", display_price=399, unit_quantity="6 x 33 cl"
        ),
    ]
    client.article = SimpleNamespace(
        id="s1",
        name="Soda",
        product_name="Soda",
        producer=None,
        description="Description du produit",
        highlights=["Caractéristique"],
        raw={"token": "secret", "other_product": "secret"},
    )
    if diagnostic_id is None:
        monkeypatch.delenv("PICNIC_LOG_PRODUCT_DETAILS_ID", raising=False)
    else:
        monkeypatch.setenv("PICNIC_LOG_PRODUCT_DETAILS_ID", diagnostic_id)

    with caplog.at_level(logging.WARNING, logger="picnic_skill.picnic"):
        products = gateway.search("soda")

    assert [product.product_id for product in products] == ["s1", "s2"]
    diagnostics = [
        json.loads(record.getMessage().removeprefix("PICNIC_PRODUCT_DETAILS_DIAGNOSTIC "))
        for record in caplog.records
        if record.getMessage().startswith("PICNIC_PRODUCT_DETAILS_DIAGNOSTIC ")
    ]
    if diagnostic_id == "s1":
        assert client.article_ids == ["s1"]
        assert diagnostics == [
            {
                "id": "s1",
                "name": "Soda",
                "product_name": "Soda",
                "producer": None,
                "description": "Description du produit",
                "highlights": ["Caractéristique"],
            }
        ]
        assert "secret" not in caplog.text
    else:
        assert client.article_ids == []
        assert diagnostics == []


@pytest.mark.parametrize("failure", ["wrong-id", "network"])
def test_product_details_diagnostic_failure_does_not_change_results(
    search_gateway, monkeypatch, caplog, failure
):
    gateway, client = search_gateway
    client.results = [
        SearchResultItem(
            id="s1", name="Soda", display_price=449, unit_quantity="6 x 33 cl"
        )
    ]
    monkeypatch.setenv("PICNIC_LOG_PRODUCT_DETAILS_ID", "s1")
    if failure == "network":
        def fail(_product_id):
            raise requests.Timeout("sensitive details")

        client.get_article = fail
    else:
        client.article = SimpleNamespace(id="s-other", description="wrong product")

    with caplog.at_level(logging.WARNING, logger="picnic_skill.picnic"):
        products = gateway.search("soda")

    assert products == [ProductSnapshot("s1", "Soda", None, "6 x 33 cl", 449)]
    assert "Picnic product details diagnostic" in caplog.text
    assert "PICNIC_PRODUCT_DETAILS_DIAGNOSTIC" not in caplog.text
    assert "sensitive details" not in caplog.text
    assert "wrong product" not in caplog.text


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
