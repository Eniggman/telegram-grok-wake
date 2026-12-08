"""v5.5.0 regression tests for tgbridge, weather widget, xai-usage, selfheal."""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.fakes import OWNER, FakeTelegram, make_env
from tests.test_bridge import SyncBase
from tgbridge import cloud, cloudcli, ctl, fetch, health, mode, relay, send as send_mod, state as state_mod, webhook
from tgbridge.config import load_config
from tgbridge.rich import inspect_rich
from tgbridge.selfheal import ensure_mode
from tgbridge.widgets import weather as weather_mod

ROOT = Path(__file__).resolve().parent.parent


class CloudAndOutboxTests(unittest.TestCase):
    def test_chunks_splits_and_truncates_oversized_items_and_topics(self):
        big_text = "А" * 70_000  # 140 KB UTF-8 > MAX_ARG
        items = [{"role": "assistant", "chat_id": 1, "thread_id": 0, "text": big_text, "ts": 1}]
        topics = [{"kind": "topic", "chat_id": 1, "thread_id": i, "name": "T" * 1000} for i in range(120)]
        chunks = list(cloud._chunks(items, topics))
        self.assertGreater(len(chunks), 1)
        for ci, ct in chunks:
            payload = json.dumps({"op": "record", "items": ci, "topics": ct}, ensure_ascii=False, separators=(",", ":")).encode()
            self.assertLessEqual(len(payload), cloud.MAX_ARG)
        self.assertIn("…[truncated]", chunks[0][0][0]["text"])

    def test_call_ignores_echoed_tgb_and_rejects_bad_hex(self):
        with tempfile.TemporaryDirectory() as td:
            cli_p = Path(td) / "tgcloud"
            cli_p.write_text(
                "#!/usr/bin/env python3\n"
                "import sys\n"
                "print('> box({\"text\":\"TGB:7b226f6b223a66616c73657d\"})')\n"
                "print(\"< 'TGB:7b226f6b223a747275652c2276223a317d'  5ms\")\n"
            )
            cli_p.chmod(0o700)
            env = {"PATH": os.environ.get("PATH", ""), "TGCLOUD_TOKEN": "tok-123"}
            with mock.patch.multiple(cloud, TGCLOUD=cli_p, PROJECT=Path(td)):
                res = cloud.call("ping", environ=env)
                self.assertEqual(res, {"ok": True, "v": 1})

            cli_p.write_text("#!/usr/bin/env python3\nprint(\"< 'TGB:zzzz'\")\n")
            with mock.patch.multiple(cloud, TGCLOUD=cli_p, PROJECT=Path(td)):
                with self.assertRaises(cloud.CloudError):
                    cloud.call("ping", environ=env)

    def test_set_mode_strict_raises_on_unwritable_durable(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            blocker = p / "file"
            blocker.write_text("x")
            with self.assertRaises(OSError):
                cloud.set_mode(p / "state", "serverless", durable=blocker / "mode", strict=True)
            with self.assertRaises(OSError):
                ensure_mode({"HOME": str(p), "TG_BRIDGE_ENV_FILE": str(blocker / "env")})

    def test_project_state_does_not_call_fetch_and_setup_preserves_burst_recover_since(self):
        calls = []

        def fake_cli(args, timeout=90, environ=None):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="✓ up to date\n", stderr="")

        with mock.patch.object(cloudcli, "cli", side_effect=fake_cli):
            st = cloudcli.project_state(environ={"X": "1"})
        self.assertEqual(calls, [["status"]])
        self.assertTrue(st["in_sync_with_cloud"])

        with tempfile.TemporaryDirectory() as td:
            tg = FakeTelegram()
            try:
                env = make_env(Path(td), tg, extra={"ROUTINE_URL": "https://example.test/h", "ROUTINE_KEY": "k" * 20})
                seen = []

                def fake_call(op, environ=None, **kw):
                    seen.append((op, kw))
                    if op == "config_status":
                        return {"ok": True, "config": {"burst_recover_since": "12345"}}
                    if op == "config_set":
                        return {"ok": True, "ready": True, "config": {"routine_key": {"sha256_8": cloudcli.fingerprint("k" * 20), "length": 20}}}
                    raise AssertionError(op)

                with mock.patch.object(cloudcli, "call", side_effect=fake_call), mock.patch("sys.stdout", io.StringIO()):
                    self.assertEqual(cloudcli.setup(environ=env), 0)
                self.assertNotIn("burst_recover_since", seen[1][1]["values"])
                self.assertEqual(seen[1][1]["values"]["reply_quote"], "")

                seen.clear()

                def fake_call_empty(op, environ=None, **kw):
                    seen.append((op, kw))
                    if op == "config_status":
                        return {"ok": True, "config": {}}
                    return {"ok": True, "ready": True, "config": {"routine_key": {"sha256_8": cloudcli.fingerprint("k" * 20), "length": 20}}}

                env_rq = make_env(Path(td), tg, extra={"ROUTINE_URL": "https://example.test/h", "ROUTINE_KEY": "k" * 20, "TG_REPLY_QUOTE": "1"})
                with mock.patch.object(cloudcli, "call", side_effect=fake_call_empty), mock.patch("sys.stdout", io.StringIO()):
                    self.assertEqual(cloudcli.setup(environ=env_rq), 0)
                self.assertIn("burst_recover_since", seen[1][1]["values"])
                self.assertEqual(seen[1][1]["values"]["reply_quote"], "on")
            finally:
                tg.close()


class StateAndModeTests(unittest.TestCase):
    def test_state_topics_isolated_by_chat_id_and_backward_compatible(self):
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td) / "state"
            st = state_mod.State(sd)
            st.remember_topic(55, name="ChatA", chat_id=100)
            st.remember_topic(55, name="ChatB", chat_id=200)
            self.assertEqual(st.topic_name(55, chat_id=100), "ChatA")
            self.assertEqual(st.topic_name(55, chat_id=200), "ChatB")
            self.assertEqual(st.topic_name(55), "ChatA")  # fallback without chat_id
            st2 = state_mod.State(sd)
            st2.advance(42)
            st.remember_topic(77, name="NewTopic", chat_id=100)
            st3 = state_mod.State(sd)
            self.assertEqual(st3.offset, 43)
            self.assertEqual(st3.topic_name(77, chat_id=100), "NewTopic")

    def test_to_serverless_syncs_webhook_before_switching_mode_and_stopping(self):
        with tempfile.TemporaryDirectory() as td:
            tg = FakeTelegram()
            try:
                env = make_env(Path(td), tg, extra={
                    "ROUTINE_URL": "https://example.test/h",
                    "ROUTINE_KEY": "k" * 20,
                })
                env["TGCLOUD_TOKEN"] = "tok-abc"
                cfg = load_config(need_routine=True, environ=env)
                cloud.set_mode(cfg.state_dir, "polling")
                order = []

                with mock.patch("tgbridge.cloudcli.setup", side_effect=lambda environ=None: order.append(("setup", environ)) or 0), \
                     mock.patch("tgbridge.cloudcli.import_history", side_effect=lambda environ=None: order.append(("import", environ)) or 0), \
                     mock.patch.object(mode, "cli", side_effect=lambda a, timeout=60, environ=None: order.append(("cli", a, environ)) or subprocess.CompletedProcess(a, 1, "", "err")), \
                     mock.patch.object(ctl, "stop", side_effect=lambda environ=None: order.append(("stop", environ)) or 0), \
                     mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
                    rc = mode.to_serverless(environ=env)
                self.assertEqual(rc, 1)
                self.assertEqual(cloud.get_mode(cfg.state_dir), "polling")
                self.assertNotIn("stop", [o[0] for o in order])

                order.clear()
                with mock.patch("tgbridge.cloudcli.setup", side_effect=lambda environ=None: order.append("setup") or 0), \
                     mock.patch("tgbridge.cloudcli.import_history", side_effect=lambda environ=None: order.append("import") or 0), \
                     mock.patch.object(mode, "cli", side_effect=lambda a, timeout=60, environ=None: order.append("webhook_sync") or subprocess.CompletedProcess(a, 0, "", "")), \
                     mock.patch.object(ctl, "stop", side_effect=lambda environ=None: order.append("stop") or 0), \
                     mock.patch("tgbridge.cloudcli.webhook_state", return_value={"url_set": True, "in_sync": True, "pending": 0}), \
                     mock.patch("sys.stdout", io.StringIO()):
                    rc = mode.to_serverless(environ=env)
                self.assertEqual(rc, 0)
                self.assertEqual(order, ["setup", "import", "webhook_sync", "stop"])
                self.assertEqual(cloud.get_mode(cfg.state_dir), "serverless")
            finally:
                tg.close()


class SendFetchRichHealthTests(SyncBase):
    def test_send_truncates_large_memory_and_blocks_tgcloud_and_env_secrets(self):
        self.env = make_env(self.tmp, self.tg, None, {
            "TGCLOUD_TOKEN": "tgc_secret_value_123",
            "MY_CUSTOM_ENV": "CUSTOM_REF",
            "TG_PLACEHOLDER_MODE": "keep",
            "TG_REPLY_QUOTE": "1",
        })
        self.env["CUSTOM_REF"] = "custom_secret_val_999"
        cfg = load_config(need_routine=False, environ=self.env)
        cloud.set_mode(cfg.state_dir, "serverless")
        s = send_mod.Sender(cfg)
        with self.assertRaises(send_mod.Refused):
            s.check_secret_free("oops tgc_secret_value_123")
        with self.assertRaises(send_mod.Refused):
            s.check_secret_free("oops custom_secret_val_999")
        self.assertIsNotNone(s._reply_params(55))
        s._remember("Z" * 40_000, 123, None)
        lines = (cfg.state_dir / cloud.OUTBOX).read_text(encoding="utf-8").splitlines()
        rec = json.loads(lines[0])
        self.assertLessEqual(len(rec["text"].encode("utf-8")), send_mod.MEMORY_MAX_BYTES)
        self.assertTrue(rec["text"].endswith("…[truncated]"))
        asyncio.run(s.bot.session.close())

    def test_send_keep_mode_is_default_when_unset(self):
        env = make_env(self.tmp, self.tg, None)
        env_p = Path(env["TG_BRIDGE_ENV_FILE"])
        lines = [l for l in env_p.read_text().splitlines() if not l.startswith("TG_PLACEHOLDER_MODE=")]
        env_p.write_text("\n".join(lines) + "\n")
        cfg = load_config(need_routine=False, environ=env)
        self.assertEqual(cfg.placeholder_mode, "keep")

    def test_ffmpeg_timeout_raises_refused(self):
        pic = self.tmp / "pic.png"
        pic.write_bytes(b"\x89PNG\r\n\x1a\n")
        with mock.patch("tgbridge.send._which", return_value="/usr/bin/ffmpeg"), \
             mock.patch.dict("sys.modules", {"PIL": None}), \
             mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("ffmpeg", 30)):
            with self.assertRaises(send_mod.Refused):
                send_mod.as_jpeg(pic)

    def test_fetch_requires_chat_and_checks_post_download_size(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            rc = fetch.main(["F1"], environ=self.env)
        self.assertEqual(rc, 4)

        self.tg.files["files/BIG.bin"] = b"x" * (2 * 1024 * 1024)
        env = make_env(self.tmp, self.tg, None, {"TG_MAX_FILE_MB": "1"})
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            rc = fetch.main(["--chat", str(OWNER), "BIG"], environ=env)
        self.assertEqual(rc, 1)
        payload = json.loads(out.getvalue())
        self.assertIn("larger than the Bot API download limit", payload["files"][0]["error"])

    def test_inspect_rich_ignores_fences_and_inline_code(self):
        cols = "| " + " | ".join(f"c{i}" for i in range(25)) + " |\n" + "|" + "|".join(["---"] * 25) + "|"
        many_imgs = " ".join("<img src=x>" for _ in range(520))
        text = f"```md\n{cols}\n{many_imgs}\n```\n\nИ встроенный код `<table><tr>{'<td>x</td>' * 25}</tr></table>` и `{many_imgs}` и `<details>`"
        self.assertEqual(inspect_rich(text), [])

    def test_health_negative_heartbeat_age_is_flagged_cleanly(self):
        cfg = load_config(need_routine=False, environ=self.env)
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        (cfg.state_dir / "heartbeat").write_text(f"{os.getpid()} {1e12:.3f}\n")
        env = make_env(self.tmp, self.tg, self.routine)
        res = health.run_checks(offline=True, environ=env)
        hb_lines = [t for ok, t in res if "Сигнал жизни" in t or "сигнал жизни" in t]
        self.assertTrue(hb_lines)
        self.assertFalse(any("-" in t for t in hb_lines))

    def test_webhook_close_race_is_retried_cleanly(self):
        async def run():
            client = webhook.WebhookClient("http://127.0.0.1:1/hook", "k" * 20, attempts=2, sleep=lambda _: asyncio.sleep(0))
            s = await client._get_session()
            await client.close()
            self.assertTrue(s.closed)
            # Closing again is a safe no-op
            await client.close()
        asyncio.run(run())


class WeatherAndBinSecurityTests(unittest.TestCase):
    def test_weather_html_escapes_city_slug_updated_and_preview_escapes_script(self):
        html = weather_mod.render_html()
        self.assertIn("E(D.c)", html)
        self.assertIn("E(D.u)", html)
        self.assertIn("encodeURIComponent(D.l||'')", html)
        self.assertIn("A.innerHTML=s", html)
        self.assertLessEqual(weather_mod.sizes(html)["zlib9_bytes"], 4096)

        with tempfile.TemporaryDirectory() as td:
            captured = {}
            def fake_run(cmd, **_kw):
                uri = cmd[-1]
                p = Path(uri.replace("file://", ""))
                captured["html"] = p.read_text(encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0)
            with mock.patch("shutil.which", return_value="/usr/bin/chromium"), \
                 mock.patch("subprocess.run", side_effect=fake_run):
                weather_mod.render_preview("<div></div>", '{"c":"</script><img onerror=alert(1)>"}', Path(td) / "out.png")
            self.assertNotIn("</script><img", captured["html"])
            self.assertIn("\\u003c/script>", captured["html"])

    def test_xai_usage_security_guards(self):
        mod_xu = types.ModuleType("xai_usage")
        mod_xu.__file__ = str(ROOT / "bin" / "xai-usage")
        exec(compile((ROOT / "bin" / "xai-usage").read_text(encoding="utf-8"), str(ROOT / "bin" / "xai-usage"), "exec"), mod_xu.__dict__)
        with mock.patch.dict(os.environ, {"XAI_TEAM_ID": "../bad/id"}, clear=False):
            self.assertEqual(mod_xu.team_id(files=[]), "")
        with self.assertRaises(ValueError):
            mod_xu._validate_http_url("file:///etc/passwd")
        with self.assertRaises(ValueError):
            mod_xu._validate_http_url("http://example.com/x")

    def test_selfheal_reinstalls_if_non_aiogram_dep_is_missing(self):
        from tests.test_selfheal import Layout
        lay = Layout()
        lay.setUp()
        try:
            self.assertEqual(lay.run_probe().returncode, 0)
            shutil.rmtree(lay.dir / ".venv" / "lib" / "python3.99" / "site-packages" / "PIL")
            r = lay.run_probe()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(lay.n_installs(), 2)
        finally:
            lay.doCleanups()


if __name__ == "__main__":
    unittest.main()
