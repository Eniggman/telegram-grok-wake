# shellcheck shell=bash
# Sourced by every bin/ entry point (not run directly). Needs DIR and PY to be set.
#
# tg_selfheal: make sure the bridge can run after the box was replaced by a fresh one.
#   * Python deps in .venv and the tgcloud CLI in serverless/node_modules are present
#     (installed with bin/tg-install --if-needed when something is missing);
#   * the intake mode file exists (restored from ~/.config/tg-bridge/mode, else
#     defaults to serverless; an explicit `tg-mode polling` is kept).
# Fast path: a marker file in the state dir plus a few file tests, no forks (~1 ms).
# Slow path: one run at a time (flock), output goes to $STATE/selfheal.log.
# Opt out with TG_SELFHEAL=0. On failure: message on stderr and exit code 3.

_tgh_paths() {
  TGH_STATE="${TG_BRIDGE_HOME:-$HOME/.local/state/tg-bridge}"
  TGH_STATE="${TGH_STATE/#\~/$HOME}"
  local envf="${TG_BRIDGE_ENV_FILE:-$HOME/.config/tg-bridge/env}"
  envf="${envf/#\~/$HOME}"
  TGH_CONF="${envf%/*}"
  [ "$TGH_CONF" = "$envf" ] && TGH_CONF="."
  TGH_MARK="$TGH_STATE/selfheal.ok"
  TGH_LOG="$TGH_STATE/selfheal.log"
}

_tgh_fresh() {
  # 0 when nothing needs doing. Only built-ins and file tests (no subprocess).
  local mark="$TGH_MARK" d found="" pkg
  [ -x "$PY" ] && [ -f "$mark" ] || return 1
  [ -s "$TGH_STATE/mode" ] && [ -s "$TGH_CONF/mode" ] || return 1
  if command -v npm >/dev/null 2>&1; then
    [ -x "$DIR/serverless/node_modules/.bin/tgcloud" ] || return 1
  fi
  for pkg in aiogram tenacity supervisor PIL; do
    found=""
    for d in "$DIR"/.venv/lib/python3*/site-packages/"$pkg"; do [ -d "$d" ] && found=1; done
    [ -n "$found" ] || return 1
  done
  # dependency lists or the interpreter are newer than the last successful check
  [ "$DIR/requirements.txt" -nt "$mark" ] && return 1
  [ "$DIR/serverless/package-lock.json" -nt "$mark" ] && return 1
  [ "$PY" -nt "$mark" ] && return 1
  return 0
}

_tgh_log() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S %Z')" "$*" >>"$TGH_LOG"; }

_tgh_fail() {
  _tgh_log "FAILED: $*"
  {
    echo "❌ tg-bridge self-heal failed: $*"
    echo "   Log: $TGH_LOG (last lines below). Manual fix: $DIR/bin/tg-install, then $DIR/bin/tg-mode serverless, then $DIR/bin/tg-health"
    tail -n 15 "$TGH_LOG" 2>/dev/null | sed 's/^/   | /'
  } >&2
  exec 9>&- 2>/dev/null || true
  return 3
}

tg_selfheal() {
  [ "${TG_SELFHEAL:-1}" = "0" ] && return 0
  _tgh_paths
  _tgh_fresh && return 0

  # Slow path: only one heal at a time; the others wait and then re-check.
  mkdir -p "$TGH_STATE" 2>/dev/null && chmod 700 "$TGH_STATE" 2>/dev/null
  if ! { exec 9>"$TGH_STATE/selfheal.lock"; } 2>/dev/null; then
    echo "❌ tg-bridge self-heal: cannot write to $TGH_STATE" >&2
    return 3
  fi
  if [ -f "$TGH_LOG" ] && [ "$(stat -c %s "$TGH_LOG" 2>/dev/null || echo 0)" -gt 200000 ]; then
    tail -n 200 "$TGH_LOG" >"$TGH_LOG.tmp" 2>/dev/null && mv -f "$TGH_LOG.tmp" "$TGH_LOG"
  fi
  if ! flock -w "${TG_SELFHEAL_LOCK_WAIT:-900}" 9; then
    _tgh_fail "another self-heal is still running (lock $TGH_STATE/selfheal.lock)"; return 3
  fi
  if _tgh_fresh; then exec 9>&-; return 0; fi   # a concurrent run already did it

  _tgh_log "self-heal start (pid $$)"
  if ! "$DIR/bin/tg-install" --if-needed >>"$TGH_LOG" 2>&1; then
    _tgh_fail "dependency installation failed (bin/tg-install --if-needed)"; return 3
  fi
  if ! PYTHONPATH="$DIR${PYTHONPATH:+:$PYTHONPATH}" "$PY" -m tgbridge.selfheal >>"$TGH_LOG" 2>&1; then
    _tgh_fail "could not restore the intake mode file"; return 3
  fi
  if command -v npm >/dev/null 2>&1 && [ ! -x "$DIR/serverless/node_modules/.bin/tgcloud" ]; then
    _tgh_fail "tgcloud CLI is missing after install (npm ci)"; return 3
  fi
  : >"$TGH_MARK" && chmod 600 "$TGH_MARK"
  _tgh_log "self-heal done"
  echo "tg-bridge: self-heal done (dependencies/mode restored; log: $TGH_LOG)" >&2
  exec 9>&-
  return 0
}
