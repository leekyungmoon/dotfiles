"""Mark tmux windows with the state of the AI coding agents in their panes.

tmux/tmux-agent-update runs this; it is a shell gate that throttles the calls
tmux/statusbar.tmux makes from status-right every status-interval. The scan
reads only panes whose foreground program is Claude Code, Codex or the Copilot
CLI, never sends keys, and sets two window options that the window-status
formats in tmux/statusbar.tmux render on each window tab:

  @agent_status_emoji  🙋 waiting for you   ⏳ working   💤 idle
  @agent_kind_color    tab color of the agent that decided the state

A window with several panes shows its most urgent agent pane
(🙋 > ⏳ > 💤); panes without an agent are ignored and never read.

The screen and title rules follow agenmux agents/{claude,codex}.conf
(https://github.com/snirt/agenmux, MIT). The Copilot CLI has no upstream
rules; its patterns are a best guess.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

EMOJI = {"blocked": "🙋", "working": "⏳", "idle": "💤"}
RANK = {"blocked": 3, "working": 2, "idle": 1}
COLOR = {"claude": "#d97757", "codex": "#10a37f", "copilot": "#8957e5"}
SCREEN_LINES = 20  # bottom non-empty screen lines the screen rules look at

_BRAILLE = "".join(chr(c) for c in range(0x2800, 0x2900))
_I, _M = re.IGNORECASE, re.MULTILINE

# Per agent, (where, state, pattern) in check order: the first match decides,
# nothing matching means idle.
RULES = {
    # claude.conf CHECK_ORDER="wt ws is bs": working comes first so that a
    # permission prompt already answered but still on screen is not blocked.
    "claude": (
        ("title", "working", re.compile("^[◐◓◑◒" + _BRAILLE + "] ")),
        ("screen", "working", re.compile(
            r"esc to interrupt|ctrl\+c to interrupt"
            r"|^\s*[*·✢✳✶✻✽]\s+\S.*…(\s+\([^)\n]*[0-9]+[smh](\s|·|\))|\s*$)",
            _I | _M)),
        ("screen", "idle", re.compile(r"^\s*❯\s*$", _M)),
        ("screen", "blocked", re.compile(
            r"do you want to proceed\?|waiting for permission"
            r"|do you want to allow this connection\?|tab to amend"
            r"|ctrl\+e to explain|enter to select.*esc to cancel"
            r"|esc to cancel.*enter to select|run a dynamic workflow\?", _I)),
    ),
    # codex.conf CHECK_ORDER="bt wt bs ws"
    "codex": (
        ("title", "blocked", re.compile("Action Required", _I)),
        ("title", "working", re.compile("^[" + _BRAILLE + "] ")),
        ("screen", "blocked", re.compile(
            r"press enter to confirm or esc to cancel|enter to submit answer"
            r"|enter to submit all|allow command\?|\[y/n\]|yes \(y\)", _I)),
        ("screen", "working", re.compile(r"esc to interrupt", _I)),
    ),
    "copilot": (
        ("screen", "blocked", re.compile(
            r"do you want to|allow .*\?|\[y/n\]|enter to select"
            r"|esc to cancel.*enter to (select|confirm)", _I)),
        ("screen", "working", re.compile(r"esc to (interrupt|cancel)", _I)),
    ),
}

# The native Claude Code binary runs under its version as the process name.
_VERSION_NAME = re.compile(r"^\d+\.\d+\.\d+$")
_PANE_FORMAT = "\t".join((
    "#{window_id}", "#{session_name}", "#{window_index}", "#{pane_index}",
    "#{pane_id}", "#{pane_current_command}", "#{pane_tty}", "#{pane_title}"))
_SEPARATOR = "@@tmux-agent-update:%d@@"


def tmux(*args: str) -> str | None:
    """stdout of one tmux client call, or None when it fails."""
    try:
        done = subprocess.run(["tmux", *args], capture_output=True, text=True)
    except OSError:
        return None
    return done.stdout if done.returncode == 0 else None


def tty_commands(tty: str) -> str:
    """Command lines of the processes on a pane's tty."""
    try:
        done = subprocess.run(["ps", "-o", "args=", "-t", tty.removeprefix("/dev/")],
                              capture_output=True, text=True)
    except OSError:
        return ""
    return done.stdout


def kind_of(command: str, tty: str, commands=tty_commands) -> str | None:
    """Agent kind of a pane from its foreground command, else None.

    CLIs started through node (the npm Copilot CLI) show up as "node"; for
    those the command lines on the pane's tty decide.
    """
    name = command.lower()
    if name in ("claude", "claude-code") or _VERSION_NAME.match(name):
        return "claude"
    if name in ("codex", "copilot"):
        return name
    if name in ("node", "bun"):
        lines = commands(tty)
        for kind in ("copilot", "codex", "claude"):
            if re.search(r"(^|/)%s(\s|$)" % kind, lines, _M):
                return kind
    return None


def classify(kind: str, title: str, screen: str) -> tuple[str, str]:
    """(state, reason) of one agent pane from its title and visible screen."""
    lines = [line for line in screen.splitlines() if line.strip()]
    text = "\n".join(lines[-SCREEN_LINES:])
    for where, state, pattern in RULES[kind]:
        match = pattern.search(title if where == "title" else text)
        if match:
            return state, f"{where}:{match.group(0).strip()[:28]}"
    return "idle", "fallback"


def most_urgent(panes) -> dict[str, tuple[str, str]]:
    """{window_id: (state, kind)} from (window_id, state, kind) per agent pane.

    The first pane wins a tie, so the order of list-panes breaks it.
    """
    best: dict[str, tuple[str, str]] = {}
    for window, state, kind in panes:
        if window not in best or RANK[state] > RANK[best[window][0]]:
            best[window] = (state, kind)
    return best


def clear_ops(window: str) -> list[str]:
    return ["set-option", "-wqu", "-t", window, "@agent_status_emoji", ";",
            "set-option", "-wqu", "-t", window, "@agent_kind_color", ";"]


def plan(windows, want, have) -> list[str]:
    """tmux arguments that move every window's marks from have to want.

    want and have map window ids to [emoji, color]. have is None on the first
    run: then every window without an agent is cleared, so marks left by an
    earlier scanner do not survive.
    """
    ops: list[str] = []
    for window in windows:
        mark = want.get(window)
        if have is not None and have.get(window) == mark:
            continue
        if mark:
            ops += ["set-option", "-wq", "-t", window, "@agent_status_emoji", mark[0], ";",
                    "set-option", "-wq", "-t", window, "@agent_kind_color", mark[1], ";"]
        elif have is None or window in have:
            ops += clear_ops(window)
    return ops[:-1]


def capture(pane_ids: list[str]) -> dict[str, str] | None:
    """Visible screen of each pane through a single tmux client call.

    None when the call fails (a pane closed meanwhile): the caller then keeps
    the current marks instead of judging panes without their screens.
    """
    if not pane_ids:
        return {}
    args: list[str] = []
    for i, pane in enumerate(pane_ids):
        if args:
            args.append(";")
        args += ["capture-pane", "-p", "-J", "-t", pane,
                 ";", "display-message", "-p", _SEPARATOR % i]
    out = tmux(*args)
    if out is None:
        return None
    screens: dict[str, str] = {}
    lines: list[str] = []
    for line in out.splitlines():
        if len(screens) < len(pane_ids) and line == _SEPARATOR % len(screens):
            screens[pane_ids[len(screens)]] = "\n".join(lines)
            lines = []
        else:
            lines.append(line)
    return screens


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 and argv[1] in ("--print", "--clear") else "--update"
    run_dir = os.environ.get("TMUX_AGENT_UPDATE_DIR") or "."
    state_path = os.path.join(run_dir, "state.json")

    out = tmux("list-panes", "-a", "-F", _PANE_FORMAT)
    if out is None:
        return 0
    panes = [line.split("\t", 7) for line in out.splitlines() if line.count("\t") >= 7]
    windows = list(dict.fromkeys(pane[0] for pane in panes))

    if mode == "--clear":
        ops: list[str] = []
        for window in windows:
            ops += clear_ops(window)
        if ops:
            tmux(*ops[:-1])
        try:
            os.remove(state_path)
        except FileNotFoundError:
            pass
        print(f"cleared {len(windows)} windows")
        return 0

    agents = []
    for window, session, window_index, pane_index, pane, command, tty, title in panes:
        kind = kind_of(command, tty)
        if kind:
            agents.append((window, f"{session}:{window_index}.{pane_index}", pane, kind, title))
    screens = capture([agent[2] for agent in agents])
    if screens is None:
        return 0

    rows, judged = [], []
    for window, where, pane, kind, title in agents:
        state, reason = classify(kind, title, screens.get(pane, ""))
        rows.append((where, kind, state, reason))
        judged.append((window, state, kind))
    want = {window: [EMOJI[state], COLOR[kind]]
            for window, (state, kind) in most_urgent(judged).items()}

    if mode == "--print":
        for where, kind, state, reason in sorted(rows):
            print(f"{where:<28} {kind:<8} {EMOJI[state]} {state:<8} {reason}")
        print(f"-- {len(rows)} agent panes in {len(want)} of {len(windows)} windows")
        return 0

    try:
        with open(state_path, encoding="utf-8") as f:
            have = json.load(f)
    except (OSError, ValueError):
        have = None
    ops = plan(windows, want, have)
    if ops and tmux(*ops) is None:
        return 0  # keep the old state so the next scan retries
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(want, f)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
