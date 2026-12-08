"""Secrets-file fallback. Fixture values only, always under a temp directory."""

import io
import os
import stat
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.fakes import ROUTINE_KEY, TOKEN, make_env
from tests.test_bridge import SyncBase
from tgbridge.config import TOKEN_RE, ConfigError, load_config, parse_env_file
from tgbridge.health import main as health_main
from tgbridge.health import run_checks
from tgbridge.mode import main as mode_main
from tgbridge.secretscli import main as secrets_main
from tgbridge.secretsfile import resolve_env_file, resolve_secrets_path

OTHER_TOKEN = "987654321:CCOtherFixtureToken_abcdefghijklmnop"
OTHER_KEY = "someone-elses-routine-key-0000000000"
EXTRA_KEY = "EXTRA_FIXTURE"
EXTRA_VALUE = "extra-fixture-not-a-token-0001"
FOO_VALUE = "foo-fixture-value-0123456789"


def _write_private(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, mode)


def _rewrite_env(env: dict, drop_prefixes: tuple[str, ...], extra: list[str]) -> None:
    path = Path(env["TG_BRIDGE_ENV_FILE"])
    kept = [line for line in path.read_text(encoding="utf-8").splitlines()
            if not line.startswith(drop_prefixes)]
    _write_private(path, "\n".join(kept + extra) + "\n")


def _indirect(env: dict) -> dict:
    """Env file names variables; values are not stored in the file."""
    out = dict(env)
    _rewrite_env(out, ("TG_BOT_TOKEN=", "ROUTINE_KEY="), [
        "TG_BOT_TOKEN_ENV=TG_BOT_TOKEN",
        "ROUTINE_KEY_ENV=TGGROK_ROUTINE_KEY",
    ])
    return out


class SecretsPathTests(unittest.TestCase):
    def test_paths_follow_the_passed_home(self):
        import tempfile
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            env = {"HOME": str(root / "home"), "TG_BRIDGE_SECRETS_FILE": "rel/secrets"}
            self.assertEqual(resolve_secrets_path(env), root / "home" / "rel" / "secrets")
            env["TG_BRIDGE_SECRETS_FILE"] = "~/sec-file"
            self.assertEqual(resolve_secrets_path(env), root / "home" / "sec-file")
            env = {"HOME": str(root), "TG_BRIDGE_ENV_FILE": str(root / "cfg" / "env")}
            self.assertEqual(resolve_secrets_path(env), root / "cfg" / "secrets")
            self.assertEqual(resolve_env_file(env), root / "cfg" / "env")
            bare = {"HOME": str(root / "home")}
            self.assertEqual(resolve_secrets_path(bare), root / "home" / ".config" / "tg-bridge" / "secrets")
            self.assertEqual(resolve_env_file(bare), root / "home" / ".config" / "tg-bridge" / "env")


class SecretsFileTests(SyncBase):
    def setUp(self):
        super().setUp()
        self.assertTrue(TOKEN_RE.match(OTHER_TOKEN))
        self.assertNotEqual(OTHER_TOKEN, TOKEN)

    def _secrets(self) -> Path:
        return Path(self.env["TG_BRIDGE_ENV_FILE"]).parent / "secrets"

    def _parsed(self, path: Path) -> dict[str, str]:
        return parse_env_file(path.read_text(encoding="utf-8"))

    def _assert_private(self, path: Path) -> None:
        self.assertTrue(path.is_file())
        self.assertFalse(path.is_symlink())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        for entry in path.parent.iterdir():
            self.assertFalse(entry.name.startswith(".secrets."), entry.name)
            if entry.is_file() and not entry.is_symlink():
                self.assertEqual(stat.S_IMODE(entry.stat().st_mode) & 0o077, 0, entry.name)

    def test_file_source_is_not_copied(self):
        cfg = load_config(need_routine=True, environ=self.env)
        self.assertEqual(cfg.secret_sources["TG_BOT_TOKEN"], "file")
        self.assertEqual(cfg.secret_sources["ROUTINE_KEY"], "file")
        self.assertFalse(self._secrets().exists())

    def test_env_wins_and_refreshes_when_the_file_differs(self):
        env = _indirect(self.env)
        env["TG_BOT_TOKEN"] = TOKEN
        env["TGGROK_ROUTINE_KEY"] = ROUTINE_KEY
        _write_private(self._secrets(), "\n".join([
            f"TG_BOT_TOKEN={OTHER_TOKEN}",
            f"TGGROK_ROUTINE_KEY={OTHER_KEY}",
            f"{EXTRA_KEY}={EXTRA_VALUE}",
        ]) + "\n")
        os.chmod(Path(env["TG_BRIDGE_ENV_FILE"]).parent, 0o755)
        seen = []
        real_replace = os.replace

        def checking_replace(src, dst):
            self.assertEqual(Path(src).parent, Path(dst).parent)
            self.assertEqual(stat.S_IMODE(os.stat(src).st_mode) & 0o077, 0)
            seen.append(Path(dst).name)
            return real_replace(src, dst)

        with mock.patch("tgbridge.secretsfile.os.replace", checking_replace):
            cfg = load_config(need_routine=True, environ=env)
        self.assertEqual(cfg.token, TOKEN)
        self.assertEqual(cfg.routine_key, ROUTINE_KEY)
        self.assertEqual(cfg.secret_sources["TG_BOT_TOKEN"], "env:TG_BOT_TOKEN")
        self.assertEqual(cfg.secret_sources["ROUTINE_KEY"], "env:TGGROK_ROUTINE_KEY")
        data = self._parsed(self._secrets())
        self.assertEqual(data["TG_BOT_TOKEN"], TOKEN)
        self.assertEqual(data["TGGROK_ROUTINE_KEY"], ROUTINE_KEY)
        self.assertEqual(data[EXTRA_KEY], EXTRA_VALUE)
        self.assertNotIn(OTHER_TOKEN, data.values())
        self.assertNotIn(OTHER_KEY, data.values())
        self.assertTrue(seen)
        self._assert_private(self._secrets())
        self.assertTrue(str(self._secrets()).startswith(str(self.tmp)))

    def test_same_env_value_does_not_rewrite(self):
        env = _indirect(self.env)
        env["TG_BOT_TOKEN"] = TOKEN
        env["TGGROK_ROUTINE_KEY"] = ROUTINE_KEY
        text = "\n".join([
            "# keep-me",
            f"TG_BOT_TOKEN={TOKEN}",
            f"TGGROK_ROUTINE_KEY={ROUTINE_KEY}",
        ]) + "\n"
        _write_private(self._secrets(), text)
        cfg = load_config(need_routine=True, environ=env)
        self.assertEqual(cfg.secret_sources["TG_BOT_TOKEN"], "env:TG_BOT_TOKEN")
        self.assertEqual(self._secrets().read_text(encoding="utf-8"), text)

    def test_file_fallback_when_referenced_env_is_missing(self):
        env = _indirect(self.env)
        env.pop("TG_BOT_TOKEN", None)
        env["TG_BOT_TOKEN"] = ""
        _write_private(self._secrets(), "\n".join([
            "# keep-me",
            f"TG_BOT_TOKEN={TOKEN}",
            f"TGGROK_ROUTINE_KEY={ROUTINE_KEY}",
        ]) + "\n")
        cfg = load_config(need_routine=True, environ=env)
        self.assertEqual(cfg.token, TOKEN)
        self.assertEqual(cfg.routine_key, ROUTINE_KEY)
        self.assertEqual(cfg.secret_sources["TG_BOT_TOKEN"], "secrets-file:TG_BOT_TOKEN")
        self.assertEqual(cfg.secret_sources["ROUTINE_KEY"], "secrets-file:TGGROK_ROUTINE_KEY")
        self.assertIn("# keep-me", self._secrets().read_text(encoding="utf-8"))

    def test_canonical_name_fallback_without_indirection(self):
        _rewrite_env(self.env, ("TG_BOT_TOKEN=",), [])
        _write_private(self._secrets(), f"TG_BOT_TOKEN={TOKEN}\n")
        cfg = load_config(need_routine=True, environ=self.env)
        self.assertEqual(cfg.token, TOKEN)
        self.assertEqual(cfg.secret_sources["TG_BOT_TOKEN"], "secrets-file:TG_BOT_TOKEN")
        self.assertEqual(cfg.secret_sources["ROUTINE_KEY"], "file")

    def test_neither_env_nor_file_raises_without_the_value(self):
        env = _indirect(self.env)
        env["ROUTINE_KEY"] = OTHER_KEY  # generic name must be ignored
        with self.assertRaises(ConfigError) as caught:
            load_config(need_routine=True, environ=env)
        text = str(caught.exception)
        self.assertIn("TG_BOT_TOKEN", text)
        self.assertIn("bin/tg-secrets save", text)
        self.assertIn(str(self._secrets()), text)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(OTHER_TOKEN, text)
        self.assertNotIn(ROUTINE_KEY, text)
        self.assertNotIn(OTHER_KEY, text)
        self.assertFalse(self._secrets().exists())

    def test_open_permissions_are_refused(self):
        env = _indirect(self.env)
        env["TG_BOT_TOKEN"] = TOKEN
        env["TGGROK_ROUTINE_KEY"] = ROUTINE_KEY
        _write_private(self._secrets(), f"TG_BOT_TOKEN={OTHER_TOKEN}\nTGGROK_ROUTINE_KEY={OTHER_KEY}\n", 0o644)
        with self.assertRaises(ConfigError) as caught:
            load_config(need_routine=True, environ=env)
        text = str(caught.exception)
        self.assertIn("chmod 600", text)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(OTHER_TOKEN, text)
        self.assertNotIn(ROUTINE_KEY, text)
        self.assertNotIn(OTHER_KEY, text)
        self.assertEqual(stat.S_IMODE(self._secrets().stat().st_mode), 0o644)
        self.assertEqual(self._parsed(self._secrets())["TG_BOT_TOKEN"], OTHER_TOKEN)

    def test_symlink_is_refused(self):
        env = _indirect(self.env)
        env["TG_BOT_TOKEN"] = TOKEN
        target = self.tmp / "cfg" / "secret-target"
        _write_private(target, f"TG_BOT_TOKEN={TOKEN}\n")
        os.symlink(target, self._secrets())
        with self.assertRaises(ConfigError) as caught:
            load_config(need_routine=True, environ=env)
        text = str(caught.exception)
        self.assertIn("symlink", text)
        self.assertNotIn(TOKEN, text)
        self.assertTrue(self._secrets().is_symlink())

    def test_indirection_does_not_store_the_generic_key(self):
        env = _indirect(self.env)
        env["TG_BOT_TOKEN"] = TOKEN
        env["ROUTINE_KEY"] = OTHER_KEY
        env["TGGROK_ROUTINE_KEY"] = ROUTINE_KEY
        cfg = load_config(need_routine=True, environ=env)
        self.assertEqual(cfg.routine_key, ROUTINE_KEY)
        self.assertEqual(cfg.secret_sources["ROUTINE_KEY"], "env:TGGROK_ROUTINE_KEY")
        data = self._parsed(self._secrets())
        self.assertEqual(data.get("TGGROK_ROUTINE_KEY"), ROUTINE_KEY)
        self.assertNotIn("ROUTINE_KEY", data)
        raw = self._secrets().read_text(encoding="utf-8")
        self.assertNotIn(OTHER_KEY, raw)

    def test_refresh_failure_still_returns_the_env_value(self):
        env = _indirect(self.env)
        env["TG_BOT_TOKEN"] = TOKEN
        env["TGGROK_ROUTINE_KEY"] = ROUTINE_KEY
        blocker = self.tmp / "not-a-directory"
        _write_private(blocker, "nope\n")
        env["TG_BRIDGE_SECRETS_FILE"] = str(blocker / "secrets")
        cfg = load_config(need_routine=True, environ=env)
        self.assertEqual(cfg.token, TOKEN)
        self.assertEqual(cfg.secret_sources["TG_BOT_TOKEN"], "env:TG_BOT_TOKEN")
        self.assertFalse((blocker / "secrets").exists())
        self.assertFalse(self._secrets().exists())
        self.assertEqual(blocker.read_text(encoding="utf-8"), "nope\n")

    def test_refresh_stays_under_the_temp_home(self):
        env = _indirect(self.env)
        home = self.tmp / "home"
        work = self.tmp / "work"
        home.mkdir(mode=0o700)
        work.mkdir(mode=0o700)
        env["HOME"] = str(home)
        env["TG_BRIDGE_SECRETS_FILE"] = "rel/secrets"
        env["TG_BOT_TOKEN"] = TOKEN
        env["TGGROK_ROUTINE_KEY"] = ROUTINE_KEY
        previous = os.getcwd()
        try:
            os.chdir(work)
            with mock.patch("os.path.expanduser", side_effect=AssertionError("expanduser")), \
                    mock.patch("pathlib.Path.expanduser", side_effect=AssertionError("expanduser")), \
                    mock.patch("pathlib.Path.home", side_effect=AssertionError("home")):
                cfg = load_config(need_routine=True, environ=env)
        finally:
            os.chdir(previous)
        self.assertEqual(cfg.token, TOKEN)
        stored = home / "rel" / "secrets"
        self.assertTrue(stored.is_file())
        self.assertFalse((work / "rel").exists())
        self.assertFalse(self._secrets().exists())
        self._assert_private(stored)
        self.assertEqual(self._parsed(stored)["TG_BOT_TOKEN"], TOKEN)

    def test_save_prints_names_only_and_sets_modes(self):
        env = _indirect(self.env)
        env_path = Path(env["TG_BRIDGE_ENV_FILE"])
        body = env_path.read_text(encoding="utf-8")
        if not body.endswith("\n"):
            body += "\n"
        _write_private(env_path, body + "FOO_ENV=FOO_TOKEN_NAME\n")
        env["TG_BOT_TOKEN"] = TOKEN
        env["TGGROK_ROUTINE_KEY"] = ROUTINE_KEY
        env["FOO_TOKEN_NAME"] = FOO_VALUE
        os.chmod(Path(env["TG_BRIDGE_ENV_FILE"]).parent, 0o755)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = secrets_main(["save"], environ=env)
        text = out.getvalue() + err.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("saved: TG_BOT_TOKEN", text)
        self.assertIn("saved: TGGROK_ROUTINE_KEY", text)
        self.assertIn("saved: FOO_TOKEN_NAME", text)
        for secret in (TOKEN, OTHER_TOKEN, ROUTINE_KEY, OTHER_KEY, FOO_VALUE):
            self.assertNotIn(secret, text)
        data = self._parsed(self._secrets())
        self.assertEqual(data["TG_BOT_TOKEN"], TOKEN)
        self.assertEqual(data["TGGROK_ROUTINE_KEY"], ROUTINE_KEY)
        self.assertEqual(data["FOO_TOKEN_NAME"], FOO_VALUE)
        self._assert_private(self._secrets())

    def test_save_skips_empty_env_and_does_not_print_file_values(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = secrets_main(["save"], environ=dict(self.env))
        text = out.getvalue() + err.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("skipped (env empty): TG_BOT_TOKEN", text)
        self.assertIn("skipped (env empty): ROUTINE_KEY", text)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(ROUTINE_KEY, text)
        self.assertFalse(self._secrets().exists())

    def test_save_merges_existing_keys(self):
        env = _indirect(self.env)
        env["TG_BOT_TOKEN"] = TOKEN
        _write_private(self._secrets(), f"{EXTRA_KEY}={EXTRA_VALUE}\nTG_BOT_TOKEN={OTHER_TOKEN}\n")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = secrets_main(["save"], environ=env)
        text = out.getvalue() + err.getvalue()
        self.assertEqual(code, 0)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(OTHER_TOKEN, text)
        self.assertNotIn(EXTRA_VALUE, text)
        self.assertNotIn(ROUTINE_KEY, text)
        data = self._parsed(self._secrets())
        self.assertEqual(data["TG_BOT_TOKEN"], TOKEN)
        self.assertEqual(data[EXTRA_KEY], EXTRA_VALUE)
        self._assert_private(self._secrets())

    def test_save_refuses_insecure_file_without_printing_values(self):
        env = _indirect(self.env)
        env["TG_BOT_TOKEN"] = TOKEN
        _write_private(self._secrets(), f"TG_BOT_TOKEN={OTHER_TOKEN}\n", 0o644)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = secrets_main(["save"], environ=env)
        text = out.getvalue() + err.getvalue()
        self.assertEqual(code, 2)
        self.assertIn("chmod 600", text)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(OTHER_TOKEN, text)
        self.assertEqual(self._parsed(self._secrets())["TG_BOT_TOKEN"], OTHER_TOKEN)

    def test_status_is_names_only(self):
        env = _indirect(self.env)
        env["TG_BOT_TOKEN"] = TOKEN
        _write_private(self._secrets(), f"TGGROK_ROUTINE_KEY={ROUTINE_KEY}\n")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = secrets_main(["status"], environ=env)
        text = out.getvalue() + err.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("TG_BOT_TOKEN: env=yes file=no", text)
        self.assertIn("TGGROK_ROUTINE_KEY: env=no file=yes", text)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(ROUTINE_KEY, text)
        self.assertNotIn("симв", text)

    def test_health_text_and_json_omit_fixture_values(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            health_main(["--json"], environ=self.env)
        blob = out.getvalue() + err.getvalue()
        self.assertNotIn(TOKEN, blob)
        self.assertNotIn(ROUTINE_KEY, blob)
        self.assertIn("Токен бота:", blob)
        self.assertIn("file", blob)
        text_out, text_err = io.StringIO(), io.StringIO()
        with redirect_stdout(text_out), redirect_stderr(text_err):
            health_main([], environ=self.env)
        rendered = text_out.getvalue() + text_err.getvalue()
        self.assertNotIn(TOKEN, rendered)
        self.assertNotIn(ROUTINE_KEY, rendered)
        self.assertIn("Токен бота:", rendered)

    def test_health_fallback_names_the_secrets_file(self):
        env = _indirect(self.env)
        _write_private(self._secrets(), f"TG_BOT_TOKEN={TOKEN}\nTGGROK_ROUTINE_KEY={ROUTINE_KEY}\n")
        res = run_checks(offline=True, environ=env)
        blob = "\n".join(line for _, line in res)
        self.assertNotIn(TOKEN, blob)
        self.assertNotIn(ROUTINE_KEY, blob)
        self.assertTrue(any("fallback" in line and "secrets-file:TG_BOT_TOKEN" in line for _, line in res))
        self.assertTrue(any("файл секретов" in line for _, line in res))
        out = io.StringIO()
        with redirect_stdout(out):
            health_main(["--offline", "--json"], environ=env)
        self.assertNotIn(TOKEN, out.getvalue())
        self.assertNotIn(ROUTINE_KEY, out.getvalue())
        self.assertIn("secrets-file:TG_BOT_TOKEN", out.getvalue())

    def test_health_missing_token_stays_failed_and_reports_mode(self):
        env = _indirect(self.env)
        res = run_checks(offline=True, environ=env)
        blob = "\n".join(line for _, line in res)
        self.assertFalse(res[0][0])
        self.assertIn("bin/tg-secrets save", blob)
        self.assertIn("bin/tg-mode serverless", blob)
        self.assertNotIn(TOKEN, blob)
        self.assertNotIn(ROUTINE_KEY, blob)
        self.assertNotIn(OTHER_KEY, blob)
        out = io.StringIO()
        with redirect_stdout(out):
            code = health_main(["--offline"], environ=env)
        rendered = out.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("❌", rendered)
        self.assertNotIn(TOKEN, rendered)
        self.assertIn("bin/tg-secrets save", rendered)

    def test_health_missing_token_still_reports_serverless_mode(self):
        env = _indirect(self.env)
        state = self.tmp / "state"
        state.mkdir(mode=0o700, exist_ok=True)
        _write_private(state / "mode", "serverless\n")
        res = run_checks(offline=True, environ=env)
        blob = "\n".join(line for _, line in res)
        self.assertFalse(res[0][0])
        self.assertIn("Telegram Serverless", blob)
        self.assertNotIn("bin/tg-mode serverless", blob)
        self.assertNotIn(TOKEN, blob)
        self.assertIn("bin/tg-secrets save", blob)

    def test_mode_status_mentions_serverless_when_polling(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = mode_main(["status"], environ=self.env)
        text = out.getvalue() + err.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("polling", out.getvalue())
        self.assertIn("bin/tg-mode serverless", text)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(ROUTINE_KEY, text)

    def test_mode_status_serverless_has_no_switch_hint(self):
        state = self.tmp / "state"
        state.mkdir(mode=0o700, exist_ok=True)
        _write_private(state / "mode", "serverless\n")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = mode_main(["status"], environ=self.env)
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), "serverless")
        self.assertNotIn(TOKEN, out.getvalue() + err.getvalue())

    def test_mode_config_error_suggests_save(self):
        env = _indirect(self.env)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = mode_main(["status"], environ=env)
        text = out.getvalue() + err.getvalue()
        self.assertEqual(code, 2)
        self.assertIn("bin/tg-secrets save", text)
        self.assertIn("bin/tg-health", text)
        self.assertIn("bin/tg-mode serverless", text)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(ROUTINE_KEY, text)
        self.assertNotIn(OTHER_KEY, text)

    def test_wrapper_points_at_the_module(self):
        path = Path(__file__).resolve().parent.parent / "bin" / "tg-secrets"
        text = path.read_text(encoding="utf-8")
        self.assertIn("-m tgbridge.secretscli", text)
        self.assertNotIn(TOKEN, text)
        self.assertTrue(os.access(path, os.X_OK))


if __name__ == "__main__":
    unittest.main()
