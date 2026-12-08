"""State-store behaviour: config lifecycle, membership identity and persistence."""

from datetime import datetime, timedelta, timezone

from autokick.state import StateStore

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
DAY = timedelta(days=1)


def make_store():
    return StateStore(":memory:")


def configure(store, guild_id=1, days=7, now=T0, channel=55, text="gone"):
    store.set_guild_config(
        guild_id,
        inactivity_days=days,
        notification_channel_id=channel,
        notification_text=text,
        now=now,
    )


def test_config_roundtrip():
    store = make_store()
    configure(store, guild_id=42, days=3, now=T0, channel=99, text="bye")
    config = store.get_guild_config(42)
    assert config is not None
    assert config.guild_id == 42
    assert config.inactivity_days == 3
    assert config.notification_channel_id == 99
    assert config.notification_text == "bye"
    assert config.enabled_at == T0


def test_config_isolated_per_guild():
    store = make_store()
    configure(store, guild_id=1, days=7, channel=10, text="one")
    configure(store, guild_id=2, days=14, channel=20, text="two")
    assert store.get_guild_config(1).inactivity_days == 7
    assert store.get_guild_config(2).inactivity_days == 14
    assert store.get_guild_config(3) is None


def test_re_set_preserves_enablement_and_updates_fields():
    store = make_store()
    configure(store, days=7, now=T0, channel=10, text="old")
    configure(store, days=14, now=T0 + DAY, channel=20, text="new")
    config = store.get_guild_config(1)
    assert config.enabled_at == T0
    assert config.inactivity_days == 14
    assert config.notification_channel_id == 20
    assert config.notification_text == "new"


def test_re_set_after_disable_gets_fresh_enablement():
    store = make_store()
    configure(store, days=7, now=T0)
    assert store.disable_guild(1) is True
    assert store.disable_guild(1) is False
    configure(store, days=7, now=T0 + 10 * DAY)
    assert store.get_guild_config(1).enabled_at == T0 + 10 * DAY


def test_list_configs_sorted_by_guild():
    store = make_store()
    configure(store, guild_id=2)
    configure(store, guild_id=1)
    assert [c.guild_id for c in store.list_guild_configs()] == [1, 2]


def test_activity_records_and_updates():
    store = make_store()
    assert store.get_last_activity(1, 5) is None
    store.record_activity(1, 5, T0)
    assert store.get_last_activity(1, 5) == T0
    store.record_activity(1, 5, T0 + DAY)
    assert store.get_last_activity(1, 5) == T0 + DAY
    assert store.get_last_activity(1, 6) is None


def test_join_starts_new_membership_and_clears_activity():
    store = make_store()
    store.record_activity(1, 5, T0)
    store.record_membership_join(1, 5, T0 + DAY)
    assert store.get_membership_started(1, 5) == T0 + DAY
    assert store.get_last_activity(1, 5) is None


def test_leave_deletes_membership_and_activity():
    store = make_store()
    store.record_membership_join(1, 5, T0)
    store.record_activity(1, 5, T0 + DAY)
    store.record_membership_leave(1, 5)
    assert store.get_membership_started(1, 5) is None
    assert store.get_last_activity(1, 5) is None


def test_ensure_membership_is_a_noop_when_the_join_time_is_unchanged():
    store = make_store()
    store.record_activity(1, 5, T0 + 2 * DAY)
    store.ensure_membership(1, 5, T0 + DAY)
    assert store.get_membership_started(1, 5) == T0 + DAY
    assert store.get_last_activity(1, 5) == T0 + 2 * DAY
    store.ensure_membership(1, 5, T0 + DAY)
    assert store.get_membership_started(1, 5) == T0 + DAY
    assert store.get_last_activity(1, 5) == T0 + 2 * DAY


def test_rejoin_while_disconnected_moves_the_join_and_drops_only_older_activity():
    store = make_store()
    store.ensure_membership(1, 5, T0)
    store.record_activity(1, 5, T0 + DAY)
    # The member leaves and rejoins while the gateway is disconnected, so no
    # membership events arrive; Discord later reports the new join time.
    store.ensure_membership(1, 5, T0 + 2 * DAY)
    assert store.get_membership_started(1, 5) == T0 + 2 * DAY
    # Activity from the earlier membership no longer counts.
    assert store.get_last_activity(1, 5) is None
    # Activity at or after the new join time is preserved.
    store.record_activity(1, 5, T0 + 2 * DAY)
    store.record_activity(1, 5, T0 + 3 * DAY)
    store.ensure_membership(1, 5, T0 + 2 * DAY)
    assert store.get_membership_started(1, 5) == T0 + 2 * DAY
    assert store.get_last_activity(1, 5) == T0 + 3 * DAY


def test_ensure_membership_without_a_join_time_writes_nothing():
    store = make_store()
    store.record_activity(1, 5, T0)
    store.ensure_membership(1, 5, None)
    assert store.get_membership_started(1, 5) is None
    assert store.get_last_activity(1, 5) == T0


def test_late_activity_never_moves_the_recorded_time_backwards():
    store = make_store()
    store.record_activity(1, 5, T0 + DAY)
    store.record_activity(1, 5, T0)
    assert store.get_last_activity(1, 5) == T0 + DAY
    store.record_activity(1, 5, T0 + 2 * DAY)
    assert store.get_last_activity(1, 5) == T0 + 2 * DAY


def test_ensure_membership_drops_activity_from_earlier_membership():
    store = make_store()
    store.record_activity(1, 5, T0)
    store.ensure_membership(1, 5, T0 + DAY)
    assert store.get_last_activity(1, 5) is None


def test_leave_rejoin_then_discovery_uses_new_membership():
    store = make_store()
    store.record_membership_join(1, 5, T0)
    store.record_activity(1, 5, T0 + DAY)
    store.record_membership_leave(1, 5)
    store.record_membership_join(1, 5, T0 + 10 * DAY)
    assert store.get_last_activity(1, 5) is None
    assert store.get_membership_started(1, 5) == T0 + 10 * DAY


def test_state_persists_across_reopen(tmp_path):
    path = tmp_path / "state.db"
    store = StateStore(path)
    configure(store, guild_id=7, days=5, now=T0, channel=3, text="persisted")
    store.record_membership_join(7, 8, T0)
    store.record_activity(7, 8, T0 + DAY)
    store.begin_gateway_session(T0 + 2 * DAY, resumed=False)
    store.close()

    reopened = StateStore(path)
    config = reopened.get_guild_config(7)
    assert config is not None
    assert config.notification_text == "persisted"
    assert config.enabled_at == T0
    assert reopened.get_last_activity(7, 8) == T0 + DAY
    assert reopened.get_membership_started(7, 8) == T0
    assert reopened.get_session_floor() == T0 + 2 * DAY


def test_session_floor_only_moves_on_fresh_session():
    store = make_store()
    assert store.get_session_floor() is None
    store.begin_gateway_session(T0, resumed=False)
    assert store.get_session_floor() == T0
    store.begin_gateway_session(T0 + DAY, resumed=True)
    assert store.get_session_floor() == T0
    store.begin_gateway_session(T0 + 2 * DAY, resumed=False)
    assert store.get_session_floor() == T0 + 2 * DAY


def test_eligibility_requires_config():
    store = make_store()
    store.record_activity(1, 5, T0 - 30 * DAY)
    assert store.reference_time(1, 5) is None
    assert store.is_kick_candidate(1, 5, T0) is False
