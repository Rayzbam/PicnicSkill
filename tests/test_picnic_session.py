import json
import logging
import os
from types import SimpleNamespace

import pytest
from picnic_skill.picnic import (
    PicnicGateway,
    PicnicProductChanged,
    PicnicProductUnavailable,
    PicnicSession,
    PicnicSessionFile,
    ProductSnapshot,
)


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

    assert len(diagnostics) == 6
    assert [entry["source"] for entry in diagnostics] == [
        "search",
        "article",
        "search",
        "article",
        "search",
        "article",
    ]
    assert [entry["result_index"] for entry in diagnostics] == [1, 1, 2, 2, 3, 3]
    assert all("s-3" not in json.dumps(entry) for entry in diagnostics)
    assert diagnostics[0]["data"]["raw"] == {"search_result": 0}
    assert "raw" not in diagnostics[1]["data"]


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
