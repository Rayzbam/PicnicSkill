import logging
import math
import os
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Favorite:
    product_id: str
    name: str
    format: str | None
    purchased_at: int
    price_cents: int | None


def _date(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return int(parsed.astimezone(timezone.utc).timestamp())
    except (ValueError, OverflowError, OSError):
        return None


def _text(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def _identifier(value):
    return value if _text(value) == value else None


def _items(value):
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError("Invalid history collection")
    return value


def _price(line, article, count):
    decorators = getattr(article, "decorators", None)
    if decorators is not None and not isinstance(decorators, (list, tuple)):
        return None
    quantities = [
        getattr(decorator, "quantity", None)
        for decorator in decorators or []
        if getattr(decorator, "type", None) == "QUANTITY"
    ]
    if count != 1 or len(quantities) != 1:
        return None
    quantity = quantities[0]
    price = getattr(line, "price", None)
    if (
        type(quantity) is not int
        or quantity <= 0
        or type(price) is not int
        or price < 0
        or price % quantity
    ):
        return None
    return price // quantity


class FavoritesService:
    def __init__(self, gateway, path, refresh_days=7, now=None):
        if (
            isinstance(refresh_days, bool)
            or not isinstance(refresh_days, (int, float))
            or not math.isfinite(refresh_days)
            or refresh_days <= 0
        ):
            raise ValueError("refresh_days must be a positive finite number")
        self.gateway = gateway
        self.path = Path(path)
        self._interval = refresh_days * 86400
        self._now = now if now is not None else time.time
        self._lock = threading.Lock()
        self._refreshing = False
        self._retry_at = None
        self._favorites = {}
        self._last_success = None
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        try:
            descriptor = os.open(self.path, flags, 0o600)
        except FileExistsError:
            if self.path.is_symlink() or not self.path.is_file():
                raise ValueError("Favorites path must be a regular file")
        else:
            os.close(descriptor)
        os.chmod(self.path, 0o600)
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS favorites ("
                "product_id TEXT PRIMARY KEY, name TEXT NOT NULL, format TEXT, "
                "purchased_at INTEGER NOT NULL, price_cents INTEGER)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS refresh_state ("
                "id INTEGER PRIMARY KEY CHECK (id = 1), last_success REAL NOT NULL)"
            )
            self._favorites = {
                row[0]: Favorite(*row)
                for row in connection.execute(
                    "SELECT product_id, name, format, purchased_at, price_cents "
                    "FROM favorites"
                )
            }
            state = connection.execute(
                "SELECT last_success FROM refresh_state WHERE id = 1"
            ).fetchone()
            if state is not None:
                self._last_success = state[0]

    def _connect(self):
        connection = sqlite3.connect(self.path)
        try:
            connection.execute("PRAGMA journal_mode = DELETE")
            connection.execute("PRAGMA synchronous = FULL")
        except Exception:
            connection.close()
            raise
        return connection

    def _claim_refresh(self):
        with self._lock:
            current = self._now()
            if (
                self._refreshing
                or (self._retry_at is not None and current < self._retry_at)
                or (
                    self._last_success is not None
                    and current < self._last_success + self._interval
                )
            ):
                return False
            self._refreshing = True
            return True

    def schedule_refresh(self):
        if not self._claim_refresh():
            return
        try:
            threading.Thread(
                target=self._refresh_claimed,
                name="picnic-favorites-refresh",
                daemon=True,
            ).start()
        except Exception:
            self._failed()

    def refresh(self):
        if not self._claim_refresh():
            return False
        return self._refresh_claimed()

    def _failed(self):
        with self._lock:
            self._retry_at = self._now() + min(3600, self._interval)
            self._refreshing = False
        _LOGGER.warning("Picnic favorites refresh failed; retry deferred")

    def _refresh_claimed(self):
        try:
            favorites = self._collect()
            completed_at = self._now()
            with closing(self._connect()) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("DELETE FROM favorites")
                connection.executemany(
                    "INSERT INTO favorites VALUES (?, ?, ?, ?, ?)",
                    [
                        (
                            favorite.product_id,
                            favorite.name,
                            favorite.format,
                            favorite.purchased_at,
                            favorite.price_cents,
                        )
                        for favorite in favorites.values()
                    ],
                )
                connection.execute(
                    "INSERT OR REPLACE INTO refresh_state VALUES (1, ?)",
                    (completed_at,),
                )
            with self._lock:
                self._favorites = favorites
                self._last_success = completed_at
                self._retry_at = None
                self._refreshing = False
            return True
        except Exception:
            self._failed()
            return False

    def _collect(self):
        summaries = self.gateway._run(lambda client: client.get_deliveries())
        if not isinstance(summaries, (list, tuple)):
            raise ValueError("Missing delivery summaries")
        completed = {}
        for summary in _items(summaries):
            date = _date(getattr(summary, "creation_time", None))
            delivery_id = _identifier(getattr(summary, "delivery_id", None))
            if (
                getattr(summary, "status", None) == "COMPLETED"
                and date is not None
                and delivery_id is not None
            ):
                completed[delivery_id] = max(date, completed.get(delivery_id, date))
        delivery_ids = sorted(completed, key=lambda key: (-completed[key], key))[:10]
        favorites = {}
        for delivery_id in delivery_ids:
            delivery = self.gateway._run(
                lambda client, key=delivery_id: client.get_delivery(key)
            )
            if delivery is None or getattr(delivery, "orders", None) is None:
                raise ValueError("Missing delivery")
            if getattr(delivery, "status", None) in ("CANCELLED", "CANCELED"):
                continue
            for order in _items(getattr(delivery, "orders", None)):
                if getattr(order, "status", None) in ("CANCELLED", "CANCELED"):
                    continue
                date = _date(getattr(order, "creation_time", None))
                if date is None:
                    continue
                for line in _items(getattr(order, "items", None)):
                    articles = _items(getattr(line, "items", None))
                    for article in articles:
                        product_id = _identifier(getattr(article, "id", None))
                        name = _text(getattr(article, "name", None))
                        if product_id is None or name is None:
                            continue
                        favorite = Favorite(
                            product_id,
                            name,
                            _text(getattr(article, "unit_quantity", None)),
                            date,
                            _price(line, article, len(articles)),
                        )
                        previous = favorites.get(product_id)
                        if previous is None or date > previous.purchased_at:
                            favorites[product_id] = favorite
                        elif date == previous.purchased_at:
                            selected = min(
                                (previous, favorite),
                                key=lambda item: (item.name, item.format or ""),
                            )
                            favorites[product_id] = Favorite(
                                product_id,
                                selected.name,
                                selected.format,
                                date,
                                (
                                    favorite.price_cents
                                    if (
                                        favorite.price_cents == previous.price_cents
                                        and favorite.format == previous.format
                                    )
                                    else None
                                ),
                            )
        return favorites

    def most_recent(self, products):
        with self._lock:
            favorites = self._favorites
        candidates = {
            favorite.product_id: favorite
            for product in products
            if (
                favorite := favorites.get(
                    _identifier(getattr(product, "product_id", None))
                )
            )
            is not None
        }
        if not candidates:
            return None
        latest = max(favorite.purchased_at for favorite in candidates.values())
        matches = [
            favorite
            for favorite in candidates.values()
            if favorite.purchased_at == latest
        ]
        return matches[0] if len(matches) == 1 else None
