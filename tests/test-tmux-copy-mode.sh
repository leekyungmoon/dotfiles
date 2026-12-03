#!/usr/bin/env bash
# Acceptance tests for tmux/copy-mode.conf, the iTerm2-style copy mode keys.
#
# A disposable tmux server on a socket inside a fresh temporary directory
# sources the file, and a client attached through a pseudo-terminal types the
# keys, so the caller's real sessions are never touched. copy-command is then
# pointed at a stub that writes what it receives to a file, so the caller's
# clipboard is never touched either.

set -uo pipefail

unset TMUX TMUX_PANE TMUX_TMPDIR

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
conf=${repo_root}/tmux/copy-mode.conf

for tool in tmux python3; do
  if ! command -v "${tool}" >/dev/null 2>&1; then
    printf 'SKIP: %s is not installed\n' "${tool}" >&2
    exit 0
  fi
done

work=$(mktemp -d "${TMPDIR:-/tmp}/tmux-copy-mode.XXXXXX") || exit 1
sock=${work}/sock

cleanup() {
  # kill-server only with -S, and only for the socket inside this test's dir.
  if [[ -S ${sock} && ${sock} == "${work}"/* ]]; then
    tmux -S "${sock}" kill-server 2>/dev/null
  fi
  rm -rf -- "${work}"
}
trap cleanup EXIT

python3 -I - "${sock}" "${conf}" "${work}" <<'PY'
import fcntl, os, pty, re, select, signal, struct, subprocess, sys, termios, time

sock, conf, work = sys.argv[1:4]
out = os.path.join(work, "copied")
env = {k: v for k, v in os.environ.items() if not k.startswith("TMUX")}
env["TERM"] = "xterm-256color"
failures, checks = [], 0


def tm(*args):
    r = subprocess.run(["tmux", "-S", sock, *args], env=env,
                       capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"FAIL: tmux {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.rstrip("\n")


def expect(label, want, got):
    global checks
    checks += 1
    if want != got:
        failures.append(f"FAIL: {label}\n  expected: {want!r}\n  actual:   {got!r}")


def version_at_least(major, minor):
    v = subprocess.run(["tmux", "-V"], capture_output=True, text=True).stdout
    num = "".join(c for c in v.split()[-1] if c.isdigit() or c == ".")
    parts = [int(p) for p in num.split(".") if p][:2] + [0]
    return (parts[0], parts[1]) >= (major, minor)


# Three prompts marked with OSC 133 A, their output marked with OSC 133 C.
content = (
    r"printf '\033]133;A\007$ first one\n\033]133;C\007out1\n"
    r"\033]133;A\007$ second\n\033]133;C\007out2a\nout2b\n"
    r"\033]133;A\007$ '; exec sleep 600"
)
tm("-f", "/dev/null", "new-session", "-d", "-s", "t", "-x", "60", "-y", "15",
   "sh", "-c", content)
tm("set", "-s", "escape-time", "0")
tm("source-file", conf)

configured = tm("show", "-sv", "copy-command")
expect("copy-command tries wl-copy, xclip, xsel and pbcopy", True,
       all(tool in configured for tool in ("wl-copy", "xclip", "xsel", "pbcopy")))
expect("mouse drag copies through copy-command", "copy-pipe-and-cancel",
       tm("list-keys", "-T", "copy-mode-vi", "MouseDragEnd1Pane").split()[-1])

stub = os.path.join(work, "pbcopy-stub")
with open(stub, "w") as f:
    f.write(f"#!/bin/sh\ncat > '{out}.tmp' && mv '{out}.tmp' '{out}'\n")
os.chmod(stub, 0o755)
tm("set", "-s", "copy-command", stub)

pid, fd = pty.fork()
if pid == 0:
    os.execvpe("tmux", ["tmux", "-S", sock, "attach", "-t", "t"], env)
fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 16, 60, 0, 0))


def drain(seconds):
    """Read what tmux draws for the client and return it."""
    seen = b""
    end = time.time() + seconds
    while time.time() < end:
        ready, _, _ = select.select([fd], [], [], 0.02)
        if ready:
            try:
                seen += os.read(fd, 65536)
            except OSError:
                break
    return seen


def keys(*seq):
    seen = b""
    for k in seq:
        os.write(fd, k.encode())
        seen += drain(0.12)
    return seen


def cursor_shapes(seen):
    """DECSCUSR requests (ESC [ n SP q) in the order tmux sent them."""
    return [int(n or 0) for n in re.findall(rb"\x1b\[(\d*) q", seen)]


def fmt(f):
    return tm("display", "-p", "-t", "t", f)


def copied(wait=2.0):
    end = time.time() + wait
    while time.time() < end:
        if os.path.exists(out):
            with open(out) as f:
                return f.read().rstrip("\n")
        time.sleep(0.05)
    return None


def cursor_line():
    # The copy mode position indicator ([n/m]) is drawn over the top line.
    return re.sub(r"\s*\[\d+/\d+\]$", "", fmt("#{copy_cursor_line}")).rstrip()


def reset():
    if os.path.exists(out):
        os.remove(out)


drain(1.0)
ALT_SHIFT_C, ALT_C, ESC, CTRL_K = "\x1bC", "\x1bc", "\x1b", "\x0b"

keys(ALT_SHIFT_C)
expect("Alt-Shift-C enters copy mode", "1", fmt("#{pane_in_mode}"))
keys(ALT_SHIFT_C)
expect("Alt-Shift-C again leaves copy mode", "0", fmt("#{pane_in_mode}"))

keys(ALT_SHIFT_C, ESC)
expect("Esc leaves copy mode", "0", fmt("#{pane_in_mode}"))

SELECTED = "#{||:#{selection_present},#{selection_active}}"
keys(ALT_SHIFT_C, "g", " ")
expect("Space starts a selection", "1", fmt(SELECTED))
keys(" ")
expect("Space again clears the selection", "0", fmt(SELECTED))
keys("v")
expect("v starts a selection", "1", fmt(SELECTED))
keys("v")
expect("v again clears the selection", "0", fmt(SELECTED))
keys("q")

reset()
keys(ALT_SHIFT_C, "g", "0", " ", "$", "y")
expect("y copies the selection through copy-command", "$ first one", copied())
expect("y leaves copy mode", "0", fmt("#{pane_in_mode}"))

reset()
keys(ALT_SHIFT_C, "g", "0", "l", "l", "v", "l", "l", "l", "l", ALT_C)
expect("Alt-C copies the selection", "first", copied())
expect("Alt-C leaves copy mode", "0", fmt("#{pane_in_mode}"))

reset()
keys(ALT_SHIFT_C, "g", "j", "0", "v", "$", CTRL_K)
expect("C-k copies the selection", "out1", copied())

reset()
keys(ALT_SHIFT_C, "g", "l", "l", "l", "\r")
expect("Return moves down one line", "1", fmt("#{copy_cursor_y}"))
expect("Return moves to the start of the line", "0", fmt("#{copy_cursor_x}"))
expect("Return stays in copy mode", "1", fmt("#{pane_in_mode}"))
expect("Return does not copy", None, copied(wait=0.5))
keys("q")

if version_at_least(3, 3):
    keys(ALT_SHIFT_C, "[")
    expect("[ goes to the previous prompt", "$ second", cursor_line())
    keys("[")
    expect("[ again goes one prompt further up", "$ first one", cursor_line())
    keys("]")
    expect("] goes to the next prompt", "$ second", cursor_line())
    keys("q")

if version_at_least(3, 3):
    seen = keys(ALT_SHIFT_C) + drain(0.3)
    expect("copy mode cursor is a blinking underline", 3, (cursor_shapes(seen) or [None])[-1])
    expect("copy mode cursor is orange", True, b"\x1b]12;rgb:ff/87/00" in seen)
    seen = keys("q") + drain(0.3)
    expect("leaving resets the cursor colour", True, b"\x1b]112" in seen)
    expect("leaving restores the terminal's default cursor", 0, (cursor_shapes(seen) or [None])[-1])

    tm("set", "-g", "@copy_mode_cursor_style", "bar")
    tm("set", "-g", "@copy_mode_cursor_colour", "#00ff00")
    seen = keys(ALT_SHIFT_C) + drain(0.3)
    expect("@copy_mode_cursor_style picks the shape", 6, (cursor_shapes(seen) or [None])[-1])
    expect("@copy_mode_cursor_colour picks the colour", True, b"\x1b]12;rgb:00/ff/00" in seen)
    keys("q")

os.kill(pid, signal.SIGTERM)
os.waitpid(pid, 0)

for failure in failures:
    print(failure, file=sys.stderr)
if failures:
    print(f"FAIL: {len(failures)} of {checks} checks", file=sys.stderr)
    sys.exit(1)
print(f"PASS: tmux copy mode ({checks} checks)")
PY
