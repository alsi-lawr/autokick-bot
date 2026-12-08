"""Kick sweep behaviour: exemptions, hierarchy, notification ordering and pauses."""

import asyncio
from datetime import datetime, timedelta, timezone

from autokick.sweep import KickSweeper
from autokick.state import StateStore

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
DAY = timedelta(days=1)
TEXT = "see you"
OLD_JOIN = T0 - 30 * DAY
CHANNEL_ID = 55
BOT_ROLE_ID = 20_000

# Sentinel telling FakeGuild to build a default bot member; an explicit
# None means the guild really has no cached bot member.
MISSING = object()


class SweepFailure(Exception):
    pass


class FakePermissions:
    def __init__(self, **perms):
        self.__dict__.update(perms)


class FakeRole:
    """Role stand-in: permissions drive exemptions, and the hierarchy
    comparison mirrors discord.py's Role, where positions decide and distinct
    roles at a tied position are ordered by snowflake id."""

    def __init__(self, role_id=0, position=0, **perms):
        self.id = role_id
        self.position = position
        self.permissions = FakePermissions(**perms)

    def __lt__(self, other):
        if self.position < other.position:
            return True
        if self.position == other.position:
            return self.id > other.id
        return False


class FakeMember:
    def __init__(self, member_id, events, *, bot=False, roles=(), top_position=0,
                 top_role_id=None, joined_at=OLD_JOIN, kick_fails=False):
        self.id = member_id
        self.bot = bot
        self.roles = list(roles)
        self.top_role = FakeRole(
            top_role_id if top_role_id is not None else 10_000 + member_id,
            top_position,
        )
        self.joined_at = joined_at
        self.guild = None
        self.events = events
        self.kick_fails = kick_fails

    async def kick(self, *, reason=None):
        if self.kick_fails:
            raise SweepFailure("kick failed")
        self.events.append(("kick", self.id))


class FakeMe:
    def __init__(self, *, kick_members=True, top_position=100, top_role_id=BOT_ROLE_ID):
        self.guild_permissions = FakePermissions(kick_members=kick_members)
        self.top_role = FakeRole(top_role_id, top_position)


class FakeChannel:
    def __init__(self, events, *, channel_id=CHANNEL_ID, view=True, send=True,
                 fail_first_send=False, on_send=None, on_permissions=None):
        self.id = channel_id
        self.name = f"channel-{channel_id}"
        self.events = events
        self.view = view
        self.send_ok = send
        self.fail_first_send = fail_first_send
        self.on_send = on_send
        self.on_permissions = on_permissions

    def permissions_for(self, member):
        if self.on_permissions is not None:
            self.on_permissions()
        return FakePermissions(view_channel=self.view, send_messages=self.send_ok)

    async def send(self, content, allowed_mentions=None):
        if self.fail_first_send:
            self.fail_first_send = False
            raise SweepFailure("send failed")
        self.events.append(("send", content, allowed_mentions))
        if self.on_send is not None:
            self.on_send()


class FakeGuild:
    def __init__(self, guild_id, events, *, members=(), channels=(), me=MISSING,
                 owner_id=900, missing_members=False):
        self.id = guild_id
        self.owner_id = owner_id
        self.members = list(members)
        self.channels = list(channels)
        self.me = FakeMe() if me is MISSING else me
        self.missing_members = missing_members
        self.unavailable = False
        for member in self.members:
            member.guild = self

    def get_channel(self, channel_id):
        return next((c for c in self.channels if c.id == channel_id), None)

    def get_member(self, member_id):
        if self.missing_members:
            return None
        return next((m for m in self.members if m.id == member_id), None)


def make_world(events, *, members=(), channels=(), me=MISSING, configured=True,
               connected=True, now=None, enabled_days_ago=8, config_days=7,
               missing_members=False, guild_id=1, owner_id=900):
    store = StateStore(":memory:")
    if configured:
        store.set_guild_config(
            guild_id,
            inactivity_days=config_days,
            notification_channel_id=channels[0].id if channels else CHANNEL_ID,
            notification_text=TEXT,
            now=T0 - enabled_days_ago * DAY,
        )
    guild = FakeGuild(guild_id, events, members=members, channels=channels, me=me,
                      owner_id=owner_id, missing_members=missing_members)
    sweeper = KickSweeper(
        store,
        now=now if now is not None else (lambda: T0),
        is_connected=lambda: connected,
    )
    return store, guild, sweeper


def run_sweep(sweeper, guild):
    asyncio.run(sweeper.sweep([guild]))


def no_mentions(allowed_mentions):
    return (
        allowed_mentions.everyone,
        allowed_mentions.users,
        allowed_mentions.roles,
        allowed_mentions.replied_user,
    ) == (False, False, False, False)


def kinds(events):
    return [event[0] for event in events]


def test_eligible_member_is_kicked_then_notified():
    events = []
    store, guild, sweeper = make_world(events, members=[FakeMember(1, events)],
                                       channels=[FakeChannel(events)])
    run_sweep(sweeper, guild)
    assert len(events) == 2
    assert events[0] == ("kick", 1)
    kind, content, mentions = events[1]
    assert kind == "send"
    assert content == TEXT
    assert no_mentions(mentions)


def test_exempt_members_are_skipped_and_control_member_is_kicked():
    events = []
    members = [
        FakeMember(1, events),
        FakeMember(900, events),
        FakeMember(2, events, bot=True),
        FakeMember(3, events, roles=[FakeRole(administrator=True)]),
        FakeMember(4, events, roles=[FakeRole(manage_guild=True)]),
        FakeMember(5, events, roles=[FakeRole(kick_members=True)]),
    ]
    _, guild, sweeper = make_world(events, members=members, channels=[FakeChannel(events)])
    run_sweep(sweeper, guild)
    assert kinds(events) == ["kick", "send"]
    assert events[0][1] == 1


def test_guild_owner_is_exempt_even_without_a_role():
    events = []
    members = [FakeMember(900, events)]
    _, guild, sweeper = make_world(events, members=members, channels=[FakeChannel(events)])
    run_sweep(sweeper, guild)
    assert events == []


def test_member_at_or_above_bot_role_is_not_kicked():
    events = []
    members = [
        # Tied position but a smaller snowflake id, which ranks above the
        # bot's role; member 2 sits at a strictly higher position.
        FakeMember(1, events, top_position=100),
        FakeMember(2, events, top_position=101),
    ]
    _, guild, sweeper = make_world(events, members=members, channels=[FakeChannel(events)])
    run_sweep(sweeper, guild)
    assert events == []


def test_member_sharing_the_bot_top_role_is_not_kicked():
    events = []
    members = [FakeMember(1, events, top_position=100, top_role_id=BOT_ROLE_ID)]
    _, guild, sweeper = make_world(events, members=members, channels=[FakeChannel(events)])
    run_sweep(sweeper, guild)
    assert events == []


def test_tied_role_position_is_ordered_by_snowflake_id():
    events = []
    # Tied with the bot's top role position, but a larger snowflake id: the
    # library orders distinct tied roles by id, so this member ranks below
    # the bot and is kicked.
    members = [FakeMember(1, events, top_position=100, top_role_id=31_000)]
    _, guild, sweeper = make_world(events, members=members, channels=[FakeChannel(events)])
    run_sweep(sweeper, guild)
    assert kinds(events) == ["kick", "send"]
    assert events[0][1] == 1


def test_bot_missing_kick_permission_skips_guild():
    events = []
    me = FakeMe(kick_members=False)
    _, guild, sweeper = make_world(events, members=[FakeMember(1, events)],
                                   channels=[FakeChannel(events)], me=me)
    run_sweep(sweeper, guild)
    assert events == []


def test_unavailable_guild_me_skips_guild():
    events = []
    _, guild, sweeper = make_world(events, members=[FakeMember(1, events)],
                                   channels=[FakeChannel(events)], me=None)
    run_sweep(sweeper, guild)
    assert events == []


def test_unavailable_guild_yields_no_kick_even_when_connected():
    events = []
    _, guild, sweeper = make_world(events, members=[FakeMember(1, events)],
                                   channels=[FakeChannel(events)], connected=True)
    guild.unavailable = True
    run_sweep(sweeper, guild)
    assert events == []


def test_unavailable_guild_me_before_a_kick_pauses_the_sweep():
    events = []
    members = [FakeMember(1, events), FakeMember(2, events)]
    _, guild, sweeper = make_world(events, members=members, channels=[FakeChannel(events)])
    guild.channels[0].on_permissions = lambda: setattr(guild, "me", None)
    run_sweep(sweeper, guild)
    assert events == []


def test_missing_channel_skips_guild():
    events = []
    _, guild, sweeper = make_world(events, members=[FakeMember(1, events)], channels=())
    run_sweep(sweeper, guild)
    assert events == []


def test_unviewable_channel_skips_guild():
    events = []
    _, guild, sweeper = make_world(events, members=[FakeMember(1, events)],
                                   channels=[FakeChannel(events, view=False)])
    run_sweep(sweeper, guild)
    assert events == []


def test_unsendable_channel_skips_guild():
    events = []
    _, guild, sweeper = make_world(events, members=[FakeMember(1, events)],
                                   channels=[FakeChannel(events, send=False)])
    run_sweep(sweeper, guild)
    assert events == []


def test_notification_failure_pauses_the_rest_of_the_sweep():
    events = []
    channel = FakeChannel(events, fail_first_send=True)
    first, second = FakeMember(1, events), FakeMember(2, events)
    _, guild, sweeper = make_world(events, members=[first, second], channels=[channel])
    run_sweep(sweeper, guild)
    assert events == [("kick", 1)]
    # The channel works again and the kicked member is gone: the next sweep proceeds.
    guild.members = [second]
    run_sweep(sweeper, guild)
    assert len(events) == 3
    assert events[1] == ("kick", 2)
    assert events[2][0] == "send" and events[2][1] == TEXT and no_mentions(events[2][2])


def test_channel_unusable_at_kick_time_pauses_without_kicking():
    events = []
    members = [FakeMember(1, events), FakeMember(2, events)]
    channel = FakeChannel(events)
    _, guild, sweeper = make_world(events, members=members, channels=[channel])
    channel.on_send = lambda: setattr(channel, "view", False)
    run_sweep(sweeper, guild)
    # Member 2 is never kicked: its notification destination broke after the
    # first kick, so the sweep pauses before the second kick.
    assert kinds(events) == ["kick", "send"]


def test_config_change_mid_sweep_notifies_the_new_channel_with_new_text():
    first_events, second_events = [], []
    members = [FakeMember(1, first_events), FakeMember(2, first_events)]
    channel = FakeChannel(first_events)
    moved_channel = FakeChannel(second_events, channel_id=66)
    store, guild, sweeper = make_world(
        first_events, members=members, channels=[channel, moved_channel]
    )

    def move_configuration():
        store.set_guild_config(
            guild.id,
            inactivity_days=7,
            notification_channel_id=66,
            notification_text="moved",
            now=T0 - 8 * DAY,
        )

    channel.on_send = move_configuration
    run_sweep(sweeper, guild)
    # The first notification used the snapshot at sweep start; the second kick
    # used the fresh config's channel and text instead of the old channel.
    assert first_events[0] == ("kick", 1)
    assert first_events[1] == ("send", TEXT, first_events[1][2])
    assert no_mentions(first_events[1][2])
    assert first_events[2] == ("kick", 2)
    assert len(second_events) == 1
    assert second_events[0][0] == "send"
    assert second_events[0][1] == "moved"
    assert no_mentions(second_events[0][2])


def test_kick_failure_skips_notification_and_continues():
    events = []
    members = [FakeMember(1, events, kick_fails=True), FakeMember(2, events)]
    _, guild, sweeper = make_world(events, members=members, channels=[FakeChannel(events)])
    run_sweep(sweeper, guild)
    assert kinds(events) == ["kick", "send"]
    assert events[0][1] == 2


def test_disconnected_gateway_pauses_kicks():
    events = []
    _, guild, sweeper = make_world(events, members=[FakeMember(1, events)],
                                   channels=[FakeChannel(events)], connected=False)
    run_sweep(sweeper, guild)
    assert events == []


def test_member_missing_on_recheck_is_skipped():
    events = []
    _, guild, sweeper = make_world(events, members=[FakeMember(1, events)],
                                   channels=[FakeChannel(events)], missing_members=True)
    run_sweep(sweeper, guild)
    assert events == []


def test_config_disabled_mid_sweep_stops_kicks():
    events = []
    store, guild, sweeper = make_world(events, members=[FakeMember(1, events)],
                                       channels=[FakeChannel(events)])
    guild.channels[0].on_permissions = lambda: store.disable_guild(guild.id)
    run_sweep(sweeper, guild)
    assert events == []


def test_activity_seen_on_recheck_blocks_the_kick():
    events = []
    calls = []

    def now():
        calls.append(T0)
        if len(calls) == 2:
            store.record_activity(1, 1, T0)
        return T0

    store, guild, sweeper = make_world(events, members=[FakeMember(1, events)],
                                       channels=[FakeChannel(events)], now=now)
    run_sweep(sweeper, guild)
    assert len(calls) == 2
    assert events == []


def test_recent_activity_blocks_the_kick():
    events = []
    store, guild, sweeper = make_world(events, members=[FakeMember(1, events)],
                                       channels=[FakeChannel(events)])
    store.record_activity(1, 1, T0 - DAY)
    run_sweep(sweeper, guild)
    assert events == []


def test_missing_joined_at_is_not_invented():
    events = []
    member = FakeMember(1, events, joined_at=None)
    store, guild, sweeper = make_world(events, members=[member],
                                       channels=[FakeChannel(events)])
    run_sweep(sweeper, guild)
    # No membership row is written for the unknown join time; the member is
    # still measured from enablement, which is when they were already present.
    assert store.get_membership_started(1, 1) is None
    assert kinds(events) == ["kick", "send"]


def test_unconfigured_guild_is_untouched():
    events = []
    _, guild, sweeper = make_world(events, members=[FakeMember(1, events)],
                                   channels=[FakeChannel(events)], configured=False)
    run_sweep(sweeper, guild)
    assert events == []


def test_members_are_processed_in_id_order():
    events = []
    members = [FakeMember(3, events), FakeMember(1, events), FakeMember(2, events)]
    _, guild, sweeper = make_world(events, members=members, channels=[FakeChannel(events)])
    run_sweep(sweeper, guild)
    assert [event[1] for event in events if event[0] == "kick"] == [1, 2, 3]
    assert sum(1 for event in events if event[0] == "send") == 3
