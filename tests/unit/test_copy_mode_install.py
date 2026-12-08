"""The post action that installs linux-terminal-copy-mode at its pinned commit.

The upstream repository is a local fixture: a git repository whose
``install.sh`` records how it was called and creates what the real one
creates. Real git and a real shell run it; nothing leaves the temporary
directory and nothing is fetched.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from installer import phases  # noqa: E402
from installer.platform import Target  # noqa: E402
from installer.runner import Runner  # noqa: E402

RUN_ID = "20260101T000000Z-0123abcd"

INSTALL_SH = """#!/bin/sh
printf '%s\\n' "$*" >> "$HOME/calls"
relay=yes
for arg in "$@"; do
  [ "$arg" = --no-relay ] && relay=no
done
mkdir -p "$XDG_DATA_HOME/linux-terminal-copy-mode/tmux"
echo "# VERSION" > "$XDG_DATA_HOME/linux-terminal-copy-mode/tmux/copy-mode.conf"
if [ "$relay" = yes ]; then
  command -v cargo >/dev/null || { echo "cargo is not in PATH" >&2; exit 4; }
  mkdir -p "$HOME/.local/bin"
  printf '#!/bin/sh\\necho VERSION\\n' > "$HOME/.local/bin/copymode"
  chmod +x "$HOME/.local/bin/copymode"
fi
if [ -e "$HOME/fail" ]; then
  echo "the build broke" >&2
  exit 3
fi
"""


class GitRunner(Runner):
    """The real runner with an isolated git configuration and a scripted
    answer to "is cargo installed"."""

    def __init__(self, git_env: dict[str, str], cargo: str | None):
        self.git_env = git_env
        self.cargo = cargo

    def run(self, argv, *, timeout, check=True, env=None, input=None, cwd=None,
            read_only=False):
        merged = dict(os.environ if env is None else env)
        if Path(str(argv[0])).name == "git":
            merged.update(self.git_env)
        return super().run(argv, timeout=timeout, check=check, env=merged, input=input,
                           cwd=cwd, read_only=read_only)

    def which(self, name):
        if name == "cargo":
            return self.cargo
        return super().which(name)


class CopyModeInstallTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pdf-copy-mode-")
        root = Path(self._tmp.name)
        self.home = root / "home"
        self.home.mkdir()
        self.target = Target(uid=os.getuid(), gid=os.getgid(), username="fixture",
                             home=self.home, data_home=self.home / ".local/share",
                             state_home=self.home / ".local/state",
                             config_home=self.home / ".config",
                             cache_home=self.home / ".cache")
        (root / "githome").mkdir()
        (root / "gitconfig").write_text(
            "[user]\n\tname = Fixture\n\temail = fixture@example.invalid\n"
            "[init]\n\tdefaultBranch = main\n[advice]\n\tdetachedHead = false\n"
            "[protocol \"file\"]\n\tallow = always\n")
        self.git_env = {"HOME": str(root / "githome"),
                        "GIT_CONFIG_GLOBAL": str(root / "gitconfig"),
                        "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
        self.upstream = root / "upstream"
        self.git("init", "--quiet", str(self.upstream))
        self.first = self.release("1")
        self.repo = root / "dotfiles"
        (self.repo / "manifests").mkdir(parents=True)
        self.pin(self.first)
        # A cargo that exists, for the fixture's `command -v cargo`.
        self.cargo_dir = root / "cargo-bin"
        self.cargo_dir.mkdir()
        cargo = self.cargo_dir / "cargo"
        cargo.write_text("#!/bin/sh\nexit 0\n")
        cargo.chmod(0o755)
        self.cargo = str(cargo)

    def tearDown(self):
        self._tmp.cleanup()

    def git(self, *args) -> str:
        env = {**os.environ, **self.git_env}
        return subprocess.run(["git", *args], env=env, check=True, capture_output=True,
                              timeout=60).stdout.decode().strip()

    def release(self, version: str) -> str:
        script = self.upstream / "install.sh"
        script.write_text(INSTALL_SH.replace("VERSION", version))
        self.git("-C", str(self.upstream), "add", "-A")
        self.git("-C", str(self.upstream), "commit", "--quiet", "-m", f"release {version}")
        return self.git("-C", str(self.upstream), "rev-parse", "HEAD")

    def pin(self, commit: str, url: str | None = None):
        (self.repo / "manifests" / "copy-mode.json").write_text(json.dumps({
            "schema": 1, "name": "linux-terminal-copy-mode",
            "url": url or str(self.upstream), "commit": commit}))

    def install(self, *, cargo: bool = True, system: str = "linux"):
        runner = GitRunner(self.git_env, self.cargo if cargo else None)
        return phases.install_copy_mode(self.target, runner, self.repo, RUN_ID,
                                        system=system)

    def calls(self) -> list[str]:
        path = self.home / "calls"
        return path.read_text().splitlines() if path.exists() else []

    @property
    def data(self) -> Path:
        return self.target.data_home / "linux-terminal-copy-mode"

    @property
    def relay(self) -> Path:
        return self.home / ".local/bin/copymode"

    def test_without_a_manifest_nothing_is_done(self):
        (self.repo / "manifests" / "copy-mode.json").unlink()
        self.assertEqual(self.install(), ("SKIPPED", ["copy-mode-manifest-absent"], {}))
        self.assertEqual(self.calls(), [])

    def test_a_malformed_manifest_is_refused(self):
        for bad in ({"schema": 2, "url": "u", "commit": "0" * 40},
                    {"schema": 1, "url": "", "commit": "0" * 40},
                    {"schema": 1, "url": "u", "commit": "abc"}):
            (self.repo / "manifests" / "copy-mode.json").write_text(json.dumps(bad))
            with self.assertRaises(ValueError):
                self.install()
        result = phases.post_install_phase(
            self.target, GitRunner(self.git_env, None), repo_root=self.repo, run_id=RUN_ID,
            systemd_units_applied=False, skip_zplug=True, skip_vimplug=True)
        self.assertEqual(result.status, "FAIL")
        self.assertTrue(any(r.startswith("copy-mode:") for r in result.reasons), result.reasons)

    def test_installs_the_pinned_commit_with_the_relay(self):
        status, reasons, details = self.install()
        self.assertEqual((status, reasons), ("PASS", []))
        self.assertEqual(details, {"relay": True, "state": "installed"})
        # The start-up files of this repository source the installed files
        # themselves, so the upstream installer leaves them alone.
        self.assertEqual(self.calls(), ["--no-shell --no-tmux"])
        src = self.target.data_home / "linux-terminal-copy-mode.src"
        self.assertEqual(self.git("-C", str(src), "rev-parse", "HEAD"), self.first)
        self.assertTrue(os.access(self.relay, os.X_OK))
        self.assertEqual((self.data / "tmux/copy-mode.conf").read_text(), "# 1\n")
        self.assertEqual((self.data / ".installed").read_text(), f"{self.first} relay\n")

    def test_a_second_run_does_nothing(self):
        self.install()
        self.assertEqual(self.install(), ("PASS", [], {"state": "at-pin", "relay": True}))
        self.assertEqual(len(self.calls()), 1)

    def test_a_new_pin_replaces_the_installed_copy(self):
        self.install()
        second = self.release("2")
        self.pin(second)
        status, _, details = self.install()
        self.assertEqual((status, details["state"]), ("PASS", "installed"))
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual((self.data / "tmux/copy-mode.conf").read_text(), "# 2\n")
        src = self.target.data_home / "linux-terminal-copy-mode.src"
        self.assertEqual(self.git("-C", str(src), "rev-parse", "HEAD"), second)
        # The checkout it replaces is kept with the run's backups.
        backup = self.target.state_root / "backups" / "copy-mode" / RUN_ID
        self.assertEqual(self.git("-C", str(backup), "rev-parse", "HEAD"), self.first)

    def test_without_cargo_only_the_files_are_installed_and_it_says_so(self):
        status, reasons, details = self.install(cargo=False)
        self.assertEqual(status, "PASS")
        self.assertEqual(len(reasons), 1)
        self.assertIn("cargo is not installed", reasons[0])
        self.assertEqual(details, {"relay": False, "state": "installed"})
        self.assertEqual(self.calls(), ["--no-shell --no-tmux --no-relay"])
        self.assertFalse(self.relay.exists())
        self.assertTrue((self.data / "tmux/copy-mode.conf").is_file())
        # Still said on the next run, and once cargo is there the relay
        # is built.
        status, reasons, details = self.install(cargo=False)
        self.assertEqual((status, len(reasons), details["state"]), ("PASS", 1, "at-pin"))
        self.assertEqual(len(self.calls()), 1)
        status, reasons, details = self.install()
        self.assertEqual((status, reasons, details), ("PASS", [], {"relay": True,
                                                              "state": "installed"}))
        self.assertTrue(os.access(self.relay, os.X_OK))

    def test_cargo_under_the_home_directory_is_found_and_put_on_the_path(self):
        local = self.home / ".cargo" / "bin"
        local.mkdir(parents=True)
        (local / "cargo").write_text("#!/bin/sh\nexit 0\n")
        (local / "cargo").chmod(0o755)
        status, reasons, details = self.install(cargo=False)
        self.assertEqual((status, reasons, details["relay"]), ("PASS", [], True))
        self.assertTrue(os.access(self.relay, os.X_OK))

    def test_macos_gets_the_files_only_and_no_complaint(self):
        status, reasons, details = self.install(system="darwin")
        self.assertEqual((status, reasons, details), ("PASS", [], {"relay": False,
                                                              "state": "installed"}))
        self.assertEqual(self.calls(), ["--no-shell --no-tmux --no-relay"])

    def test_a_failing_installer_fails_the_step_and_is_run_again(self):
        (self.home / "fail").write_text("")
        status, reasons, _ = self.install()
        self.assertEqual(status, "FAIL")
        self.assertIn("install.sh failed (3)", reasons[0])
        self.assertIn("the build broke", reasons[0])
        self.assertFalse((self.data / ".installed").exists())
        (self.home / "fail").unlink()
        self.assertEqual(self.install()[0], "PASS")
        self.assertEqual(len(self.calls()), 2)

    def test_a_missing_relay_is_installed_again(self):
        self.install()
        self.relay.unlink()
        status, _, details = self.install()
        self.assertEqual((status, details["state"]), ("PASS", "installed"))
        self.assertTrue(os.access(self.relay, os.X_OK))

    def test_a_commit_that_cannot_be_fetched_fails_the_step(self):
        self.pin("f" * 40)
        status, reasons, _ = self.install()
        self.assertEqual(status, "FAIL")
        self.assertTrue(reasons[0].startswith("copy-mode:"), reasons)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.target.data_home / "linux-terminal-copy-mode.src").exists())


class PinnedManifestTests(unittest.TestCase):
    def test_the_manifest_in_the_repository_is_well_formed(self):
        spec = phases.load_copy_mode(REPO_ROOT)
        self.assertIsNotNone(spec)
        self.assertEqual(spec["name"], phases.COPY_MODE_NAME)
        self.assertTrue(spec["url"].startswith("https://github.com/"))

    def test_the_start_up_files_use_the_installed_copy(self):
        # The files that source the installed copy name the directory the
        # step installs into, and nothing refers to a vendored copy.
        for rel in ("zsh/zshenv", "bashrc", "tmux/tmux.conf", "config/wezterm/wezterm.lua"):
            text = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("/linux-terminal-copy-mode", text, rel)
            self.assertNotIn("vendor/linux-terminal-copy-mode", text, rel)
        self.assertNotIn("linux-terminal-copy-mode",
                         (REPO_ROOT / ".gitmodules").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
