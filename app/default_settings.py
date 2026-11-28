"""Apply build-time default settings on a fresh installation only."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from PySide6.QtCore import QSettings

from .config_backup import apply_settings


DEFAULT_SETTINGS_FILE = "默认设置.json"
DEFAULTS_MARKER = "installation/default_settings_loaded"


def _default_settings_path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / DEFAULT_SETTINGS_FILE
    return Path(__file__).resolve().parents[1] / DEFAULT_SETTINGS_FILE


def apply_bundled_defaults() -> bool:
    """Load packaged defaults only when this user has no existing settings."""
    settings = QSettings()
    if settings.contains(DEFAULTS_MARKER):
        return False
    if settings.allKeys():
        # Existing installations keep every current preference unchanged.
        settings.setValue(DEFAULTS_MARKER, "existing-settings")
        settings.sync()
        return False

    path = _default_settings_path()
    if not path.is_file():
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    stats = apply_settings(payload, conflict="skip")
    applied = bool(stats.get("applied"))
    stores = payload.get("stores") or {}
    for name, store_payload in stores.items():
        if name == "main" or "/" not in str(name):
            continue
        organization, application = str(name).split("/", 1)
        store = QSettings(organization, application)
        store_stats = apply_settings(store_payload, conflict="skip", settings=store)
        applied = applied or bool(store_stats.get("applied"))
    settings.setValue(
        DEFAULTS_MARKER,
        "loaded:%s" % str(payload.get("version") or 1),
    )
    settings.sync()
    return applied
