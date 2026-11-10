# 🧪 Support matrix

Supported targets are the Ubuntu LTS releases **22.04 (jammy)**,
**24.04 (noble)** and **26.04 (resolute)** on **amd64** and **arm64**,
installed by a normal (non-root) user. Anything else (including interim
releases such as 25.10 or 26.10) is refused before any change — by
`etc/install` (the one-liner) first, and again by `install.py` itself.

Status values:

- **pass** — verified on a real machine of that kind, with the date.
- **fail** — verified broken; see notes.
- **pending verification** — not yet run on a real machine. Nothing in
  this column is claimed to work.


## Results

| Ubuntu | Arch | One-liner install | `dotfiles update` | `restore --baseline` | GNOME settings | input-remapper tabs | Verified on |
| ------ | ---- | ----------------- | ----------------- | -------------------- | -------------- | ------------------- | ----------- |
| 24.04 | amd64 | pass (over an existing wookayin/dotfiles install) | pending verification | pending verification | pending verification | pending verification | 2026-09-28, 24.04.5 amd64, over SSH |
| 24.04 | arm64 | pending verification | pending verification | pending verification | pending verification | pending verification | — |
| 22.04 | amd64 | pending verification | pending verification | pending verification | pending verification | pending verification | — |
| 22.04 | arm64 | pending verification | pending verification | pending verification | pending verification | pending verification | — |
| 26.04 | amd64 | pending verification | pending verification | pending verification | pending verification | pending verification | — |
| 26.04 | arm64 | pending verification | pending verification | pending verification | pending verification | pending verification | — |


## Pre-release checks (2026-09-28)

What was checked before publishing, none of it on a fresh target machine:

| Check | 22.04 amd64 | 22.04 arm64 | 24.04 amd64 | 24.04 arm64 |
| ----- | ----------- | ----------- | ----------- | ----------- |
| apt profile resolves with `--no-install-recommends`, no forbidden package, no removal (`apt-get -s` against the release's archive) | pass | pass | pass | pass |
| Pinned tool artifacts: checksum/signature entry exists, URL answers | pass | pass | pass | pass |
| Pinned tools downloaded, verified and run (`--version`) | not run | not run | pass (node, nvim, fzf, codex) | not run |
| GNOME keys validated against the release's compiled schemas | pass | pass (same `all` packages) | pass | pass (same `all` packages) |
| tmux config and fzf pickers on the release's tmux (3.2a / 3.4 binaries, isolated server) | pass | not run | pass | not run |
| Installer, update, restore and one-liner flows in disposable homes (fake apt/sudo/systemctl), GNOME apply/restore on a private D-Bus, tmux save/kill/restore on isolated servers | — | — | pass (on a 24.04 amd64 host) | — |
| Unit tests on the release's Python | pass (3.10) | not run | pass (3.12) | not run |

Not verified yet anywhere: a real one-liner run on a fresh machine (real
sudo apt, Chrome repo, chsh, systemd user units at login), live GNOME
pickup of the settings, input-remapper with a physical keyboard, and any
execution on arm64. Those rows in the results table stay "pending
verification" until someone runs them.

## Ubuntu 26.04 checks (2026-11-10)

What was checked before adding 26.04, in `ubuntu:26.04` (26.04.1)
containers on a 24.04 amd64 host, none of it on a real 26.04 machine:

| Check | 26.04 amd64 | 26.04 arm64 |
| ----- | ----------- | ----------- |
| apt profile resolves with `--no-install-recommends`, no forbidden package, no removal (`apt-get -s` against the release's archive and the Google Chrome repository) | pass (301 packages) | pass (299 packages) |
| GNOME keys validated against the release's compiled schemas (GNOME 50, the release's own GLib 2.88 tools) | pass (64 of 64) | not run separately (same schema sources) |
| input-remapper 2.2.0: fixtures regenerated with the package's own classes, adapters verified with its own loaders and `_FindGroups` | pass (56 of 56 checks; files byte-identical to 2.0.1's except the recorded version) | — (architecture independent) |
| One-liner install as a non-root user with sudo-rs: real `apt`, Google Chrome repository, pinned node/nvim/fzf/font, `chsh` | pass (`RELOGIN_REQUIRED`; GUI pending, no desktop session) | not run |
| Unit tests on the release's Python | pass (3.14) | not run |
| Integration and shell tests (disposable homes, isolated tmux 3.6 servers, real dconf on a private bus with the release's GNOME schemas) | pass, except 8 checks that need a systemd user manager, which fail the same way in an identical 24.04 container; one tmux-resurrect timing check failed once in four runs in both containers | not run |

Not verified yet: anything on a real 26.04 machine (desktop session, GNOME
pickup, input-remapper with a physical keyboard, systemd user units) and
any execution on arm64.

## Copilot CLI and Sidekick checks (2026-11-06)

On Ubuntu 24.04 amd64, the official Copilot CLI v1.0.106 archive was installed
in a disposable home through the real package installer. Its pinned SHA-256,
executable version, link requests and repeat installation were verified.
No login or AI request was made. The arm64 artifact has a recorded official
release digest, but its execution remains unverified.

The optional runtime tests use disposable homes:

- `tests/integration/test_copilot_cli_package.py`: official CLI extraction and
  repeat installation (`DOTFILES_COPILOT_CLI_NETWORK_TEST=1`).
- `tests/integration/test_sidekick_runtime.py`: real Sidekick and lazy.nvim,
  with a recording CLI fixture and a private tmux server
  (`DOTFILES_SIDEKICK_RUNTIME_TEST=1`).
- `tests/integration/test_copilot_runtime.py`: existing inline Copilot plugin
  and unsigned account behavior (`DOTFILES_COPILOT_NETWORK_TEST=1`).

Authenticated agent edits and subscription access require a user's own
interactive session and are not covered by these tests.


## Known release differences

These come from the package manifests (`manifests/packages.json`,
`desktop/gnome-settings.json`), not from the results above.

| | 22.04 | 24.04 | 26.04 |
| - | ----- | ----- | ----- |
| tmux (Ubuntu package) | 3.2a — degraded, see below | 3.4 | 3.6a |
| input-remapper | 1.4.0 | 2.0.1 | 2.2.0 |
| GNOME Shell | 42 | 46 | 50 |
| python3 | 3.10 | 3.12 | 3.14 |
| `Super+Ctrl+1..9` (open new app window) | not available, skipped as not-applicable | managed | managed |
| `Ctrl+Super+Left/Right` tab chord (input-remapper preset) | not available: input-remapper 1.4 cannot express it, so no preset is written; `status` shows it as `PENDING_GUI` (`input-remapper-1.4-cannot-express-intent`) and it is never retried | managed | managed |
| `Ctrl+Alt+T` opens | GNOME Terminal | GNOME Terminal | Ptyxis, see below |
| `sudo` | sudo | sudo | sudo-rs (update-alternatives) |

On 22.04 the "input-remapper tabs" column therefore records whether the
installer reports the chord as unavailable, not whether the chord works.

### 26.04

- **Default terminal.** 26.04 ships GNOME Terminal (installed and
  managed here) but defaults to Ptyxis: `Ctrl+Alt+T` opens Ptyxis, and
  the managed tab/window shortcuts apply only in GNOME Terminal windows.
  Which terminal opens is not managed.
- **Workspace keys.** GNOME 50 adds the keypad aliases
  `Super+KP_Prior`/`KP_Next` (and with `Shift`) to the workspace
  left/right defaults. The managed values do not include them, so they
  are unbound when the settings are applied; `restore` brings them back.
- **input-remapper 2.2.0** keeps the 2.0 preset format but groups devices
  by their `Uniq` (e.g. a Bluetooth address) as well, and keeps key-less
  axis devices in a group; the installer follows the installed version's
  grouping, so two identical Bluetooth keyboards get separate presets.
- **tmux 3.6** reports `#{config_files}` as the default search path as
  written, not the files it loaded, so a running server started without
  `-f` always counts as using `~/.tmux.conf` when the installer brings it
  to the new configuration.
- **sudo-rs and uutils.** `/usr/bin/sudo` is sudo-rs and most core
  utilities are the Rust uutils by default; the one-liner and
  `install.py` ran unchanged against both. The uutils `timeout` sends its
  `--kill-after` KILL to the command only, not its process group, so
  `pbcopy`, `pbpaste` and `tmux-smart-paste` use GNU's `gnutimeout`
  (always installed alongside the uutils) when it exists.

### tmux 3.2a on 22.04

The Ubuntu 22.04 tmux is accepted as-is (tmux ships no official binaries,
and building it would need a C toolchain, which this profile never
installs). The configuration loads without errors, but:

- `allow-passthrough` does not exist before 3.3, so terminal passthrough
  sequences are dropped.
- Dragging windows on the status line to reorder them is not bound
  (needs 3.4).
- `fzf --tmux` popups need tmux 3.3, so the `prefix S` session picker, the
  `prefix @` file picker and the `prefix ?` cheatsheet run plain fzf inside
  `display-popup` instead.


## What is never installed

On every cell: no Docker/containers, ROS, `gh`/`glab`, nvm/conda/pyenv,
apt Node.js, C/C++ toolchain, GNOME Shell/`ubuntu-desktop` or display
manager. The apt plan is simulated first and the install stops if any of
these would be pulled in.


## Reporting a result

When you verify a cell, record the date, the `python3 ~/.dotfiles/install.py
status` summary and the installed commit, and update the row above. Keep
hostnames, usernames and device names out of the report.
