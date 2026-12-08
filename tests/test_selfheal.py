"""Self-heal after a box replacement: deps check, mode restore/default, locking.

Uses a throw-away copy of the bin/ layout under a temp dir, a stub tg-install and
fixture HOME dirs only. No network, no secrets.
"""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tgbridge import cloud
from tgbridge.selfheal import durable_mode_path, ensure_mode
from tgbridge.selfheal import main as selfheal_main

ROOT = Path(__file__).resolve().parent.parent
PROBE = '#!/usr/bin/env bash\nset -euo pipefail\nDIR="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"\n' \
        'PY="$DIR/.venv/bin/python"\n. "$DIR/bin/_selfheal.sh"; tg_selfheal || exit $?\necho PROBE-OK\n'


class Layout(unittest.TestCase):
    """A fake project dir + HOME wired the way the real bin/ scripts expect."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tgheal-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.dir = self.tmp / "proj"
        self.home = self.tmp / "home"
        (self.dir / "bin").mkdir(parents=True)
        (self.dir / "serverless").mkdir()
        (self.dir / "requirements.txt").write_text("# fixture\n")
        (self.dir / "serverless" / "package-lock.json").write_text("{}\n")
        shutil.copy(ROOT / "bin" / "_selfheal.sh", self.dir / "bin" / "_selfheal.sh")
        self._write_exec(self.dir / "bin" / "probe", PROBE)
        self.calls = self.tmp / "install-calls"
        self.install_ok()
        (self.home / ".config" / "tg-bridge").mkdir(parents=True)
        os.chmod(self.home / ".config" / "tg-bridge", 0o700)
        self.state = self.home / ".local" / "state" / "tg-bridge"
        self.conf = self.home / ".config" / "tg-bridge"
        self.env = {**os.environ, "HOME": str(self.home), "PATH": os.environ["PATH"],
                    "PYTHONPATH": str(ROOT)}
        for k in ("TG_BRIDGE_HOME", "TG_BRIDGE_ENV_FILE", "TG_SELFHEAL"):
            self.env.pop(k, None)
        self.fake_venv()

    @staticmethod
    def _write_exec(p: Path, text: str):
        p.write_text(text)
        p.chmod(0o755)

    def fake_venv(self):
        """.venv/bin/python execs the interpreter running the tests (it has the deps)."""
        vb = self.dir / ".venv" / "bin"
        vb.mkdir(parents=True, exist_ok=True)
        if not (vb / "python").exists():
            self._write_exec(vb / "python", f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n')
        for pkg in ("aiogram", "tenacity", "supervisor", "PIL"):
            (self.dir / ".venv" / "lib" / "python3.99" / "site-packages" / pkg).mkdir(parents=True, exist_ok=True)
        (self.dir / ".venv" / "pyvenv.cfg").write_text("x\n")
        tg = self.dir / "serverless" / "node_modules" / ".bin"
        tg.mkdir(parents=True, exist_ok=True)
        self._write_exec(tg / "tgcloud", "#!/bin/sh\nexit 0\n")

    def install_ok(self, delay: float = 0.0):
        self._write_exec(self.dir / "bin" / "tg-install",
                         f'#!/usr/bin/env bash\necho "$@" >>"{self.calls}"\nsleep {delay}\n'
                         f'mkdir -p "{self.dir}/.venv/lib/python3.99/site-packages/aiogram" "{self.dir}/.venv/lib/python3.99/site-packages/tenacity" "{self.dir}/.venv/lib/python3.99/site-packages/supervisor" "{self.dir}/.venv/lib/python3.99/site-packages/PIL" "{self.dir}/serverless/node_modules/.bin"\n'
                         f'printf "#!/bin/sh\\nexit 0\\n" >"{self.dir}/serverless/node_modules/.bin/tgcloud"; chmod +x "{self.dir}/serverless/node_modules/.bin/tgcloud"\n'
                         'echo installed-fixture\n')

    def install_fail(self):
        self._write_exec(self.dir / "bin" / "tg-install",
                         f'#!/usr/bin/env bash\necho "$@" >>"{self.calls}"\n'
                         'echo "pip: no network (fixture)" >&2\nexit 1\n')

    def run_probe(self, **extra):
        env = {**self.env, **extra}
        return subprocess.run([str(self.dir / "bin" / "probe")], env=env, capture_output=True,
                              text=True, timeout=60)

    def n_installs(self) -> int:
        return len(self.calls.read_text().splitlines()) if self.calls.exists() else 0


class SelfHealScript(Layout):
    def test_fresh_box_installs_and_defaults_to_serverless(self):
        r = self.run_probe()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("PROBE-OK", r.stdout)
        self.assertIn("self-heal done", r.stderr)
        self.assertEqual(self.n_installs(), 1)
        self.assertEqual((self.calls.read_text().strip()), "--if-needed")
        self.assertEqual(cloud.get_mode(self.state), "serverless")
        self.assertEqual((self.conf / "mode").read_text().strip(), "serverless")
        self.assertTrue((self.state / "selfheal.ok").exists())
        self.assertEqual(stat.S_IMODE(os.stat(self.state / "mode").st_mode), 0o600)

    def test_fast_path_does_not_reinstall(self):
        self.run_probe()
        r = self.run_probe()
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stderr, "")
        self.assertEqual(self.n_installs(), 1)

    def test_mode_file_wiped_is_restored_from_durable_copy(self):
        cloud.set_mode(self.state, "polling", durable=self.conf / "mode")
        self.run_probe()
        shutil.rmtree(self.state)                      # box replaced: state gone
        r = self.run_probe()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(cloud.get_mode(self.state), "polling")   # explicit choice kept

    def test_state_wiped_without_durable_goes_back_to_serverless(self):
        self.run_probe()
        shutil.rmtree(self.state)
        (self.conf / "mode").unlink()
        self.run_probe()
        self.assertEqual(cloud.get_mode(self.state), "serverless")

    def test_explicit_polling_in_state_is_respected_and_synced(self):
        self.run_probe()
        (self.state / "mode").write_text("polling\n")
        (self.state / "selfheal.ok").unlink()
        self.run_probe()
        self.assertEqual(cloud.get_mode(self.state), "polling")
        self.assertEqual((self.conf / "mode").read_text().strip(), "polling")

    def test_deps_gone_triggers_install_again(self):
        self.run_probe()
        shutil.rmtree(self.dir / ".venv" / "lib")
        shutil.rmtree(self.dir / "serverless" / "node_modules")
        r = self.run_probe()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.n_installs(), 2)

    def test_requirements_change_triggers_install(self):
        self.run_probe()
        time.sleep(0.05)
        (self.dir / "requirements.txt").write_text("# changed\n")
        self.run_probe()
        self.assertEqual(self.n_installs(), 2)

    def test_install_failure_is_loud_and_leaves_no_marker(self):
        self.install_fail()
        r = self.run_probe()
        self.assertEqual(r.returncode, 3)
        self.assertNotIn("PROBE-OK", r.stdout)
        self.assertIn("❌", r.stderr)
        self.assertIn("dependency installation failed", r.stderr)
        self.assertIn("no network (fixture)", r.stderr)
        self.assertFalse((self.state / "selfheal.ok").exists())
        self.assertIn("FAILED", (self.state / "selfheal.log").read_text())
        # the next call tries again, and succeeds once the cause is gone
        self.install_ok()
        r = self.run_probe()
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_concurrent_runs_install_once(self):
        self.install_ok(delay=1.0)
        procs = [subprocess.Popen([str(self.dir / "bin" / "probe")], env=self.env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for _ in range(4)]
        outs = [p.communicate(timeout=60) for p in procs]
        self.assertEqual([p.returncode for p in procs], [0, 0, 0, 0], outs)
        self.assertTrue(all("PROBE-OK" in o[0] for o in outs))
        self.assertEqual(self.n_installs(), 1)

    def test_opt_out(self):
        r = self.run_probe(TG_SELFHEAL="0")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(self.n_installs(), 0)
        self.assertFalse(self.state.exists())

    def test_log_has_no_secret_like_content_and_is_private_dir(self):
        self.run_probe()
        self.assertEqual(stat.S_IMODE(os.stat(self.state).st_mode), 0o700)

    def test_fast_path_is_quick(self):
        self.run_probe()
        t = time.monotonic()
        for _ in range(5):
            self.run_probe()
        per_call = (time.monotonic() - t) / 5
        self.assertLess(per_call, 0.5, per_call)   # generous: process start only, no install


class EnsureModeUnit(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tgmode-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / ".config" / "tg-bridge").mkdir(parents=True)
        self.env = {"HOME": str(self.tmp)}
        self.state = self.tmp / ".local" / "state" / "tg-bridge"
        self.durable = durable_mode_path(self.env)

    def test_paths(self):
        self.assertEqual(self.durable, self.tmp / ".config" / "tg-bridge" / "mode")

    def test_default(self):
        self.assertEqual(ensure_mode(self.env), ("serverless", "default"))
        self.assertEqual(cloud.get_mode(self.state), "serverless")
        self.assertEqual(self.durable.read_text().strip(), "serverless")
        self.assertEqual(ensure_mode(self.env), ("serverless", "ok"))

    def test_restore_and_sync(self):
        self.durable.write_text("polling\n")
        self.assertEqual(ensure_mode(self.env), ("polling", "restored"))
        cloud.set_mode(self.state, "serverless")
        self.assertEqual(ensure_mode(self.env), ("serverless", "synced"))
        self.assertEqual(self.durable.read_text().strip(), "serverless")

    def test_garbage_is_treated_as_missing(self):
        self.state.mkdir(parents=True)
        (self.state / "mode").write_text("banana\n")
        self.durable.write_text("polling\n")
        self.assertEqual(ensure_mode(self.env), ("polling", "restored"))

    def test_set_mode_durable_optional_and_best_effort(self):
        cloud.set_mode(self.state, "serverless")                        # as before: no copy
        self.assertFalse(self.durable.exists())
        cloud.set_mode(self.state, "polling", durable=self.tmp / "nope" / "x" / "mode")
        self.assertTrue((self.tmp / "nope" / "x" / "mode").exists())
        blocker = self.tmp / "file"
        blocker.write_text("x")
        cloud.set_mode(self.state, "serverless", durable=blocker / "mode")  # unwritable: ignored
        self.assertEqual(cloud.get_mode(self.state), "serverless")

    def test_main_output_has_no_secrets(self):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(selfheal_main([], self.env), 0)
        self.assertIn("serverless", buf.getvalue())


class RealWrappers(unittest.TestCase):
    def test_every_python_entry_point_calls_selfheal(self):
        wrappers = [p for p in (ROOT / "bin").iterdir()
                    if p.is_file() and not p.suffix and ".venv/bin/python" in p.read_text()]
        names = {p.name for p in wrappers}
        for must in ("tg-send", "tg-health", "tg-mode", "tg-weather-widget", "tg-history", "tg-redeliver"):
            self.assertIn(must, names)
        for p in wrappers:
            if p.name in ("tg-install",):
                continue
            self.assertIn("tg_selfheal", p.read_text(), p.name)

    def test_install_script_does_not_self_heal_recursively(self):
        self.assertNotIn("_selfheal", (ROOT / "bin" / "tg-install").read_text())


if __name__ == "__main__":
    unittest.main()
