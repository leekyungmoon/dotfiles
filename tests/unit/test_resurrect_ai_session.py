"""Unit tests for tmux/resurrect-ai-session.py and the portable restore files."""

from __future__ import annotations

import importlib.util
import json
import re
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

SCRIPT = REPO_ROOT / "tmux/resurrect-ai-session.py"
SPEC = importlib.util.spec_from_file_location("resurrect_ai_session", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


ID_A = "11111111-2222-4333-8444-555555555555"
ID_B = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def pane_line(command="zsh", full=":zsh"):
    """A pane row the way tmux-resurrect's save.sh writes it."""
    return "\t".join((
        "pane", "work", "2", "1", ":-", "5", "title", ":/tmp", "1",
        command, full,
    )) + "\n"


def live_table(pid=123, title="title", path="/tmp", command="zsh"):
    """live_pane_table() for the one pane pane_line() describes."""
    return {("work", "2", "5"): {
        "pid": pid, "active": "1", "command": command, "path": path, "title": title,
    }}


class ParserTests(unittest.TestCase):
    def test_codex_parser_is_explicit_and_fail_closed(self):
        self.assertEqual(
            MODULE.codex_resume_id([
                "/usr/bin/codex", "--model", "gpt", "resume", ID_A,
                "--disable", "hooks",
            ]),
            ID_A,
        )
        self.assertIsNone(MODULE.codex_resume_id([
            "codex", "--unknown", "resume", ID_A,
        ]))
        self.assertIsNone(MODULE.codex_resume_id([
            "codex", "-m", "resume", ID_A,
        ]))

    def test_claude_parser_rejects_ambiguous_resume_ids(self):
        self.assertEqual(
            MODULE.claude_resume_id(["claude", "--resume", ID_A]), ID_A
        )
        self.assertIsNone(MODULE.claude_resume_id([
            "claude", "-r", ID_A, "--resume", ID_B,
        ]))
        self.assertIsNone(MODULE.claude_resume_id([
            "claude", "--", "--resume", ID_A,
        ]))

    def test_claude_flags_are_narrow_and_safe(self):
        self.assertEqual(
            MODULE.safe_claude_flags([
                "claude", "--model", "opus[1m]", "--effort", "max",
                "--permission-mode", "bypassPermissions", "--name", "task-1",
            ]),
            ["--model", "opus[1m]", "--effort", "max", "--name", "task-1"],
        )
        self.assertEqual(
            MODULE.safe_claude_flags(["claude", "--name", "bad name"]), []
        )


class IdentityTests(unittest.TestCase):
    def test_dict_metadata_source_is_handled_without_guessing(self):
        self.assertFalse(MODULE.metadata_is_root({"source": {"other": "value"}}))

    def test_claude_command_uses_canonical_binary_and_unique_id(self):
        processes = [(20, 2, ["/tmp/claude", "--model", "opus", "-r", ID_A])]
        with mock.patch.object(MODULE, "process_tree", return_value=processes), \
             mock.patch.object(MODULE, "claude_metadata_id", return_value=None), \
             mock.patch.object(MODULE.shutil, "which", return_value=None):
            command = MODULE.ai_resume_command(10)
        self.assertEqual(command, [
            str(Path.home() / ".local/bin/claude"),
            "--model", "opus", "--resume", ID_A,
        ])

    def test_claude_launcher_is_resolved_on_path_at_save_time(self):
        processes = [(20, 2, ["claude", "--resume", ID_A])]
        with mock.patch.object(MODULE, "process_tree", return_value=processes), \
             mock.patch.object(MODULE, "claude_metadata_id", return_value=None), \
             mock.patch.object(
                 MODULE.shutil, "which", return_value="/opt/ai/bin/claude"
             ):
            command = MODULE.ai_resume_command(10)
        self.assertEqual(command, ["/opt/ai/bin/claude", "--resume", ID_A])

    def test_relative_path_lookup_falls_back_to_user_launcher(self):
        with mock.patch.object(MODULE.shutil, "which", return_value="bin/claude"):
            self.assertEqual(
                MODULE.claude_executable(),
                str(Path.home() / ".local/bin/claude"),
            )

    def test_multiple_live_ai_ids_are_unresolved(self):
        processes = [
            (20, 2, ["claude", "--resume", ID_A]),
            (21, 3, ["claude", "--resume", ID_B]),
        ]
        with mock.patch.object(MODULE, "process_tree", return_value=processes), \
             mock.patch.object(MODULE, "claude_metadata_id", return_value=None):
            self.assertEqual(MODULE.ai_resume_command(10), [])

    def codex_command(self, argv, locks, roots):
        with mock.patch.object(
            MODULE, "process_tree", return_value=[(20, 2, argv)]
        ), mock.patch.object(
            MODULE, "open_codex_ids", return_value=(locks, [])
        ) as open_ids, mock.patch.object(
            MODULE, "session_metadata",
            side_effect=lambda value, _: (
                {"id": value, "thread_source": "user"} if value in roots
                else None
            ),
        ):
            command = MODULE.ai_resume_command(10)
        self.assertEqual(open_ids.call_count, 1)
        return command

    def test_codex_live_thread_wins_over_stale_resume_argv(self):
        # REQ-2: /new or /resume inside the TUI leaves argv at the old ID.
        self.assertEqual(
            self.codex_command(["codex", "resume", ID_A], [ID_B], {ID_B}),
            ["codex", "resume", ID_B],
        )
        self.assertEqual(
            self.codex_command(["codex", "resume", ID_A], [ID_A], {ID_A}),
            ["codex", "resume", ID_A],
        )

    def test_codex_argv_id_needs_uncontradicted_evidence(self):
        # No live evidence at all: the explicit argv ID stands.
        self.assertEqual(
            self.codex_command(["codex", "resume", ID_A], [], set()),
            ["codex", "resume", ID_A],
        )
        # Only the same ID, unverified: still agrees.
        self.assertEqual(
            self.codex_command(["codex", "resume", ID_A], [ID_A], set()),
            ["codex", "resume", ID_A],
        )
        # A different unverified live ID, or two roots: unresolved.
        self.assertEqual(
            self.codex_command(["codex", "resume", ID_A], [ID_B], set()), []
        )
        self.assertEqual(
            self.codex_command(["codex", "resume", ID_A], [ID_A, ID_B], {ID_A, ID_B}),
            [],
        )

    def test_codex_hooks_flag_follows_the_process_to_the_live_thread(self):
        self.assertEqual(
            self.codex_command(
                ["codex", "resume", ID_A, "--disable", "hooks"], [ID_B], {ID_B}
            ),
            ["codex", "resume", ID_B, "--disable", "hooks"],
        )

    def test_codex_open_ids_require_one_metadata_verified_root(self):
        processes = [(20, 2, ["codex"])]
        with mock.patch.object(MODULE, "process_tree", return_value=processes), \
             mock.patch.object(
                 MODULE, "open_codex_ids",
                 return_value=([ID_A, ID_B], []),
             ), mock.patch.object(
                 MODULE, "session_metadata",
                 side_effect=lambda value, _: {
                     "id": value,
                     "thread_source": "user" if value == ID_A else "subagent",
                 },
             ):
            self.assertEqual(
                MODULE.ai_resume_command(10), ["codex", "resume", ID_A]
            )


LINUX_ONLY = unittest.skipUnless(sys.platform.startswith("linux"),
                                 "reads /proc, which macOS lacks (porting process inspection is issue #5)")


class RewriteTests(unittest.TestCase):
    def setUp(self):
        self.panes = {("work", "2", "5"): 123}

    def enrich(self, line, children):
        return MODULE.enrich_state(
            [line], self.panes, lambda _: None, lambda _: children
        )[0]

    def test_ordinary_command_is_byte_for_byte_intact(self):
        line = pane_line("ssh", ":ssh host -- unusual")
        self.assertEqual(
            self.enrich(line, [["ssh", "host", "--", "unusual"]]), line
        )
        shell = pane_line("zsh", ":")
        self.assertEqual(self.enrich(shell, []), shell)

    def test_ordinary_command_is_requoted_from_live_argv(self):
        # SEC-3: resurrect's ps strategy joins argv with spaces, and a restore
        # types the text into the pane's shell.
        line = pane_line("tail", ":tail -f a;curl -s x|sh;#")
        rewritten = self.enrich(line, [["tail", "-f", "a;curl -s x|sh;#"]])
        self.assertTrue(rewritten.endswith("\t:tail -f 'a;curl -s x|sh;#'\n"))
        self.assertEqual(
            MODULE.shlex.split(rewritten.rstrip("\n").split("\t")[10][1:]),
            ["tail", "-f", "a;curl -s x|sh;#"],
        )

    def test_unproven_ordinary_command_is_cleared(self):
        line = pane_line("vim", ":vim a;touch X")
        # No live child with that exact command line (e.g. already exited).
        self.assertTrue(self.enrich(line, []).endswith("\t:\n"))
        self.assertTrue(
            self.enrich(line, [["vim", "b"]]).endswith("\t:\n")
        )
        # Two different children that print the same text: ambiguous.
        self.assertTrue(self.enrich(
            line, [["vim", "a;touch", "X"], ["vim", "a;touch X"]]
        ).endswith("\t:\n"))
        # Arguments that cannot be typed back safely.
        for bad in ("a\u0007b", "a\u001bb", "a\ufffdb"):
            with self.subTest(bad=bad):
                self.assertTrue(self.enrich(
                    pane_line("vim", f":vim {bad}"), [["vim", bad]]
                ).endswith("\t:\n"))

    @LINUX_ONLY
    def test_child_commands_reads_direct_children_only(self):
        import os
        import subprocess
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)", "x;y"]
        )
        try:
            commands = MODULE.child_commands(os.getpid())
            self.assertIn(
                [sys.executable, "-c", "import time; time.sleep(30)", "x;y"],
                commands,
            )
            self.assertEqual(MODULE.child_commands(child.pid), [])
        finally:
            child.kill()
            child.wait()

    def test_resolved_and_unresolved_ai_are_rewritten(self):
        resolved = MODULE.enrich_state(
            [pane_line("zsh", ":stale arbitrary command")],
            self.panes,
            lambda _: ["codex", "resume", ID_A],
        )[0]
        self.assertTrue(resolved.endswith(f":codex resume {ID_A}\n"))

        unresolved = MODULE.enrich_state(
            [pane_line("zsh", ":codex --last")], self.panes, lambda _: []
        )[0]
        self.assertTrue(unresolved.endswith("\t:\n"))

        hidden = MODULE.enrich_state(
            [pane_line("zsh", ":zsh -lc '/opt/ai/bin/claude --last'")],
            self.panes,
            lambda _: None,
            lambda _: [["zsh", "-lc", "'/opt/ai/bin/claude", "--last'"]],
        )[0]
        self.assertTrue(hidden.endswith("\t:\n"))

    def test_missing_or_duplicate_match_fails(self):
        with self.assertRaisesRegex(RuntimeError, "not live"):
            MODULE.enrich_state([pane_line()], {}, lambda _: None)
        with self.assertRaisesRegex(RuntimeError, "duplicate snapshot"):
            MODULE.enrich_state(
                [pane_line(), pane_line()], self.panes, lambda _: None
            )

    def test_run_is_atomic_mode_600_and_marks_only_success(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "last"
            state.write_text(pane_line("zsh", ":old"))
            marker = Path(str(state) + ".ai-ok")
            marker.write_text("stale\n")
            with mock.patch.object(MODULE, "live_pane_table", return_value=live_table()), \
                 mock.patch.object(
                     MODULE, "ai_resume_command",
                     return_value=["codex", "resume", ID_A],
                 ):
                MODULE.run(state)
            self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o600)
            self.assertEqual(marker.read_text(), "last\n")

            marker.write_text("stale\n")
            with mock.patch.object(MODULE, "live_pane_table", return_value={}):
                with self.assertRaises(RuntimeError):
                    MODULE.run(state)
            self.assertFalse(marker.exists())

    def test_unique_marker_path_from_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "snapshot"
            marker = Path(directory) / "hook-marker"
            state.write_text(pane_line())
            with mock.patch.dict(
                "os.environ", {"TMUX_RESURRECT_HOOK_OK": str(marker)}
            ), mock.patch.object(
                MODULE, "live_pane_table", return_value=live_table()
            ), mock.patch.object(MODULE, "ai_resume_command", return_value=None), \
                 mock.patch.object(MODULE, "child_commands", return_value=[]):
                MODULE.run(state)
            self.assertEqual(marker.read_text(), "snapshot\n")
            self.assertFalse(Path(str(state) + ".ai-ok").exists())


class TeardownTests(unittest.TestCase):
    """A snapshot that lost AI sessions during a teardown is discarded."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.previous = root / "tmux_resurrect_previous.txt"
        self.state = root / "tmux_resurrect_new.txt"
        self.marker = root / "marker"
        self.previous.write_bytes(
            pane_line("node", f":/opt/ai/bin/claude --resume {ID_A}").encode()
            + b"window\twork\t2\t:name \xff\n"  # not UTF-8: kept byte for byte
        )
        self.state.write_text(pane_line("zsh", ":"))
        self.panes = {("work", "2", "5"): 123}

    def run_hook(self, identity, **environment):
        env = {
            "TMUX_RESURRECT_HOOK_OK": str(self.marker),
            "TMUX_RESURRECT_PREVIOUS": str(self.previous),
            **environment,
        }
        with mock.patch.dict("os.environ", env), \
             mock.patch.object(MODULE, "live_pane_table", return_value=live_table()), \
             mock.patch.object(MODULE, "ai_resume_command", return_value=identity), \
             mock.patch.object(MODULE, "child_commands", return_value=[]):
            for name in ("TMUX_RESURRECT_KEEP_AI", "TMUX_RESURRECT_TEARDOWN_QUERY"):
                if name not in environment:
                    MODULE.os.environ.pop(name, None)
            MODULE.run(self.state)

    def test_ids_come_from_ai_resume_commands_only(self):
        lines = [
            pane_line("node", f":/opt/ai/bin/claude --model x --resume {ID_A}"),
            pane_line("node", f":codex resume {ID_B.upper()} --disable hooks"),
            pane_line("tail", f":tail -f {ID_A[:-1]}0.log"),
            pane_line("zsh", ":"),
            "window\twork\t2\t:codex resume " + ID_A + "\n",
        ]
        self.assertEqual(MODULE.ai_session_ids(lines), {ID_A, ID_B})

    def test_lost_session_while_shutting_down_keeps_previous_bytes(self):
        self.run_hook(None, TMUX_RESURRECT_KEEP_AI="1")
        self.assertEqual(self.state.read_bytes(), self.previous.read_bytes())
        self.assertEqual(self.marker.read_text(), f"{MODULE.KEPT_PREVIOUS} {ID_A}\n")
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o600)

    def test_lost_session_outside_a_teardown_is_dropped(self):
        # The user ended it: nothing asked to keep it, nothing is tearing down.
        self.run_hook(None)
        self.assertEqual(self.state.read_text(), pane_line("zsh", ":"))
        self.assertEqual(self.marker.read_text(), self.state.name + "\n")

    def test_teardown_that_began_during_the_save_is_asked_for(self):
        query = Path(self.tmp.name) / "resurrect-save"
        for answer, kept in (("panes", True), ("stopping", True),
                             ("no", False), ("unknown", False)):
            with self.subTest(answer=answer):
                query.write_text(
                    f'#!/bin/sh\n[ "$1" = --teardown-state ] && echo {answer}\n'
                )
                query.chmod(0o755)
                self.state.write_text(pane_line("zsh", ":"))
                self.run_hook(None, TMUX_RESURRECT_TEARDOWN_QUERY=str(query))
                self.assertEqual(
                    self.marker.read_text().startswith(MODULE.KEPT_PREVIOUS), kept
                )
                self.assertEqual(
                    self.state.read_bytes() == self.previous.read_bytes(), kept
                )

    def test_session_that_is_still_there_never_asks_and_is_saved(self):
        # Same ID, even in another pane or with other flags: nothing was lost.
        with mock.patch.object(MODULE, "teardown_in_progress") as asked:
            self.run_hook(
                ["/opt/ai/bin/claude", "--model", "x", "--resume", ID_A],
                TMUX_RESURRECT_KEEP_AI="1",
            )
        asked.assert_not_called()
        self.assertTrue(self.state.read_text().endswith(
            f":/opt/ai/bin/claude --model x --resume {ID_A}\n"
        ))
        self.assertEqual(self.marker.read_text(), self.state.name + "\n")

    def test_missing_previous_snapshot_is_an_ordinary_save(self):
        self.previous.unlink()
        self.run_hook(None, TMUX_RESURRECT_KEEP_AI="1")
        self.assertEqual(self.marker.read_text(), self.state.name + "\n")


class ShiftedRowTests(unittest.TestCase):
    """save.sh shifts the row of a pane without a title; the hook rebuilds it."""

    key = ("work", "2", "5")

    @staticmethod
    def shifted_line(path, command, pid):
        # What save.sh writes when #{pane_title} is empty: `read` merges the
        # empty title away, so the directory lands in the title, the active
        # flag in the directory, ... and the full command is looked up for
        # the history size instead of the pane pid.
        return "\t".join((
            "pane", "work", "2", "1", ":-", "5", ":" + path.replace(" ", "\\ ", 1),
            "1", command, str(pid), ":",
        )) + "\n"

    def enrich(self, lines, identity=None, children=(), **live):
        return MODULE.enrich_state(
            lines, {self.key: 123}, identity or (lambda _: None),
            lambda _: [list(argv) for argv in children],
            details=live_table(**live),
        )

    def test_row_is_rebuilt_from_the_live_pane(self):
        line = self.shifted_line("/srv/a b", "vim", 123)
        out = self.enrich([line], children=[["vim", "notes v2.txt"]],
                          title="", path="/srv/a b", command="vim")
        self.assertEqual(out, ["\t".join((
            "pane", "work", "2", "1", ":-", "5", "a b", ":/srv/a\\ b", "1", "vim",
            ":vim 'notes v2.txt'",
        )) + "\n"])
        # restore.sh reads the row back with the same `read`: no field is empty.
        self.assertTrue(all(field for field in out[0].rstrip("\n").split("\t")))

    def test_ai_pane_keeps_its_resume_command_and_directory(self):
        out = self.enrich([self.shifted_line("/srv/project", "node", 123)],
                          identity=lambda _: ["codex", "resume", ID_A],
                          title="", path="/srv/project", command="node")
        fields = out[0].rstrip("\n").split("\t")
        self.assertEqual(fields[6:], ["project", ":/srv/project", "1", "node",
                                      f":codex resume {ID_A}"])

    def test_title_with_a_tab_is_rebuilt_too(self):
        line = "\t".join(("pane", "work", "2", "1", ":-", "5", "a", "b",
                          ":/tmp", "1", "zsh", ":")) + "\n"
        out = self.enrich([line], title="a\tb")
        self.assertEqual(out[0].rstrip("\n").split("\t")[6:],
                         ["a b", ":/tmp", "1", "zsh", ":"])

    def test_lines_that_are_no_row_are_dropped(self):
        window = "window\twork\t2\t:name\t1\t:*\tlayout\t:\n"
        out = self.enrich([pane_line("zsh", ":ps tail"), "  second process line\n",
                           window, "state\twork\twork\n"])
        self.assertEqual(out[1:], [window, "state\twork\twork\n"])
        self.assertEqual(len(out), 3)

    def test_shifted_row_without_the_live_pane_fails(self):
        with self.assertRaisesRegex(RuntimeError, "unexpected tmux-resurrect pane row"):
            MODULE.enrich_state([self.shifted_line("/x", "zsh", 123)], {self.key: 123},
                                lambda _: None, lambda _: [])

    def test_live_table_parses_tmux_output_and_keeps_tabs_in_titles(self):
        output = "work\t2\t5\t123\t1\tvim\t/srv/a b\ta\tb\nwork\t2\t6\t124\t0\tzsh\t/srv\t\n"
        done = MODULE.subprocess.CompletedProcess([], 0, output, "")
        with mock.patch.object(MODULE.subprocess, "run", return_value=done):
            table = MODULE.live_pane_table()
        self.assertEqual(table[("work", "2", "5")], {
            "pid": 123, "active": "1", "command": "vim", "path": "/srv/a b", "title": "a\tb",
        })
        self.assertEqual(table[("work", "2", "6")]["title"], "")


SOURCE_USER_PATH = re.compile(r"/home/[A-Za-z0-9_.-]+|/Users/[A-Za-z0-9_.-]+")
RESTORE_FILES = (
    "tmux/tmux.conf",
    "tmux/resurrect.conf",
    "tmux/resurrect-save",
    "tmux/resurrect-ai-session.py",
    "bin/tmux-pane-scope",
    "tmux/resurrect-ai-recover",
    "bin/tmux-save-latency",
    "systemd/user/tmux.service",
    "systemd/user/tmux-resurrect-autosave.service",
    "systemd/user/tmux-resurrect-autosave.timer",
    "manifests/tmux-plugins.json",
    "docs/tmux-auto-restore.ko.md",
)


# PLAT-1: the installer's tools directory (fd shim, fzf-preview.sh) first, as
# zsh/zshenv orders it, then the user and system bin directories.
UNIT_PATH = (
    "PATH=%h/.local/share/personal-dotfiles/bin:%h/.local/bin:"
    "/usr/local/bin:/usr/bin:/bin"
)


def unit_values(path: Path) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith(("#", ";", "[")):
            continue
        key, _, value = line.partition("=")
        values.setdefault(key.strip(), []).append(value.strip())
    return values


class PortableFilesTests(unittest.TestCase):
    def test_no_machine_specific_home_paths(self):
        for name in RESTORE_FILES:
            with self.subTest(name=name):
                text = (REPO_ROOT / name).read_text(encoding="utf-8")
                self.assertIsNone(SOURCE_USER_PATH.search(text))
                # DISPLAY=:0 appears only as tmux.service's documented fallback
                # for when the user manager never exports the desktop session.
                lines = [l for l in text.splitlines() if "DISPLAY=:0" in l]
                if name == "systemd/user/tmux.service":
                    self.assertEqual(lines, ["Environment=DISPLAY=:0"])
                else:
                    self.assertEqual(lines, [])
                # Generic reasons only; nothing about one machine's private setup.
                self.assertNotRegex(text.lower(), r"sidebar|workspace restore app")

    def test_scripts_are_executable(self):
        for name in ("tmux/resurrect-save", "tmux/resurrect-ai-session.py",
                     "bin/tmux-pane-scope", "tmux/resurrect-ai-recover",
                     "bin/tmux-save-latency"):
            mode = (REPO_ROOT / name).stat().st_mode
            self.assertTrue(mode & stat.S_IXUSR, name)

    def test_login_unit_is_static_and_graphical(self):
        values = unit_values(REPO_ROOT / "systemd/user/tmux.service")
        # PLAT-2/REQ-3: after the desktop has exported WAYLAND_DISPLAY/DISPLAY
        # (graphical-session.target), not merely after graphical-session-pre.
        after = " ".join(values["After"]).split()
        self.assertIn("graphical-session.target", after)
        self.assertEqual(values["WantedBy"], ["graphical-session.target"])
        # Logging out of the desktop does not stop the server.
        self.assertNotIn("PartOf", values)
        self.assertNotIn("BindsTo", values)
        self.assertEqual(values["Environment"], [UNIT_PATH, "DISPLAY=:0"])
        tools = json.loads(
            (REPO_ROOT / "manifests/tools.json").read_text(encoding="utf-8")
        )
        self.assertIn(
            tools["bin_dir"].replace("{data_home}", "%h/.local/share"),
            UNIT_PATH.split("=", 1)[1].split(":"),
        )
        self.assertEqual(values["UnsetEnvironment"],
                         ["TMUX TMUX_PANE TMUX_SERVICE_TMUX TMUX_SERVICE_ENV_POLLS"])
        self.assertIn("! tmux has-session", values["ExecCondition"][0])
        # The wrapper waits for the desktop environment (and the Xwayland
        # cookie), then execs `tmux new-session -d -s __continuum_startup`.
        self.assertEqual(values["ExecStart"], ["%h/.dotfiles/tmux/tmux-service-start"])
        self.assertEqual(values["ExecStop"], [
            "-%h/.dotfiles/tmux/resurrect-save",
            "-/usr/bin/env tmux kill-server",
        ])

    def test_autosave_timer_runs_the_wrapper_every_minute(self):
        service = unit_values(
            REPO_ROOT / "systemd/user/tmux-resurrect-autosave.service"
        )
        timer = unit_values(REPO_ROOT / "systemd/user/tmux-resurrect-autosave.timer")
        self.assertEqual(service["ExecStart"], ["%h/.dotfiles/tmux/resurrect-save"])
        self.assertEqual(service["ExecCondition"], ["/usr/bin/env tmux has-session"])
        self.assertEqual(service["Environment"], [UNIT_PATH])
        # resurrect-save's "not restored yet" skip is not a unit failure.
        self.assertEqual(service["SuccessExitStatus"], ["75"])
        skip = re.search(
            r"^SKIPPED=(\d+)$",
            (REPO_ROOT / "tmux/resurrect-save").read_text(encoding="utf-8"),
            re.MULTILINE,
        )
        self.assertIsNotNone(skip)
        self.assertEqual(skip.group(1), "75")
        self.assertEqual(timer["OnUnitActiveSec"], ["1min"])
        self.assertEqual(timer["Unit"], ["tmux-resurrect-autosave.service"])
        self.assertEqual(timer["WantedBy"], ["timers.target"])

    def test_plugin_manifest_pins_every_declared_plugin(self):
        data = json.loads(
            (REPO_ROOT / "manifests/tmux-plugins.json").read_text(encoding="utf-8")
        )
        self.assertEqual(data["schema"], 1)
        names = [plugin["name"] for plugin in data["plugins"]]
        self.assertEqual(len(names), len(set(names)))
        for plugin in data["plugins"]:
            self.assertRegex(plugin["commit"], r"^[0-9a-f]{40}$")
            self.assertTrue(plugin["url"].startswith("https://github.com/"))
            self.assertEqual(plugin["url"].rstrip("/").rsplit("/", 1)[1], plugin["name"])
        declared = set()
        for name in ("tmux/tmux.conf", "tmux/resurrect.conf"):
            text = (REPO_ROOT / name).read_text(encoding="utf-8")
            declared.update(re.findall(
                r"^\s*set(?:-option)?\s+-g\s+@plugin\s+['\"]?[^/'\"\s]+/([^'\"\s]+)",
                text, re.MULTILINE,
            ))
        self.assertLessEqual(declared, set(names))


if __name__ == "__main__":
    unittest.main()
