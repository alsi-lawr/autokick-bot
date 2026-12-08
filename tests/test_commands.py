"""Slash command guards, input validation and configuration reporting."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import autokick.bot as bot_module
from autokick.bot import MAX_MESSAGE_LENGTH, AutoKickBot
from autokick.state import StateStore

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
DAY = timedelta(days=1)
CHANNEL_ID = 55
TEXT = "see you"


class Clock:
    def __init__(self, moment=T0):
        self.moment = moment

    def __call__(self):
        return self.moment


def run(coro):
    return asyncio.run(coro)


def make_bot(monkeypatch):
    monkeypatch.setattr(bot_module, "utc_now", Clock())
    return AutoKickBot(StateStore(":memory:"))


class FakePermissions:
    def __init__(self, **perms):
        self.__dict__.update(perms)


class FakeChannel:
    def __init__(self, channel_id=CHANNEL_ID, view=True, send=True):
        self.id = channel_id
        self.name = f"channel-{channel_id}"
        self.view = view
        self.send_ok = send

    def permissions_for(self, member):
        return FakePermissions(view_channel=self.view, send_messages=self.send_ok)


class FakeGuild:
    def __init__(self, guild_id=1, *, me=None, channels=()):
        self.id = guild_id
        self.me = me
        self.channels = list(channels)

    def get_channel(self, channel_id):
        return next((c for c in self.channels if c.id == channel_id), None)


class FakeRecorder:
    def __init__(self, sink):
        self.sink = sink

    async def send_message(self, content, *, ephemeral=False):
        self.sink.append(("response", content, ephemeral))

    async def send(self, content, *, ephemeral=True):
        self.sink.append(("followup", content, ephemeral))


class FakeInteraction:
    def __init__(self, guild, *, manage_guild=True):
        self.guild = guild
        self.guild_id = guild.id
        self.user = SimpleNamespace(
            guild_permissions=FakePermissions(manage_guild=manage_guild)
        )
        self.responses = []
        self.followups = []
        self.response = FakeRecorder(self.responses)
        self.followup = FakeRecorder(self.followups)


def command(monkeypatch, name):
    bot = make_bot(monkeypatch)
    cmd = bot.tree.get_command("autokick").get_command(name)
    assert cmd is not None
    return bot, cmd


def configured_guild(channel=None):
    channel = channel if channel is not None else FakeChannel()
    me = SimpleNamespace(top_role=SimpleNamespace(id=9, position=5))
    return FakeGuild(me=me, channels=[channel]), channel


def test_set_requires_manage_guild(monkeypatch):
    bot, cmd = command(monkeypatch, "set")
    guild, channel = configured_guild()
    interaction = FakeInteraction(guild, manage_guild=False)
    run(cmd.callback(interaction, days=7, channel=channel, text=TEXT))
    assert bot.store.get_guild_config(1) is None
    assert len(interaction.responses) == 1
    assert "Manage Server" in interaction.responses[0][1]
    assert interaction.responses[0][2] is True


def test_set_rejects_days_below_one(monkeypatch):
    bot, cmd = command(monkeypatch, "set")
    guild, channel = configured_guild()
    interaction = FakeInteraction(guild)
    run(cmd.callback(interaction, days=0, channel=channel, text=TEXT))
    assert bot.store.get_guild_config(1) is None
    assert len(interaction.responses) == 1


def test_set_rejects_days_beyond_what_timedelta_supports(monkeypatch):
    bot, cmd = command(monkeypatch, "set")
    guild, channel = configured_guild()
    interaction = FakeInteraction(guild)
    run(cmd.callback(interaction, days=timedelta.max.days + 1, channel=channel, text=TEXT))
    assert bot.store.get_guild_config(1) is None
    assert len(interaction.responses) == 1


def test_set_accepts_the_largest_timedelta_day_count(monkeypatch):
    bot, cmd = command(monkeypatch, "set")
    guild, channel = configured_guild()
    interaction = FakeInteraction(guild)
    run(cmd.callback(interaction, days=timedelta.max.days, channel=channel, text=TEXT))
    config = bot.store.get_guild_config(1)
    assert config is not None
    assert config.inactivity_days == timedelta.max.days


def test_set_rejects_empty_and_whitespace_text(monkeypatch):
    bot, cmd = command(monkeypatch, "set")
    guild, channel = configured_guild()
    for bad in ("", "   "):
        interaction = FakeInteraction(guild)
        run(cmd.callback(interaction, days=7, channel=channel, text=bad))
        assert bot.store.get_guild_config(1) is None
        assert len(interaction.responses) == 1


def test_set_rejects_oversized_text(monkeypatch):
    bot, cmd = command(monkeypatch, "set")
    guild, channel = configured_guild()
    interaction = FakeInteraction(guild)
    run(cmd.callback(interaction, days=7, channel=channel, text="x" * (MAX_MESSAGE_LENGTH + 1)))
    assert bot.store.get_guild_config(1) is None
    assert len(interaction.responses) == 1


def test_set_rejects_a_channel_the_bot_cannot_use(monkeypatch):
    bot, cmd = command(monkeypatch, "set")
    for kwargs in ({"view": False}, {"send": False}):
        guild, channel = configured_guild(FakeChannel(**kwargs))
        interaction = FakeInteraction(guild)
        run(cmd.callback(interaction, days=7, channel=channel, text=TEXT))
        assert bot.store.get_guild_config(1) is None
        assert len(interaction.responses) == 1


def test_set_rejects_a_guild_without_a_cached_bot_member(monkeypatch):
    bot, cmd = command(monkeypatch, "set")
    channel = FakeChannel()
    guild = FakeGuild(me=None, channels=[channel])
    interaction = FakeInteraction(guild)
    run(cmd.callback(interaction, days=7, channel=channel, text=TEXT))
    assert bot.store.get_guild_config(1) is None
    assert len(interaction.responses) == 1


def test_set_stores_a_valid_configuration(monkeypatch):
    bot, cmd = command(monkeypatch, "set")
    guild, channel = configured_guild()
    interaction = FakeInteraction(guild)
    run(cmd.callback(interaction, days=7, channel=channel, text=TEXT))
    config = bot.store.get_guild_config(1)
    assert config is not None
    assert config.inactivity_days == 7
    assert config.notification_channel_id == CHANNEL_ID
    assert config.notification_text == TEXT
    assert len(interaction.responses) == 1
    assert interaction.responses[0][2] is True
    assert interaction.followups == []


def test_show_reports_the_notification_text_in_one_message(monkeypatch):
    bot, cmd = command(monkeypatch, "show")
    guild, channel = configured_guild()
    bot.store.set_guild_config(
        1, inactivity_days=7, notification_channel_id=CHANNEL_ID,
        notification_text=TEXT, now=T0 - 8 * DAY,
    )
    interaction = FakeInteraction(guild)
    run(cmd.callback(interaction))
    assert interaction.followups == []
    assert len(interaction.responses) == 1
    kind, content, ephemeral = interaction.responses[0]
    assert kind == "response" and ephemeral is True
    assert "7 days of inactivity" in content
    assert f"#{channel.name}" in content
    assert f"Notification text: {TEXT}" in content


def test_show_splits_into_a_second_response_at_the_cap(monkeypatch):
    bot, cmd = command(monkeypatch, "show")
    long_text = "x" * MAX_MESSAGE_LENGTH
    guild, channel = configured_guild()
    bot.store.set_guild_config(
        1, inactivity_days=7, notification_channel_id=CHANNEL_ID,
        notification_text=long_text, now=T0 - 8 * DAY,
    )
    interaction = FakeInteraction(guild)
    run(cmd.callback(interaction))
    assert len(interaction.responses) == 1
    assert len(interaction.followups) == 1
    kind, summary, ephemeral = interaction.responses[0]
    assert kind == "response" and ephemeral is True
    assert "7 days of inactivity" in summary
    assert long_text not in summary
    followup_kind, followup_content, followup_ephemeral = interaction.followups[0]
    assert followup_kind == "followup" and followup_ephemeral is True
    # The followup carries the configured text verbatim; a label here would
    # push an allowed 2,000-character text past the cap.
    assert followup_content == long_text
    assert len(summary) <= MAX_MESSAGE_LENGTH
    assert len(followup_content) <= MAX_MESSAGE_LENGTH


def test_show_without_configuration(monkeypatch):
    bot, cmd = command(monkeypatch, "show")
    guild, _ = configured_guild()
    interaction = FakeInteraction(guild)
    run(cmd.callback(interaction))
    assert len(interaction.responses) == 1
    assert "not configured" in interaction.responses[0][1]
    assert interaction.followups == []


def test_show_requires_manage_guild(monkeypatch):
    bot, cmd = command(monkeypatch, "show")
    guild, _ = configured_guild()
    interaction = FakeInteraction(guild, manage_guild=False)
    run(cmd.callback(interaction))
    assert "Manage Server" in interaction.responses[0][1]
    assert interaction.followups == []


def test_disable_removes_the_configuration(monkeypatch):
    bot, cmd = command(monkeypatch, "disable")
    guild, _ = configured_guild()
    bot.store.set_guild_config(
        1, inactivity_days=7, notification_channel_id=CHANNEL_ID,
        notification_text=TEXT, now=T0 - 8 * DAY,
    )
    interaction = FakeInteraction(guild)
    run(cmd.callback(interaction))
    assert bot.store.get_guild_config(1) is None
    assert len(interaction.responses) == 1
    assert interaction.followups == []


def test_disable_requires_manage_guild(monkeypatch):
    bot, cmd = command(monkeypatch, "disable")
    guild, _ = configured_guild()
    interaction = FakeInteraction(guild, manage_guild=False)
    run(cmd.callback(interaction))
    assert "Manage Server" in interaction.responses[0][1]
