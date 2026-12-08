"""Self-heal of the intake mode after the box was replaced by a fresh one.

The state dir (~/.local/state/tg-bridge) can disappear together with the mode file;
~/.config/tg-bridge survives. So the mode is also kept in a durable copy next to the
env file (~/.config/tg-bridge/mode). `ensure_mode` makes both consistent:

  state file valid          -> it wins (an explicit `tg-mode polling` is respected);
                               the durable copy is refreshed if it differs
  state missing, durable ok -> the state file is restored from the durable copy
  neither                   -> default "serverless" is written to both

This module never reads secrets. Run as `python -m tgbridge.selfheal`
(bin/_selfheal.sh does that on the slow path).
"""

from __future__ import annotations

import sys
from pathlib import Path

from .cloud import MODE_FILE, set_mode
from .config import state_dir_only
from .secretsfile import resolve_env_file

DEFAULT_MODE = "serverless"
VALID = ("serverless", "polling")


def durable_mode_path(environ: dict[str, str] | None = None) -> Path:
    """~/.config/tg-bridge/mode: a sibling of the env file (HOME from `environ`)."""
    import os
    env = dict(os.environ if environ is None else environ)
    return resolve_env_file(env).parent / MODE_FILE


def _read(path: Path) -> str | None:
    try:
        v = path.read_text().strip()
    except OSError:
        return None
    return v if v in VALID else None


def ensure_mode(environ: dict[str, str] | None = None) -> tuple[str, str]:
    """Return (mode, action); action is one of ok, synced, restored, default."""
    state_dir = state_dir_only(environ)
    durable = durable_mode_path(environ)
    state = _read(state_dir / MODE_FILE)
    saved = _read(durable)
    if state is not None:
        if saved != state:
            set_mode(state_dir, state, durable=durable, strict=True)
            return state, "synced"
        return state, "ok"
    if saved is not None:
        set_mode(state_dir, saved, durable=durable, strict=True)
        return saved, "restored"
    set_mode(state_dir, DEFAULT_MODE, durable=durable, strict=True)
    return DEFAULT_MODE, "default"


def main(argv: list[str] | None = None, environ: dict[str, str] | None = None) -> int:
    try:
        mode, action = ensure_mode(environ)
    except OSError as e:
        print(f"selfheal: cannot write the mode file: {e}", file=sys.stderr)
        return 1
    print(f"selfheal: intake mode {mode} ({action})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
