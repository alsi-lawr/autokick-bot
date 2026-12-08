# autokick-bot

Discord bot that kicks members inactive in a guild for a configured number of
days and posts a literal notification to a configured text channel after each
successful kick.

## Running

- `nix run` runs the bot and needs the `DISCORD_TOKEN` environment variable.
- `nix build` builds the package.
- `nix flake check` builds the package and runs the test suite without a
  token or a live guild.
- `nix develop` opens a shell with Python, discord.py and pytest.

## Commands

Slash commands live under `/autokick` and are guild only. Staff need the
Manage Server permission:

- `/autokick set days:<days> channel:<text channel> text:<literal text>` sets
  a positive whole number of days, the notification channel and the literal
  notification text. Changes apply live, persist, and are isolated per guild.
- `/autokick show` shows the current configuration.
- `/autokick disable` stops enforcement for the guild.

Nothing is enforced until `/autokick set` has run for a guild.

## Intents

Default intents plus the Server Members intent (privileged; members must be
visible to be kicked) and voice state updates. The Message Content intent is
off: activity is derived from event metadata only.

## Permissions

- The bot needs Kick Members in each guild and its top role must be above the
  member's top role.
- The notification channel must be viewable and sendable by the bot. While it
  is not, kicks pause and resume once it is usable again.
- Bots, the guild owner, and holders of Administrator, Manage Server or Kick
  Members are exempt from kicks.

## Activity signals

- A message in the guild. DMs, bots and webhooks are ignored.
- A reaction add, handled as a raw event so reactions on messages the gateway
  never cached still count.
- Joining or moving into a voice channel. Voice leaves and unchanged voice
  channel state are ignored.

## Timing

- Existing members get X days from enablement.
- Members joining later get X days from join if they were never active.
- Activity resets the window.
- Membership identity is tracked: leave and rejoin starts a new membership and
  stale activity no longer counts.
- After a fresh gateway session the grace period extends for everyone from the
  reconnection time and is preserved across a successful resume.
- Kicks pause while the gateway is disconnected.
- Configuration, connection, current membership, roles and last activity are
  rechecked close to each kick.

## State and token

- Durable state is a SQLite database at `AUTOKICK_STATE_PATH`, default
  `./autokick-state.db`. It stores timestamps and member/guild IDs only.
- The token is read from the `DISCORD_TOKEN` environment variable.
