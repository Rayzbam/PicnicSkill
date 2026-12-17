import logging
import os
import sqlite3
import threading
from dataclasses import FrozenInstanceError
from datetime import datetime
from types import SimpleNamespace as NS

import pytest

from picnic_skill.favorites import Favorite, FavoritesService


def summary(index, status="COMPLETED", date=None):
    return NS(
        delivery_id=f"delivery-{index}",
        creation_time=date or f"2026-01-{index:02}T10:00:00Z",
        status=status,
    )


def article(product_id="article-1", name="Milk", format="1 L", quantity=2):
    return NS(
        id=product_id,
        name=name,
        unit_quantity=format,
        price=999999,
        decorators=[NS(type="QUANTITY", quantity=quantity)],
    )


def line(item=None, price=200):
    return NS(id="selling-1", items=[item or article()], price=price)


def order(date="2026-01-02T10:00:00+02:00", lines=None, status="COMPLETED"):
    return NS(
        creation_time=date,
        items=lines if lines is not None else [line()],
        status=status,
    )


def products(*ids):
    return [NS(product_id=product_id) for product_id in ids]


class Clock:
    def __init__(self):
        self.value = 1800000000

    def __call__(self):
        return self.value


class Gateway:
    def __init__(self, summaries=None, details=None):
        self.summaries = summaries if summaries is not None else [summary(1)]
        self.details = details if details is not None else {
            "delivery-1": NS(orders=[order()])
        }
        self.calls = []
        self.operations = []
        self.lock = threading.RLock()
        self.failure = None
        self.entered = None
        self.release = None

    def _run(self, operation):
        with self.lock:
            self.operations.append(operation)
            return operation(self)

    def get_deliveries(self):
        self.calls.append("summaries")
        if self.failure == "summaries":
            raise RuntimeError("secret-token payment-data")
        return self.summaries

    def get_delivery(self, delivery_id):
        self.calls.append(delivery_id)
        if self.entered is not None:
            self.entered.set()
            if not self.release.wait(5):
                raise RuntimeError("test timeout")
        if self.failure == delivery_id:
            raise RuntimeError("secret-token payment-data")
        return self.details[delivery_id]


@pytest.fixture
def setup(tmp_path):
    gateway = Gateway()
    clock = Clock()
    path = tmp_path / "private" / "favorites.sqlite"
    service = FavoritesService(gateway, path, now=clock)
    return service, gateway, clock, path


def test_latest_order_date_exact_article_id_metadata_and_persistence(setup):
    service, gateway, clock, path = setup
    gateway.details["delivery-1"].orders = [
        order("2026-01-03T00:00:00Z", [line(article(name=" New ", format=" 500 ml "))]),
        order("2026-01-02T23:00:00Z", [line(article(name="Old"))]),
    ]

    assert service.refresh() is True
    expected = Favorite(
        "article-1", "New", "500 ml",
        int(datetime.fromisoformat("2026-01-03T00:00:00+00:00").timestamp()), 100,
    )
    assert service.most_recent(products("article-1")) == expected
    assert service.most_recent(products("selling-1", " article-1", "ARTICLE-1")) is None
    with pytest.raises(FrozenInstanceError):
        expected.name = "changed"
    restored = FavoritesService(gateway, path, now=clock)
    assert restored.most_recent(products("article-1")) == expected
    assert restored.refresh() is False
    assert gateway.calls == ["summaries", "delivery-1"]
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT last_success FROM refresh_state").fetchone() == (
            clock.value,
        )
        assert connection.execute("SELECT name FROM favorites").fetchall() == [("New",)]
        assert set(
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        ) == {"favorites", "refresh_state"}
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700


def test_ten_latest_completed_unique_deliveries_and_separate_gateway_operations(setup):
    service, gateway, _, _ = setup
    gateway.summaries = [summary(n) for n in range(1, 13)] + [
        summary(13, "CURRENT"), summary(14, "CANCELLED"), summary(12),
        NS(delivery_id="undated", status="COMPLETED", creation_time=None),
        NS(delivery_id="", status="COMPLETED", creation_time="2026-01-20T00:00:00Z"),
    ]
    gateway.details = {
        f"delivery-{n}": NS(orders=[order(f"2026-01-{n:02}T00:00:00Z")])
        for n in range(1, 13)
    }

    assert service.refresh()
    assert gateway.calls == ["summaries"] + [f"delivery-{n}" for n in range(12, 2, -1)]
    assert len(gateway.operations) == 11
    assert service.most_recent(products("article-1")).purchased_at == int(
        datetime.fromisoformat("2026-01-12T00:00:00+00:00").timestamp()
    )


@pytest.mark.parametrize("date", [None, "", "invalid", "2026-01-03T10:00:00", True])
def test_invalid_order_date_is_not_replaced_by_delivery_date(setup, date):
    service, gateway, _, _ = setup
    gateway.details["delivery-1"].orders = [order(date)]
    assert service.refresh()
    assert service.most_recent(products("article-1")) is None


@pytest.mark.parametrize("status", ["CANCELLED", "CANCELED"])
def test_cancelled_orders_and_deliveries_are_ignored(setup, status):
    service, gateway, _, _ = setup
    gateway.details["delivery-1"].orders = [
        order(status=status), order(lines=[line(article("kept"))])
    ]
    assert service.refresh()
    assert service.most_recent(products("article-1")) is None
    assert service.most_recent(products("kept")) is not None
    gateway.details["delivery-1"].status = status
    assert service._collect() == {}


def test_missing_delivery_orders_preserves_cached_history(setup):
    service, gateway, clock, _ = setup
    assert service.refresh()
    before = service.most_recent(products("article-1"))
    clock.value += 8 * 86400
    gateway.details["delivery-1"] = NS(orders=None)

    assert service.refresh() is False
    assert service.most_recent(products("article-1")) == before


@pytest.mark.parametrize(
    "quantity,price,expected",
    [(2, 200, 100), (3, 300, 100), (2, 201, None), (1, 0, 0),
     (True, 200, None), (False, 200, None), (0, 200, None), (-1, 200, None),
     (2.0, 200, None), ("2", 200, None), (None, 200, None),
     (2, True, None), (2, -100, None), (2, 200.0, None), (2, None, None)],
)
def test_historical_unit_price_only_from_reliable_line(setup, quantity, price, expected):
    service, gateway, _, _ = setup
    gateway.details["delivery-1"].orders = [
        order(lines=[line(article(quantity=quantity), price)])
    ]
    assert service.refresh()
    assert service.most_recent(products("article-1")).price_cents == expected


@pytest.mark.parametrize(
    "decorators",
    [[], [NS(type="OTHER", quantity=2)],
     [NS(type="QUANTITY", quantity=2), NS(type="QUANTITY", quantity=2)],
     [NS(type="QUANTITY")], "invalid"],
)
def test_quantity_requires_one_explicit_quantity_decorator(setup, decorators):
    service, gateway, _, _ = setup
    gateway.details["delivery-1"].orders[0].items[0].items[0].decorators = decorators
    assert service.refresh()
    assert service.most_recent(products("article-1")).price_cents is None


def test_multiple_articles_never_share_line_price(setup):
    service, gateway, _, _ = setup
    gateway.details["delivery-1"].orders = [
        order(lines=[NS(id="selling", price=200, items=[article("a"), article("b")])])
    ]
    assert service.refresh()
    assert service.most_recent(products("a")).price_cents is None
    assert service.most_recent(products("b")).price_cents is None


def test_latest_purchase_does_not_reuse_older_valid_price(setup):
    service, gateway, _, _ = setup
    gateway.details["delivery-1"].orders = [
        order("2026-01-04T00:00:00Z", [line(article(name="Latest"), 201)]),
        order("2026-01-03T00:00:00Z"),
    ]
    assert service.refresh()
    favorite = service.most_recent(products("article-1"))
    assert favorite.name == "Latest"
    assert favorite.price_cents is None
    assert favorite.purchased_at == int(
        datetime.fromisoformat("2026-01-04T00:00:00+00:00").timestamp()
    )


def test_same_purchase_time_with_different_formats_has_no_historical_price(setup):
    service, gateway, _, _ = setup
    gateway.details["delivery-1"].orders = [
        order(lines=[
            line(article(format="1 L")),
            line(article(format="2 L")),
        ])
    ]
    assert service.refresh()
    assert service.most_recent(products("article-1")).price_cents is None


@pytest.mark.parametrize("format,expected", [(" 1 kg ", "1 kg"), (None, None), ("", None), (2, None)])
def test_formats_are_trimmed_or_unavailable(setup, format, expected):
    service, gateway, _, _ = setup
    gateway.details["delivery-1"].orders = [order(lines=[line(article(format=format))])]
    assert service.refresh()
    assert service.most_recent(products("article-1")).format == expected


@pytest.mark.parametrize("product_id,name", [(None, "Milk"), ("", "Milk"), (" id ", "Milk"), (1, "Milk"), ("id", ""), ("id", None)])
def test_invalid_article_information_is_ignored(setup, product_id, name):
    service, gateway, _, _ = setup
    gateway.details["delivery-1"].orders = [
        order(lines=[line(article(product_id=product_id, name=name))])
    ]
    assert service.refresh()
    assert service.most_recent(products("id", "article-1", "selling-1")) is None


def test_timezone_equivalent_dates_tie_only_across_distinct_result_ids(setup):
    service, gateway, _, _ = setup
    gateway.details["delivery-1"].orders = [
        order("2026-01-03T10:00:00+02:00", [line(article("a"))]),
        order("2026-01-03T08:00:00Z", [line(article("b"))]),
        order("2026-01-02T00:00:00Z", [line(article("older"))]),
    ]
    assert service.refresh()
    assert service.most_recent(products("a", "b", "older")) is None
    assert service.most_recent(products("a", "a", "older")).product_id == "a"
    assert service.most_recent(products("unknown")) is None
    assert service.most_recent([]) is None


def test_equal_purchases_of_one_id_do_not_select_conflicting_price(setup):
    service, gateway, _, _ = setup
    gateway.details["delivery-1"].orders = [
        order(lines=[line(price=200), line(price=300)])
    ]
    assert service.refresh()
    assert service.most_recent(products("article-1")).price_cents is None


@pytest.mark.parametrize("failure", ["summaries", "delivery-1"])
def test_api_failure_preserves_previous_snapshot_timestamp_and_sanitizes_logs(
    setup, caplog, failure
):
    service, gateway, clock, path = setup
    assert service.refresh()
    original = service.most_recent(products("article-1"))
    clock.value += 7 * 86400
    gateway.summaries = [summary(1), summary(2)]
    gateway.details["delivery-2"] = NS(orders=[order(lines=[line(article("new"))])])
    gateway.failure = failure

    with caplog.at_level(logging.WARNING):
        assert service.refresh() is False
    assert service.most_recent(products("article-1")) == original
    assert service.most_recent(products("new")) is None
    assert FavoritesService(gateway, path, now=clock).most_recent(products("article-1")) == original
    assert "refresh failed" in caplog.text
    assert "secret" not in caplog.text
    assert "payment" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT last_success FROM refresh_state").fetchone()[0] == (
            clock.value - 7 * 86400
        )
    calls = list(gateway.calls)
    service.schedule_refresh()
    assert service.refresh() is False
    assert gateway.calls == calls
    clock.value += 3600
    gateway.failure = None
    assert service.refresh()


def test_sqlite_failure_rolls_back_delete_and_preserves_old_snapshot(setup):
    service, gateway, clock, path = setup
    assert service.refresh()
    original = service.most_recent(products("article-1"))
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TRIGGER fail_insert BEFORE INSERT ON favorites "
            "BEGIN SELECT RAISE(ABORT, 'private database error'); END"
        )
    clock.value += 7 * 86400
    gateway.details["delivery-1"].orders = [order(lines=[line(article("new"))])]
    assert service.refresh() is False
    assert service.most_recent(products("article-1")) == original
    restored = FavoritesService(gateway, path, now=clock)
    assert restored.most_recent(products("article-1")) == original
    assert restored.most_recent(products("new")) is None


def test_successful_empty_history_replaces_old_list(setup):
    service, gateway, clock, path = setup
    assert service.refresh()
    clock.value += 7 * 86400
    gateway.summaries = []
    assert service.refresh()
    assert FavoritesService(gateway, path, now=clock).most_recent(products("article-1")) is None


def test_configurable_interval_uses_time_of_success(setup):
    _, gateway, clock, path = setup
    service = FavoritesService(gateway, path, refresh_days=2, now=clock)
    assert service.refresh()
    clock.value += 2 * 86400 - 1
    assert service.refresh() is False
    clock.value += 1
    assert service.refresh()
    assert gateway.calls == ["summaries", "delivery-1"] * 2


def test_order_creation_not_delivery_creation_controls_recency(setup):
    service, gateway, _, _ = setup
    gateway.summaries = [summary(1), summary(2)]
    gateway.details = {
        "delivery-1": NS(orders=[order("2026-01-05T00:00:00Z", [line(article("a"))])]),
        "delivery-2": NS(orders=[order("2026-01-04T00:00:00Z", [line(article("b"))])]),
    }
    assert service.refresh()
    assert service.most_recent(products("a", "b")).product_id == "a"


@pytest.mark.parametrize("invalid", ["summaries", "detail", "orders"])
def test_incomplete_response_preserves_previous_list(setup, invalid):
    service, gateway, clock, path = setup
    assert service.refresh()
    original = service.most_recent(products("article-1"))
    clock.value += 7 * 86400
    if invalid == "summaries":
        gateway.summaries = None
    elif invalid == "detail":
        gateway.details["delivery-1"] = NS()
    else:
        gateway.details["delivery-1"].orders = "invalid"
    assert service.refresh() is False
    assert service.most_recent(products("article-1")) == original
    assert FavoritesService(gateway, path, now=clock).most_recent(products("article-1")) == original


def test_interval_starts_after_network_collection_completes(setup):
    service, gateway, clock, path = setup
    original_run = gateway._run

    def slow_run(operation):
        result = original_run(operation)
        clock.value += 60
        return result

    gateway._run = slow_run
    assert service.refresh()
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT last_success FROM refresh_state").fetchone()[0] == clock.value
    clock.value += 7 * 86400 - 1
    assert service.refresh() is False


@pytest.mark.parametrize("days", [0, -1, True, None, "7", float("inf"), float("nan")])
def test_invalid_refresh_interval_is_rejected(tmp_path, days):
    with pytest.raises(ValueError):
        FavoritesService(Gateway(), tmp_path / "favorites.sqlite", refresh_days=days)


def test_background_is_nonblocking_deduplicated_and_keeps_search_available(setup, monkeypatch):
    service, gateway, clock, _ = setup
    assert service.refresh()
    original = service.most_recent(products("article-1"))
    clock.value += 7 * 86400
    gateway.entered = threading.Event()
    gateway.release = threading.Event()
    finished = threading.Event()
    refresh = service._refresh_claimed

    def tracked_refresh():
        try:
            return refresh()
        finally:
            finished.set()

    monkeypatch.setattr(service, "_refresh_claimed", tracked_refresh)
    launched = threading.Event()

    def launch():
        service.schedule_refresh()
        launched.set()

    caller = threading.Thread(target=launch)
    caller.start()
    try:
        assert launched.wait(2)
        assert gateway.entered.wait(2)
        contenders = [threading.Thread(target=service.schedule_refresh) for _ in range(12)]
        for contender in contenders:
            contender.start()
        for contender in contenders:
            contender.join(2)
            assert not contender.is_alive()
        assert service.refresh() is False
        found = []
        searched = threading.Event()

        def search():
            found.append(service.most_recent(products("article-1")))
            searched.set()

        reader = threading.Thread(target=search)
        reader.start()
        assert searched.wait(2)
        reader.join(2)
        assert found == [original]
        assert gateway.calls == ["summaries", "delivery-1"] * 2
    finally:
        gateway.release.set()
        caller.join(2)
        assert finished.wait(5)
    assert service.refresh() is False


def test_gateway_lock_is_released_between_detail_calls(setup):
    service, gateway, _, _ = setup
    gateway.summaries = [summary(1), summary(2)]
    gateway.details["delivery-2"] = NS(orders=[])
    operations = []
    run = gateway._run

    def checked_run(operation):
        available = threading.Event()

        def acquire():
            with gateway.lock:
                available.set()

        contender = threading.Thread(target=acquire)
        contender.start()
        assert available.wait(2)
        contender.join(2)
        operations.append(operation)
        return run(operation)

    gateway._run = checked_run
    assert service.refresh()
    assert len(operations) == 3


def test_thread_start_failure_is_logged_and_cools_down(setup, monkeypatch, caplog):
    service, gateway, _, _ = setup

    def fail_start(self):
        raise RuntimeError("secret-thread-error")

    monkeypatch.setattr(threading.Thread, "start", fail_start)
    with caplog.at_level(logging.WARNING):
        service.schedule_refresh()
    assert service.refresh() is False
    assert gateway.calls == []
    assert "refresh failed" in caplog.text
    assert "secret" not in caplog.text
