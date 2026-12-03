"""Unit tests for tmux/tmux_agent_update.py (agent state on tmux window tabs)."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "tmux/tmux_agent_update.py"
SPEC = importlib.util.spec_from_file_location("tmux_agent_update", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

CLAUDE_WORKING = """\
⏺ Reading the depth merge code.

✻ Pondering… (12s · ↑ 1.2k tokens · esc to interrupt)

────────────────────────────────
❯
────────────────────────────────
"""
CLAUDE_SPINNER_ONLY = "✶ Crafting… (8s · ↓ 120 tokens)\n"
CLAUDE_IDLE = """\
⏺ Done. The fix is in vmrs/src/merge.cpp.

────────────────────────────────
❯
────────────────────────────────
  ? for shortcuts
"""
CLAUDE_PERMISSION = """\
 Bash command
   make -C build

 Do you want to proceed?
 ❯ 1. Yes
   2. Yes, and don't ask again for make commands
   3. No, and tell Claude what to do differently (esc)
"""
CLAUDE_QUESTION = """\
 Which branch should the fix target?
 ❯ 1. develop
   2. master
 Enter to select · ↑/↓ to navigate · Esc to cancel
"""
CODEX_WORKING = "• Working (5s • esc to interrupt)\n"
CODEX_APPROVAL = """\
  Allow command?
  $ rm -rf build
  ▌ Yes (y)   No (n)
"""


class KindTests(unittest.TestCase):
    def test_agent_commands(self):
        self.assertEqual(MODULE.kind_of("claude", "/dev/pts/1"), "claude")
        self.assertEqual(MODULE.kind_of("codex", "/dev/pts/1"), "codex")
        self.assertEqual(MODULE.kind_of("copilot", "/dev/pts/1"), "copilot")

    def test_native_claude_is_named_after_its_version(self):
        self.assertEqual(MODULE.kind_of("2.1.335", "/dev/pts/1"), "claude")

    def test_other_programs_are_not_agents(self):
        for command in ("zsh", "ssh", "vim", "python3", "sleep"):
            with self.subTest(command=command):
                self.assertIsNone(MODULE.kind_of(command, "/dev/pts/1"))

    def test_node_is_resolved_from_the_tty_command_lines(self):
        seen = []

        def commands(tty):
            seen.append(tty)
            return "-zsh\nnode /usr/local/lib/node_modules/.bin/copilot --banner\n"

        self.assertEqual(MODULE.kind_of("node", "/dev/pts/7", commands), "copilot")
        self.assertEqual(seen, ["/dev/pts/7"])

    def test_node_without_an_agent_is_not_an_agent(self):
        self.assertIsNone(MODULE.kind_of("node", "/dev/pts/7", lambda tty: "node server.js\n"))

    def test_tty_is_only_inspected_for_node(self):
        def commands(tty):
            raise AssertionError("ps must not run for " + tty)

        self.assertIsNone(MODULE.kind_of("ssh", "/dev/pts/7", commands))


class ClassifyTests(unittest.TestCase):
    def state(self, kind, screen, title=""):
        return MODULE.classify(kind, title, screen)[0]

    def test_claude_states(self):
        self.assertEqual(self.state("claude", CLAUDE_WORKING), "working")
        self.assertEqual(self.state("claude", CLAUDE_SPINNER_ONLY), "working")
        self.assertEqual(self.state("claude", CLAUDE_IDLE), "idle")
        self.assertEqual(self.state("claude", CLAUDE_PERMISSION), "blocked")
        self.assertEqual(self.state("claude", CLAUDE_QUESTION), "blocked")

    def test_claude_spinner_title_means_working(self):
        self.assertEqual(self.state("claude", CLAUDE_IDLE, title="⠂ Fix depth merge"), "working")

    def test_claude_working_wins_over_an_answered_prompt_still_on_screen(self):
        self.assertEqual(self.state("claude", CLAUDE_PERMISSION + CLAUDE_WORKING), "working")

    def test_codex_states(self):
        self.assertEqual(self.state("codex", CODEX_WORKING), "working")
        self.assertEqual(self.state("codex", CODEX_APPROVAL), "blocked")
        self.assertEqual(self.state("codex", "› Ask Codex to do anything\n"), "idle")
        self.assertEqual(self.state("codex", CODEX_WORKING, title="Action Required"), "blocked")
        self.assertEqual(self.state("codex", "", title="⠹ codex"), "working")

    def test_only_the_bottom_lines_count(self):
        stale = CLAUDE_PERMISSION + "\n".join(f"output {i}" for i in range(40))
        self.assertEqual(self.state("claude", stale), "idle")

    def test_reason_names_the_matching_rule(self):
        self.assertEqual(MODULE.classify("claude", "", CLAUDE_IDLE)[1], "screen:❯")
        self.assertEqual(MODULE.classify("codex", "", "")[1], "fallback")


class MostUrgentTests(unittest.TestCase):
    def test_a_window_shows_its_most_urgent_agent_pane(self):
        best = MODULE.most_urgent([
            ("@1", "working", "claude"),
            ("@1", "blocked", "codex"),
            ("@1", "idle", "claude"),
        ])
        self.assertEqual(best, {"@1": ("blocked", "codex")})

    def test_windows_are_independent(self):
        best = MODULE.most_urgent([
            ("@1", "idle", "claude"),
            ("@2", "working", "codex"),
            ("@1", "idle", "codex"),
        ])
        self.assertEqual(best, {"@1": ("idle", "claude"), "@2": ("working", "codex")})

    def test_no_agent_panes_mean_no_marks(self):
        self.assertEqual(MODULE.most_urgent([]), {})


class PlanTests(unittest.TestCase):
    MARK = ["⏳", "#d97757"]

    def test_first_run_marks_agents_and_clears_every_other_window(self):
        ops = MODULE.plan(["@1", "@2"], {"@1": self.MARK}, None)
        self.assertEqual(ops, [
            "set-option", "-wq", "-t", "@1", "@agent_status_emoji", "⏳", ";",
            "set-option", "-wq", "-t", "@1", "@agent_kind_color", "#d97757", ";",
            "set-option", "-wqu", "-t", "@2", "@agent_status_emoji", ";",
            "set-option", "-wqu", "-t", "@2", "@agent_kind_color",
        ])

    def test_unchanged_marks_send_nothing(self):
        self.assertEqual(MODULE.plan(["@1", "@2"], {"@1": self.MARK}, {"@1": self.MARK}), [])

    def test_a_window_whose_agent_left_is_cleared(self):
        ops = MODULE.plan(["@1", "@2"], {}, {"@1": self.MARK})
        self.assertEqual(ops, MODULE.clear_ops("@1")[:-1])

    def test_a_changed_state_is_rewritten(self):
        ops = MODULE.plan(["@1"], {"@1": ["🙋", "#10a37f"]}, {"@1": self.MARK})
        self.assertIn("🙋", ops)
        self.assertIn("#10a37f", ops)
        self.assertNotEqual(ops[-1], ";")


if __name__ == "__main__":
    unittest.main()
