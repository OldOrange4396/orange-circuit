"""Export the current user's safe OrangeCircuit preferences for fresh installs."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from PySide6.QtCore import QCoreApplication


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config_backup import _encode_value, settings_snapshot  # noqa: E402
from app.theme import DEFAULT_THEME, THEME_KEY  # noqa: E402
from PySide6.QtCore import QSettings  # noqa: E402


EXCLUDED_KEYS = {
    "devlib/auto_login",
    "devlib/nickname",
    "devlib/username",
    "gallery/root",
    "installation/default_settings_loaded",
    "ui/welcome_bg",
}


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("usage: export_default_settings.py OUTPUT.json")
    app = QCoreApplication([])
    app.setOrganizationName("OrangeCircuit")
    app.setApplicationName("OrangeCircuit")
    payload = settings_snapshot()
    items = payload.setdefault("items", {})
    for key in EXCLUDED_KEYS:
        items.pop(key, None)
    # Fresh installs use the release theme regardless of the build user's choice.
    items[THEME_KEY] = _encode_value(DEFAULT_THEME)
    payload["version"] = 2

    stores = {}
    for name, organization, application in (
        ("laojuzhitu/hole_panel", "laojuzhitu", "hole_panel"),
        ("LaoJuZhiTu/SymbolEditor", "LaoJuZhiTu", "SymbolEditor"),
    ):
        store = QSettings(organization, application)
        stores[name] = {
            "format": payload.get("format", "orange-circuit-settings"),
            "version": 1,
            "items": {
                key: _encode_value(store.value(key))
                for key in store.allKeys()
            },
        }
    payload["stores"] = stores
    Path(sys.argv[1]).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("Exported %d default settings plus %d secondary stores"
          % (len(items), len(stores)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
