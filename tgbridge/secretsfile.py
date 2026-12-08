"""Durable secrets file used when a referenced environment variable is empty.

The file is a sibling of the env file (production: ~/.config/tg-bridge/secrets),
mode 600, parent directory 700. Lines are KEY=VALUE. This module never logs values.
"""

from __future__ import annotations

import os
import re
import stat
import tempfile
from pathlib import Path

from .config import ConfigError, _ENV_NAME_RE, _check_private_file, parse_env_file

_HEADER = "# tg-bridge secrets (chmod 600). Logs and commands print names only.\n"
_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


def home_of(env: dict[str, str]) -> Path:
    """HOME from the passed environ dict. Does not call Path.expanduser()."""
    home = (env.get("HOME") or "").strip()
    if home:
        return Path(home)
    return Path.home()


def resolve_path(raw: str, env: dict[str, str]) -> Path:
    """Absolute path, or a path relative to this environ's HOME.

    `~` and `~/...` use HOME from `env`, not the process home. A relative
    TG_BRIDGE_SECRETS_FILE is anchored at that HOME (not the working directory).
    """
    raw = (raw or "").strip()
    if raw == "~":
        return home_of(env)
    if raw.startswith("~/"):
        return home_of(env) / raw[2:]
    path = Path(raw)
    if path.is_absolute():
        return path
    return home_of(env) / path


def resolve_env_file(env: dict[str, str]) -> Path:
    """Env-file path. `~` is resolved with this environ's HOME, not expanduser().

    A relative TG_BRIDGE_ENV_FILE stays relative, matching the historical
    Path.expanduser() behaviour for non-tilde paths.
    """
    raw = (env.get("TG_BRIDGE_ENV_FILE") or "").strip() or "~/.config/tg-bridge/env"
    if raw == "~" or raw.startswith("~/"):
        return resolve_path(raw, env)
    return Path(raw)


def resolve_secrets_path(env: dict[str, str]) -> Path:
    """Secrets file: TG_BRIDGE_SECRETS_FILE, else the sibling of the env file.

    With no env file configured, the default env path is ~/.config/tg-bridge/env,
    so the sibling is $HOME/.config/tg-bridge/secrets using this environ's HOME.
    """
    raw = (env.get("TG_BRIDGE_SECRETS_FILE") or "").strip()
    if raw:
        return resolve_path(raw, env)
    return resolve_env_file(env).parent / "secrets"


def read_present_env_file(path: Path) -> dict[str, str]:
    """Parse a private env file. Missing is fine. Insecure or a symlink is refused."""
    if path.is_symlink():
        raise ConfigError(f"{path}: must not be a symlink")
    if not path.exists():
        return {}
    _check_private_file(path)
    return parse_env_file(path.read_text(encoding="utf-8"))


def read_secrets(path: Path) -> dict[str, str]:
    """Parse the secrets file. Missing means no fallback. Never follows a symlink."""
    if path.is_symlink():
        raise ConfigError(f"{path}: must not be a symlink")
    if not path.exists():
        return {}
    _check_private_file(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"{path}: cannot read the secrets file") from e
    return parse_env_file(text)


def considered_refs(file_values: dict[str, str]) -> list[str]:
    """Env var names to persist: every *_ENV target, plus the bot token and routine key."""
    names: list[str] = []
    seen: set[str] = set()

    def add(name: str) -> None:
        # Same alphabet as parse_env_file, so a saved name can be read back.
        if name and name not in seen and _KEY_RE.match(name):
            seen.add(name)
            names.append(name)

    for key, val in file_values.items():
        if key.endswith("_ENV"):
            add((val or "").strip())
    add("TG_BOT_TOKEN")
    routine_ref = (file_values.get("ROUTINE_KEY_ENV") or "").strip()
    if not routine_ref or not _ENV_NAME_RE.match(routine_ref):
        routine_ref = "ROUTINE_KEY"
    add(routine_ref)
    return names


def _render(data: dict[str, str]) -> str:
    lines = [_HEADER.rstrip("\n")]
    for key, value in data.items():
        if not _KEY_RE.match(key):
            continue
        if value is None or value == "" or "\n" in value or "\r" in value:
            continue
        lines.append(f"{key}={value}")
    lines.append("")
    return "\n".join(lines)


def ensure_private_dir(path: Path) -> None:
    """Create `path` if needed and chmod 700 when we own it. Never follow a symlink."""
    if path.is_symlink():
        raise ConfigError(f"{path}: must not be a symlink")
    if not path.exists():
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = path.lstat()
    if stat.S_ISLNK(st.st_mode):
        raise ConfigError(f"{path}: must not be a symlink")
    if not stat.S_ISDIR(st.st_mode):
        raise ConfigError(f"{path}: not a directory")
    if st.st_uid != os.getuid():
        raise ConfigError(f"{path}: folder must be owned by the current user")
    os.chmod(path, 0o700)


def write_secrets(path: Path, data: dict[str, str]) -> None:
    """Atomic replace: temp file in the same directory, mode 600, then os.replace."""
    if path.is_symlink():
        raise ConfigError(f"{path}: must not be a symlink")
    ensure_private_dir(path.parent)
    payload = _render(data).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".secrets.")
    tmp = Path(tmp_name)
    closed = False
    try:
        view = payload
        while view:
            n = os.write(fd, view)
            if n <= 0:
                raise OSError("short write")
            view = view[n:]
        os.fsync(fd)
        os.close(fd)
        closed = True
        os.chmod(tmp, 0o600)
        if stat.S_IMODE(tmp.stat().st_mode) & 0o077:
            raise ConfigError(f"{tmp}: temp file was created with open permissions")
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    finally:
        if not closed:
            try:
                os.close(fd)
            except OSError:
                pass
    os.chmod(path, 0o600)


def refresh_secrets(path: Path, current: dict[str, str], updates: dict[str, str]) -> None:
    """Persist env-provided values that differ. A write failure does not raise.

    `current` is updated in memory so a later refresh in the same load keeps
    keys already accepted. File-only secrets are never added by the caller.
    """
    if not updates:
        return
    changed = False
    for key, value in updates.items():
        if not value or not _KEY_RE.match(key):
            continue
        if current.get(key) != value:
            current[key] = value
            changed = True
    if not changed:
        return
    try:
        write_secrets(path, current)
    except (OSError, ConfigError):
        return


def save_from_env(env: dict[str, str]) -> tuple[int, list[str]]:
    """Merge env-provided secrets into the file. Lines name keys only, never values.

    Returns (0, lines) when at least one secret was saved, (1, lines) when none
    of the considered variables were set.
    """
    file_values = read_present_env_file(resolve_env_file(env))
    secrets_path = resolve_secrets_path(env)
    current = read_secrets(secrets_path)
    lines: list[str] = []
    updates: dict[str, str] = {}
    for ref in considered_refs(file_values):
        val = env.get(ref, "")
        if val:
            updates[ref] = val
            lines.append(f"saved: {ref}")
        else:
            lines.append(f"skipped (env empty): {ref}")
    if not updates:
        return 1, lines
    merged = dict(current)
    merged.update(updates)
    write_secrets(secrets_path, merged)
    return 0, lines


def status_lines(env: dict[str, str]) -> list[str]:
    """Names only: whether each considered variable is in the environ and/or the file."""
    file_values = read_present_env_file(resolve_env_file(env))
    secrets_path = resolve_secrets_path(env)
    current = read_secrets(secrets_path)
    lines = []
    for ref in considered_refs(file_values):
        in_env = "yes" if env.get(ref, "") else "no"
        in_file = "yes" if current.get(ref, "") else "no"
        lines.append(f"{ref}: env={in_env} file={in_file}")
    return lines
