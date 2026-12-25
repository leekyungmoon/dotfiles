"""Unit tests for bin/tmux-pane-scope against a fake tmux, systemd and cgroup tree.

Nothing here talks to a real tmux server or systemd: the script's run()
(tmux, systemctl, busctl) and its /proc and /sys readers are replaced.
"""

from __future__ import annotations

import fnmatch
import importlib.machinery
import importlib.util
import io
import json
import re
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "bin/tmux-pane-scope"


def load():
    loader = importlib.machinery.SourceFileLoader("tmux_pane_scope", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # no __pycache__ in the checkout's bin/
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


MODULE = load()

SERVER_CG = "/app.slice/tmux.service"
INVOCATION = "0123456789abcdef0123456789abcdef"


class World:
    """The tmux server (pid 100) with one pane (%5, shell 200), as tmux,
    systemd and the cgroup tree report them."""

    def __init__(self):
        self.socket = "/tmp/tmux-1000/default"
        self.restore = "on"
        self.panes = [(200, "%5")]
        # pid -> (parent, cgroup)
        self.procs = {
            100: (1, SERVER_CG),          # the server
            200: (100, SERVER_CG),        # the pane's shell
            201: (200, SERVER_CG),        # a program in the pane
            202: (200, "/elsewhere"),     # started with systemd-run: stays
        }
        self.environ = {100: {"INVOCATION_ID": INVOCATION}}
        self.unit = {"ControlGroup": SERVER_CG, "InvocationID": INVOCATION}
        self.systemctl_status = 0
        self.busctl_status = []       # exit status per call, then 0
        self.busctl_missing = False
        self.calls = []

    def run(self, cmd, env=None):
        self.calls.append(list(cmd))
        done = lambda code, out="", err="": subprocess.CompletedProcess(cmd, code, out, err)
        program, args = cmd[0], list(cmd[1:])
        if program == "tmux":
            if args[:1] == ["-L"]:
                args = args[2:]
            if args[0] == "display-message":
                return done(0, f"100\t{self.socket}\n")
            if args[0] == "show-option":
                return done(0, self.restore + "\n")
            if args[0] == "list-panes":
                return done(0, "".join(f"{pid} {pane}\n" for pid, pane in self.panes))
        if program == "systemctl":
            if self.systemctl_status:
                return done(self.systemctl_status, "", "no systemd")
            return done(0, "".join(f"{k}={v}\n" for k, v in self.unit.items()))
        if program == "busctl":
            if self.busctl_missing:
                return done(127, "", "No such file or directory: 'busctl'")
            code = self.busctl_status.pop(0) if self.busctl_status else 0
            return done(code, "", "Unit tmux-pane-5-200.scope already exists." if code else "")
        raise AssertionError(f"unexpected command {cmd}")

    def started(self):
        """(unit name, pids) of every StartTransientUnit call."""
        result = []
        for cmd in self.calls:
            if cmd[0] == "busctl" and "StartTransientUnit" in cmd:
                at = cmd.index("StartTransientUnit")
                count = int(cmd[cmd.index("au") + 1])
                first = cmd.index("au") + 2
                result.append((cmd[at + 2], [int(p) for p in cmd[first:first + count]]))
        return result

    def patches(self):
        return [
            mock.patch.object(MODULE, "run", self.run),
            mock.patch.object(MODULE, "cgroup_of",
                              lambda pid: self.procs.get(pid, (0, None))[1]),
            mock.patch.object(MODULE, "environ_value",
                              lambda pid, name: self.environ.get(pid, {}).get(name)),
            mock.patch.object(MODULE, "ppid_map",
                              lambda: {pid: parent for pid, (parent, _) in self.procs.items()}),
            mock.patch.object(MODULE, "read_procs",
                              lambda cg: [pid for pid, (_, c) in self.procs.items() if c == cg]),
            mock.patch.object(MODULE, "comm", lambda pid: "gitstatusd"),
        ]


class PaneScopeTest(unittest.TestCase):
    def setUp(self):
        self.world = World()
        for patch in self.world.patches():
            patch.start()
            self.addCleanup(patch.stop)

    def main(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            status = MODULE.main(list(argv))
        return status, out.getvalue()


class NamingTests(PaneScopeTest):
    def test_pane_scope_names_are_what_resurrect_save_watches_at_shutdown(self):
        save = (REPO_ROOT / "tmux/resurrect-save").read_text(encoding="utf-8")
        patterns = re.findall(r"'(tmux-pane-[^']*)'", save)
        self.assertEqual(patterns, ["tmux-pane-*.scope"])
        self.assertEqual(MODULE.unit_name("%12", 345), "tmux-pane-12-345.scope")
        self.main("hook", "200", "%5")
        self.world.busctl_status = [1]  # name taken: the retry adds a suffix
        self.main("hook", "200", "%5")
        names = [name for name, _ in self.world.started()]
        self.assertEqual(len(names), 3)
        for name in names:
            with self.subTest(name=name):
                self.assertTrue(fnmatch.fnmatchcase(name, patterns[0]), name)
        self.assertRegex(names[2], r"^tmux-pane-5-200-\d+\.scope$")
        # Strays are not panes: a stopping stray never skips a save.
        self.assertFalse(fnmatch.fnmatchcase("tmux-stray-gitstatusd-300.scope", patterns[0]))


class ServerIdentityTests(PaneScopeTest):
    def managed(self):
        return MODULE.managed(100, SERVER_CG, self.world.socket)

    def test_only_the_server_tmux_service_started_is_managed(self):
        self.assertTrue(self.managed())
        cases = {
            "another socket": lambda w: setattr(w, "socket", "/tmp/x/socket"),
            "another cgroup": lambda w: w.unit.update(ControlGroup="/other.service"),
            "no invocation": lambda w: w.unit.update(InvocationID=""),
            # A tmux started inside a pane inherits INVOCATION_ID, but not the
            # cgroup; one started from a scratch environment has neither.
            "server without it": lambda w: w.environ.update({100: {}}),
            "another invocation": lambda w: w.environ.update({100: {"INVOCATION_ID": "x"}}),
            "no systemd": lambda w: setattr(w, "systemctl_status", 127),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.world = World()
                for patch in self.world.patches():
                    patch.start()
                    self.addCleanup(patch.stop)
                change(self.world)
                self.assertFalse(self.managed())

    def test_unmanaged_server_is_never_touched(self):
        self.world.socket = "/tmp/test/socket"
        self.assertEqual(self.main("hook", "200", "%5")[0], 0)
        status, out = self.main("sweep")
        self.assertEqual(status, 0)
        self.assertIn("not the tmux server tmux.service started", json.loads(out)["skipped"])
        self.assertEqual(self.world.started(), [])
        self.assertFalse(json.loads(self.main("status")[1])["managed"])


class HookTests(PaneScopeTest):
    def test_moves_what_the_pane_still_has_in_the_server_cgroup(self):
        self.assertEqual(self.main("hook", "200", "%5")[0], 0)
        self.assertEqual(self.world.started(), [("tmux-pane-5-200.scope", [200, 201])])
        call = next(c for c in self.world.calls if c[0] == "busctl")
        self.assertIn("app-tmuxpanes.slice", call)

    def test_waits_until_the_restore_is_complete(self):
        self.world.restore = "restoring"
        self.assertEqual(self.main("hook", "200", "%5")[0], 0)
        self.assertEqual(self.world.started(), [])

    def test_bad_arguments_and_moved_panes_are_quiet(self):
        self.assertEqual(self.main("hook", "", "%5")[0], 0)
        self.world.procs.update({200: (100, "/moved"), 201: (200, "/moved")})
        self.assertEqual(self.main("hook", "200", "%5")[0], 0)
        self.assertEqual(self.world.started(), [])

    def test_missing_busctl_fails_without_a_traceback(self):
        self.world.busctl_missing = True
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(self.main("hook", "200", "%5")[0], 1)
        self.assertIn("failed", err.getvalue())


class SweepTests(PaneScopeTest):
    def test_waits_for_the_restore_unless_told_it_is_building_panes(self):
        self.world.restore = "restoring"
        status, out = self.main("sweep")
        self.assertEqual((status, json.loads(out)), (0, {"skipped": "restore not complete"}))
        self.assertEqual(self.world.started(), [])
        status, out = self.main("sweep", "--during-restore")
        self.assertEqual(status, 0)
        self.assertEqual(self.world.started(), [("tmux-pane-5-200.scope", [200, 201])])
        self.assertEqual(json.loads(out)["panes_moved"], 1)

    def test_strays_get_one_scope_per_process_tree(self):
        # Left their pane and re-parented to the user manager (pid 50).
        self.world.procs.update({300: (50, SERVER_CG), 301: (300, SERVER_CG),
                                 310: (50, SERVER_CG)})
        status, out = self.main("sweep")
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(out)["strays"], 3)
        self.assertEqual(sorted(self.world.started())[1:], [
            ("tmux-stray-gitstatusd-300.scope", [300, 301]),
            ("tmux-stray-gitstatusd-310.scope", [310]),
        ])

    def test_dry_run_moves_nothing(self):
        status, out = self.main("sweep", "--dry-run")
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(out)["panes_to_move"], 1)
        self.assertEqual(self.world.started(), [])


class StatusTests(PaneScopeTest):
    def test_status_counts_panes_inside_and_outside(self):
        self.world.panes.append((400, "%6"))
        self.world.procs[400] = (100, "/user.slice/app-tmuxpanes.slice/tmux-pane-6-400.scope")
        report = json.loads(self.main("status")[1])
        self.assertTrue(report["managed"])
        self.assertEqual((report["panes"], report["panes_in_server_cgroup"],
                          report["panes_in_scopes"]), (2, 1, 1))
        self.assertEqual(self.world.started(), [])


class ScriptTests(unittest.TestCase):
    def test_executable_and_names_no_home(self):
        self.assertTrue(SCRIPT.stat().st_mode & 0o100)
        self.assertNotRegex(SCRIPT.read_text(encoding="utf-8"), r"/home/[A-Za-z0-9_.-]+")


if __name__ == "__main__":
    unittest.main()
