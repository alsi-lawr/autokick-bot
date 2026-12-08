"""SQLite-backed persistent state and kick eligibility for the autokick bot.

The store keeps only guild configuration, activity timestamps and membership
identity. All times are timezone-aware UTC, and every method that depends on
the current time takes an explicit ``now`` so behaviour is deterministic in
tests.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS guild_config (
    guild_id INTEGER PRIMARY KEY,
    inactivity_days INTEGER NOT NULL,
    notification_channel_id INTEGER NOT NULL,
    notification_text TEXT NOT NULL,
    enabled_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS activity (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    last_activity_at TEXT NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS membership (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    joined_at TEXT NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS session (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    floor_at TEXT
);
"""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def _parse(text: str) -> datetime:
    return datetime.fromisoformat(text)


@dataclass(frozen=True)
class GuildConfig:
    guild_id: int
    inactivity_days: int
    notification_channel_id: int
    notification_text: str
    enabled_at: datetime


def _config_from_row(row: sqlite3.Row) -> GuildConfig:
    return GuildConfig(
        guild_id=row["guild_id"],
        inactivity_days=row["inactivity_days"],
        notification_channel_id=row["notification_channel_id"],
        notification_text=row["notification_text"],
        enabled_at=_parse(row["enabled_at"]),
    )


class StateStore:
    """Shared SQLite state for commands, activity events and the kick sweep."""

    def __init__(self, path):
        self._path = str(path)
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def set_guild_config(
        self,
        guild_id: int,
        *,
        inactivity_days: int,
        notification_channel_id: int,
        notification_text: str,
        now: datetime,
    ) -> None:
        existing = self._conn.execute(
            "SELECT enabled_at FROM guild_config WHERE guild_id = ?", (guild_id,)
        ).fetchone()
        enabled_at = existing["enabled_at"] if existing is not None else _iso(now)
        self._conn.execute(
            """
            INSERT INTO guild_config
                (guild_id, inactivity_days, notification_channel_id, notification_text, enabled_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                inactivity_days = excluded.inactivity_days,
                notification_channel_id = excluded.notification_channel_id,
                notification_text = excluded.notification_text
            """,
            (guild_id, inactivity_days, notification_channel_id, notification_text, enabled_at),
        )
        self._conn.commit()

    def get_guild_config(self, guild_id: int) -> GuildConfig | None:
        row = self._conn.execute(
            "SELECT * FROM guild_config WHERE guild_id = ?", (guild_id,)
        ).fetchone()
        return _config_from_row(row) if row is not None else None

    def list_guild_configs(self) -> list[GuildConfig]:
        rows = self._conn.execute("SELECT * FROM guild_config ORDER BY guild_id").fetchall()
        return [_config_from_row(row) for row in rows]

    def disable_guild(self, guild_id: int) -> bool:
        cursor = self._conn.execute("DELETE FROM guild_config WHERE guild_id = ?", (guild_id,))
        self._conn.commit()
        return cursor.rowcount > 0

    def record_activity(self, guild_id: int, user_id: int, now: datetime) -> None:
        """Record observed activity without ever moving the timestamp backwards.

        A late observation that carries an older timestamp is ignored so a
        delayed event cannot shrink the inactivity window.
        """
        existing = self.get_last_activity(guild_id, user_id)
        if existing is not None and now <= existing:
            return
        self._conn.execute(
            """
            INSERT INTO activity (guild_id, user_id, last_activity_at)
            VALUES (?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET last_activity_at = excluded.last_activity_at
            """,
            (guild_id, user_id, _iso(now)),
        )
        self._conn.commit()

    def get_last_activity(self, guild_id: int, user_id: int) -> datetime | None:
        row = self._conn.execute(
            "SELECT last_activity_at FROM activity WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ).fetchone()
        return _parse(row["last_activity_at"]) if row is not None else None

    def record_membership_join(self, guild_id: int, user_id: int, now: datetime) -> None:
        """Start a new membership instance and drop activity from earlier ones."""
        self._conn.execute(
            """
            INSERT INTO membership (guild_id, user_id, joined_at)
            VALUES (?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET joined_at = excluded.joined_at
            """,
            (guild_id, user_id, _iso(now)),
        )
        self._conn.execute(
            "DELETE FROM activity WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        self._conn.commit()

    def record_membership_leave(self, guild_id: int, user_id: int) -> None:
        self._conn.execute(
            "DELETE FROM membership WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        self._conn.execute(
            "DELETE FROM activity WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        self._conn.commit()

    def ensure_membership(self, guild_id: int, user_id: int, joined_at: datetime | None) -> None:
        """Record a membership instance and update it when Discord reports a new one.

        A different valid ``joined_at`` means the membership started over
        (for example a rejoin while the gateway was disconnected, so no
        membership events arrived): activity from before the new join time no
        longer counts, while activity at or after it is kept.

        A missing ``joined_at`` is never invented; the conservative session
        floor already covers members whose join time is unknown.
        """
        if joined_at is None:
            return
        joined_text = _iso(joined_at)
        row = self._conn.execute(
            "SELECT joined_at FROM membership WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ).fetchone()
        if row is not None and _parse(row["joined_at"]) == joined_at:
            return
        self._conn.execute(
            """
            INSERT INTO membership (guild_id, user_id, joined_at)
            VALUES (?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET joined_at = excluded.joined_at
            """,
            (guild_id, user_id, joined_text),
        )
        self._conn.execute(
            "DELETE FROM activity WHERE guild_id = ? AND user_id = ? AND last_activity_at < ?",
            (guild_id, user_id, joined_text),
        )
        self._conn.commit()

    def get_membership_started(self, guild_id: int, user_id: int) -> datetime | None:
        row = self._conn.execute(
            "SELECT joined_at FROM membership WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ).fetchone()
        return _parse(row["joined_at"]) if row is not None else None

    def begin_gateway_session(self, now: datetime, *, resumed: bool) -> None:
        """Start the reconnect grace floor at ``now`` for a fresh gateway session.

        A successful resume keeps the existing floor instead of moving it.
        """
        if resumed:
            return
        self._conn.execute(
            """
            INSERT INTO session (id, floor_at) VALUES (1, ?)
            ON CONFLICT(id) DO UPDATE SET floor_at = excluded.floor_at
            """,
            (_iso(now),),
        )
        self._conn.commit()

    def get_session_floor(self) -> datetime | None:
        row = self._conn.execute("SELECT floor_at FROM session WHERE id = 1").fetchone()
        if row is None or row["floor_at"] is None:
            return None
        return _parse(row["floor_at"])

    def reference_time(self, guild_id: int, user_id: int) -> datetime | None:
        """The moment the inactivity window for a member currently starts from."""
        config = self.get_guild_config(guild_id)
        if config is None:
            return None
        activity = self.get_last_activity(guild_id, user_id)
        membership = self.get_membership_started(guild_id, user_id)
        base = activity if activity is not None else membership
        if base is None:
            base = config.enabled_at
        # Members present when the guild was configured are measured from
        # enablement even if they joined earlier or were active before.
        if base < config.enabled_at:
            base = config.enabled_at
        floor = self.get_session_floor()
        if floor is not None and base < floor:
            base = floor
        return base

    def is_kick_candidate(self, guild_id: int, user_id: int, now: datetime) -> bool:
        config = self.get_guild_config(guild_id)
        if config is None:
            return False
        reference = self.reference_time(guild_id, user_id)
        if reference is None:
            return False
        return now - reference >= timedelta(days=config.inactivity_days)
