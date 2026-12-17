#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""slitra_update.py - in-app update support (pure Python, no Qt imports).

Flow:
  1. check_for_update() reads the release manifest (update.json) and returns UpdateInfo
     when the manifest version is newer than the running version.
  2. download_installer() streams the installer into %LOCALAPPDATA%\\Slitra\\updates,
     reports progress, verifies the size and SHA-256, and only then publishes the .exe.
  3. launch_installer() starts the verified installer elevated via ShellExecute "runas"
     with /SILENT /CLOSEAPPLICATIONS /NORESTART /RELAUNCH=1. installer.iss backs up the
     database before installing, replaces the program files, and starts Slitra.exe again
     as the original user.

The pure functions keep this module testable without Qt, a network or a real installer.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable, Dict, Optional

from app_info import UPDATE_MANIFEST_URL

USER_AGENT = "Slitra-Updater/1.0"
MAX_MANIFEST_BYTES = 64 * 1024
MAX_INSTALLER_BYTES = 300 * 1024 * 1024
DOWNLOAD_CHUNK = 64 * 1024

# /SILENT shows the Inno Setup progress window, /CLOSEAPPLICATIONS lets setup close a
# still-running Slitra, /NORESTART avoids rebooting, /RELAUNCH=1 tells installer.iss to
# start the new Slitra.exe as the original user once installation has finished.
INSTALLER_SWITCHES = ("/SILENT", "/CLOSEAPPLICATIONS", "/NORESTART", "/RELAUNCH=1")

_VERSION_RE = re.compile(r"^[vV]?(\d+(?:\.\d+)*)$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class UpdateError(Exception):
    """A user-presentable update failure."""


class UpdateCancelled(UpdateError):
    """The user cancelled the download."""


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    installer_url: str
    sha256: str
    size_bytes: int
    notes: str = ""
    published_at: str = ""


def parse_version(value: object) -> Optional[tuple]:
    """Return a comparable numeric tuple ('4.2' -> (4, 2, 0)) or None when invalid."""
    if not isinstance(value, str):
        return None
    m = _VERSION_RE.match(value.strip())
    if not m:
        return None
    parts = [int(p) for p in m.group(1).split(".")]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def is_newer(latest: str, current: str) -> bool:
    lv, cv = parse_version(latest), parse_version(current)
    if lv is None or cv is None:
        return False
    return lv > cv


def _allowed_download_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    if parsed.scheme == "https" and parsed.hostname:
        return True
    # Plain HTTP is only accepted for loopback test servers; production installers are HTTPS.
    return parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1")


def updates_dir() -> str:
    """Per-user folder for downloaded installers (never needs admin rights)."""
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "Slitra", "updates")


def update_from_manifest(current: str, manifest: object) -> Optional[UpdateInfo]:
    """Validate a manifest dict and return UpdateInfo only when it is newer than current."""
    if not isinstance(manifest, dict):
        raise UpdateError("The update manifest is not valid.")
    raw_version = manifest.get("version")
    if parse_version(raw_version) is None:
        raise UpdateError("The update manifest has an invalid version number.")
    version = raw_version.strip()
    if version[:1] in ("v", "V"):
        version = version[1:]

    sha = manifest.get("sha256")
    if not isinstance(sha, str) or not _SHA256_RE.match(sha.strip()):
        raise UpdateError("The update manifest has an invalid installer checksum.")

    url = manifest.get("installer_url")
    if not isinstance(url, str) or not _allowed_download_url(url.strip()):
        raise UpdateError("The update manifest has an invalid installer URL.")

    size = manifest.get("size_bytes")
    if isinstance(size, bool) or not isinstance(size, int) or not (0 < size <= MAX_INSTALLER_BYTES):
        raise UpdateError("The update manifest has an invalid installer size.")

    notes = manifest.get("notes", "")
    if not isinstance(notes, str):
        notes = ""
    published = manifest.get("published_at", "")
    if not isinstance(published, str):
        published = ""

    if not is_newer(version, current):
        return None
    return UpdateInfo(
        version=version,
        installer_url=url.strip(),
        sha256=sha.strip().lower(),
        size_bytes=size,
        notes=notes.strip()[:4000],
        published_at=published.strip()[:64],
    )


def fetch_manifest(url: str = UPDATE_MANIFEST_URL, timeout: float = 10.0) -> Dict:
    if not _allowed_download_url(url):
        raise UpdateError("The update address is not a secure HTTPS URL.")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(MAX_MANIFEST_BYTES + 1)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise UpdateError("The update manifest is too large.")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise UpdateError("The update manifest could not be read.") from exc
    if not isinstance(data, dict):
        raise UpdateError("The update manifest is not valid.")
    return data


def check_for_update(current: str, manifest_url: str = UPDATE_MANIFEST_URL,
                     timeout: float = 10.0) -> Optional[UpdateInfo]:
    """Return UpdateInfo when a newer release is published; raises UpdateError on bad data/network."""
    try:
        manifest = fetch_manifest(manifest_url, timeout=timeout)
    except UpdateError:
        raise
    except Exception as exc:
        raise UpdateError("Could not reach the update server.") from exc
    return update_from_manifest(current, manifest)


def download_installer(
    info: UpdateInfo,
    dest_dir: Optional[str] = None,
    progress: Optional[Callable[[int, int], None]] = None,
    cancel_event=None,
    timeout: float = 30.0,
) -> str:
    """Download, verify and return the path of the installer EXE.

    The EXE is written as a .part file and only renamed into place after the byte count and
    SHA-256 match the manifest. Any failure or cancellation removes the partial file.
    """
    if parse_version(info.version) is None:
        raise UpdateError("The update version is invalid.")
    if not _allowed_download_url(info.installer_url):
        raise UpdateError("The update address is not secure.")
    if not _SHA256_RE.match(info.sha256 or "") or not (0 < int(info.size_bytes) <= MAX_INSTALLER_BYTES):
        raise UpdateError("The update information is incomplete.")

    dest_dir = dest_dir or updates_dir()
    os.makedirs(dest_dir, exist_ok=True)
    final_path = os.path.join(dest_dir, "SlitraSetup-%s.exe" % info.version)
    part_path = final_path + ".part"
    total = int(info.size_bytes)
    req = urllib.request.Request(info.installer_url, headers={"User-Agent": USER_AGENT})
    digest = hashlib.sha256()
    downloaded = 0

    try:
        if os.path.exists(part_path):
            os.remove(part_path)
        if cancel_event is not None and cancel_event.is_set():
            raise UpdateCancelled("Update cancelled.")
        try:
            response = urllib.request.urlopen(req, timeout=timeout)
        except Exception as exc:
            raise UpdateError("Could not download the update.") from exc
        with response as resp, open(part_path, "wb") as fh:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise UpdateCancelled("Update cancelled.")
                try:
                    chunk = resp.read(DOWNLOAD_CHUNK)
                except Exception as exc:
                    raise UpdateError("The download was interrupted.") from exc
                if not chunk:
                    break
                downloaded += len(chunk)
                if downloaded > total:
                    raise UpdateError("The downloaded file is larger than expected.")
                fh.write(chunk)
                digest.update(chunk)
                if progress is not None:
                    progress(downloaded, total)
        if downloaded != total:
            raise UpdateError("The download is incomplete (%d of %d bytes)." % (downloaded, total))
        if not hmac.compare_digest(digest.hexdigest(), info.sha256.lower()):
            raise UpdateError("The downloaded installer failed its integrity check.")
        os.replace(part_path, final_path)
    except BaseException:
        try:
            if os.path.exists(part_path):
                os.remove(part_path)
        except OSError:
            pass
        raise

    # Best-effort cleanup of older downloaded installers once the new one is safely in place.
    try:
        for name in os.listdir(dest_dir):
            if (name.startswith("SlitraSetup-") and name.endswith(".exe")
                    and name != os.path.basename(final_path)):
                try:
                    os.remove(os.path.join(dest_dir, name))
                except OSError:
                    pass
    except OSError:
        pass
    return final_path


def installer_args() -> str:
    return " ".join(INSTALLER_SWITCHES)


def _shell_execute_runas(path: str, params: str) -> int:
    """Start an EXE elevated through ShellExecuteW('runas'); returns the HINSTANCE as int."""
    import ctypes
    from ctypes import wintypes

    shell32 = ctypes.windll.shell32
    shell32.ShellExecuteW.argtypes = [
        wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
        wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int,
    ]
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    rc = shell32.ShellExecuteW(None, "runas", str(path), params, None, 1)
    return int(rc or 0)


def launch_installer(path: str) -> None:
    """Start the verified installer; returns once Windows accepted the launch request."""
    if not os.path.isfile(path):
        raise UpdateError("The downloaded installer could not be found.")
    if os.name == "nt":
        try:
            rc = _shell_execute_runas(str(path), installer_args())
        except OSError as exc:
            raise UpdateError("Windows could not start the installer: %s" % exc) from exc
        if rc <= 32:
            raise UpdateError(
                "Windows could not start the installer (error %d). The update may have been cancelled." % rc)
        return
    subprocess.Popen([str(path), *INSTALLER_SWITCHES])
