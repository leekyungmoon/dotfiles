#!/usr/bin/env bash
# Acceptance tests for the copy mode module of linux-terminal-copy-mode (installed
# by install.py) as loaded by config/wezterm/wezterm.lua: the keys WezTerm ends up
# with, read back with `wezterm show-keys`, which evaluates the config without
# opening a window.

set -uo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
config=${repo_root}/config/wezterm/wezterm.lua

if ! command -v wezterm >/dev/null 2>&1; then
  printf 'SKIP: wezterm is not installed\n' >&2
  exit 0
fi
data=${XDG_DATA_HOME:-}
[[ ${data} == /* ]] || data=${HOME}/.local/share
if [[ ! -r ${data}/linux-terminal-copy-mode/wezterm/iterm2_copy_mode.lua ]]; then
  printf 'SKIP: linux-terminal-copy-mode is not installed (run install.py)\n' >&2
  exit 0
fi

failures=0
checks=0

# expect LABEL PATTERN TEXT: TEXT has a line matching the extended regex.
expect() {
  local label=$1 pattern=$2 text=$3
  checks=$((checks + 1))
  if grep -qE -- "${pattern}" <<<"${text}"; then
    return 0
  fi
  printf 'FAIL: %s\n  no line matches: %s\n' "${label}" "${pattern}" >&2
  failures=$((failures + 1))
}

keys=$(wezterm --config-file "${config}" show-keys --lua 2>&1) || {
  printf 'FAIL: wezterm could not load %s\n%s\n' "${config}" "${keys}" >&2
  exit 1
}
copy=$(wezterm --config-file "${config}" show-keys --lua --key-table copy_mode 2>&1)

case $(uname -s) in
  Darwin) mod=CMD ;;
  *) mod=ALT ;;
esac

expect "${mod}-Shift-C enters copy mode" "mods = '${mod}', key = 'C', action = act.EmitEvent" "${keys}"
expect "${mod}-Shift-C leaves copy mode" "mods = '${mod}', key = 'C', action = act.Multiple\\{ \\{ EmitEvent .*'Close'" "${copy}"
expect "${mod}-C copies and leaves" "mods = '${mod}', key = 'c', action = act.Multiple\\{ \\{ EmitEvent .*CopyTo" "${copy}"
expect "y copies and leaves" "mods = 'NONE', key = 'y', action = act.Multiple\\{ \\{ EmitEvent .*CopyTo" "${copy}"
expect "C-k copies and leaves" "mods = 'CTRL', key = 'k', action = act.Multiple\\{ \\{ EmitEvent .*CopyTo" "${copy}"
expect "Esc leaves and restores the cursor" "mods = 'NONE', key = 'Escape', action = act.Multiple\\{ \\{ EmitEvent .*'Close'" "${copy}"
expect "Space toggles the selection" "mods = 'NONE', key = 'phys:Space', action = act.EmitEvent" "${copy}"
expect "v toggles the selection" "mods = 'NONE', key = 'v', action = act.EmitEvent" "${copy}"
expect "C-Space stops selecting" "mods = 'CTRL', key = 'phys:Space', action = act.Multiple\\{ 'ClearSelection'" "${copy}"
expect "[ goes to the previous prompt" "key = '\\[', action = act.CopyMode\\{ MoveBackwardZoneOfType = +'Prompt'" "${copy}"
expect "] goes to the next prompt" "key = '\\]', action = act.CopyMode\\{ MoveForwardZoneOfType = +'Prompt'" "${copy}"
expect "Return moves to the next line" "mods = 'NONE', key = 'Enter', action = act.CopyMode 'MoveToStartOfNextLine'" "${copy}"

if [[ ${mod} == ALT ]]; then
  expect "Ctrl-T opens a tab, as in GNOME Terminal" "mods = 'CTRL', key = 't', action = act.SpawnTab" "${keys}"
  expect "Ctrl-W closes the tab, as in GNOME Terminal" "mods = 'CTRL', key = 'w', action = act.CloseCurrentTab" "${keys}"
  expect "Ctrl-Shift-T opens a window, as in GNOME Terminal" "mods = 'CTRL', key = 'T', action = act.SpawnWindow" "${keys}"
fi

if (( failures > 0 )); then
  printf 'FAIL: %d of %d checks\n' "${failures}" "${checks}" >&2
  exit 1
fi
printf 'PASS: wezterm copy mode (%d checks)\n' "${checks}"
