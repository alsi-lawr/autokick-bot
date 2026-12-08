"""Entry point: reads the token from the environment and runs the bot."""

from __future__ import annotations

import logging
import os
import sys

from .bot import DEFAULT_STATE_PATH, STATE_PATH_ENV_VAR, TOKEN_ENV_VAR, AutoKickBot
from .state import StateStore


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    token = os.environ.get(TOKEN_ENV_VAR)
    if not token:
        print(f"{TOKEN_ENV_VAR} environment variable is required.", file=sys.stderr)
        return 2
    state_path = os.environ.get(STATE_PATH_ENV_VAR, DEFAULT_STATE_PATH)
    store = StateStore(state_path)
    bot = AutoKickBot(store)
    bot.run(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
