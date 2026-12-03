"""Integration tests for tmux/tmux-agent-update and its statusbar wiring.

Each test runs a disposable tmux server on a socket inside a fresh /tmp
directory, started with ``-f /dev/null`` and an environment built from
scratch, so the caller's real server and config are never touched:
TMUX/TMUX_PANE never reach a child, every harness call passes ``-S``, and
kill-server is sent only to a socket inside the test's own directory.

Agent panes are faked with ``exec -a claude|codex sleep``: tmux names a pane
after argv[0] of its foreground process, and the text printed before the exec
stays on screen for the scanner to read.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
GATE = REPO_ROOT / "tmux/tmux-agent-update"
STATUSBAR = REPO_ROOT / "tmux/statusbar.tmux"
TMUX = shutil.which("tmux", path="/usr/bin:/bin")
BASH = shutil.which("bash", path="/usr/bin:/bin")

WORKING = "printf '✻ Pondering… (3s · esc to interrupt)\\n'; exec -a claude sleep 600"
IDLE = "printf '❯\\n'; exec -a claude sleep 600"
BLOCKED = "printf 'Allow command?\\n$ rm -rf build\\n[y/n] '; exec -a codex sleep 600"


@unittest.skipUnless(TMUX and BASH and shutil.which("python3"), "tmux, bash and python3 are required")
class AgentUpdateTests(unittest.TestCase):
    def setUp(self):
        # Short path: a unix socket path must fit in 107 bytes.
        self.root = Path(tempfile.mkdtemp(prefix="tau", dir="/tmp"))
        self.socket = self.root / "sock"
        self.runtime = self.root / "run"
        self.runtime.mkdir()
        self.env = {
            "HOME": str(self.root),
            "PATH": "/usr/bin:/bin",
            "SHELL": BASH,
            "LANG": "C.UTF-8",
            "TERM": "xterm-256color",
            "XDG_RUNTIME_DIR": str(self.runtime),
        }
        self.tmux("new-session", "-d", "-s", "t", "-x", "120", "-y", "30", WORKING, start=True)

    def tearDown(self):
        if self.socket.exists() and self.socket.parent == self.root:
            self.tmux("kill-server", check=False)
        shutil.rmtree(self.root, ignore_errors=True)

    def tmux(self, *args, check=True, start=False):
        argv = [TMUX, "-u", "-S", str(self.socket)]
        if start:
            argv += ["-f", "/dev/null"]
        done = subprocess.run(argv + list(args), env=self.env, capture_output=True,
                              text=True, timeout=20)
        if check and done.returncode != 0:
            self.fail(f"tmux {args} failed: {done.stderr}")
        return done.stdout.strip()

    def gate(self, *args, interval="0"):
        env = dict(self.env, TMUX=f"{self.socket},0,0", TMUX_AGENT_SCAN_INTERVAL=interval)
        return subprocess.run([str(GATE), *args], env=env, capture_output=True, text=True,
                              timeout=30)

    def wait_for_commands(self, expected: dict[str, str]):
        deadline = time.monotonic() + 10
        while True:
            current = {pane: self.tmux("display-message", "-p", "-t", pane,
                                       "#{pane_current_command}") for pane in expected}
            if current == expected:
                return
            if time.monotonic() > deadline:
                self.fail(f"panes did not start: {current}")
            time.sleep(0.1)

    def mark(self, window):
        return (self.tmux("show-options", "-wqv", "-t", window, "@agent_status_emoji"),
                self.tmux("show-options", "-wqv", "-t", window, "@agent_kind_color"))

    def build_windows(self):
        """t:0 Claude working, t:1 Claude idle + Codex blocked, t:2 no agent."""
        self.tmux("new-window", "-t", "t:1", IDLE)
        self.tmux("split-window", "-t", "t:1", BLOCKED)
        self.tmux("new-window", "-t", "t:2", "sleep 600")
        self.wait_for_commands({"t:0.0": "claude", "t:1.0": "claude", "t:1.1": "codex",
                                "t:2.0": "sleep"})
        # The pane names switch at exec, right after the printf; give the
        # screens a moment to settle.
        time.sleep(0.2)

    def test_marks_follow_the_most_urgent_agent_pane(self):
        self.build_windows()
        self.assertEqual(self.gate("-S", "t").returncode, 0)
        self.assertEqual(self.mark("t:0"), ("⏳", "#d97757"))
        self.assertEqual(self.mark("t:1"), ("🙋", "#10a37f"))
        self.assertEqual(self.mark("t:2"), ("", ""))

        self.tmux("kill-pane", "-t", "t:1.1")
        self.tmux("respawn-pane", "-k", "-t", "t:0.0", "sleep 600")
        self.wait_for_commands({"t:0.0": "sleep"})
        self.assertEqual(self.gate().returncode, 0)
        self.assertEqual(self.mark("t:1"), ("💤", "#d97757"))
        self.assertEqual(self.mark("t:0"), ("", ""))

    def test_scans_are_throttled_and_print_and_clear_work(self):
        self.build_windows()
        self.gate()
        self.tmux("kill-pane", "-t", "t:1.1")
        self.gate(interval="3")  # within the interval: no scan
        self.assertEqual(self.mark("t:1"), ("🙋", "#10a37f"))

        printed = self.gate("--print")
        self.assertEqual(printed.returncode, 0, printed.stderr)
        self.assertIn("t:0.0", printed.stdout)
        self.assertIn("working", printed.stdout)
        self.assertIn("2 agent panes in 2 of 3 windows", printed.stdout)
        self.assertEqual(self.mark("t:1"), ("🙋", "#10a37f"), "--print changes nothing")

        self.assertEqual(self.gate("--clear").returncode, 0)
        for window in ("t:0", "t:1", "t:2"):
            self.assertEqual(self.mark(window), ("", ""))
        states = list(self.runtime.glob("tmux-agent-update-*/*/stamp"))
        self.assertEqual(len(states), 1, "state lives under XDG_RUNTIME_DIR, per server")

    def test_statusbar_wires_the_scanner_and_can_be_turned_off(self):
        self.tmux("run-shell", str(STATUSBAR))
        status_right = self.tmux("show-options", "-gv", "status-right")
        self.assertIn(f"#({GATE} -S ", status_right)
        self.assertIn("@agent_kind_color", self.tmux("show-options", "-gv", "@status_window_color"))

        self.tmux("set-option", "-w", "-t", "t:0", "@agent_status_emoji", "⏳")
        self.tmux("set-option", "-g", "@agent_status", "off")
        self.tmux("run-shell", str(STATUSBAR))
        self.assertNotIn("tmux-agent-update", self.tmux("show-options", "-gv", "status-right"))
        self.assertEqual(self.tmux("show-options", "-gqv", "@agent_status_emoji"), "")
        self.assertEqual(self.mark("t:0"), ("", ""), "turning it off clears the marks")


if __name__ == "__main__":
    unittest.main()
