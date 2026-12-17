import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from picnic_skill.picnic import ProductSnapshot
from picnic_skill.state import StateStore


def test_request_id_is_claimed_only_once(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")

    assert store.claim_request("request-1")
    assert not store.claim_request("request-1")


def test_pending_action_is_bound_to_user_and_alexa_session(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")
    product = ProductSnapshot("s123", "Lait", "Marque", "1 L", 129)
    store.save_quantity("user-a", "session-a", "lait", product, None, 9999999999)

    assert store.get_pending("user-a", "session-a") is not None
    assert store.get_pending("user-a", "session-b") is None
    assert store.get_pending("user-b", "session-a") is None


def test_expired_confirmation_cannot_be_claimed(tmp_path):
    current_time = [100]
    store = StateStore(tmp_path / "state.sqlite3", now=lambda: current_time[0])
    product = ProductSnapshot("s123", "Lait", None, "1 L", 129)
    store.save_quantity("user", "session", "lait", product, None, 101)
    assert store.save_confirmation(
        "user", "session", "lait", product, 1, 101
    )

    current_time[0] = 101

    assert store.claim_confirmation("user", "session") is None


def test_expired_quantity_request_cannot_be_promoted_to_confirmation(tmp_path):
    current_time = [100]
    store = StateStore(tmp_path / "state.sqlite3", now=lambda: current_time[0])
    product = ProductSnapshot("s123", "Lait", None, "1 L", 129)
    store.save_quantity("user", "session", "lait", product, None, 101)

    current_time[0] = 101

    assert not store.save_confirmation(
        "user", "session", "lait", product, 1, 200
    )


def test_candidate_list_persists_and_selection_promotes_only_the_chosen_product(
    tmp_path,
):
    store = StateStore(tmp_path / "state.sqlite3")
    products = [
        ProductSnapshot("s1", "Lait demi-écrémé", "Marque", "1 L", 129),
        ProductSnapshot("s2", "Lait entier", "Autre", "1 L", 139),
    ]
    store.save_choices(
        "user", "session", "lait", products, 2, 9999999999
    )

    pending = store.get_pending("user", "session")
    assert pending.status == "choose"
    assert pending.candidates == tuple(products)
    assert pending.quantity == 2
    assert store.select_candidate("user", "session", 3) is None
    assert store.get_pending("user", "session").status == "choose"

    selected = store.select_candidate("user", "session", 2)

    assert selected.status == "quantity_after_choice"
    assert selected.product == products[1]
    assert selected.quantity == 2
    pending = store.get_pending("user", "session")
    assert pending.status == "quantity_after_choice"
    assert pending.product == products[1]
    assert pending.candidates == ()


def test_selected_product_can_be_claimed_for_single_direct_add(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")
    products = [
        ProductSnapshot("s1", "Lait demi-écrémé", "Marque", "6 x 50 cl", 509),
        ProductSnapshot("s2", "Lait entier", "Autre", "1 L", 139),
    ]
    store.save_choices(
        "user", "session", "lait", products, None, 9999999999
    )
    store.select_candidate("user", "session", 1)

    pending = store.claim_selected_product("user", "session", 2)

    assert pending.status == "processing"
    assert pending.product == products[0]
    assert pending.quantity == 2
    assert store.claim_selected_product("user", "session", 2) is None


def test_processing_addition_cannot_be_cancelled(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")
    product = ProductSnapshot("s123", "Lait", None, "1 L", 129)
    store.save_quantity("user", "session", "lait", product, 1, 9999999999)
    assert store.save_confirmation(
        "user", "session", "lait", product, 1, 9999999999
    )
    assert store.claim_confirmation("user", "session") is not None

    assert store.cancel_pending("user", "session") == "processing"
    assert store.get_pending("user", "session").status == "processing"


def test_processing_favorite_cannot_be_replaced_or_deleted_by_duplicate_requests(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")
    product = ProductSnapshot("s123", "Lait", None, "1 L", 129)
    assert store.save_favorite_confirmation(
        "user", "session", "lait", product, 1, [product], None, 9999999999
    )
    assert store.claim_confirmation("user", "session").status == "favorite_confirm"
    assert store.claim_confirmation("user", "session") is None
    assert store.select_candidate("user", "session", 1) is None
    assert not store.save_favorite_confirmation(
        "user", "session", "lait", product, 1, [product], None, 9999999999
    )
    assert not store.save_quantity("user", "session", "lait", product, None, 9999999999)
    assert store.get_pending("user", "session").status == "processing"
    store.complete_addition("user", "session", True)
    assert store.get_pending("user", "session").status == "done"


def test_concurrent_yes_and_quantity_reply_claim_favorite_only_once(tmp_path):
    path = tmp_path / "state.sqlite3"
    stores = [StateStore(path), StateStore(path)]
    product = ProductSnapshot("s123", "Lait", None, "1 L", 129)
    stores[0].save_favorite_confirmation(
        "user", "session", "lait", product, 1, [product], None, 9999999999
    )
    barrier = Barrier(2)

    def claim(index):
        barrier.wait(timeout=5)
        if index == 0:
            return stores[index].claim_confirmation("user", "session")
        return stores[index].claim_favorite_quantity("user", "session", product, 2)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(claim, [0, 1]))
    assert sum(result is not None for result in results) == 1
    assert stores[0].get_pending("user", "session").status == "processing"

def test_expired_selected_product_cannot_be_claimed_for_direct_add(tmp_path):
    current_time = [100]
    store = StateStore(tmp_path / "state.sqlite3", now=lambda: current_time[0])
    products = [
        ProductSnapshot("s1", "Lait demi-écrémé", "Marque", "6 x 50 cl", 509),
        ProductSnapshot("s2", "Lait entier", "Autre", "1 L", 139),
    ]
    store.save_choices("user", "session", "lait", products, None, 101)
    store.select_candidate("user", "session", 1)

    current_time[0] = 101

    assert store.claim_selected_product("user", "session", 1) is None
    assert store.get_pending("user", "session") is None


def test_existing_state_database_is_migrated_for_candidate_storage(tmp_path):
    database = tmp_path / "state.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            CREATE TABLE pending_actions (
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

    StateStore(database)

    with sqlite3.connect(database) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(pending_actions)")
        }
    assert "candidates_json" in columns
