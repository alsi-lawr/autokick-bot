"""Activity decisions for messages, raw reactions and voice state changes."""

from types import SimpleNamespace

from autokick.bot import message_activity, reaction_activity, voice_activity


def message(guild_id=None, author_id=10, author_bot=False, webhook_id=None):
    return SimpleNamespace(
        guild=None if guild_id is None else SimpleNamespace(id=guild_id),
        author=SimpleNamespace(id=author_id, bot=author_bot),
        webhook_id=webhook_id,
    )


def test_guild_message_counts():
    assert message_activity(message(guild_id=1, author_id=42)) == (1, 42)


def test_dm_message_ignored():
    assert message_activity(message(guild_id=None)) is None


def test_bot_message_ignored():
    assert message_activity(message(guild_id=1, author_bot=True)) is None


def test_webhook_message_ignored():
    assert message_activity(message(guild_id=1, webhook_id=99)) is None


def reaction(guild_id=None, user_id=7, member=None):
    return SimpleNamespace(guild_id=guild_id, user_id=user_id, member=member)


def test_guild_reaction_counts_without_member():
    # Raw events on uncached messages carry no member object.
    assert reaction_activity(reaction(guild_id=1, user_id=7, member=None)) == (1, 7)


def test_reaction_from_bot_member_ignored():
    member = SimpleNamespace(bot=True)
    assert reaction_activity(reaction(guild_id=1, user_id=7, member=member)) is None


def test_reaction_from_human_member_counts():
    member = SimpleNamespace(bot=False)
    assert reaction_activity(reaction(guild_id=1, user_id=7, member=member)) == (1, 7)


def test_dm_reaction_ignored():
    assert reaction_activity(reaction(guild_id=None, user_id=7)) is None


def voice(member_id=5, bot=False, guild_id=1, channel=None):
    return SimpleNamespace(
        id=member_id,
        bot=bot,
        guild=SimpleNamespace(id=guild_id),
    )


def state(channel_id):
    return SimpleNamespace(channel=None if channel_id is None else SimpleNamespace(id=channel_id))


def test_voice_join_counts():
    member = voice()
    assert voice_activity(member, state(None), state(11)) == (1, 5)


def test_voice_move_counts():
    member = voice()
    assert voice_activity(member, state(11), state(22)) == (1, 5)


def test_voice_leave_ignored():
    member = voice()
    assert voice_activity(member, state(11), state(None)) is None


def test_unchanged_voice_channel_ignored():
    member = voice()
    assert voice_activity(member, state(11), state(11)) is None


def test_voice_bot_ignored():
    member = voice(bot=True)
    assert voice_activity(member, state(None), state(11)) is None
