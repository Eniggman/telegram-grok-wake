"""Box ↔ Telegram Serverless (v4).

Inbound messages are handled by the Serverless project in ./serverless (Telegram
runs it from its own webhook). The box talks to that project only through the
official CLI, `tgcloud` (npm package @tgcloud/cli, pinned in
serverless/package-lock.json), authenticated by the TGCLOUD_TOKEN environment
variable (never written to disk, never printed):

  tgcloud run endpoints/box '<json>'   → admin ops on the bot's database
  tgcloud webhook / status / push / migrate

`endpoints/box` refuses calls with Mini App init data, so only `tgcloud run`
can reach it. It answers with "TGB:<hex of JSON>", which is parsed here; the rest
of the CLI output (which echoes the arguments) is discarded and never logged.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECT = ROOT / "serverless"
TGCLOUD = PROJECT / "node_modules" / ".bin" / "tgcloud"
TOKEN_ENV = "TGCLOUD_TOKEN"
RESULT_RE = re.compile(r"^\s*<\s*['\"]?TGB:([0-9a-f]+)['\"]?")
RESULT_RAW_RE = re.compile(r"^\s*TGB:([0-9a-f]+)\s*$")
MAX_ARG = 100_000  # stay well below Linux MAX_ARG_STRLEN (128 KiB)
RECORD_CHUNK_LIMIT = MAX_ARG - 5000

MODE_FILE = "mode"            # in the state dir: "serverless" or "polling"
OUTBOX = "cloud-outbox.jsonl"  # tg-send replies waiting to be stored in the cloud


class CloudError(Exception):
    pass


def have_token(environ=None) -> bool:
    return bool((environ if environ is not None else os.environ).get(TOKEN_ENV, "").strip())


def _env(environ=None) -> dict:
    env = dict(environ if environ is not None else os.environ)
    env.update({"NO_COLOR": "1", "FORCE_COLOR": "0", "CI": "1"})
    return env


def cli(args: list[str], timeout: float = 90, environ=None) -> subprocess.CompletedProcess:
    """Run the tgcloud CLI in the project folder (output captured, not shown)."""
    if not TGCLOUD.exists():
        raise CloudError(f"tgcloud CLI missing; run: (cd {PROJECT} && npm ci)")
    if not have_token(environ):
        raise CloudError(f"{TOKEN_ENV} is not set in this environment")
    try:
        return subprocess.run([str(TGCLOUD), *args], cwd=PROJECT, env=_env(environ), capture_output=True,
                              text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise CloudError(f"tgcloud {args[0]} timed out after {int(timeout)}s") from None


def _error_line(out: str) -> str:
    """A safe one-line error from CLI output: only the CLI's own ✗/Error lines,
    never the echoed argument header (which may contain a secret)."""
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("✗") or s.startswith("Error"):
            return s[:300]
    return "no result from tgcloud run"


def call(op: str, timeout: float = 90, environ=None, **params) -> dict:
    payload = json.dumps({"op": op, **params}, ensure_ascii=False, separators=(",", ":"))
    if len(payload.encode()) > MAX_ARG:
        raise CloudError("request too large; split it")
    proc = cli(["run", "endpoints/box", payload, "--ctx", "{box:true}"], timeout=timeout, environ=environ)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    hex_payload = None
    for line in out.splitlines():
        if line.lstrip().startswith(">"):
            continue
        m = RESULT_RE.match(line) or RESULT_RAW_RE.match(line)
        if m:
            hex_payload = m.group(1)
    if not hex_payload:
        raise CloudError(_error_line(out))
    try:
        data = json.loads(bytes.fromhex(hex_payload).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise CloudError("invalid response from tgcloud run") from None
    if not isinstance(data, dict):
        raise CloudError("invalid response from tgcloud run")
    if not data.get("ok"):
        raise CloudError(str(data.get("error") or "error"))
    return data


# -- intake mode ---------------------------------------------------------------
def get_mode(state_dir: Path) -> str:
    try:
        v = (Path(state_dir) / MODE_FILE).read_text().strip()
    except OSError:
        return "polling"
    return v if v in ("serverless", "polling") else "polling"


def _write_mode(p: Path, mode: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=p.parent,
            prefix=f".{p.name}.", suffix=".tmp", delete=False,
        ) as f:
            tmp_path = Path(f.name)
            os.chmod(tmp_path, 0o600)
            f.write(mode + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, p)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def set_mode(state_dir: Path, mode: str, durable: Path | None = None, *, strict: bool = False) -> None:
    """Persist the intake mode. With `durable`, also write a copy outside the state
    dir (~/.config/tg-bridge/mode) so a box replacement does not lose it (selfheal.py)."""
    _write_mode(Path(state_dir) / MODE_FILE, mode)
    if durable is not None:
        try:
            _write_mode(Path(durable), mode)
        except OSError:
            if strict:
                raise


# -- outbound memory (tg-send) -------------------------------------------------
def queue_record(state_dir: Path, item: dict) -> None:
    """Append one memory item (bot reply or topic) to the local outbox. Cheap and
    never fails a send; flush() moves it to the cloud."""
    p = Path(state_dir) / OUTBOX
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, (json.dumps(item, ensure_ascii=False) + "\n").encode())
    finally:
        os.close(fd)


def spawn_flush(state_dir: Path) -> None:
    """Flush the outbox in a detached background process (tg-send returns at once)."""
    try:
        subprocess.Popen([sys.executable, "-m", "tgbridge.cloudcli", "flush", "--quiet"],
                         cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)},
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError:
        pass


def flush(state_dir: Path, environ=None, caller=None) -> dict:
    """Send queued items to the cloud. Single instance (flock); items are removed
    only after the cloud stored them (idempotent on retry)."""
    call_fn = caller or call
    state_dir = Path(state_dir)
    lock_path = state_dir / (OUTBOX + ".lock")
    fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"ok": True, "busy": True}
        total = {"ok": True, "added": 0, "skipped": 0, "sent": 0}
        p = state_dir / OUTBOX
        for _ in range(20):  # new items may arrive while flushing
            if not p.exists() or p.stat().st_size == 0:
                break
            lines = p.read_text(encoding="utf-8").splitlines()
            items, topics = [], []
            for line in lines:
                try:
                    it = json.loads(line)
                except ValueError:
                    continue
                (topics if it.get("kind") == "topic" else items).append(it)
            for chunk in _chunks(items, topics):
                res = call_fn("record", environ=environ, items=chunk[0], topics=chunk[1])
                total["added"] += res.get("added", 0)
                total["skipped"] += res.get("skipped", 0)
                total["sent"] += len(chunk[0]) + len(chunk[1])
            _drop_lines(p, len(lines))
        return total
    finally:
        os.close(fd)


def _truncate_str_bytes(s: str, max_bytes: int) -> str:
    raw = s.encode("utf-8")
    if len(raw) <= max_bytes:
        return s
    mark = "…[truncated]"
    mb = mark.encode("utf-8")
    if max_bytes <= len(mb):
        return raw[:max_bytes].decode("utf-8", errors="ignore")
    return raw[: max_bytes - len(mb)].decode("utf-8", errors="ignore") + mark


def _shrink_entry(entry: dict, limit: int = RECORD_CHUNK_LIMIT) -> tuple[dict, int]:
    e = {k: v for k, v in entry.items() if k != "kind"}
    n = len(json.dumps(e, ensure_ascii=False).encode())
    if n <= limit:
        return e, n
    if isinstance(e.get("text"), str) and e["text"]:
        without = dict(e, text="")
        overhead = len(json.dumps(without, ensure_ascii=False).encode())
        budget = max(64, (limit - overhead) // 2)
        # Binary search or step down in UTF-8 bytes so JSON-escaped length still fits
        lo, hi = 0, len(e["text"].encode("utf-8"))
        best = _truncate_str_bytes(e["text"], min(budget, hi))
        while lo <= hi:
            mid = (lo + hi) // 2
            cand = dict(e, text=_truncate_str_bytes(e["text"], mid))
            cn = len(json.dumps(cand, ensure_ascii=False).encode())
            if cn <= limit:
                best = cand["text"]
                lo = mid + 1
            else:
                hi = mid - 1
        e = dict(e, text=best)
        n = len(json.dumps(e, ensure_ascii=False).encode())
    if n > limit and isinstance(e.get("name"), str) and e["name"]:
        e = dict(e, name=_truncate_str_bytes(e["name"], 256))
        n = len(json.dumps(e, ensure_ascii=False).encode())
    if n > limit and "attachments" in e:
        e = {k: v for k, v in e.items() if k != "attachments"}
        n = len(json.dumps(e, ensure_ascii=False).encode())
    return e, n


def _chunks(items: list, topics: list):
    limit = RECORD_CHUNK_LIMIT
    cur_items, cur_topics, size = [], [], 0
    for raw in items:
        it, n = _shrink_entry(raw, limit)
        if cur_items and size + n + 2 > limit:
            yield cur_items, []
            cur_items, size = [], 0
        cur_items.append(it)
        size += n + 2
    for raw in topics:
        t, n = _shrink_entry(raw, limit)
        if (cur_items or cur_topics) and size + n + 2 > limit:
            yield cur_items, cur_topics
            cur_items, cur_topics, size = [], [], 0
        cur_topics.append(t)
        size += n + 2
    if cur_items or cur_topics:
        yield cur_items, cur_topics


def _drop_lines(p: Path, n: int) -> None:
    """Remove the first n lines (those just stored), keeping anything appended since."""
    fd = os.open(p, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with os.fdopen(os.dup(fd), "r+", encoding="utf-8") as f:
            lines = f.read().splitlines(keepends=True)
            f.seek(0)
            f.writelines(lines[n:])
            f.truncate()
    finally:
        os.close(fd)


def outbox_size(state_dir: Path) -> int:
    p = Path(state_dir) / OUTBOX
    try:
        return sum(1 for line in p.read_text(encoding="utf-8").splitlines() if line.strip())
    except OSError:
        return 0


def wait_stop(chat_id: int, draft_id: int, environ=None) -> bool:
    try:
        return bool(call("stop_check", timeout=30, environ=environ, chat_id=chat_id, draft_id=draft_id).get("stopped"))
    except CloudError:
        return False


def now() -> int:
    return int(time.time())
