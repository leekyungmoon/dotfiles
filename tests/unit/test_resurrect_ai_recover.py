"""Unit tests for tmux/resurrect-ai-recover (evidence, parsing, pane checks)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import re
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "tmux/resurrect-ai-recover"


def load():
    loader = importlib.machinery.SourceFileLoader("resurrect_ai_recover", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    # The script has no .py suffix and lives in the installer-owned checkout:
    # load it without leaving a __pycache__ next to it.
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


MODULE = load()

A = "11111111-2222-4333-8444-555555555555"
B = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
C = "cccccccc-1111-4222-8333-444444444444"
D = "dddddddd-1111-4222-8333-444444444444"
CLAUDE = "/opt/ai/bin/claude"


def pane(window, full, command="node", directory="/work", session="work", index="1"):
    return "\t".join((
        "pane", session, str(window), "1", ":*", index, "title", f":{directory}",
        "1", command, f":{full}",
    )) + "\n"


def claude(conversation):
    return f"{CLAUDE} --resume {conversation}"


class Snapshots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.count = 0

    def snapshot(self, *lines):
        self.count += 1
        path = self.directory / f"tmux_resurrect_20260101T0000{self.count:02d}.txt"
        path.write_text("".join(lines) + "window\twork\t1\t:name\t1\t:*\tlayout\t:\n")
        return path


class CommandTests(unittest.TestCase):
    def test_only_what_the_save_hook_writes_is_a_resume_command(self):
        accepted = {
            f"codex resume {A}": ("codex", A),
            f"codex resume {A} --disable hooks": ("codex", A),
            claude(A): ("claude", A),
            f"{CLAUDE} --model 'opus[1m]' --effort max --name task-1 --resume {A.upper()}":
                ("claude", A),
            f"{CLAUDE} --name 'a b' --disallowedTools 'Bash(git push:*)' 'Read(~/.ssh/**)' "
            f"--resume {A}": ("claude", A),
            f"/usr/bin/env CLAUDE_CONFIG_DIR=/srv/claude-work {CLAUDE} --resume {A}":
                ("claude", A),
        }
        for command, expected in accepted.items():
            with self.subTest(command=command):
                self.assertEqual(MODULE.resume_command(command), expected)
        for command in (
            f"claude --resume {A}",                       # not an absolute launcher
            f"{CLAUDE} --resume {A}; touch PWNED",
            f"{CLAUDE} --dangerously-skip-permissions --resume {A}",
            f"{CLAUDE} --name $HOME --resume {A}",         # raw text a shell would expand
            f"{CLAUDE} --disallowedTools Bash(git push:*) --resume {A}",
            f"{CLAUDE} fix it --resume {A}",               # a prompt
            f"/usr/bin/env CLAUDE_CONFIG_DIR=work {CLAUDE} --resume {A}",
            f"/usr/bin/env PATH=/tmp {CLAUDE} --resume {A}",
            f"/usr/bin/env CLAUDE_CONFIG_DIR=/srv/claude-work",
            f"{CLAUDE} --resume not-an-id",
            f"/opt/ai/bin/other --resume {A}",
            f"codex resume {A} --yolo",
            "codex resume not-an-id",
            "codex --last",
            f"node /x/wrapper.js _run codex resume {A}",   # raw ps text
            f"{CLAUDE} --resume '{A}",                     # unbalanced quote
            "",
        ):
            with self.subTest(command=command):
                self.assertIsNone(MODULE.resume_command(command))

    def test_script_is_executable_and_names_no_home(self):
        self.assertTrue(SCRIPT.stat().st_mode & stat.S_IXUSR)
        self.assertNotRegex(SCRIPT.read_text(encoding="utf-8"), r"/home/[A-Za-z0-9_.-]+")


class EvidenceTests(Snapshots):
    def test_rows_carry_position_directory_and_command(self):
        path = self.snapshot(
            pane(3, claude(A), directory="/work/with\\ space dir", index="2"),
            pane(4, ""),
            pane(5, "tail -f log", command="tail"),
        )
        rows, running = MODULE.ai_rows(path)
        self.assertEqual(running, 1)
        self.assertEqual(rows, [{
            "session": "work", "window": "3", "pane": "2",
            "cwd": "/work/with space dir", "kind": "claude", "id": A,
            "command": claude(A), "evidence": path.name,
        }])

    def test_unfinished_save_is_recognised_by_its_raw_ai_command(self):
        path = self.snapshot(
            pane(1, claude(A)),
            pane(2, f"node /x/wrapper.js _run codex resume {B}"),
            pane(3, "", command="claude"),  # running, never proven: still finished
        )
        self.assertEqual(MODULE.ai_rows(path), (None, 3))
        finished = self.snapshot(pane(1, claude(A)), pane(3, "", command="claude"))
        self.assertEqual(len(MODULE.ai_rows(finished)[0]), 1)

    def test_one_session_per_pane_is_the_most_recently_recorded(self):
        old = {"session": "s", "window": "1", "pane": "1", "id": A, "evidence": "e1"}
        new = {"session": "s", "window": "1", "pane": "1", "id": B, "evidence": "e2"}
        other = {"session": "s", "window": "2", "pane": "1", "id": C, "evidence": "e1"}
        rows = MODULE.one_per_pane([old, new, other])
        self.assertNotIn("skip", new)
        self.assertNotIn("skip", other)
        self.assertIn(B[:8], old["skip"])
        self.assertEqual([row["id"] for row in rows], [A, B, C])

    def test_snapshot_restored_at_server_start_is_the_newest_finished_before_it(self):
        self.snapshot(pane(1, claude(A)))                                   # ...T000001
        wanted = self.snapshot(pane(1, claude(B)))                          # ...T000002
        self.snapshot(pane(1, f"claude --resume {C}", command="claude"))    # raw
        self.snapshot(pane(1, claude(D)))                                   # after start
        started = int(time.mktime(time.strptime("20260101T000004", "%Y%m%dT%H%M%S")))
        with mock.patch.object(MODULE, "tmux", return_value=f"{started}\n"):
            self.assertEqual(MODULE.restored_snapshot(self.directory), wanted)

    def test_snapshot_taken_during_a_shutdown_is_recognised(self):
        before = self.snapshot(pane(1, claude(A)), pane(2, claude(B)), pane(3, claude(C)))
        shutdown = self.snapshot(pane(1, ""), pane(2, ""), pane(3, ""))
        self.assertEqual(MODULE.taken_during_shutdown(shutdown, self.directory),
                         (before.name, 3))
        # Most, not all: one session the user ended a moment earlier.
        ended = self.snapshot(pane(1, claude(A)), pane(2, claude(B)), pane(3, ""))
        self.assertEqual(MODULE.taken_during_shutdown(ended, self.directory), ("", 0))

    def test_unfinished_shutdown_snapshot_counts_by_what_still_ran(self):
        before = self.snapshot(*(pane(i, claude(c)) for i, c in enumerate((A, B, C, D), 1)))
        raw = self.snapshot(pane(1, f"claude --resume {A}", command="claude"),
                            pane(2, ""), pane(3, ""), pane(4, ""))
        self.assertEqual(MODULE.taken_during_shutdown(raw, self.directory), (before.name, 3))


class LiveStateTests(unittest.TestCase):
    def table(self, extra=None):
        table = {
            100: {"comm": "zsh", "ppid": 1, "pgrp": 100, "tpgid": 100, "argv": ["zsh"]},
        }
        table.update(extra or {})
        return table

    def row(self, **changes):
        row = {"session": "s", "window": "1", "pane": "1", "cwd": "/work",
               "kind": "codex", "id": A, "command": f"codex resume {A}"}
        row.update(changes)
        return row

    def live(self, **changes):
        pane_ = {"session": "s", "window": "1", "pane": "1", "id": "%1", "pid": "100",
                 "command": "zsh", "in_mode": "0", "dead": "0", "cursor_y": "0",
                 "pane_active": "1", "window_active": "1", "attached": "0", "cwd": "/work"}
        pane_.update(changes)
        return {("s", "1", "1"): pane_}

    def refusal(self, row=None, panes=None, table=None, running=None, prompt=">"):
        with mock.patch.object(MODULE, "prompt_text", return_value=prompt), \
             mock.patch.object(MODULE, "transcript_exists", return_value=True), \
             mock.patch.object(MODULE.shutil, "which", return_value="/usr/bin/codex"), \
             mock.patch.object(MODULE, "started_in", return_value=False):
            return MODULE.refusal(
                row or self.row(), self.live() if panes is None else panes,
                table or self.table(), running or {}, re.compile(r"\W*"),
            )

    def test_idle_shell_at_an_empty_prompt_is_accepted(self):
        self.assertIsNone(self.refusal())

    def test_every_unsafe_state_is_refused(self):
        child = {101: {"comm": "ssh", "ppid": 100, "pgrp": 101, "tpgid": 101,
                       "argv": ["ssh", "example-host"]}}
        cases = {
            "already running": dict(running={A: "s:2.1"}),
            "no pane at that position": dict(panes={}),
            "working directory differs": dict(panes=self.live(cwd="/elsewhere")),
            "tmux mode": dict(panes=self.live(in_mode="1")),
            "not a shell: ssh": dict(panes=self.live(command="ssh")),
            "a program is running": dict(table=self.table(child)),
            "looking at the pane": dict(panes=self.live(attached="1")),
            "text typed at the prompt": dict(prompt="> rm -rf"),
        }
        for reason, arguments in cases.items():
            with self.subTest(reason=reason):
                self.assertIn(reason, self.refusal(**arguments) or "")
        # A background job in the pane's shell: the terminal belongs to it.
        busy = self.table()
        busy[100]["tpgid"] = 555
        self.assertIn("a program is running", self.refusal(table=busy))

    def test_running_ids_ignore_what_the_shared_codex_server_holds(self):
        table = {
            100: {"comm": "zsh", "ppid": 1, "pgrp": 100, "tpgid": 200, "argv": ["zsh"]},
            200: {"comm": "codex", "ppid": 100, "pgrp": 200, "tpgid": 200,
                  "argv": ["codex", "resume", A]},
            300: {"comm": "codex", "ppid": 1, "pgrp": 300, "tpgid": -1,
                  "argv": ["/opt/codex", "app-server", "--listen", "unix://"]},
            400: {"comm": "codex", "ppid": 1, "pgrp": 400, "tpgid": -1,
                  "argv": ["/opt/bin/codex", "--no-daemon"]},
        }
        held = {300: ([B], []), 400: ([C], [])}
        with mock.patch.object(MODULE.HOOK, "claude_metadata_id", return_value=None), \
             mock.patch.object(MODULE.HOOK, "open_codex_ids",
                               side_effect=lambda pid: held.get(pid, ([], []))):
            running = MODULE.running_ids(table, self.live())
        self.assertEqual(running, {A: "s:1.1", C: "pid 400, outside tmux"})


if __name__ == "__main__":
    unittest.main()
