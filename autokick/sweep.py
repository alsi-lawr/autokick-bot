"""The periodic kick sweep: exemptions, hierarchy checks, notification ordering and pauses."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable, Iterable

import discord

from .state import StateStore

logger = logging.getLogger(__name__)


def holds_permission(member, permission: str) -> bool:
    """True when a member holds a permission directly or through any of their roles."""
    if member.id == member.guild.owner_id:
        return True
    return any(getattr(role.permissions, permission, False) for role in member.roles)


def is_exempt(member, guild) -> bool:
    if member.bot:
        return True
    if member.id == guild.owner_id:
        return True
    return (
        holds_permission(member, "administrator")
        or holds_permission(member, "manage_guild")
        or holds_permission(member, "kick_members")
    )


def can_kick(bot_member, member) -> bool:
    """True when the bot outranks the member in the role hierarchy.

    discord.py's Role comparison is used directly: positions decide the
    order and distinct roles at a tied position are ordered by snowflake id,
    so a top role never kicks its own holder.
    """
    return bot_member.top_role > member.top_role


def channel_is_usable(channel, guild) -> bool:
    if channel is None:
        return False
    permissions = channel.permissions_for(guild.me)
    return bool(permissions.view_channel and permissions.send_messages)


class KickSweeper:
    """Runs one kick pass over guilds, rechecking everything close to each kick.

    ``now`` and ``is_connected`` are injected so the sweep is deterministic in
    tests and pauses while the gateway is disconnected.
    """

    def __init__(self, store: StateStore, *, now: Callable[[], datetime], is_connected: Callable[[], bool]) -> None:
        self._store = store
        self._now = now
        self._is_connected = is_connected

    async def sweep(self, guilds: Iterable) -> None:
        for guild in guilds:
            await self._sweep_guild(guild)

    async def _sweep_guild(self, guild) -> None:
        if guild.unavailable:
            logger.info("guild %s: guild unavailable, skipping guild", guild.id)
            return
        config = self._store.get_guild_config(guild.id)
        if config is None:
            return
        if not self._is_connected():
            logger.info("guild %s: gateway disconnected, kicks paused", guild.id)
            return
        if guild.me is None:
            logger.warning("guild %s: bot guild member unavailable, skipping guild", guild.id)
            return
        if not guild.me.guild_permissions.kick_members:
            logger.warning("guild %s: bot lacks Kick Members, skipping guild", guild.id)
            return
        channel = guild.get_channel(config.notification_channel_id)
        if not channel_is_usable(channel, guild):
            logger.warning(
                "guild %s: notification channel %s unusable, kicks paused",
                guild.id,
                config.notification_channel_id,
            )
            return

        # Members are visited in a deterministic order; discord.py paces the
        # sequential HTTP calls below.
        for member in sorted(guild.members, key=lambda member: member.id):
            if not await self._consider_member(guild, member):
                break

    async def _consider_member(self, guild, member) -> bool:
        """Kick one member when eligible; False pauses the rest of this sweep."""
        if member.bot or is_exempt(member, guild):
            return True
        if guild.me is None:
            logger.warning("guild %s: bot guild member unavailable, kicks paused", guild.id)
            return False
        if not can_kick(guild.me, member):
            return True
        now = self._now()
        # A member whose join time is unknown gets no invented membership row;
        # the conservative session floor covers it instead.
        self._store.ensure_membership(guild.id, member.id, member.joined_at)
        if not self._store.is_kick_candidate(guild.id, member.id, now):
            return True

        # Recheck configuration, connection, guild availability, membership,
        # roles and activity close to the kick, and resolve the notification
        # channel from the fresh config so a changed configuration is never
        # paired with the channel captured at sweep start.
        fresh_config = self._store.get_guild_config(guild.id)
        if fresh_config is None:
            return True
        if not self._is_connected():
            logger.info("guild %s: gateway disconnected, kicks paused", guild.id)
            return True
        if guild.me is None:
            logger.warning("guild %s: bot guild member unavailable, kicks paused", guild.id)
            return False
        fresh_member = guild.get_member(member.id)
        if fresh_member is None:
            return True
        if is_exempt(fresh_member, guild) or not can_kick(guild.me, fresh_member):
            return True
        if not self._store.is_kick_candidate(guild.id, fresh_member.id, self._now()):
            return True
        channel = guild.get_channel(fresh_config.notification_channel_id)
        if not channel_is_usable(channel, guild):
            logger.warning(
                "guild %s: notification channel %s unusable at kick time, kicks paused",
                guild.id,
                fresh_config.notification_channel_id,
            )
            return False

        try:
            await fresh_member.kick(
                reason=f"autokick: inactive for {fresh_config.inactivity_days}+ days"
            )
        except Exception:
            logger.exception("guild %s: kick failed for member %s", guild.id, fresh_member.id)
            return True
        logger.info("guild %s: kicked member %s", guild.id, fresh_member.id)

        try:
            await channel.send(
                fresh_config.notification_text,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception:
            logger.exception(
                "guild %s: notification failed after kicking member %s, kicks paused",
                guild.id,
                fresh_member.id,
            )
            return False
        return True
