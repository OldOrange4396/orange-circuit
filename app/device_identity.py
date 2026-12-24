"""Device comparison independent of database row IDs and transport suffixes."""
import gzip
import hashlib
import json
import re
import zlib


def base_name(name):
    return re.sub(r"(?:-重复[0-9]*)+$", "", name) or name


def definition(db, rows, name=None):
    device = rows["devices"][0]
    old = device["name"]
    name = name or base_name(old)
    connectors = sorted(rows["connectors"], key=lambda r: (r["sort_order"] or 0, r["id"]))
    ids = {"devices": {device["id"]: 1},
           "connectors": {c["id"]: i for i, c in enumerate(connectors, 1)}}
    pins = sorted(rows["pins"], key=lambda r: (ids["connectors"].get(r["connector_id"], 0),
                                               r["sort_order"] or 0, r["id"]))
    ids["pins"] = {pin["id"]: i for i, pin in enumerate(pins, 1)}
    assets = []
    for row in rows["attachments"]:
        filename = db._remap_gallery_filename(row["filename"], ids["connectors"])
        data = row["data"]
        if isinstance(data, str):
            data = data.encode()
        if filename.startswith(("__stp_mesh__", db.GALLERY_LAYOUT_PREFIX, "__layout_geom__")) and data[:2] == b"\x1f\x8b":
            try:
                data = gzip.decompress(data)
            except (OSError, EOFError, zlib.error):
                pass
        assets.append((filename, hashlib.sha256(data).hexdigest(), row["id"]))
    assets.sort()
    ids["attachments"] = {a[2]: i for i, a in enumerate(assets, 1)}

    def fields(row):
        item = {k: v for k, v in row.items() if k not in ("id", "sort_order")}
        for key in ("symbol", "connector_symbols"):
            if key in item:
                try:
                    item[key] = json.loads(item[key] or "null")
                except (TypeError, ValueError):
                    pass
        return db._remap_snapshot_refs(item, ids)

    plugs = [fields(c) for c in connectors]
    if device["category"] == "terminal" and len(plugs) == 1 and plugs[0]["model"] == plugs[0]["plug_no"] == old:
        plugs[0]["model"] = plugs[0]["plug_no"] = name
    normalized = [dict(fields(device), name=name), plugs, [fields(p) for p in pins],
                  [a[:2] for a in assets]]
    return db._called_revision(normalized)


def candidates(db, name, part_number):
    """Prefer the local original, then existing conflict copies and release archives."""
    result = []
    for did, label in db.conn.execute(
            "SELECT id,name FROM glib.devices WHERE part_number=? AND substr(name,1,?)=? ORDER BY id",
            (part_number, len(name), name)):
        if label == name or base_name(label) == name or db._release_archive_name_matches(label, name):
            result.append((did, label))
    return sorted(result, key=lambda pair: (pair[1] != name, "-重复" in pair[1]))


def resolve(db, rows, used):
    device = rows["devices"][0]
    original, number = device["name"], device["part_number"]
    base = base_name(original)
    digest = definition(db, rows, base)
    choices = candidates(db, base, number)
    for did, label in choices:
        if definition(db, db._device_library_rows(did, "glib"), base) == digest:
            return did, label, False
    # Do not re-import a deliberately deleted definition when an old drawing is opened.
    if db.conn.execute("SELECT 1 FROM glib.deleted_definitions WHERE digest=?", (digest,)).fetchone():
        return None
    if (base, number) not in used:
        return None, base, False
    index = 1
    while True:
        label = base + "-重复" + (str(index) if index > 1 else "")
        if (label, number) not in used:
            return None, label, True
        index += 1
