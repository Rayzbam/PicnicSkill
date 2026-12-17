import json
import os
import sqlite3
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

from picnic_skill.picnic import ProductSnapshot


@dataclass(frozen=True)
class PendingAction:
    status: str
    search_term: str
    product: ProductSnapshot
    quantity: int | None
    expires_at: int
    candidates: tuple[ProductSnapshot, ...] = ()
    fallback_quantity: int | None = None


class StateStore:
    def __init__(self, path: Path, now=None):
        self.path = Path(path)
        self.now = now or time.time
        self._lock = threading.RLock()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS used_requests (
                    request_id TEXT PRIMARY KEY,
                    created_at INTEGER NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS pending_actions (
                    user_key TEXT NOT NULL,
                    session_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    search_term TEXT NOT NULL,
                    product_id TEXT NOT NULL,
                    product_name TEXT NOT NULL,
                    brand TEXT,
                    format TEXT,
                    price_cents INTEGER,
                    quantity INTEGER,
                    expires_at INTEGER NOT NULL,
                    PRIMARY KEY (user_key, session_key)
                )
                """
            )
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(pending_actions)")
            }
            if "candidates_json" not in columns:
                connection.execute(
                    """
                    ALTER TABLE pending_actions
                    ADD COLUMN candidates_json TEXT NOT NULL DEFAULT '[]'
                    """
                )
            if "fallback_quantity" not in columns:
                connection.execute(
                    "ALTER TABLE pending_actions ADD COLUMN fallback_quantity INTEGER"
                )
        if self.path.exists():
            os.chmod(self.path, 0o600)

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def claim_request(self, request_id: str, retention_seconds: int = 86400) -> bool:
        if not request_id or len(request_id) > 256:
            return False
        now = int(self.now())
        with self._lock, self._connect() as connection:
            connection.execute(
                "DELETE FROM used_requests WHERE created_at < ?",
                (now - retention_seconds,),
            )
            try:
                connection.execute(
                    "INSERT INTO used_requests (request_id, created_at) VALUES (?, ?)",
                    (request_id, now),
                )
            except sqlite3.IntegrityError:
                return False
            return True

    def save_quantity(
        self, user_key, session_key, search_term, product, quantity, expires_at
    ):
        return self._save(
            user_key,
            session_key,
            "quantity",
            search_term,
            product,
            quantity,
            expires_at,
        )

    def save_choices(
        self, user_key, session_key, search_term, candidates, quantity, expires_at
    ):
        return self._save(
            user_key,
            session_key,
            "choose",
            search_term,
            candidates[0],
            quantity,
            expires_at,
            candidates,
        )

    def save_favorite_confirmation(
        self, user_key, session_key, search_term, product, quantity,
        candidates, fallback_quantity, expires_at,
    ):
        return self._save(
            user_key, session_key, "favorite_confirm", search_term, product,
            quantity, expires_at, candidates, fallback_quantity,
        )

    def decline_favorite(self, user_key, session_key):
        now = int(self.now())
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM pending_actions WHERE user_key = ? AND session_key = ?",
                (user_key, session_key),
            ).fetchone()
            if row is None or row["status"] != "favorite_confirm":
                return None
            if row["expires_at"] <= now:
                connection.execute(
                    "DELETE FROM pending_actions WHERE user_key = ? AND session_key = ?",
                    (user_key, session_key),
                )
                return None
            candidates = self._candidates_from_row(row)
            if not candidates:
                raise ValueError("Favorite confirmation has no fallback candidates")
            product = candidates[0]
            connection.execute(
                """
                UPDATE pending_actions
                SET status = ?, product_id = ?, product_name = ?, brand = ?,
                    format = ?, price_cents = ?, quantity = fallback_quantity,
                    fallback_quantity = NULL
                WHERE user_key = ? AND session_key = ? AND status = 'favorite_confirm'
                """,
                (
                    "choose" if len(candidates) > 1 else "quantity",
                    product.product_id, product.name, product.brand,
                    product.format, product.price_cents, user_key, session_key,
                ),
            )
            updated = connection.execute(
                "SELECT * FROM pending_actions WHERE user_key = ? AND session_key = ?",
                (user_key, session_key),
            ).fetchone()
            return self._pending_from_row(updated)

    def update_favorite_quantity(self, user_key, session_key, product, quantity):
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE pending_actions
                SET quantity = ?, fallback_quantity = ?
                WHERE user_key = ? AND session_key = ?
                    AND status = 'favorite_confirm' AND expires_at > ?
                    AND product_id = ?
                """,
                (
                    quantity, quantity, user_key, session_key,
                    int(self.now()), product.product_id,
                ),
            )
            return cursor.rowcount == 1

    def claim_favorite_quantity(self, user_key, session_key, product, quantity):
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT * FROM pending_actions
                WHERE user_key = ? AND session_key = ?
                    AND status = 'favorite_confirm' AND expires_at > ?
                    AND product_id = ?
                """,
                (user_key, session_key, int(self.now()), product.product_id),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                """
                UPDATE pending_actions SET status = 'processing', quantity = ?
                WHERE user_key = ? AND session_key = ?
                """,
                (quantity, user_key, session_key),
            )
            return replace(self._pending_from_row(row), quantity=quantity)

    def select_candidate(self, user_key, session_key, choice_number):
        now = int(self.now())
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT * FROM pending_actions
                WHERE user_key = ? AND session_key = ?
                """,
                (user_key, session_key),
            ).fetchone()
            if row is None or row["status"] != "choose":
                return None
            if row["expires_at"] <= now:
                connection.execute(
                    "DELETE FROM pending_actions WHERE user_key = ? AND session_key = ?",
                    (user_key, session_key),
                )
                return None
            candidates = self._candidates_from_row(row)
            if choice_number < 1 or choice_number > len(candidates):
                return None
            product = candidates[choice_number - 1]
            cursor = connection.execute(
                """
                UPDATE pending_actions
                SET status = 'quantity_after_choice',
                    product_id = ?,
                    product_name = ?,
                    brand = ?,
                    format = ?,
                    price_cents = ?,
                    candidates_json = '[]'
                WHERE user_key = ? AND session_key = ? AND status = 'choose'
                    AND expires_at > ?
                """,
                (
                    product.product_id,
                    product.name,
                    product.brand,
                    product.format,
                    product.price_cents,
                    user_key,
                    session_key,
                    now,
                ),
            )
            if cursor.rowcount != 1:
                return None
            return PendingAction(
                status="quantity_after_choice",
                search_term=row["search_term"],
                product=product,
                quantity=row["quantity"],
                expires_at=row["expires_at"],
            )

    def claim_selected_product(self, user_key, session_key, quantity):
        now = int(self.now())
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT * FROM pending_actions
                WHERE user_key = ? AND session_key = ?
                """,
                (user_key, session_key),
            ).fetchone()
            if (
                row is None
                or row["status"] != "quantity_after_choice"
                or row["expires_at"] <= now
            ):
                if row is not None and row["expires_at"] <= now:
                    connection.execute(
                        """
                        DELETE FROM pending_actions
                        WHERE user_key = ? AND session_key = ?
                        """,
                        (user_key, session_key),
                    )
                return None
            cursor = connection.execute(
                """
                UPDATE pending_actions
                SET status = 'processing', quantity = ?
                WHERE user_key = ? AND session_key = ?
                    AND status = 'quantity_after_choice' AND expires_at > ?
                """,
                (quantity, user_key, session_key, now),
            )
            if cursor.rowcount != 1:
                return None
            selected = connection.execute(
                """
                SELECT * FROM pending_actions
                WHERE user_key = ? AND session_key = ?
                """,
                (user_key, session_key),
            ).fetchone()
            return self._pending_from_row(selected)

    def save_confirmation(
        self, user_key, session_key, search_term, product, quantity, expires_at
    ):
        now = int(self.now())
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE pending_actions
                SET status = 'confirm',
                    product_id = ?,
                    product_name = ?,
                    brand = ?,
                    format = ?,
                    price_cents = ?,
                    quantity = ?,
                    expires_at = ?,
                    candidates_json = '[]'
                WHERE user_key = ? AND session_key = ? AND status = 'quantity'
                    AND expires_at > ?
                """,
                (
                    product.product_id,
                    product.name,
                    product.brand,
                    product.format,
                    product.price_cents,
                    quantity,
                    expires_at,
                    user_key,
                    session_key,
                    now,
                ),
            )
            return cursor.rowcount == 1

    def _save(
        self,
        user_key,
        session_key,
        status,
        search_term,
        product,
        quantity,
        expires_at,
        candidates=(),
        fallback_quantity=None,
    ):
        candidates_json = json.dumps(
            [
                {
                    "product_id": candidate.product_id,
                    "name": candidate.name,
                    "brand": candidate.brand,
                    "format": candidate.format,
                    "price_cents": candidate.price_cents,
                }
                for candidate in candidates
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO pending_actions (
                    user_key, session_key, status, search_term, product_id,
                    product_name, brand, format, price_cents, quantity, expires_at,
                    candidates_json, fallback_quantity
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (user_key, session_key) DO UPDATE SET
                    status = excluded.status,
                    search_term = excluded.search_term,
                    product_id = excluded.product_id,
                    product_name = excluded.product_name,
                    brand = excluded.brand,
                    format = excluded.format,
                    price_cents = excluded.price_cents,
                    quantity = excluded.quantity,
                    expires_at = excluded.expires_at,
                    candidates_json = excluded.candidates_json,
                    fallback_quantity = excluded.fallback_quantity
                WHERE pending_actions.status != 'processing'
                """,
                (
                    user_key,
                    session_key,
                    status,
                    search_term,
                    product.product_id,
                    product.name,
                    product.brand,
                    product.format,
                    product.price_cents,
                    quantity,
                    expires_at,
                    candidates_json,
                    fallback_quantity,
                ),
            )
            return cursor.rowcount == 1

    def get_pending(self, user_key, session_key):
        now = int(self.now())
        with self._lock, self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM pending_actions
                WHERE user_key = ? AND session_key = ?
                """,
                (user_key, session_key),
            ).fetchone()
            if row is None:
                return None
            if row["expires_at"] <= now:
                connection.execute(
                    "DELETE FROM pending_actions WHERE user_key = ? AND session_key = ?",
                    (user_key, session_key),
                )
                return None
            try:
                return self._pending_from_row(row)
            except (TypeError, ValueError, KeyError):
                connection.execute(
                    "DELETE FROM pending_actions WHERE user_key = ? AND session_key = ?",
                    (user_key, session_key),
                )
                return None

    def claim_confirmation(self, user_key, session_key):
        now = int(self.now())
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT * FROM pending_actions
                WHERE user_key = ? AND session_key = ?
                """,
                (user_key, session_key),
            ).fetchone()
            if row is None:
                return None
            if row["expires_at"] <= now:
                connection.execute(
                    "DELETE FROM pending_actions WHERE user_key = ? AND session_key = ?",
                    (user_key, session_key),
                )
                return None
            if row["status"] not in ("confirm", "favorite_confirm"):
                return None
            if row["quantity"] is None:
                return None
            cursor = connection.execute(
                """
                UPDATE pending_actions SET status = 'processing'
                WHERE user_key = ? AND session_key = ?
                    AND status IN ('confirm', 'favorite_confirm')
                """,
                (user_key, session_key),
            )
            if cursor.rowcount != 1:
                return None
            return self._pending_from_row(row)

    def complete_addition(self, user_key, session_key, succeeded):
        status = "done" if succeeded else "failed"
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                UPDATE pending_actions SET status = ?
                WHERE user_key = ? AND session_key = ? AND status = 'processing'
                """,
                (status, user_key, session_key),
            )

    def discard_pending(self, user_key, session_key):
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """
                DELETE FROM pending_actions
                WHERE user_key = ? AND session_key = ? AND status != 'processing'
                """,
                (user_key, session_key),
            )
            return cursor.rowcount == 1

    def cancel_pending(self, user_key, session_key):
        now = int(self.now())
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT status, expires_at FROM pending_actions
                WHERE user_key = ? AND session_key = ?
                """,
                (user_key, session_key),
            ).fetchone()
            if row is None:
                return "none"
            if row["status"] == "processing":
                return "processing"
            if row["expires_at"] <= now:
                connection.execute(
                    "DELETE FROM pending_actions WHERE user_key = ? AND session_key = ?",
                    (user_key, session_key),
                )
                return "none"
            cursor = connection.execute(
                """
                DELETE FROM pending_actions
                WHERE user_key = ? AND session_key = ? AND status != 'processing'
                """,
                (user_key, session_key),
            )
            return "cancelled" if cursor.rowcount == 1 else "none"

    @staticmethod
    def _pending_from_row(row):
        return PendingAction(
            status=row["status"],
            search_term=row["search_term"],
            product=ProductSnapshot(
                product_id=row["product_id"],
                name=row["product_name"],
                brand=row["brand"],
                format=row["format"],
                price_cents=row["price_cents"],
            ),
            quantity=row["quantity"],
            expires_at=row["expires_at"],
            candidates=StateStore._candidates_from_row(row),
            fallback_quantity=row["fallback_quantity"],
        )

    @staticmethod
    def _candidates_from_row(row):
        values = json.loads(row["candidates_json"] or "[]")
        if not isinstance(values, list):
            raise ValueError("Stored Picnic candidates are invalid")
        candidates = []
        for value in values:
            if not isinstance(value, dict):
                raise ValueError("Stored Picnic candidate is invalid")
            candidates.append(ProductSnapshot(**value))
        return tuple(candidates)
