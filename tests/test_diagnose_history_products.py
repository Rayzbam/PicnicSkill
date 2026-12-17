import json
from types import SimpleNamespace

import pytest

from picnic_skill import diagnose_history_products as diagnostic
from picnic_skill.picnic import PicnicOperationError


def summary(index, status="COMPLETED"):
    return SimpleNamespace(
        delivery_id=f"delivery-{index}",
        creation_time=f"2026-01-{index:02}T10:00:00Z",
        status=status,
    )


def article(name="private product", product_id="article-1", quantity=2, price=100):
    return SimpleNamespace(
        id=product_id,
        name=name,
        price=price,
        unit_quantity="1 L",
        decorators=[SimpleNamespace(type="QUANTITY", quantity=quantity)],
    )


def line(item, line_id="selling-1", price=200, display_price=200):
    return SimpleNamespace(
        id=line_id, items=[item], price=price, display_price=display_price
    )


class Client:
    def __init__(self, summaries, orders):
        self.summaries = summaries
        self.orders = orders
        self.detail_calls = []
        self.search_calls = []

    def get_deliveries(self):
        return self.summaries

    def get_delivery(self, delivery_id):
        self.detail_calls.append(delivery_id)
        return SimpleNamespace(orders=self.orders)

    def search(self, name):
        self.search_calls.append(name)
        return SimpleNamespace(
            items=[SimpleNamespace(id="selling-1"), SimpleNamespace(id="article-1")]
        )


def test_diagnostic_limits_completed_deliveries_and_checks_both_identifiers():
    purchase = article()
    order = SimpleNamespace(
        status="COMPLETED",
        creation_time="2026-01-19T10:00:00Z",
        items=[line(purchase)],
    )
    client = Client(
        [summary(index) for index in range(1, 13)]
        + [summary(13, "CURRENT"), summary(12)],
        [order],
    )

    report = diagnostic.collect_products(client)

    assert client.detail_calls == [f"delivery-{n}" for n in range(12, 2, -1)]
    assert client.search_calls == ["private product"]
    assert report["deliveries_examined"] == 10
    assert report["products_searched"] == 1
    assert report["article_id_found_in_search"] == 1
    assert report["line_id_found_in_search"] == 1
    assert report["comparable_multi_quantity_lines"] == 1
    assert report["multi_quantity_line_equals_unit_times_quantity"] == 1
    assert "private" not in json.dumps(report)


def test_price_comparisons_require_single_article_and_valid_explicit_quantity():
    first = article(name="one", quantity=True)
    second = article(name="two", product_id=None, quantity=3)
    mixed_line = SimpleNamespace(
        id=None, items=[first, second], price=300, display_price=300
    )
    cancelled = SimpleNamespace(status="CANCELLED", items=[line(article())])
    order = SimpleNamespace(status=None, creation_time=None, items=[mixed_line])
    client = Client([summary(1)], [cancelled, order])

    report = diagnostic.collect_products(client)

    assert report["cancelled_orders_skipped"] == 1
    assert report["products_searched"] == 2
    assert report["article_id_found_in_search"] == 1
    assert report["line_id_found_in_search"] == 0
    assert report["products_with_explicit_quantity"] == 1
    assert report["comparable_single_article_lines"] == 0
    assert report["comparable_multi_quantity_lines"] == 0


def test_explicit_examples_are_private_and_prioritize_multiple_quantities():
    orders = [
        SimpleNamespace(
            status="COMPLETED",
            creation_time="2026-01-02T00:00:00Z",
            items=[
                line(article(name=f"product-{index}", product_id=f"id-{index}", quantity=1))
                for index in range(5)
            ]
            + [line(article(name="multiple", quantity=3), price=300)],
        )
    ]
    client = Client([summary(1)], orders)

    report = diagnostic.collect_products(client, include_examples=True)

    assert len(report["private_examples"]) == 5
    assert report["private_examples"][0]["name"] == "multiple"
    assert report["private_examples"][0]["quantity"] == 3
    assert report["private_examples"][0]["article_price_cents"] == 100
    assert report["private_examples"][0]["line_price_cents"] == 300
    assert "selling-1" not in json.dumps(report)


def test_no_eligible_deliveries_performs_no_detail_or_search():
    client = Client([summary(1, "CURRENT")], [])

    report = diagnostic.collect_products(client)

    assert report["deliveries_examined"] == 0
    assert report["products_searched"] == 0
    assert client.detail_calls == []
    assert client.search_calls == []


@pytest.mark.parametrize("fails", [False, True])
def test_command_sanitizes_errors_and_warns_for_private_examples(
    monkeypatch, capsys, fails
):
    class Gateway:
        def __init__(self, _session, country_code):
            assert country_code == "FR"

        def _run(self, operation):
            if fails:
                raise PicnicOperationError("secret-session")
            return operation(Client([], []))

    monkeypatch.setattr(diagnostic, "PicnicGateway", Gateway)

    code = diagnostic.main(["--examples"])
    output = capsys.readouterr()

    assert code == int(fails)
    assert "secret-session" not in output.out + output.err
    assert "achats personnels" in output.err
    if fails:
        assert "Diagnostic impossible" in output.err
    else:
        assert json.loads(output.out)["private_examples"] == []
