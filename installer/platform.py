"""Platform, ownership and root resolution.

Everything the installer writes is anchored to one resolved owner and a set of
roots underneath that owner's home. This module is the only place that decides
who "the installing user" is; the rest of the installer takes the resolved
:class:`Target` and never re-reads ``HOME`` or ``SUDO_USER``.
"""

from __future__ import annotations

import dataclasses
import json
import os
import plistlib
import pwd
import re
import subprocess
from pathlib import Path

# Ubuntu LTS releases with a verified profile in manifests/packages.json and
# desktop/gnome-settings.json. etc/install keeps the same list.
SUPPORTED_RELEASES = ("22.04", "24.04", "26.04")
SUPPORTED_ARCHITECTURES = ("amd64", "arm64")

# macOS: this major release or later, on Apple silicon only. Homebrew supplies
# the packages (manifests/packages.json "homebrew"), and every pinned tool in
# manifests/tools.json has a darwin-arm64 artifact. Intel Macs would need a
# second set of artifacts; etc/install keeps the same minimum.
MACOS = "macos"
MACOS_MIN_MAJOR = 15
SUPPORTED_MACOS_ARCHITECTURES = ("arm64",)
SYSTEM_VERSION_PLIST = Path("/System/Library/CoreServices/SystemVersion.plist")
# Homebrew's default prefix; HOMEBREW_PREFIX in the environment overrides it.
HOMEBREW_PREFIXES = {"arm64": "/opt/homebrew", "amd64": "/usr/local"}

# dpkg architecture -> canonical name. Anything else is unsupported rather than
# guessed; a wrong guess would download the wrong binary artifacts.
_ARCH_ALIASES = {
    "amd64": "amd64",
    "x86_64": "amd64",
    "arm64": "arm64",
    "aarch64": "arm64",
}

APP_NAME = "personal-dotfiles"


class PlatformError(Exception):
    """The current machine cannot be used as an installation target."""


@dataclasses.dataclass(frozen=True)
class Platform:
    distribution: str
    release: str
    architecture: str

    @property
    def is_macos(self) -> bool:
        return self.distribution == MACOS

    @property
    def artifact_key(self) -> str:
        """The key of this platform's binaries in manifests/tools.json.

        Linux artifacts keep their dpkg architecture names; macOS ones are
        ``darwin-<arch>``, so a Mac can never pick a Linux build.
        """

        return f"darwin-{self.architecture}" if self.is_macos else self.architecture

    @property
    def is_supported(self) -> bool:
        if self.is_macos:
            return (macos_release_supported(self.release)
                    and self.architecture in SUPPORTED_MACOS_ARCHITECTURES)
        return (
            self.distribution == "ubuntu"
            and self.release in SUPPORTED_RELEASES
            and self.architecture in SUPPORTED_ARCHITECTURES
        )


@dataclasses.dataclass(frozen=True)
class Target:
    """The resolved installation owner and the roots owned by them."""

    uid: int
    gid: int
    username: str
    home: Path
    data_home: Path
    state_home: Path
    config_home: Path
    cache_home: Path

    @property
    def repo_root(self) -> Path:
        """The git checkout itself: ``~/.dotfiles`` (as in upstream)."""

        return self.home / ".dotfiles"

    @property
    def staging_root(self) -> Path:
        """Scratch clones only; never the installed checkout."""

        return self.data_home / APP_NAME / "staging"

    @property
    def state_root(self) -> Path:
        return self.state_home / APP_NAME

    @property
    def compat_link(self) -> Path:
        """Alias of :attr:`repo_root`, kept for existing callers."""

        return self.repo_root

    def to_json(self) -> str:
        payload = {k: str(v) for k, v in dataclasses.asdict(self).items()}
        return json.dumps(payload, indent=2, sort_keys=True)


def parse_os_release(text: str) -> tuple[str, str]:
    """Return ``(distribution_id, version_id)`` from ``/etc/os-release`` text."""

    fields: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        fields[key.strip()] = value

    distribution = fields.get("ID", "").strip().lower()
    release = fields.get("VERSION_ID", "").strip()
    if not distribution or not release:
        raise PlatformError("/etc/os-release does not declare ID and VERSION_ID")
    return distribution, release


def normalize_architecture(raw: str) -> str:
    key = raw.strip().lower()
    try:
        return _ARCH_ALIASES[key]
    except KeyError:
        raise PlatformError(
            f"unsupported CPU architecture {raw!r}; "
            f"supported: {', '.join(SUPPORTED_ARCHITECTURES)}"
        ) from None


def detect_architecture() -> str:
    """Prefer dpkg's opinion, since packages are what we install."""

    try:
        completed = subprocess.run(
            ["dpkg", "--print-architecture"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return normalize_architecture(os.uname().machine)
    return normalize_architecture(completed.stdout)


def current_system() -> str:
    """``darwin`` on macOS, ``linux`` on Linux (lower-cased uname otherwise)."""

    return os.uname().sysname.strip().lower()


def homebrew_prefix(platform: Platform, env: dict[str, str] | None = None) -> Path | None:
    """Homebrew's prefix for ``platform`` (None off macOS): an absolute
    ``HOMEBREW_PREFIX`` from the environment, else the architecture's
    default (/opt/homebrew on Apple silicon, /usr/local on Intel)."""

    if not platform.is_macos:
        return None
    env = os.environ if env is None else env
    declared = (env.get("HOMEBREW_PREFIX") or "").strip()
    if declared.startswith("/"):
        return Path(declared.rstrip("/") or "/")
    return Path(HOMEBREW_PREFIXES.get(platform.architecture, "/opt/homebrew"))


def macos_release_supported(release: str) -> bool:
    match = re.match(r"^([0-9]+)(\.[0-9]+){0,2}$", release.strip())
    return bool(match) and int(match.group(1)) >= MACOS_MIN_MAJOR


def detect_macos_release(plist_path: Path | None = None) -> str:
    """ProductVersion (e.g. ``26.5.2``), read the way ``sw_vers`` reads it."""

    path = plist_path or SYSTEM_VERSION_PLIST
    try:
        with open(path, "rb") as handle:
            data = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException, ValueError) as exc:
        raise PlatformError(f"cannot read the macOS version from {path}: {exc}") from exc
    version = str(data.get("ProductVersion", "")).strip() if isinstance(data, dict) else ""
    if not version:
        raise PlatformError(f"{path} does not declare ProductVersion")
    return version


def _rosetta_translated() -> bool:
    try:
        completed = subprocess.run(["sysctl", "-n", "sysctl.proc_translated"],
                                   capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0 and completed.stdout.strip() == "1"


def detect_macos_architecture(machine: str | None = None, *,
                              translated=_rosetta_translated) -> str:
    """The Mac's architecture as this process sees it.

    An x86_64 python3 on Apple silicon runs under Rosetta and would pick
    Intel binaries; refuse it with the fix instead of installing the wrong
    ones.
    """

    raw = machine if machine is not None else os.uname().machine
    if raw.strip().lower() == "x86_64" and translated():
        raise PlatformError(
            "python3 runs under Rosetta (x86_64) on an Apple silicon Mac; run the "
            "installer with an arm64 python3, such as Homebrew's "
            "/opt/homebrew/bin/python3")
    return normalize_architecture(raw)


def detect_platform(os_release_path: Path | None = None, *, sysname: str | None = None,
                    system_version_path: Path | None = None) -> Platform:
    system = sysname if sysname is not None else os.uname().sysname
    if system == "Darwin":
        return Platform(MACOS, detect_macos_release(system_version_path),
                        detect_macos_architecture())
    path = os_release_path or Path("/etc/os-release")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PlatformError(f"cannot read {path}: {exc}") from exc
    distribution, release = parse_os_release(text)
    return Platform(distribution, release, detect_architecture())


def require_supported_platform(platform: Platform) -> None:
    if platform.is_macos:
        if not macos_release_supported(platform.release):
            raise PlatformError(
                f"unsupported macOS release {platform.release!r}; "
                f"macOS {MACOS_MIN_MAJOR} or later is required"
            )
        if platform.architecture not in SUPPORTED_MACOS_ARCHITECTURES:
            seen = "Intel (x86_64)" if platform.architecture == "amd64" \
                else repr(platform.architecture)
            raise PlatformError(
                f"unsupported Mac architecture {seen}; "
                "this installer supports Apple silicon (arm64) Macs only"
            )
        return
    if platform.distribution != "ubuntu":
        raise PlatformError(
            f"unsupported distribution {platform.distribution!r}; "
            "this installer targets Ubuntu and macOS only"
        )
    if platform.release not in SUPPORTED_RELEASES:
        raise PlatformError(
            f"unsupported Ubuntu release {platform.release!r}; "
            f"supported: {', '.join(SUPPORTED_RELEASES)}"
        )
    if platform.architecture not in SUPPORTED_ARCHITECTURES:
        raise PlatformError(
            f"unsupported architecture {platform.architecture!r}; "
            f"supported: {', '.join(SUPPORTED_ARCHITECTURES)}"
        )


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


def _resolve_existing_prefix(path: Path) -> Path:
    """Resolve the longest existing prefix of ``path``, keeping the remainder.

    ``Path.resolve()`` on a not-yet-created path still resolves the parents it
    can see, which is what we need to catch a symlinked parent that escapes the
    owner's home. The walk stops at anything that exists *as a link*, including
    a dangling one: treating a dangling link as "not created yet" would hide
    that a later mkdir follows it somewhere else.
    """

    existing = path
    tail: list[str] = []
    while not os.path.lexists(existing):
        if existing.parent == existing:
            break
        tail.append(existing.name)
        existing = existing.parent
    resolved = existing.resolve()
    for name in reversed(tail):
        resolved = resolved / name
    return resolved


def _anchored_root(
    env: dict[str, str],
    variable: str,
    default: Path,
    home: Path,
    resolved_home: Path,
) -> Path:
    """Honour an XDG variable only when it stays inside the owner's home."""

    raw = env.get(variable, "").strip()
    if not raw:
        return default
    candidate = Path(raw)
    if not candidate.is_absolute():
        raise PlatformError(f"{variable} must be an absolute path, got {raw!r}")
    # Both views must agree. Lexically outside means another user's tree even
    # if a link currently points back in; resolved outside means a symlinked
    # parent escapes, even though the spelling looks like it is under home.
    if not _is_within(candidate, home):
        raise PlatformError(
            f"{variable}={raw!r} is outside {home}; refusing to install into a "
            "path that may belong to another user"
        )
    resolved = _resolve_existing_prefix(candidate)
    if not _is_within(resolved, resolved_home):
        raise PlatformError(
            f"{variable}={raw!r} escapes {home} through a symlinked parent"
        )
    return candidate


def resolve_target(
    env: dict[str, str] | None = None,
    *,
    euid: int | None = None,
    getpwuid=pwd.getpwuid,
) -> Target:
    """Resolve the installation owner from the effective UID and passwd.

    The whole installer refuses to run as root, including under ``sudo``:
    ``SUDO_USER`` is an environment string, not proof of ownership, and
    trusting it would let a root shell write into somebody else's home.

    ``euid`` and ``getpwuid`` exist so tests can model other users; production
    callers pass neither.
    """

    env = dict(os.environ if env is None else env)
    uid = os.geteuid() if euid is None else euid
    if uid == 0:
        raise PlatformError(
            "refusing to run as root. Run this installer as your normal user; "
            "it will ask for sudo only for the package steps."
        )

    try:
        entry = getpwuid(uid)
    except KeyError as exc:
        raise PlatformError(f"uid {uid} has no passwd entry") from exc

    home = Path(entry.pw_dir)
    if not home.is_absolute():
        raise PlatformError(f"passwd home for {entry.pw_name!r} is not absolute")

    declared_home = env.get("HOME", "").strip()
    if declared_home and Path(declared_home) != home:
        # A mismatched HOME is how a config write ends up in the wrong tree.
        raise PlatformError(
            f"HOME={declared_home!r} does not match the passwd home {home} for "
            f"user {entry.pw_name!r}; refusing to guess which one is correct"
        )

    try:
        home_stat = home.stat()
    except FileNotFoundError:
        raise PlatformError(f"passwd home {home} does not exist") from None
    if home_stat.st_uid != uid:
        raise PlatformError(
            f"{home} is owned by uid {home_stat.st_uid}, not {uid}; refusing to "
            "install into a home the installing user does not own"
        )

    resolved_home = _resolve_existing_prefix(home)

    return Target(
        uid=uid,
        gid=entry.pw_gid,
        username=entry.pw_name,
        home=home,
        data_home=_anchored_root(
            env, "XDG_DATA_HOME", home / ".local" / "share", home, resolved_home
        ),
        state_home=_anchored_root(
            env, "XDG_STATE_HOME", home / ".local" / "state", home, resolved_home
        ),
        config_home=_anchored_root(
            env, "XDG_CONFIG_HOME", home / ".config", home, resolved_home
        ),
        cache_home=_anchored_root(
            env, "XDG_CACHE_HOME", home / ".cache", home, resolved_home
        ),
    )


_SESSION_TYPES = ("wayland", "x11")


def session_kind(env: dict[str, str] | None = None) -> str:
    """Classify the graphical session: ``wayland``, ``x11`` or ``none``."""

    env = dict(os.environ if env is None else env)
    declared = env.get("XDG_SESSION_TYPE", "").strip().lower()
    if declared in _SESSION_TYPES:
        return declared
    if env.get("WAYLAND_DISPLAY", "").strip():
        return "wayland"
    if env.get("DISPLAY", "").strip():
        return "x11"
    return "none"


_GENERATION_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$")


def is_generation_id(value: str) -> bool:
    return bool(_GENERATION_RE.match(value))
