"""Find the pi binary and describe it.

The plugin must work with any released pi version. So this module never
refuses on a number: it finds the binary, reads the version, and returns
warnings when the build is outside the tested range. A refusal happens
only when pi cannot run at all, and then the error names the install
command.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading

from . import config
from .errors import PiNotFound, PiNotRunnable

_SEMVER = re.compile(r"(\d+)\.(\d+)\.(\d+)")

_cache: dict[str, tuple[float, str]] = {}
_cache_lock = threading.Lock()

_SEARCH_PATHS = (
    "~/.local/bin/pi",
    "/usr/local/bin/pi",
    "/opt/homebrew/bin/pi",
    "~/.bun/bin/pi",
    "~/.npm-global/bin/pi",
)

INSTALL_FIX = (
    "Install pi with `npm install -g @earendil-works/pi-coding-agent`, "
    "then check it with `pi --version`."
)


def find_pi(explicit: str | None = None) -> str:
    """Return the path to the pi executable, or raise PiNotFound."""
    if explicit:
        if os.path.isfile(explicit) or shutil.which(explicit):
            return explicit
        raise PiNotFound(
            f"pi was not found at the given path: {explicit!r}.",
            fix=INSTALL_FIX,
            path=explicit,
        )
    found = shutil.which("pi")
    if found:
        return found
    for candidate in _SEARCH_PATHS:
        expanded = os.path.expanduser(candidate)
        if os.path.isfile(expanded) and os.access(expanded, os.X_OK):
            return expanded
    raise PiNotFound(
        "The pi executable is not on PATH and is not in the usual install locations.",
        fix=INSTALL_FIX,
        searched=list(_SEARCH_PATHS),
    )


def parse_semver(text: str | None):
    """Return (major, minor, patch) from a version string, or None."""
    if not text:
        return None
    match = _SEMVER.search(text)
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


def read_version(pi_path: str, timeout: float = config.PI_PROBE_TIMEOUT_S) -> str | None:
    """Run `pi --version` and return its output, or None on failure."""
    try:
        stat = os.stat(pi_path)
    except OSError:
        return None
    key = pi_path
    stamp = stat.st_mtime
    with _cache_lock:
        cached = _cache.get(key)
        if cached and cached[0] == stamp:
            return cached[1]
    try:
        proc = subprocess.run(
            [pi_path, "--version"],
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = (proc.stdout or proc.stderr or "").strip()
    if proc.returncode != 0 or not text:
        return None
    with _cache_lock:
        _cache[key] = (stamp, text)
    return text


def check_auth(pi_path: str, provider: str | None = None, timeout: float = config.PI_PROBE_TIMEOUT_S) -> dict:
    """Ask pi whether a provider is ready. Returns a small dict, never raises."""
    args = [pi_path, "auth", "check", "--json"]
    if provider:
        args.extend(["--provider", provider])
    try:
        proc = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"status": "unknown", "error": str(exc)}
    raw = (proc.stdout or "").strip()
    try:
        payload = json.loads(raw) if raw else {}
    except ValueError:
        payload = {"status": "unknown", "raw": raw[:400]}
    if proc.returncode not in (0, 1, 2) and not payload:
        payload.setdefault("status", "unknown")
    return payload


def probe(pi_path: str | None = None) -> dict:
    """Locate pi and report its version and any warning.

    Raises PiNotFound when the binary is absent. Raises PiNotRunnable when
    the binary exists but cannot print its version.
    """
    path = find_pi(pi_path)
    version_text = read_version(path)
    if version_text is None:
        raise PiNotRunnable(
            f"pi was found at {path!r} but `pi --version` did not answer.",
            fix="Run `pi --version` by hand. Repair the install, then retry.",
            path=path,
        )
    version = parse_semver(version_text)
    warnings: list[str] = []
    low = parse_semver(config.TESTED_PI[0])
    high = parse_semver(config.TESTED_PI[1])
    if version is None:
        warnings.append(
            f"The pi version string {version_text!r} is not a plain semantic version. "
            "The plugin assumes the RPC protocol from the tested range."
        )
    elif low and high and (version < low or version > high):
        warnings.append(
            f"pi {version_text} is outside the tested range "
            f"{config.TESTED_PI[0]} to {config.TESTED_PI[1]}. The plugin continues; "
            "if a command is rejected, report the fault with the version."
        )
    return {
        "path": path,
        "version": version_text,
        "semver": list(version) if version else None,
        "tested": list(config.TESTED_PI),
        "warnings": warnings,
    }
