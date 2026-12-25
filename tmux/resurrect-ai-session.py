#!/usr/bin/env python3
"""Enrich a tmux-resurrect snapshot with proven Codex/Claude resume IDs.

resurrect-ai-session.py STATE_FILE    tmux-resurrect's post-save-layout hook
resurrect-ai-session.py --restored STATE_FILE
                                      after a restore of that snapshot: its
                                      conversations wait to be seen running
                                      (see carry_over)
resurrect-ai-session.py --self-test   exit 0 when process inspection works on
                                      this platform, else 1 with the reason

tmux-resurrect runs the hook after the snapshot file is written and before
"last" is repointed at it.  resurrect-save passes:

  TMUX_RESURRECT_HOOK_OK         marker file that reports this hook's result
  TMUX_RESURRECT_PREVIOUS        the snapshot "last" points at now
  TMUX_RESURRECT_KEEP_AI         non-empty: systemd is shutting down
  TMUX_RESURRECT_TEARDOWN_QUERY  resurrect-save itself (--teardown-state)

A snapshot that lost a Codex/Claude session of the previous one while systemd
is tearing the workspace down is discarded here (see keep_previous).

Processes are inspected through /proc on Linux and through libproc and
sysctl (installer/darwin_proc.py) on macOS.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Callable, Iterable
import unicodedata


UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
ROLLOUT_UUID_RE = re.compile(
    r"rollout-[^/]*-([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\.jsonl$"
)
SESSION_META_MAX_BYTES = 64 * 1024
# Server option: conversations the last restore typed into their panes and no
# save has seen running yet (carry_over).
PENDING_OPTION = "@tmux-ai-pending"
# Line types tmux-resurrect's save.sh writes.
ROW_TYPES = {"pane", "window", "state", "grouped_session"}
# First word of the marker when the previous snapshot was kept instead.
KEPT_PREVIOUS = "kept-previous"

# macOS has no /proc. There the same facts (parent, start time, exact argv,
# open files) come from libproc and sysctl through installer/darwin_proc.py,
# which this script loads from its own checkout on first use. Linux never
# loads it: process_tree, open_codex_ids and child_commands keep their /proc
# code and only hand over to their darwin_* twins on macOS.
DARWIN = sys.platform == "darwin"
_darwin_proc = None  # installer/darwin_proc.py once it is known to work
_darwin_problem = None  # why it cannot be used, once that is known
_warned = False


def proc_stat(pid: int) -> tuple[int, int] | None:
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
        fields = text[text.rfind(")") + 2 :].split()
        return int(fields[1]), int(fields[19])
    except (OSError, ValueError, IndexError):
        return None


def proc_cmdline(pid: int) -> list[str]:
    try:
        return [
            item.decode(errors="replace")
            for item in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            if item
        ]
    except OSError:
        return []


def process_tree(root_pid: int) -> list[tuple[int, int, list[str]]]:
    if DARWIN:
        return darwin_process_tree(root_pid)
    children: dict[int, list[int]] = {}
    starts: dict[int, int] = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        stat = proc_stat(pid)
        if stat is not None:
            ppid, start = stat
            children.setdefault(ppid, []).append(pid)
            starts[pid] = start

    result: list[tuple[int, int, list[str]]] = []
    queue = [root_pid]
    seen: set[int] = set()
    while queue:
        pid = queue.pop(0)
        if pid in seen:
            continue
        seen.add(pid)
        queue.extend(children.get(pid, []))
        argv = proc_cmdline(pid)
        if argv:
            result.append((pid, starts.get(pid, 0), argv))
    return result


def _import_darwin_proc():
    """installer/darwin_proc.py of this checkout.

    tmux runs this script from the checkout's tmux/ directory, through the
    compatibility link, which resolve() follows: the checkout is two levels
    up. It goes first on sys.path for the import, so that another package
    named installer (pypa's, in site-packages) never stands in.
    """
    # The checkout is installer-owned source: importing from it must not
    # leave __pycache__ there.
    sys.dont_write_bytecode = True
    root = str(Path(__file__).resolve().parent.parent)
    added = root not in sys.path
    if added:
        sys.path.insert(0, root)
    try:
        from installer import darwin_proc
    finally:
        if added:
            sys.path.remove(root)
    return darwin_proc


def darwin_backend(warn: bool = True):
    """installer/darwin_proc.py when it can inspect processes, else None.

    Without it nothing about the programs in a pane can be proven, so every
    pane command is cleared, as on any system without /proc, and the
    snapshot is still saved: layout, directories and pane contents are
    restored, programs are not. That is said once on stderr (the tmux or
    launchd log), and --self-test reports it.
    """
    global _darwin_proc, _darwin_problem
    if _darwin_proc is None and _darwin_problem is None:
        try:
            module = _import_darwin_proc()
            if module.available():
                _darwin_proc = module
            else:
                _darwin_problem = module.unavailable_reason() or "no reason given"
        except Exception as error:  # a broken checkout must not stop the save
            _darwin_problem = f"cannot load installer/darwin_proc.py: {error}"
    if _darwin_proc is None and warn:
        warn_unavailable(_darwin_problem)
    return _darwin_proc


def warn_unavailable(problem: str | None) -> None:
    """One line on stderr per run, however many panes there are."""
    global _warned
    if _warned:
        return
    _warned = True
    print(
        f"resurrect AI hook: cannot inspect processes ({problem}); "
        "pane commands that cannot be proven are cleared from this snapshot",
        file=sys.stderr,
    )


def darwin_query(function, *args):
    """``function(*args)`` of installer/darwin_proc.py.

    Its calls answer None for whatever they cannot tell and are written
    never to raise. Should one raise all the same (on a macOS it does not
    know), that is a None too, with the warning: the save goes on without
    the commands that cannot be proven, instead of failing and keeping
    the previous snapshot.
    """
    try:
        return function(*args)
    except Exception as error:
        name = getattr(function, "__name__", "a call")
        warn_unavailable(f"darwin_proc.{name} failed: {error}")
        return None


def darwin_process_tree(root_pid: int) -> list[tuple[int, int, list[str]]]:
    """process_tree on macOS: the same walk over libproc's process table.

    The start time is in microseconds since the epoch (only its order
    matters). argv is exact, empty arguments included: macOS ps prints them
    too (as a double space), which requoted_command relies on.
    """
    backend = darwin_backend()
    if backend is None:
        return []
    pids = darwin_query(backend.all_pids)
    if pids is None:
        warn_unavailable("the process table cannot be read")
        return []
    children: dict[int, list[int]] = {}
    starts: dict[int, int] = {}
    for pid in pids:
        info = darwin_query(backend.bsd_info, pid)
        if info is not None:
            children.setdefault(info.ppid, []).append(pid)
            starts[pid] = round(info.start * 1000000)

    result: list[tuple[int, int, list[str]]] = []
    queue = [root_pid]
    seen: set[int] = set()
    while queue:
        pid = queue.pop(0)
        if pid in seen:
            continue
        seen.add(pid)
        queue.extend(children.get(pid, []))
        argv = darwin_query(backend.argv, pid)
        if argv:
            result.append((pid, starts.get(pid, 0), argv))
    return result


def program_name(name: str) -> str:
    """A program name as program_kind compares it: unchanged on Linux. On
    macOS, whose file systems ignore case by default, "Claude" or "CODEX"
    runs the same program as claude or codex, so in lower case."""
    return name.lower() if DARWIN else name


def program_kind(argv: list[str]) -> str | None:
    if not argv:
        return None
    name = program_name(Path(argv[0]).name)
    return name if name in {"codex", "claude"} else None


def codex_resume_id(argv: list[str]) -> str | None:
    value_options = {
        "-c", "--config", "--enable", "--disable", "-i", "--image",
        "-m", "--model", "--local-provider", "-p", "--profile",
        "-s", "--sandbox", "-a", "--ask-for-approval", "-C", "--cd",
        "--add-dir", "--remote", "--remote-auth-token-env",
    }
    bool_options = {
        "--oss", "--full-auto", "--dangerously-bypass-approvals-and-sandbox",
        "--dangerously-bypass-hook-trust", "--search", "--no-alt-screen",
        "--approve-for-me", "--worktree", "--strict-config",
        "--include-non-interactive", "-h", "--help", "-V", "--version",
        "--last", "--all",
    }
    index = 1
    found_resume = False
    session_id: str | None = None
    while index < len(argv):
        arg = argv[index]
        if arg == "--":
            break
        if arg in value_options:
            if index + 1 >= len(argv):
                return None
            index += 2
            continue
        if any(
            arg.startswith(option + "=")
            for option in value_options
            if option.startswith("--")
        ):
            index += 1
            continue
        if arg in bool_options:
            index += 1
            continue
        if arg.startswith("-"):
            return None
        if not found_resume:
            if arg != "resume":
                return None
            found_resume = True
        elif session_id is None:
            if not UUID_RE.fullmatch(arg):
                return None
            session_id = arg
        index += 1
    return session_id if found_resume else None


# How many values each option of Claude Code takes (`claude --help`, 2.1.358):
# "" none, "1" one, "?" at most one, "+" one or more. An option's values must
# be told from a prompt, which a resume never sends again.
CLAUDE_OPTIONS: dict[str, str] = {
    **dict.fromkeys((
        "--allow-account-switch", "--allow-dangerously-skip-permissions",
        "--ax-screen-reader", "--bare", "--bg", "--background", "--brief",
        "--chrome", "-c", "--continue", "--dangerously-skip-permissions",
        "--desktop", "--disable-slash-commands",
        "--exclude-dynamic-system-prompt-sections", "--fork-session",
        "--forward-subagent-text", "-h", "--help", "--ide",
        "--include-hook-events", "--include-partial-messages", "--no-chrome",
        "--no-session-persistence", "-p", "--print", "--replay-user-messages",
        "--restricted", "--safe-mode", "--strict-mcp-config", "--tmux",
        "--verbose", "-v", "--version",
    ), ""),
    **dict.fromkeys((
        "--agent", "--agents", "--append-system-prompt", "--autocompact",
        "--debug-file", "--effort", "--environment", "--fallback-model",
        "--input-format", "--json-schema", "--max-budget-usd", "--model",
        "-n", "--name", "--output-format", "--permission-mode",
        "--permission-prompts", "--plugin-dir", "--plugin-url",
        "--remote-control-session-name-prefix", "--session-id",
        "--setting-sources", "--settings", "--system-prompt",
        "--system-prompt-snapshot",
    ), "1"),
    **dict.fromkeys((
        "--cloud", "-d", "--debug", "--from-pr", "--prompt-suggestions",
        "--remote-control", "-r", "--resume", "--teleport", "-w", "--worktree",
    ), "?"),
    **dict.fromkeys((
        "--add-dir", "--allowedTools", "--allowed-tools", "--betas",
        "--disallowedTools", "--disallowed-tools", "--file", "--mcp-config",
        "--tools",
    ), "+"),
}
# Left out of the resume command: they choose or create the conversation,
# which --resume <id> names, or fetch something once.
CLAUDE_SESSION_OPTIONS = frozenset((
    "-r", "--resume", "-c", "--continue", "--session-id", "--fork-session",
    "--from-pr", "--teleport", "-w", "--worktree", "--tmux", "--file",
))
# Never given again without the user, who may not even be there after a
# reboot: the resumed session asks for permission like any other.
CLAUDE_BYPASS_OPTIONS = frozenset((
    "--dangerously-skip-permissions", "--allow-dangerously-skip-permissions",
))
# Not a conversation that a pane could take up again.
CLAUDE_ONE_SHOT_OPTIONS = frozenset((
    "-p", "--print", "--bg", "--background", "--cloud", "--desktop",
    "--environment", "--no-session-persistence", "-h", "--help", "-v",
    "--version",
))


def claude_resume_id(argv: list[str]) -> str | None:
    """The conversation argv names, when it names exactly one."""
    found: set[str] = set()
    for index, arg in enumerate(argv[1:], start=1):
        if arg == "--":
            break
        if arg == "--fork-session":
            return None  # the conversation is a new one, not the one named
        if arg in {"--resume", "-r"} and index + 1 < len(argv):
            candidate = argv[index + 1]
            if UUID_RE.fullmatch(candidate):
                found.add(candidate)
        elif arg.startswith("--resume="):
            candidate = arg.split("=", 1)[1]
            if UUID_RE.fullmatch(candidate):
                found.add(candidate)
    return next(iter(found)) if len(found) == 1 else None


def claude_flags(argv: list[str]) -> list[str] | None:
    """The options to resume a Claude session with, or None when argv does
    not tell.

    Everything the user started it with is kept: leaving out one of
    --disallowedTools, --permission-mode, --tools, --setting-sources,
    --strict-mcp-config ... would give the resumed session rights the user
    had taken away. Only what names the conversation, a prompt and the
    permission bypasses are left out. An option this table does not know is
    kept as well, unless the word after it could be its value or a prompt:
    then nothing is resumed, rather than something else.
    """
    kept: list[str] = []
    index = 1
    while index < len(argv):
        arg = argv[index]
        index += 1
        if arg == "--":
            break  # only a prompt follows
        if not arg.startswith("-"):
            continue  # a prompt
        name, joined, value = arg.partition("=") if arg.startswith("--") else (arg, "", "")
        takes = CLAUDE_OPTIONS.get(name)
        words = [arg]
        if not joined and takes is None:
            if index < len(argv) and not argv[index].startswith("-"):
                return None
        elif not joined and takes == "1":
            if index == len(argv):
                return None
            value = argv[index]
            words.append(value)
            index += 1
        elif not joined and takes:
            while index < len(argv) and not argv[index].startswith("-"):
                words.append(argv[index])
                index += 1
                if takes == "?":
                    break
            if takes == "+" and len(words) == 1:
                return None  # its values are missing (/proc drops an empty one)
        if name in CLAUDE_ONE_SHOT_OPTIONS:
            return None
        if (
            name in CLAUDE_SESSION_OPTIONS or name in CLAUDE_BYPASS_OPTIONS
            or (name == "--permission-mode" and value == "bypassPermissions")
        ):
            continue
        kept.extend(words)
    return kept


# A restore types the command before the pane's shell may be reading. Until
# then the terminal keeps one line of at most 1024 (macOS) or 4096 (Linux)
# bytes and drops the rest of a longer one.
TYPED_LINE_MAX = 1000 if DARWIN else 4000
# What a shell takes literally. (Not shlex's set: a word that starts with "="
# is a command lookup in zsh.)
PLAIN_WORD_RE = re.compile(r"[A-Za-z0-9_@%+:,./-][A-Za-z0-9_@%+=:,./-]*")


def shell_word(word: str) -> str:
    if PLAIN_WORD_RE.fullmatch(word):
        return word
    quoted = shlex.quote(word)
    return quoted if quoted != word else f"'{word}'"


def shell_line(words: Iterable[str]) -> str:
    """The words as one shell command line, each read back as it is."""
    return " ".join(shell_word(word) for word in words)


def typeable(words: Iterable[str]) -> bool:
    """Whether a restore can type these words into a pane's shell unchanged:
    printable, decodable, and no longer than the terminal keeps."""
    words = list(words)
    return (
        all(word.isprintable() and "\ufffd" not in word for word in words)
        and len(shell_line(words).encode()) <= TYPED_LINE_MAX
    )


def codex_hooks_disabled(argv: list[str]) -> bool:
    for index, arg in enumerate(argv):
        if arg == "--":
            break
        if arg == "--disable=hooks":
            return True
        if arg == "--disable" and index + 1 < len(argv) and argv[index + 1] == "hooks":
            return True
    return False


def open_codex_ids(pid: int) -> tuple[list[str], list[tuple[Path, str]]] | None:
    """The thread IDs of the writer locks and rollouts pid holds open. None
    only on macOS, when that cannot be told (darwin_open_codex_ids)."""
    if DARWIN:
        return darwin_open_codex_ids(pid)
    locks: list[str] = []
    rollouts: list[tuple[Path, str]] = []
    try:
        fds = list(Path(f"/proc/{pid}/fd").iterdir())
    except OSError:
        return locks, rollouts
    session_root = str(Path.home() / ".codex/sessions") + "/"
    for fd in fds:
        try:
            raw_target = os.readlink(fd)
            target = Path(raw_target)
        except OSError:
            continue
        if (
            target.parent.name == "thread-writer-locks"
            and target.suffix == ".lock"
            and UUID_RE.fullmatch(target.stem)
        ):
            locks.append(target.stem)
        if raw_target.startswith(session_root):
            match = ROLLOUT_UUID_RE.search(raw_target)
            if match:
                rollouts.append((target, match.group(1)))
    return sorted(set(locks)), sorted(set(rollouts))


def codex_session_prefixes() -> tuple[str, ...]:
    """Where an open rollout must be for darwin_open_codex_ids: ~/.codex/
    sessions/ as HOME names it, resolved, and resolved under
    /System/Volumes/Data, the volume behind the firmlinked home folders,
    in case libproc names a file that way. In NFC, as darwin_open_codex_ids
    compares them: APFS takes every Unicode normalization of a name for
    the same name, so the kernel may spell it differently than HOME."""
    root = str(Path.home() / ".codex/sessions")
    real = os.path.realpath(root)
    prefixes = {root + "/", real + "/", "/System/Volumes/Data" + real + "/"}
    return tuple(sorted(unicodedata.normalize("NFC", prefix) for prefix in prefixes))


def darwin_open_codex_ids(pid: int) -> tuple[list[str], list[tuple[Path, str]]] | None:
    """open_codex_ids on macOS: the same checks, on libproc's names for the
    files pid holds open. None when darwin_proc cannot read them all (its
    "cannot tell": one descriptor it fails on voids the whole list, where
    /proc skips just that one). That is not "no live ID": a lock pid holds
    must never look absent, or ai_resume_command would save argv's stale ID."""
    backend = darwin_backend()
    files = darwin_query(backend.open_vnodes, pid) if backend is not None else None
    if files is None:
        return None
    locks: list[str] = []
    rollouts: list[tuple[Path, str]] = []
    session_roots = codex_session_prefixes()
    for entry in files:
        raw_target = entry.path
        if entry.nlink == 0 or not raw_target.startswith("/"):
            # Unlinked, or the kernel has no name for it. On Linux such a
            # file reads "<path> (deleted)", which neither check matches.
            continue
        target = Path(raw_target)
        if (
            target.parent.name == "thread-writer-locks"
            and target.suffix == ".lock"
            and UUID_RE.fullmatch(target.stem)
        ):
            locks.append(target.stem)
        if unicodedata.normalize("NFC", raw_target).startswith(session_roots):
            match = ROLLOUT_UUID_RE.search(raw_target)
            if match:
                rollouts.append((target, match.group(1)))
    return sorted(set(locks)), sorted(set(rollouts))


def session_metadata(
    conversation_id: str, rollouts: Iterable[tuple[Path, str]]
) -> dict[str, object] | None:
    paths = [path for path, candidate in rollouts if candidate == conversation_id]
    paths.extend(sorted((Path.home() / ".codex/sessions").glob(
        f"*/*/*/*{conversation_id}.jsonl"
    )))
    seen: set[Path] = set()
    for path in paths:
        if path in seen:
            continue
        seen.add(path)
        try:
            with path.open("r", encoding="utf-8") as stream:
                line = stream.readline(SESSION_META_MAX_BYTES + 1)
        except (OSError, UnicodeDecodeError):
            continue
        if len(line) > SESSION_META_MAX_BYTES:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict) or item.get("type") != "session_meta":
            continue
        payload = item.get("payload")
        if isinstance(payload, dict) and payload.get("id") == conversation_id:
            return payload
    return None


def metadata_is_root(payload: dict[str, object]) -> bool:
    source = payload.get("source")
    if (
        payload.get("thread_source") == "subagent"
        or payload.get("parent_thread_id")
        or (isinstance(source, dict) and "subagent" in source)
    ):
        return False
    return payload.get("thread_source") == "user" or (
        isinstance(source, str) and source in {"cli", "vscode", "exec"}
    )


def process_started(pid: int) -> float | None:
    """When pid started, in seconds since the epoch; None: cannot tell."""
    if DARWIN:
        backend = darwin_backend()
        info = darwin_query(backend.bsd_info, pid) if backend is not None else None
        return None if info is None else info.start
    stat = proc_stat(pid)
    if stat is None:
        return None
    try:
        for line in Path("/proc/stat").read_text().splitlines():
            if line.startswith("btime "):
                return int(line.split()[1]) + stat[1] / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        pass
    return None


def parent_pid(pid: int) -> int | None:
    if DARWIN:
        backend = darwin_backend()
        info = darwin_query(backend.bsd_info, pid) if backend is not None else None
        return None if info is None else info.ppid
    stat = proc_stat(pid)
    return None if stat is None else stat[0]


def process_environment(pid: int) -> dict[str, str] | None:
    """The environment pid was started with; None: cannot tell."""
    if DARWIN:
        backend = darwin_backend()
        # Empty: macOS may withhold it.
        return (darwin_query(backend.environ, pid) if backend is not None else None) or None
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return None
    pairs = (item.decode(errors="replace").partition("=") for item in raw.split(b"\0"))
    return {key: value for key, joined, value in pairs if joined and key} or None


def claude_config_dir(pid: int) -> Path | None:
    """The directory the Claude process pid keeps its state in: the
    CLAUDE_CONFIG_DIR it was started with, else ~/.claude. None when its
    environment cannot be read."""
    environment = process_environment(pid)
    if environment is None:
        return None
    declared = environment.get("CLAUDE_CONFIG_DIR", "")
    return Path(declared) if declared.startswith("/") else Path.home() / ".claude"


def read_session_file(path: Path) -> dict[str, object] | None:
    """Claude's sessions/<pid>.json. Claude rewrites it while it runs, so a
    half-written one is read again."""
    for attempt in range(3):
        if attempt:
            time.sleep(0.05)
        try:
            with path.open("r", encoding="utf-8") as stream:
                raw = stream.read(SESSION_META_MAX_BYTES + 1)
        except (OSError, UnicodeDecodeError):
            return None
        if len(raw) > SESSION_META_MAX_BYTES:
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        return data if isinstance(data, dict) else None
    return None


def claude_session(pid: int) -> tuple[str, Path] | None:
    """(conversation ID, configuration directory) from the session file of
    the running Claude pid, or None.

    The file follows the conversation: /clear and /resume inside the TUI
    change it, but never argv. After a crash a file may outlive its process
    and its pid may come back, so one written before pid started is not
    pid's. When the environment cannot be read, every ~/.claude* directory
    is asked and exactly one must answer.
    """
    directory = claude_config_dir(pid)
    directories = [directory] if directory is not None else sorted(
        path for path in Path.home().glob(".claude*") if path.is_dir()
    )
    started = process_started(pid)
    found: list[tuple[str, Path]] = []
    for candidate in directories:
        data = read_session_file(candidate / f"sessions/{pid}.json")
        if data is None or data.get("pid") != pid:
            continue
        since = data.get("startedAt")  # milliseconds
        if (
            started is not None and isinstance(since, (int, float))
            and since / 1000 < started - 5
        ):
            continue
        value = data.get("sessionId")
        if isinstance(value, str) and UUID_RE.fullmatch(value):
            found.append((value, candidate))
    return found[0] if len(found) == 1 else None


def claude_metadata_id(pid: int) -> str | None:
    session = claude_session(pid)
    return None if session is None else session[0]


def claude_transcript_exists(directory: Path, conversation_id: str) -> bool:
    return any(directory.glob(f"projects/*/{conversation_id}.jsonl"))


# Directories of versioned installs: a launcher found there stops working at
# the next update (the native installer's versions/, Homebrew's Cellar and
# Caskroom).
VERSIONED_INSTALL_PARTS = ("/versions/", "/Cellar/", "/Caskroom/")
# Homebrew's bin directories (Apple silicon, Intel): a tmux server that
# launchd started may not have them on PATH.
DARWIN_CLAUDE_LAUNCHERS = ("/opt/homebrew/bin/claude", "/usr/local/bin/claude")
# Sets another profile's CLAUDE_CONFIG_DIR for a resumed Claude, as
# resurrect.conf's @resurrect-processes spells it.
ENV_PROGRAM = "/usr/bin/env"
# resurrect.conf's @resurrect-processes pattern "/[^[:space:]]*/claude", as a
# whole path. \S also excludes every other Unicode space, so nothing it
# accepts can hold a character [[:space:]] matches in any locale.
RESTORABLE_LAUNCHER_RE = re.compile(r"/\S*/claude")


def claude_executable(exec_path: str | None = None) -> str | None:
    """Absolute Claude launcher to restore with (stable across updates).

    The live process argv[0] may point into a versioned install directory, so
    use the launcher found on PATH at save time, else ~/.local/bin/claude.
    resurrect.conf's @resurrect-processes matches any absolute path ending in
    /claude, so both forms are restored.

    On macOS (darwin_claude_executable) the launcher the live process was
    started with comes first.
    """
    if DARWIN:
        return darwin_claude_executable(exec_path)
    found = shutil.which("claude")
    if found and os.path.isabs(found):
        return found
    return str(Path.home() / ".local/bin/claude")


def darwin_claude_executable(exec_path: str | None) -> str | None:
    """claude_executable on macOS.

    ``exec_path`` is the path the live process was started with (execve's,
    as the shell found it on PATH: ~/.local/bin/claude or
    /opt/homebrew/bin/claude, not the versioned file such a symlink points
    to). It comes first because the tmux server that runs this hook may
    have been started by launchd, with a PATH that lacks the launcher. Then
    PATH, ~/.local/bin/claude and Homebrew's bin directories. A candidate
    counts only when it is an executable file and resurrect.conf's
    "/[^[:space:]]*/claude" matches it; without one this is None and the
    pane stays unresolved (cleared).
    """
    candidates: list[str] = []
    if exec_path and not any(part in exec_path for part in VERSIONED_INSTALL_PARTS):
        candidates.append(exec_path)
    found = shutil.which("claude")
    if found:
        candidates.append(found)
    candidates.append(str(Path.home() / ".local/bin/claude"))
    candidates.extend(DARWIN_CLAUDE_LAUNCHERS)
    for candidate in candidates:
        if (
            restorable_launcher(candidate)
            and os.path.isfile(candidate)
            and os.access(candidate, os.X_OK)
        ):
            return candidate
    return None


def restorable_launcher(path: str) -> bool:
    """An absolute, printable path without whitespace that ends in /claude,
    which is what resurrect.conf's @resurrect-processes restores."""
    return bool(RESTORABLE_LAUNCHER_RE.fullmatch(path)) and path.isprintable()


def launcher_path(pid: int) -> str | None:
    """The path pid was started with, on macOS; None on Linux, where
    claude_executable does not use it."""
    if not DARWIN:
        return None
    backend = darwin_backend()
    return darwin_query(backend.exec_path, pid) if backend is not None else None


def outermost(candidates: list[tuple], root: int) -> list[tuple]:
    """The candidates that no other candidate started: the program the pane
    shows, not a claude or codex that one runs as a tool."""
    pids = {candidate[0] for candidate in candidates}
    result = []
    for candidate in candidates:
        seen = {candidate[0]}
        pid = None if candidate[0] == root else parent_pid(candidate[0])
        while pid not in (None, 0, 1, root) and pid not in pids and pid not in seen:
            seen.add(pid)
            pid = parent_pid(pid)
        if pid not in pids:
            result.append(candidate)
    return result


def claude_resume_command(candidates: list[tuple]) -> list[str]:
    """The command that takes up the conversation of these Claude processes
    again; [] when it cannot be proven or typed."""
    sessions: dict[str, tuple[int, list[str], Path | None]] = {}
    for pid, _, argv, _ in candidates:
        session = claude_session(pid)
        if session is not None:
            conversation_id, directory = session
            if not claude_transcript_exists(directory, conversation_id):
                return []  # nothing said yet: there is nothing to resume
        else:
            # Before the conversation opens (the folder trust question) argv
            # is all there is.
            conversation_id, directory = claude_resume_id(argv), claude_config_dir(pid)
            if conversation_id is None:
                return []
        sessions.setdefault(conversation_id, (pid, argv, directory))
    if len(sessions) != 1:
        return []
    ((conversation_id, (pid, argv, directory)),) = sessions.items()
    flags = claude_flags(argv)
    launcher = claude_executable(launcher_path(pid))
    if flags is None or launcher is None:
        return []
    command = [launcher, *flags, "--resume", conversation_id]
    if directory is not None and directory != Path.home() / ".claude":
        # Another profile: only there does the conversation exist.
        if re.search(r"\s", str(directory)):
            return []  # resurrect.conf's pattern would not match it
        command = [ENV_PROGRAM, f"CLAUDE_CONFIG_DIR={directory}", *command]
    if not typeable(command):
        print(
            f"resurrect AI hook: the command of Claude conversation {conversation_id} "
            "cannot be typed back (too long, or a control character in it); "
            "its pane is saved without it",
            file=sys.stderr,
        )
        return []
    return command


def ai_resume_command(pane_pid: int) -> list[str] | None:
    candidates = [
        (pid, start, argv, program_kind(argv))
        for pid, start, argv in process_tree(pane_pid)
        if program_kind(argv) is not None
    ]
    if not candidates:
        return None
    shown = outermost(candidates, pane_pid)
    kinds = {kind for _, _, _, kind in shown}
    if len(kinds) != 1:
        return []
    kind = next(iter(kinds))
    if kind == "claude":
        return claude_resume_command(shown)
    # Codex's launcher and the program it starts both count: either may hold
    # the thread's files open.
    candidates = [candidate for candidate in candidates if candidate[3] == kind]
    candidates.sort(key=lambda item: (item[1], item[0]))

    explicit = {
        value
        for _, _, argv, _ in candidates
        for value in (codex_resume_id(argv),)
        if value is not None
    }
    if len(explicit) > 1:
        return []
    # The live thread (writer lock / open rollout) wins over the command line:
    # /new or /resume inside the TUI switches threads without changing argv,
    # so a "codex resume <id>" argv only names the thread the process began
    # with.
    locks: set[str] = set()
    rollouts: set[tuple[Path, str]] = set()
    for pid, _, _, _ in candidates:
        found = open_codex_ids(pid)
        if found is None:  # macOS: its open files cannot be read
            return []
        candidate_locks, candidate_rollouts = found
        locks.update(candidate_locks)
        rollouts.update(candidate_rollouts)
    live_ids = locks | {item[1] for item in rollouts}
    root_ids = {
        value
        for value in live_ids
        if (payload := session_metadata(value, rollouts)) is not None
        and metadata_is_root(payload)
    }
    if len(root_ids) == 1:
        conversation_id = next(iter(root_ids))
    elif explicit and not root_ids and live_ids <= explicit:
        # No verified root: the argv ID stands only when no live evidence
        # contradicts it (none at all, or only that same ID).
        conversation_id = next(iter(explicit))
    else:
        return []

    source_argv = next(
        (argv for _, _, argv, _ in candidates if codex_resume_id(argv) == conversation_id),
        candidates[0][2],
    )
    command = ["codex", "resume", conversation_id]
    if codex_hooks_disabled(source_argv):
        command.extend(("--disable", "hooks"))
    return command


def child_commands(pane_pid: int) -> list[list[str]]:
    """argv of every direct child of the pane process (what resurrect's
    default "ps" save strategy records as the pane command)."""
    if DARWIN:
        return darwin_child_commands(pane_pid)
    result: list[list[str]] = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return result
    for entry in entries:
        if not entry.isdigit():
            continue
        stat = proc_stat(int(entry))
        if stat is not None and stat[0] == pane_pid:
            argv = proc_cmdline(int(entry))
            if argv:
                result.append(argv)
    return result


def darwin_child_commands(pane_pid: int) -> list[list[str]]:
    """child_commands on macOS, with each child's exact argv."""
    backend = darwin_backend()
    if backend is None:
        return []
    pids = darwin_query(backend.children, pane_pid)
    if pids is None:
        warn_unavailable("the process table cannot be read")
        return []
    result: list[list[str]] = []
    for pid in pids:
        argv = darwin_query(backend.argv, pid)
        if argv:
            result.append(argv)
    return result


def requoted_command(saved: str, children: Iterable[list[str]]) -> str:
    """Shell-quoted form of the saved pane command, or "" when unproven.

    resurrect's "ps" strategy stores argv joined by spaces with no quoting,
    and a restore types that text into the pane's shell.  Rebuild it quoted
    (shell_line) from the live argv it came from; when no live child matches
    the saved text exactly, or it cannot be typed back safely (control
    characters, undecodable bytes, too long), keep nothing.
    """
    if not saved:
        return ""
    matches = {
        tuple(argv) for argv in children
        if " ".join(argv) == saved
    }
    if len(matches) != 1:
        return ""
    argv = list(next(iter(matches)))
    return shell_line(argv) if typeable(argv) else ""


def live_pane_table() -> dict[tuple[str, str, str], dict[str, object]]:
    """Every live pane by (session, window index, pane index)."""
    names = ("pid", "active", "command", "path", "title")
    pane_format = "\t".join((
        "#{session_name}", "#{window_index}", "#{pane_index}", "#{pane_pid}",
        "#{pane_active}", "#{pane_current_command}", "#{pane_current_path}",
        "#{pane_title}",  # last: a title may hold anything, even a tab
    ))
    completed = subprocess.run(
        ["tmux", "list-panes", "-a", "-F", pane_format],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    result: dict[tuple[str, str, str], dict[str, object]] = {}
    for line in completed.stdout.split("\n"):
        if not line:
            continue
        fields = line.split("\t", 3 + len(names) - 1)
        if len(fields) != 3 + len(names) or not fields[3].isdigit():
            raise RuntimeError("unexpected tmux list-panes row")
        key = (fields[0], fields[1], fields[2])
        if key in result:
            raise RuntimeError(f"duplicate live pane key: {key!r}")
        pane: dict[str, object] = dict(zip(names, fields[3:]))
        pane["pid"] = int(fields[3])
        result[key] = pane
    return result


def live_panes() -> dict[tuple[str, str, str], int]:
    """The pid of every live pane by (session, window index, pane index)."""
    return {key: int(pane["pid"]) for key, pane in live_pane_table().items()}


def shifted(fields: list[str]) -> bool:
    """Whether save.sh wrote this pane row with its fields out of place.

    save.sh reads tmux's output with `IFS=$'\\t' read`, and bash merges an
    empty field into its neighbour when IFS is whitespace, as a tab is.  With
    an empty pane title every field after it moves one place left: the
    directory lands in the title, the pane's active flag in the directory,
    and so on.  restore.sh then opens the pane in $HOME and loses its
    command.  The fields before the title, the pane's key among them, are
    still right.
    """
    return len(fields) != 11 or not fields[7].startswith(":")


def rebuilt_row(
    fields: list[str], pane: dict[str, object], children: list[list[str]]
) -> list[str]:
    """The pane row save.sh meant to write, from the live pane."""
    path = str(pane["path"])
    # Never empty again, or restore.sh's own `read` shifts the row.
    title = re.sub(r"[\t\n]", " ", str(pane["title"])) or Path(path).name or "-"
    # save.sh writes `echo $dir | sed 's/ /\\ /'`: the words joined by single
    # spaces, the first space escaped.
    directory = " ".join(path.split()).replace(" ", "\\ ", 1)
    # save.sh's ps strategy: the command line of the pane's child process.
    full = " ".join(children[0]) if len(children) == 1 else ""
    return fields[:6] + [title, ":" + directory, str(pane["active"]),
                         str(pane["command"]), ":" + full]


def enrich_state(
    lines: Iterable[str],
    panes: dict[tuple[str, str, str], int],
    identity: Callable[[int], list[str] | None] | None = None,
    commands: Callable[[int], list[list[str]]] | None = None,
    details: dict[tuple[str, str, str], dict[str, object]] | None = None,
) -> list[str]:
    identity = identity or ai_resume_command
    commands = commands or child_commands
    result: list[str] = []
    seen: set[tuple[str, str, str]] = set()
    for line in lines:
        ending = "\n" if line.endswith("\n") else ""
        body = line[:-1] if ending else line
        fields = body.split("\t")
        if fields[0] != "pane":
            # Anything but save.sh's own rows is the rest of a full command
            # that ran over several lines (its ps strategy found more than
            # one process); restore.sh would misread it.
            if fields[0] in ROW_TYPES:
                result.append(line)
            continue
        if len(fields) < 6:
            raise RuntimeError("unexpected tmux-resurrect pane row")
        key = (fields[1], fields[2], fields[5])
        if key in seen:
            raise RuntimeError(f"duplicate snapshot pane key: {key!r}")
        seen.add(key)
        if key not in panes:
            raise RuntimeError(f"snapshot pane is not live: {key!r}")
        if shifted(fields):
            if details is None or key not in details:
                raise RuntimeError("unexpected tmux-resurrect pane row")
            fields = rebuilt_row(fields, details[key], commands(panes[key]))
        command = identity(panes[key])
        if command is not None:
            fields[10] = ":" + (shell_line(command) if command else "")
        elif program_name(fields[9]) in {"codex", "claude"} or saved_command_is_ai(fields[10]):
            fields[10] = ":"
        else:
            saved = fields[10][1:] if fields[10].startswith(":") else fields[10]
            fields[10] = ":" + requoted_command(saved, commands(panes[key]))
        result.append("\t".join(fields) + ending)
    return result


def saved_command_is_ai(full_command: str) -> bool:
    command = full_command[1:] if full_command.startswith(":") else full_command
    return bool(re.search(
        r"(?<![A-Za-z0-9_.-])(?:[^\s;|&()'\"]*/)?(?:codex|claude)"
        r"(?=[\s;|&()'\"]|$)",
        command,
        # program_kind's case rule: macOS runs CODEX as codex.
        re.IGNORECASE if DARWIN else 0,
    ))


def resume_command(command: str) -> tuple[str, str] | None:
    """(kind, conversation ID) when `command` is exactly what this hook
    writes for a proven Codex/Claude session, quoting included, else None."""
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if shell_line(words) != command:
        return None  # a shell would read something else in it
    if words[:2] == ["codex", "resume"]:
        if (len(words) > 2 and UUID_RE.fullmatch(words[2])
                and words[3:] in ([], ["--disable", "hooks"])):
            return "codex", words[2].lower()
        return None
    if words[:1] == [ENV_PROGRAM]:
        if len(words) < 2 or not words[1].startswith("CLAUDE_CONFIG_DIR=/"):
            return None
        words = words[2:]
    if len(words) < 3 or not (words[0].startswith("/") and Path(words[0]).name == "claude"):
        return None
    if words[-2] != "--resume" or not UUID_RE.fullmatch(words[-1]):
        return None
    if claude_flags(words[:-2]) != words[1:-2]:
        return None
    return "claude", words[-1].lower()


def resumed_claude(command: str) -> tuple[str, Path]:
    """(launcher, configuration directory) of a Claude resume command."""
    words = shlex.split(command)
    if words[0] != ENV_PROGRAM:
        return words[0], Path.home() / ".claude"
    return words[2], Path(words[1].partition("=")[2])


def resume_rows(
    lines: Iterable[str],
) -> list[tuple[tuple[str, str, str], tuple[str, str]]]:
    """((session, window index, pane index), (command field, conversation
    ID)) of every pane row that holds a Codex/Claude resume command."""
    rows = []
    for line in lines:
        fields = line.rstrip("\n").split("\t")
        if len(fields) != 11 or fields[0] != "pane":
            continue
        parsed = resume_command(fields[10].removeprefix(":"))
        if parsed is not None:
            rows.append(((fields[1], fields[2], fields[5]), (fields[10], parsed[1])))
    return rows


def ai_session_ids(lines: Iterable[str]) -> set[str]:
    """Conversation IDs of the Codex/Claude resume commands in a snapshot."""
    return {conversation_id for _, (_, conversation_id) in resume_rows(lines)}


def previous_snapshot() -> bytes | None:
    """The snapshot "last" points at now, as resurrect-save named it."""
    value = os.environ.get("TMUX_RESURRECT_PREVIOUS")
    if not value:
        return None
    try:
        return Path(value).read_bytes()
    except OSError:
        return None


def snapshot_lines(content: bytes) -> list[str]:
    return content.decode("utf-8", errors="replace").split("\n")


def pending_conversations() -> set[str]:
    """What PENDING_OPTION of this tmux server names."""
    try:
        completed = subprocess.run(
            ["tmux", "show-option", "-gqv", PENDING_OPTION], text=True, timeout=15,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    return {value.lower() for value in UUID_RE.findall(completed.stdout)}


def set_pending(conversations: Iterable[str]) -> None:
    try:
        subprocess.run(
            ["tmux", "set-option", "-gq", PENDING_OPTION, " ".join(sorted(conversations))],
            timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def carry_over(
    enriched: list[str], previous: bytes | None, pending: set[str]
) -> tuple[list[str], set[str]]:
    """The rows with the restored conversations that have not come up yet,
    and which those are.

    A restore only types the resume commands. The programs can take minutes
    to appear (every login item competes after a boot) or fail (no network
    yet), and a save in between finds an idle shell. Replacing "last" with
    that would lose the conversations for good if the machine went down
    again. So until a save has seen a restored conversation running once, its
    pane keeps the command it was restored with, unless the pane shows
    something else by now. One that did run and then ended was ended by the
    user, and is dropped as usual.
    """
    waiting = pending - ai_session_ids(enriched)
    if not waiting or previous is None:
        return enriched, set()
    commands = {
        key: value for key, value in resume_rows(snapshot_lines(previous))
        if value[1] in waiting
    }
    result: list[str] = []
    kept: set[str] = set()
    for line in enriched:
        ending = "\n" if line.endswith("\n") else ""
        fields = line.removesuffix("\n").split("\t")
        if len(fields) == 11 and fields[0] == "pane" and fields[10] == ":":
            command, conversation_id = commands.get(
                (fields[1], fields[2], fields[5]), (None, None)
            )
            if command is not None:
                fields[10] = command
                kept.add(conversation_id)
                line = "\t".join(fields) + ending
        result.append(line)
    return result, kept


def teardown_in_progress() -> bool:
    """Whether systemd began stopping the panes or the session during this save.

    resurrect-save checked before the save started; this asks again, only
    when a session of the previous snapshot is missing, because a shutdown may
    begin while the save is running.
    """
    script = os.environ.get("TMUX_RESURRECT_TEARDOWN_QUERY")
    if not script:
        return False
    try:
        completed = subprocess.run(
            [script, "--teardown-state"], text=True, timeout=15,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.stdout.strip() in {"panes", "stopping"}


def keep_previous(
    enriched: Iterable[str], previous: bytes | None
) -> tuple[bytes, list[str]] | None:
    """The previous snapshot's bytes when it must stay "last", else None.

    At shutdown systemd stops Codex and Claude before (or while) the stop
    hook's save runs, so the new snapshot holds idle shells where sessions
    were.  It may not replace the snapshot that still names them.  Outside a
    teardown a missing session was ended by the user and is dropped as usual.
    """
    if previous is None:
        return None
    lost = sorted(ai_session_ids(snapshot_lines(previous)) - ai_session_ids(enriched))
    if not lost:
        return None
    if not os.environ.get("TMUX_RESURRECT_KEEP_AI") and not teardown_in_progress():
        return None
    return previous, lost


def full_fsync(fd: int) -> None:
    """macOS: fsync() leaves the data in the drive's write cache, so a power
    loss right after a save could leave the snapshot that 'last' points to
    empty or cut short. F_FULLFSYNC flushes that cache as well; a file
    system that refuses it (some network mounts) keeps what fsync gave."""
    import fcntl

    command = getattr(fcntl, "F_FULLFSYNC", None)
    if command is None:
        return
    try:
        fcntl.fcntl(fd, command)
    except OSError:
        pass


def atomic_write(path: Path, content: str | bytes) -> None:
    data = content.encode("utf-8") if isinstance(content, str) else content
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent,
            prefix=f".{path.name}.", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            if DARWIN:
                full_fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def run(state_path: Path) -> None:
    marker_value = os.environ.get("TMUX_RESURRECT_HOOK_OK")
    marker = Path(marker_value) if marker_value else Path(str(state_path) + ".ai-ok")
    marker.unlink(missing_ok=True)
    lines = state_path.read_text(encoding="utf-8").splitlines(keepends=True)
    table = live_pane_table()
    enriched = enrich_state(
        lines, {key: int(pane["pid"]) for key, pane in table.items()}, details=table,
    )
    previous = previous_snapshot()
    pending = pending_conversations()
    enriched, waiting = carry_over(enriched, previous, pending)
    kept = keep_previous(enriched, previous)
    if kept is not None:
        # Byte for byte the snapshot "last" already points at: upstream then
        # finds nothing changed, deletes this file and leaves "last" alone.
        content, lost = kept
        atomic_write(state_path, content)
        atomic_write(marker, f"{KEPT_PREVIOUS} {' '.join(lost)}\n")
        return
    atomic_write(state_path, "".join(enriched))
    atomic_write(marker, state_path.name + "\n")
    if waiting != pending:
        set_pending(waiting)


def note_restored(state_path: Path) -> None:
    """After a restore of this snapshot: its conversations are waited for."""
    set_pending(ai_session_ids(snapshot_lines(state_path.read_bytes())))


# --self-test starts a child with these arguments (an empty one, one with a
# space, one in Hangul) and holds a file named like Codex's
# thread-writer-locks/<uuid>.lock in a directory with a space and Hangul in
# its name: exact argv and exact file names are what the hook depends on.
SELF_TEST_ARGS = ("", "two words", "\ud55c\uae00")
SELF_TEST_ID = "00000000-0000-4000-8000-000000000000"
SELF_TEST_CHILD = (
    "import sys; sys.stdout.write('ready\\n'); sys.stdout.flush(); sys.stdin.read()"
)


def self_test_problem() -> str | None:
    """Why process inspection does not work here, or None when it does.

    It drives the hook's own functions: child_commands and process_tree
    must show a child's exact argv, and open_codex_ids a lock file this
    process holds open.
    """
    if DARWIN:
        if darwin_backend(warn=False) is None:
            return _darwin_problem
    elif not os.path.isdir("/proc/self/fd"):
        return "/proc is not available"
    arguments = ["-c", SELF_TEST_CHILD, *SELF_TEST_ARGS]
    # The /proc reader drops empty arguments; the macOS argv keeps them.
    expected = arguments if DARWIN else [arg for arg in arguments if arg]
    child = subprocess.Popen(
        [sys.executable, *arguments], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    try:
        ready, _, _ = select.select([child.stdout], [], [], 10)
        if not ready or child.stdout.readline() != b"ready\n":
            return "the test child process did not start"
        # argv[0] is not compared: a framework Python (python.org, Homebrew,
        # Xcode) re-executes itself as Python.app, which replaces it.
        if not any(argv[1:] == expected for argv in child_commands(os.getpid())):
            return "the exact argv of a child process cannot be read"
        if not any(
            pid == child.pid and argv[1:] == expected
            for pid, _, argv in process_tree(os.getpid())
        ):
            return "the process tree does not show a child process"
    finally:
        child.stdin.close()  # end of input: the child exits
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        child.stdout.close()
    with tempfile.TemporaryDirectory(prefix="resurrect-self-test.") as directory:
        lock = Path(directory, "two words \ud55c\uae00", "thread-writer-locks",
                    f"{SELF_TEST_ID}.lock")
        lock.parent.mkdir(parents=True)
        with lock.open("w"):
            found = open_codex_ids(os.getpid())
        if found is None or SELF_TEST_ID not in found[0]:
            return "the files a process holds open cannot be read"
    return None


def self_test() -> int:
    """--self-test: 0 when process inspection works here, else 1 with the
    reason on stderr. Without it every pane command would be cleared, so
    install, repair and status run this to report that instead of letting
    saves look complete."""
    try:
        problem = self_test_problem()
    except Exception as error:  # an unexpected failure is a failed test
        problem = f"unexpected error: {error}"
    if problem:
        print(f"resurrect AI hook self-test failed on {sys.platform}: {problem}",
              file=sys.stderr)
        return 1
    source = "libproc and sysctl" if DARWIN else "/proc"
    print(f"resurrect AI hook self-test: process inspection works ({source})")
    return 0


def main(argv: list[str]) -> int:
    if argv[1:] == ["--self-test"]:
        return self_test()
    restored = argv[1:2] == ["--restored"] and len(argv) == 3
    if not restored and len(argv) != 2:
        print(f"usage: {argv[0]} [--restored] STATE_FILE", file=sys.stderr)
        return 2
    try:
        if restored:
            note_restored(Path(argv[2]))
        else:
            run(Path(argv[1]))
    except Exception as error:
        print(f"resurrect AI enrichment failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
