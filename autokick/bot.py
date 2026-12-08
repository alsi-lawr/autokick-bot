"""Discord adapter: slash commands, activity events and the periodic kick sweep."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Optional

import discord
from discord import app_commands

from .sweep import KickSweeper, channel_is_usable
from .state import StateStore, utc_now

logger = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 15 * 60
MAX_MESSAGE_LENGTH = 2000
MAX_INACTIVITY_DAYS = timedelta.max.days

TOKEN_ENV_VAR = "DISCORD_TOKEN"
STATE_PATH_ENV_VAR = "AUTOKICK_STATE_PATH"
DEFAULT_STATE_PATH = "autokick-state.db"


def build_intents() -> discord.Intents:
    intents = discord.Intents.default()
    # Server Members intent: members must be visible to be kicked.
    intents.members = True
    # Voice state updates drive the join/move activity signal.
    intents.voice_states = True
    # Reaction adds drive the raw reaction signal.
    intents.reactions = True
    # Message Content stays off: activity comes from event metadata only.
    intents.message_content = False
    return intents


def message_activity(message) -> Optional[tuple[int, int]]:
    """Return (guild_id, user_id) when a message counts as guild activity."""
    if message.guild is None:
        return None
    if message.author.bot:
        return None
    if message.webhook_id is not None:
        return None
    return message.guild.id, message.author.id


def reaction_activity(payload) -> Optional[tuple[int, int]]:
    """Return (guild_id, user_id) for a reaction add that counts as activity.

    The raw event is used so reactions on messages the gateway never cached
    still count; ``member`` is then absent and the reactor cannot be inspected.
    """
    if payload.guild_id is None:
        return None
    member = getattr(payload, "member", None)
    if member is not None and member.bot:
        return None
    return payload.guild_id, payload.user_id


def voice_activity(member, before, after) -> Optional[tuple[int, int]]:
    """Return (guild_id, user_id) when a voice state change counts as activity."""
    if member.bot:
        return None
    if after.channel is None:
        return None
    if before.channel is not None and before.channel.id == after.channel.id:
        return None
    return member.guild.id, member.id


class AutoKickBot(discord.Client):
    def __init__(self, store: StateStore) -> None:
        super().__init__(intents=build_intents())
        self.store = store
        self.tree = app_commands.CommandTree(self)
        self._sweep_task: Optional[asyncio.Task] = None
        # The real gateway lifecycle, tracked from the connection events:
        # Client.is_ready can stay set across a transient disconnect.
        self._gateway_connected = False
        _register_commands(self)

    def gateway_connected(self) -> bool:
        """The sweep predicate: true only while the gateway lifecycle says connected."""
        return self._gateway_connected

    async def setup_hook(self) -> None:
        await self.tree.sync()
        self._sweep_task = asyncio.create_task(self._sweep_loop())

    async def _sweep_loop(self) -> None:
        while True:
            await asyncio.sleep(SWEEP_INTERVAL_SECONDS)
            try:
                await self._sweep_once()
            except Exception:
                logger.exception("kick sweep failed")

    async def _sweep_once(self) -> None:
        sweeper = KickSweeper(self.store, now=utc_now, is_connected=self.gateway_connected)
        await sweeper.sweep(self.guilds)

    async def on_ready(self) -> None:
        # A fresh gateway session was established (including at startup), so
        # everyone gets the grace period measured from this reconnection. The
        # floor is committed before the predicate flips so a sweep never sees
        # a connected gateway without a session floor.
        self.store.begin_gateway_session(utc_now(), resumed=False)
        self._gateway_connected = True

    async def on_resumed(self) -> None:
        # The reconnect resumed the previous session; keep the existing floor.
        self._gateway_connected = True
        self.store.begin_gateway_session(utc_now(), resumed=True)

    async def on_disconnect(self) -> None:
        # Pause real kicks for the duration of the disconnect even though
        # Client.is_ready can stay set across a transient one.
        self._gateway_connected = False

    async def on_message(self, message: discord.Message) -> None:
        target = message_activity(message)
        if target is None:
            return
        # Activity is recorded at the message's creation time; the
        # observation time would let a delayed delivery push a member's
        # activity forward.
        self.store.record_activity(target[0], target[1], message.created_at)

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        target = reaction_activity(payload)
        if target is None:
            return
        self.store.record_activity(target[0], target[1], utc_now())

    async def on_voice_state_update(self, member, before, after) -> None:
        target = voice_activity(member, before, after)
        if target is None:
            return
        self.store.record_activity(target[0], target[1], utc_now())

    async def on_member_join(self, member: discord.Member) -> None:
        # Prefer Discord's join timestamp; the observation time is only a
        # conservative fallback for the rare member object without one.
        joined_at = member.joined_at if member.joined_at is not None else utc_now()
        self.store.record_membership_join(member.guild.id, member.id, joined_at)

    async def on_member_remove(self, member: discord.Member) -> None:
        self.store.record_membership_leave(member.guild.id, member.id)


def _register_commands(bot: AutoKickBot) -> None:
    store = bot.store
    tree = bot.tree

    # guild_only on the parent group is what Discord enforces for the
    # subcommands; the API ignores per-subcommand guild_only. The default
    # permissions show the Manage Server lock in the client.
    group = app_commands.Group(
        name="autokick",
        description="Inactivity auto-kick settings for this guild.",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    async def _require_manage_server(interaction: discord.Interaction) -> bool:
        # Runtime guard on the real Member's computed guild permissions; the
        # library implies Administrator and guild ownership through them.
        guild_permissions = getattr(interaction.user, "guild_permissions", None)
        if guild_permissions is not None and guild_permissions.manage_guild:
            return True
        await interaction.response.send_message(
            "Manage Server is required to use /autokick.", ephemeral=True
        )
        return False

    @group.command(name="set", description="Configure inactivity auto-kick.")
    @app_commands.describe(
        days="Consecutive inactive days before a member is kicked.",
        channel="Text channel that receives the notification after each kick.",
        text="Literal notification text sent after each successful kick.",
    )
    async def autokick_set(
        interaction: discord.Interaction,
        days: int,
        channel: discord.TextChannel,
        text: str,
    ) -> None:
        if not await _require_manage_server(interaction):
            return
        if days < 1:
            await interaction.response.send_message(
                "days must be a positive whole number.", ephemeral=True
            )
            return
        if days > MAX_INACTIVITY_DAYS:
            await interaction.response.send_message(
                f"days must be {MAX_INACTIVITY_DAYS} or fewer.", ephemeral=True
            )
            return
        if not text.strip():
            await interaction.response.send_message(
                "text must not be empty.", ephemeral=True
            )
            return
        if len(text) > MAX_MESSAGE_LENGTH:
            await interaction.response.send_message(
                f"text must be {MAX_MESSAGE_LENGTH} characters or fewer.", ephemeral=True
            )
            return
        guild = interaction.guild
        me = guild.me if guild is not None else None
        if me is None or not channel_is_usable(channel, guild):
            await interaction.response.send_message(
                "the bot must be able to view and send messages in that channel.",
                ephemeral=True,
            )
            return
        store.set_guild_config(
            interaction.guild_id,
            inactivity_days=days,
            notification_channel_id=channel.id,
            notification_text=text,
            now=utc_now(),
        )
        await interaction.response.send_message(
            f"Autokick configured: members inactive for {days} days are kicked and "
            f"#{channel.name} is notified.",
            ephemeral=True,
        )

    @group.command(name="show", description="Show the autokick configuration for this guild.")
    async def autokick_show(interaction: discord.Interaction) -> None:
        if not await _require_manage_server(interaction):
            return
        config = store.get_guild_config(interaction.guild_id)
        if config is None:
            await interaction.response.send_message(
                "Autokick is not configured for this guild.", ephemeral=True
            )
            return
        channel = interaction.guild.get_channel(config.notification_channel_id)
        where = f"#{channel.name}" if channel is not None else f"channel {config.notification_channel_id}"
        summary = (
            f"Autokick is enabled: {config.inactivity_days} days of inactivity, "
            f"notifications go to {where}."
        )
        notification = f"Notification text: {config.notification_text}"
        if len(summary) + 1 + len(notification) <= MAX_MESSAGE_LENGTH:
            await interaction.response.send_message(
                f"{summary}\n{notification}", ephemeral=True
            )
            return
        # The configured text alone can reach the character cap, so the second
        # part gets its own ephemeral response. It is sent verbatim: the label
        # would push an allowed 2,000-character text past the cap.
        await interaction.response.send_message(summary, ephemeral=True)
        await interaction.followup.send(config.notification_text, ephemeral=True)

    @group.command(name="disable", description="Stop enforcing autokick for this guild.")
    async def autokick_disable(interaction: discord.Interaction) -> None:
        if not await _require_manage_server(interaction):
            return
        removed = store.disable_guild(interaction.guild_id)
        message = (
            "Autokick disabled for this guild."
            if removed
            else "Autokick is not configured for this guild."
        )
        await interaction.response.send_message(message, ephemeral=True)

    tree.add_command(group)
