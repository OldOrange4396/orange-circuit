"""Shared defaults for filenames associated with the current project."""

import os


def _safe_name(value):
    return "".join("_" if ch in '\\/:*?"<>|' or ord(ch) < 32 else ch
                   for ch in str(value)).strip(" .")


def project_name(db):
    path = str(getattr(db, "path", None) or "").strip()
    if path and path != ":memory:":
        name = _safe_name(os.path.splitext(os.path.basename(path))[0])
        if name:
            return name
    frame_settings = getattr(db, "get_frame_settings", None)
    if callable(frame_settings):
        title = _safe_name(frame_settings().get("project") or "")
        if title and title != "项目名称":
            return title
    return "未命名工程"


def project_filename(db, name):
    project = project_name(db)
    filename = _safe_name(name)
    if filename.casefold().startswith((project + "_").casefold()):
        return filename
    return f"{project}_{filename}"


def project_import_location(db, filename=None):
    path = str(getattr(db, "path", None) or "").strip()
    folder = os.path.dirname(os.path.abspath(path)) if path and path != ":memory:" else ""
    if filename and folder:
        candidate = os.path.join(folder, project_filename(db, filename))
        if os.path.isfile(candidate):
            return candidate
    return folder
