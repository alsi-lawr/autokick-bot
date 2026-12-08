"""Deterministic timing: enablement, join, activity resets and reconnect grace."""

from datetime import datetime, timedelta, timezone

from autokick.state import StateStore

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
SEC = timedelta(seconds=1)
DAY = timedelta(days=1)


def store_with_config(days=7, enabled_at=T0 - 20 * DAY):
    store = StateStore(":memory:")
    store.set_guild_config(
        1,
        inactivity_days=days,
        notification_channel_id=5,
        notification_text="inactive",
        now=enabled_at,
    )
    return store


def test_existing_member_kicks_exactly_at_threshold():
    store = store_with_config(days=7, enabled_at=T0 - 7 * DAY)
    assert store.is_kick_candidate(1, 5, T0 - SEC) is False
    assert store.is_kick_candidate(1, 5, T0) is True


def test_activity_resets_the_window():
    store = store_with_config(days=7, enabled_at=T0 - 20 * DAY)
    store.record_activity(1, 5, T0 - 3 * DAY)
    assert store.is_kick_candidate(1, 5, T0 + 4 * DAY - SEC) is False
    assert store.is_kick_candidate(1, 5, T0 + 4 * DAY) is True


def test_later_joiner_is_measured_from_join_not_enablement():
    store = store_with_config(days=7, enabled_at=T0 - 20 * DAY)
    joined = T0 - 3 * DAY
    store.record_membership_join(1, 5, joined)
    assert store.is_kick_candidate(1, 5, joined + 7 * DAY - SEC) is False
    assert store.is_kick_candidate(1, 5, joined + 7 * DAY) is True


def test_late_joiner_is_not_kicked_from_enablement():
    store = store_with_config(days=7, enabled_at=T0 - 20 * DAY)
    store.ensure_membership(1, 5, T0 - 19 * DAY)
    # Measured from enablement this member would already be past 7 days.
    assert store.is_kick_candidate(1, 5, T0 - 13 * DAY) is False
    assert store.is_kick_candidate(1, 5, T0 - 12 * DAY) is True


def test_activity_before_enablement_is_clamped_to_enablement():
    store = store_with_config(days=7, enabled_at=T0 - 7 * DAY)
    store.record_activity(1, 5, T0 - 30 * DAY)
    assert store.reference_time(1, 5) == T0 - 7 * DAY
    assert store.is_kick_candidate(1, 5, T0 - SEC) is False
    assert store.is_kick_candidate(1, 5, T0) is True


def test_fresh_gateway_session_extends_grace_from_reconnection():
    store = store_with_config(days=7, enabled_at=T0 - 20 * DAY)
    reconnect = T0 - 1 * DAY
    store.begin_gateway_session(reconnect, resumed=False)
    # Old activity no longer reaches the threshold until 7 days past reconnection.
    store.record_activity(1, 5, T0 - 10 * DAY)
    assert store.is_kick_candidate(1, 5, reconnect + 7 * DAY - SEC) is False
    assert store.is_kick_candidate(1, 5, reconnect + 7 * DAY) is True


def test_successful_resume_preserves_the_floor():
    store = store_with_config(days=7, enabled_at=T0 - 20 * DAY)
    reconnect = T0 - 1 * DAY
    store.begin_gateway_session(reconnect, resumed=False)
    store.begin_gateway_session(T0, resumed=True)
    assert store.get_session_floor() == reconnect
    store.record_activity(1, 5, T0 - 10 * DAY)
    assert store.is_kick_candidate(1, 5, T0 - SEC) is False
    assert store.is_kick_candidate(1, 5, reconnect + 7 * DAY) is True


def test_second_fresh_session_moves_the_floor():
    store = store_with_config(days=7, enabled_at=T0 - 30 * DAY)
    store.begin_gateway_session(T0 - 10 * DAY, resumed=False)
    store.begin_gateway_session(T0 - 1 * DAY, resumed=False)
    store.record_activity(1, 5, T0 - 20 * DAY)
    assert store.is_kick_candidate(1, 5, T0 - 2 * DAY) is False
    assert store.is_kick_candidate(1, 5, T0 - 1 * DAY + 7 * DAY) is True
