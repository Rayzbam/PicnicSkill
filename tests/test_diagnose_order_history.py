import json
from types import SimpleNamespace

import pytest

from picnic_skill import diagnose_order_history as diagnostic
from picnic_skill.picnic import (
    PicnicGateway,
    PicnicOperationError,
    PicnicSession,
    PicnicSessionFile,
)


def delivery(delivery_id, date, status="COMPLETED"):
    return SimpleNamespace(
        delivery_id=delivery_id, creation_time=date, status=status
    )


def test_history_diagnostic_limits_details_and_does_not_expose_private_fields():
    article = SimpleNamespace(
        id="private-article-id",
        name="private-product-name",
        unit_quantity="1 L",
        price=123,
    )
    line = SimpleNamespace(
        id="private-line-id", price=123, display_price=123, items=[article]
    )
    order = SimpleNamespace(
        creation_time="2026-01-03T11:00:00+01:00",
        items=[line],
        transaction_info={"bank_id": "private-bank-id"},
    )

    class Client:
        def __init__(self):
            self.requested = []

        def get_deliveries(self):
            return [
                delivery("older", "2024-01-01T10:00:00Z"),
                delivery("recent", "2026-01-03T10:00:00Z"),
                delivery("mid", "2025-01-01T10:00:00Z"),
                delivery("newest", "2026-02-01T10:00:00Z"),
                delivery("no-date", None, None),
            ]

        def get_delivery(self, delivery_id):
            self.requested.append(delivery_id)
            return SimpleNamespace(orders=[order])

    client = Client()
    result = diagnostic.collect_history(client)

    assert client.requested == ["newest", "recent", "mid"]
    assert result["delivery_count"] == 5
    assert result["statuses"] == {"COMPLETED": 4, "AUTRE_OU_ABSENT": 1}
    assert result["deliveries_with_dated_creation"] == 4
    assert result["oldest_creation_month_utc"] == "2024-01"
    assert result["newest_creation_month_utc"] == "2026-02"
    assert result["details_examined"] == 3
    assert result["fields"] == {
        "orders": 3,
        "orders_with_date": 3,
        "lines": 3,
        "lines_with_id": 3,
        "lines_with_price": 3,
        "lines_with_display_price": 3,
        "articles": 3,
        "articles_with_id": 3,
        "articles_with_name": 3,
        "articles_with_unit_quantity": 3,
        "articles_with_price": 3,
    }
    assert "private" not in json.dumps(result)


def test_empty_and_invalid_history_fields_are_not_treated_as_present():
    bad_article = SimpleNamespace(id=" ", name=None, unit_quantity="", price=True)
    bad_line = SimpleNamespace(
        id=None, price=-1, display_price="123", items=[bad_article]
    )
    bad_order = SimpleNamespace(creation_time="not a date", items=[bad_line])

    class Client:
        def get_deliveries(self):
            return [
                delivery(None, "2026-01-04T10:00:00Z", "private-status"),
                delivery("valid", "2026-01-03T10:00:00Z", "CURRENT"),
                delivery("naive", "2026-01-05T10:00:00", "CURRENT"),
            ]

        def get_delivery(self, delivery_id):
            assert delivery_id == "valid"
            return SimpleNamespace(orders=[bad_order])

    result = diagnostic.collect_history(Client())

    assert result["statuses"] == {"AUTRE_OU_ABSENT": 1, "CURRENT": 2}
    assert result["details_examined"] == 1
    assert result["deliveries_with_dated_creation"] == 2
    assert result["fields"]["articles"] == 1
    assert result["fields"]["articles_with_price"] == 0
    assert result["fields"]["articles_with_id"] == 0
    assert result["fields"]["lines_with_price"] == 0
    assert result["fields"]["orders_with_date"] == 0
    assert "private-status" not in json.dumps(result)


def test_no_deliveries_produces_an_empty_report():
    client = SimpleNamespace(get_deliveries=lambda: [])

    result = diagnostic.collect_history(client)

    assert result["delivery_count"] == 0
    assert result["details_examined"] == 0
    assert result["oldest_creation_month_utc"] is None


def test_diagnostic_preserves_rotated_session_token(tmp_path):
    session_file = PicnicSessionFile(tmp_path / "session.json")
    session_file.save(PicnicSession("old-token", "device-id"))

    class Client:
        device_id = "device-id"

        def __init__(self):
            self.session = SimpleNamespace(
                auth_token="new-token", request=lambda *_args, **_kwargs: None
            )

        def get_deliveries(self):
            return []

    gateway = PicnicGateway(session_file, client_factory=lambda **_kwargs: Client())

    assert gateway._run(diagnostic.collect_history)["delivery_count"] == 0
    assert session_file.load() == PicnicSession("new-token", "device-id")


@pytest.mark.parametrize("fails", [False, True])
def test_command_uses_gateway_and_does_not_leak_errors(monkeypatch, capsys, fails):
    class Gateway:
        def __init__(self, _session, country_code):
            assert country_code == "FR"

        def _run(self, operation):
            assert operation is diagnostic.collect_history
            if fails:
                raise PicnicOperationError("secret-session-data")
            return {"delivery_count": 0}

    monkeypatch.setattr(diagnostic, "PicnicGateway", Gateway)

    exit_code = diagnostic.main()
    output = capsys.readouterr()

    assert exit_code == int(fails)
    assert "secret-session-data" not in output.out + output.err
    if fails:
        assert "Diagnostic impossible" in output.err
    else:
        assert json.loads(output.out) == {"delivery_count": 0}
