# Self-heal after a box replacement (v5.0)

What a replacement wipes: system-installed dependencies and `~/.local/state/tg-bridge`
(including the `mode` file). What it keeps: `/workspace` and `~/.config/tg-bridge`.

| Piece | Where | Role |
|---|---|---|
| `bin/_selfheal.sh` | sourced by every Python entry point | fast check, lock, install, mode restore |
| `bin/tg-install --if-needed` | existing installer | installs only what is missing |
| `tgbridge/selfheal.py` | `python -m tgbridge.selfheal` | `ensure_mode`: state → durable → default serverless |
| `~/.config/tg-bridge/mode` | durable copy of the mode | written by `tg-mode` and by self-heal |
| `~/.local/state/tg-bridge/selfheal.ok` / `.log` / `.lock` | marker, log, lock | wiped with the state dir, which re-triggers the check |

Fast path is only file tests (about 1 ms). Slow path takes the lock (`flock`, 15 min wait,
`TG_SELFHEAL_LOCK_WAIT`), so concurrent runs install once. Failure: exit code 3 and a
`❌ tg-bridge self-heal failed: …` line with the log path; no marker is written, the next
call retries. Manual: `bin/tg-selfheal [--force|--log]`. Disable: `TG_SELFHEAL=0`.
Secrets are never read or logged by this code (the token fallback from v4.8 is unchanged).
