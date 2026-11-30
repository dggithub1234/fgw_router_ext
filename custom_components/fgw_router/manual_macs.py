"""Helpers for the manual MAC -> friendly name file (blocking I/O, run in executor)."""

from __future__ import annotations

import logging
import os
import re

_LOGGER = logging.getLogger(__name__)

_MAC_RE = re.compile(r"^(?:[0-9A-F]{2}[:-]){5}[0-9A-F]{2}$", re.IGNORECASE)


def normalize_mac(value: str) -> str | None:
    """Return 'AA:BB:CC:DD:EE:FF' for a valid MAC (':' or '-' separated), else None."""
    value = value.strip()
    if not _MAC_RE.match(value):
        return None
    return value.upper().replace("-", ":")


def file_mtime(path: str) -> float | None:
    """Return the file's modification time, or None if it does not exist."""
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


def load_manual_macs(path: str) -> dict[str, str]:
    """Parse 'MAC=Friendly Name' lines. Blank lines and '#' comments are ignored."""
    mapping: dict[str, str] = {}
    if not os.path.exists(path):
        _LOGGER.debug("No manual MAC file at %s", path)
        return mapping

    try:
        # utf-8-sig silently drops a BOM added by Windows editors
        with open(path, "r", encoding="utf-8-sig") as handle:
            for line_no, raw in enumerate(handle, start=1):
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" not in line:
                    _LOGGER.warning("%s line %d ignored (expected MAC=Name): %s", path, line_no, line)
                    continue

                raw_mac, name = line.split("=", 1)
                mac = normalize_mac(raw_mac)
                name = name.strip()
                if mac is None:
                    _LOGGER.warning("%s line %d ignored (invalid MAC): %s", path, line_no, raw_mac.strip())
                    continue
                if not name:
                    _LOGGER.warning("%s line %d ignored (empty name) for %s", path, line_no, mac)
                    continue
                if mac in mapping:
                    _LOGGER.warning("%s line %d: %s listed twice, last one wins", path, line_no, mac)
                mapping[mac] = name
    except (OSError, UnicodeDecodeError) as err:
        _LOGGER.error("Error reading %s: %s", path, err)

    return mapping
