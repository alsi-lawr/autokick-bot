"""Bot gateway lifecycle, activity hooks, sweep predicate and offline command
registration against the pinned discord.py."""

import asyncio
import inspect
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import discord

import autokick.bot as bot_module
from autokick.bot import AutoKickBot
from autokick.sweep import KickSweeper
from autokick.state import StateStore

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
DAY = timedelta(days=1)


class Clock:
    """Deterministic stand-in for the bot's wall-clock reads."""

    def __init__(self, moment=T0):
        self.moment = moment

    def __call__(self):
        return self.moment


def run(coro):
    return asyncio.run(coro)


def make_bot(monkeypatch, clock=None):
    clock = clock if clock is not None else Clock()
    monkeypatch.setattr(bot_module, "utc_now", clock)
    return AutoKickBot(StateStore(":memory:")), clock


def test_fresh_session_resets_the_floor_and_enables_the_sweep(monkeypatch):
    clock = Clock(T0)
    bot, _ = make_bot(monkeypatch, clock)
    assert bot.gateway_connected() is False
    assert bot.store.get_session_floor() is None

    run(bot.on_ready())

    assert bot.gateway_connected() is True
    assert bot.store.get_session_floor() == T0


def test_disconnect_pauses_kicks_even_when_is_ready_stays_set(monkeypatch):
    bot, _ = make_bot(monkeypatch)
    run(bot.on_ready())
    # discord.py leaves its own ready flag set across a transient disconnect.
    ready_event = asyncio.Event()
    ready_event.set()
    bot._ready = ready_event
    assert bot.is_ready() is True

    run(bot.on_disconnect())

    assert bot.gateway_connected() is False
    assert bot.is_ready() is True


def test_resume_reconnects_without_moving_the_floor(monkeypatch):
    clock = Clock(T0)
    bot, _ = make_bot(monkeypatch, clock)
    run(bot.on_ready())
    run(bot.on_disconnect())

    clock.moment = T0 + DAY
    run(bot.on_resumed())

    assert bot.gateway_connected() is True
    assert bot.store.get_session_floor() == T0


def test_next_fresh_session_moves_the_floor_again(monkeypatch):
    clock = Clock(T0)
    bot, _ = make_bot(monkeypatch, clock)
    run(bot.on_ready())
    run(bot.on_disconnect())

    clock.moment = T0 + 2 * DAY
    run(bot.on_ready())

    assert bot.store.get_session_floor() == T0 + 2 * DAY


class FakePermissions:
    def __init__(self, **perms):
        self.__dict__.update(perms)


class FakeChannel:
    def __init__(self, events, channel_id=55):
        self.id = channel_id
        self.events = events

    def permissions_for(self, member):
        return FakePermissions(view_channel=True, send_messages=True)

    async def send(self, content, allowed_mentions=None):
        self.events.append(("send", content))


class FakeRole:
    """Stand-in mirroring discord.py's Role hierarchy comparison: positions
    decide the order and distinct roles at a tied position are ordered by
    snowflake id."""

    def __init__(self, role_id, position=0):
        self.id = role_id
        self.position = position

    def __lt__(self, other):
        if self.position < other.position:
            return True
        if self.position == other.position:
            return self.id > other.id
        return False


class FakeMember:
    def __init__(self, member_id, events, joined_at):
        self.id = member_id
        self.bot = False
        self.roles = []
        self.top_role = FakeRole(10_000 + member_id)
        self.joined_at = joined_at
        self.guild = None
        self.events = events

    async def kick(self, *, reason=None):
        self.events.append(("kick", self.id))


def fake_guild(events, member_id):
    member = FakeMember(member_id, events, joined_at=T0 - 30 * DAY)
    guild = SimpleNamespace(
        id=1,
        owner_id=999,
        unavailable=False,
        members=[member],
        me=SimpleNamespace(
            guild_permissions=FakePermissions(kick_members=True),
            top_role=FakeRole(20_000, 100),
        ),
        get_channel=lambda channel_id: channel if channel_id == channel.id else None,
        get_member=lambda member_id_: member if member_id_ == member.id else None,
    )
    channel = FakeChannel(events)
    member.guild = guild
    return guild


def test_sweep_predicate_gates_the_actual_sweep(monkeypatch):
    # The floor sits at T0 - 10 days, so a member measured from enablement is
    # past the 7 day window at T0 but only while the gateway is connected.
    clock = Clock(T0 - 10 * DAY)
    bot, _ = make_bot(monkeypatch, clock)
    bot.store.set_guild_config(
        1,
        inactivity_days=7,
        notification_channel_id=55,
        notification_text="gone",
        now=T0 - 30 * DAY,
    )
    sweeper = KickSweeper(bot.store, now=lambda: T0, is_connected=bot.gateway_connected)

    connected_events = []
    run(bot.on_ready())
    run(sweeper.sweep([fake_guild(connected_events, member_id=2)]))
    assert [event[0] for event in connected_events] == ["kick", "send"]

    disconnected_events = []
    run(bot.on_disconnect())
    run(sweeper.sweep([fake_guild(disconnected_events, member_id=3)]))
    assert disconnected_events == []

    resumed_events = []
    run(bot.on_resumed())
    run(sweeper.sweep([fake_guild(resumed_events, member_id=4)]))
    assert [event[0] for event in resumed_events] == ["kick", "send"]


def test_message_hook_records_activity_at_message_creation_time(monkeypatch):
    bot, _ = make_bot(monkeypatch)
    # A delayed delivery: the message was created before the bot's observation
    # moment, and its creation time is the recorded activity timestamp.
    created_at = T0 - 2 * DAY
    message = SimpleNamespace(
        guild=SimpleNamespace(id=1),
        author=SimpleNamespace(id=7, bot=False),
        webhook_id=None,
        created_at=created_at,
    )
    run(bot.on_message(message))
    assert bot.store.get_last_activity(1, 7) == created_at


def test_ignored_messages_record_nothing(monkeypatch):
    bot, _ = make_bot(monkeypatch)
    dm = SimpleNamespace(guild=None, author=SimpleNamespace(id=7, bot=False), webhook_id=None)
    from_bot = SimpleNamespace(
        guild=SimpleNamespace(id=1), author=SimpleNamespace(id=7, bot=True), webhook_id=None
    )
    from_webhook = SimpleNamespace(
        guild=SimpleNamespace(id=1), author=SimpleNamespace(id=7, bot=False), webhook_id=99
    )
    run(bot.on_message(dm))
    run(bot.on_message(from_bot))
    run(bot.on_message(from_webhook))
    assert bot.store.get_last_activity(1, 7) is None


def test_reaction_hook_records_activity(monkeypatch):
    bot, _ = make_bot(monkeypatch)
    payload = SimpleNamespace(guild_id=1, user_id=7, member=None)
    run(bot.on_raw_reaction_add(payload))
    assert bot.store.get_last_activity(1, 7) == T0


def test_voice_hook_records_activity(monkeypatch):
    bot, _ = make_bot(monkeypatch)
    member = SimpleNamespace(id=7, bot=False, guild=SimpleNamespace(id=1))
    before = SimpleNamespace(channel=None)
    after = SimpleNamespace(channel=SimpleNamespace(id=11))
    run(bot.on_voice_state_update(member, before, after))
    assert bot.store.get_last_activity(1, 7) == T0


def test_member_join_prefers_discord_join_time(monkeypatch):
    bot, _ = make_bot(monkeypatch)
    member = SimpleNamespace(guild=SimpleNamespace(id=1), id=7, joined_at=T0 - 3 * DAY)
    run(bot.on_member_join(member))
    assert bot.store.get_membership_started(1, 7) == T0 - 3 * DAY


def test_member_join_without_join_time_uses_observation_time(monkeypatch):
    bot, _ = make_bot(monkeypatch)
    member = SimpleNamespace(guild=SimpleNamespace(id=1), id=7, joined_at=None)
    run(bot.on_member_join(member))
    assert bot.store.get_membership_started(1, 7) == T0


def test_member_remove_clears_membership(monkeypatch):
    bot, _ = make_bot(monkeypatch)
    joined = SimpleNamespace(guild=SimpleNamespace(id=1), id=7, joined_at=T0 - DAY)
    left = SimpleNamespace(guild=SimpleNamespace(id=1), id=7)
    run(bot.on_member_join(joined))
    run(bot.on_member_remove(left))
    assert bot.store.get_membership_started(1, 7) is None


def test_command_registration_is_accepted_offline(monkeypatch):
    bot, _ = make_bot(monkeypatch)
    group = bot.tree.get_command("autokick")
    assert group is not None
    assert group.guild_only is True
    assert group.default_permissions is not None
    assert group.default_permissions.manage_guild is True

    for name in ("set", "show", "disable"):
        assert group.get_command(name) is not None

    set_command = group.get_command("set")
    parameters = list(inspect.signature(set_command.callback).parameters)
    assert parameters == ["interaction", "days", "channel", "text"]
