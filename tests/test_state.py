from picnic_skill.picnic import ProductSnapshot
from picnic_skill.state import StateStore


def test_request_id_is_claimed_only_once(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")

    assert store.claim_request("request-1")
    assert not store.claim_request("request-1")


def test_pending_action_is_bound_to_user_and_alexa_session(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")
    product = ProductSnapshot("s123", "Lait", "Marque", "1 L", 129)
    store.save_quantity("user-a", "session-a", "lait", product, 9999999999)

    assert store.get_pending("user-a", "session-a") is not None
    assert store.get_pending("user-a", "session-b") is None
    assert store.get_pending("user-b", "session-a") is None


def test_expired_confirmation_cannot_be_claimed(tmp_path):
    current_time = [100]
    store = StateStore(tmp_path / "state.sqlite3", now=lambda: current_time[0])
    product = ProductSnapshot("s123", "Lait", None, "1 L", 129)
    store.save_quantity("user", "session", "lait", product, 101)
    assert store.save_confirmation(
        "user", "session", "lait", product, 1, 101
    )

    current_time[0] = 101

    assert store.claim_confirmation("user", "session") is None


def test_expired_quantity_request_cannot_be_promoted_to_confirmation(tmp_path):
    current_time = [100]
    store = StateStore(tmp_path / "state.sqlite3", now=lambda: current_time[0])
    product = ProductSnapshot("s123", "Lait", None, "1 L", 129)
    store.save_quantity("user", "session", "lait", product, 101)

    current_time[0] = 101

    assert not store.save_confirmation(
        "user", "session", "lait", product, 1, 200
    )
