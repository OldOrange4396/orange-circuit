"""Combine project drawing exports and parts lists for delivery."""

from pathlib import Path


def write_project_pdf(path, sections):
    import json
    import re
    import pymupdf
    from .drawing_export import _borderless_link, _focus_script

    with pymupdf.open() as result:
        contents = []
        bookmark_actions = {}
        actions = {}

        def focus_for(source_doc, xref, offset):
            # insert_pdf rebuilds GoTo links. Recreate only our numeric focus data.
            if not xref:
                return None
            kind, value = source_doc.xref_get_key(xref, "A/Next/OCFocus")
            if kind != "string":
                return None
            key = (offset, value)
            if key not in actions:
                refs = [(offset + int(page), int(number)) for page, number in json.loads(value)]
                actions[key] = _focus_script(result, refs)
            return actions[key]
        for title, sources in sections:
            start = len(result)
            sub_toc = []
            for source in sources:
                with pymupdf.open(source) as drawing:
                    if len(drawing):
                        sub_start = len(result)
                        src_toc = drawing.get_toc(simple=False)
                        result.insert_pdf(drawing, links=True)
                        for page in drawing:
                            dest_page = result[sub_start + page.number]
                            for old, new in zip(page.get_links(), dest_page.get_links()):
                                if (old["kind"] != pymupdf.LINK_GOTO or old["from"] != new["from"]
                                        or old["page"] + sub_start != new["page"] or not old.get("xref")):
                                    continue
                                # insert_pdf drops XYZ zoom. Keep the original destination
                                # coordinates, replacing only the page reference.
                                dest = drawing.xref_get_key(old["xref"], "A/D")[1]
                                xyz = re.fullmatch(r"\[\s*\d+\s+0\s+R\s*(/XYZ[.0-9+\s-]+)\]", dest)
                                if xyz:
                                    target = result.page_xref(new["page"])
                                    result.xref_set_key(new["xref"], "A/D", f"[{target} 0 R {xyz[1]}]")
                                action = focus_for(drawing, old["xref"], sub_start)
                                if action:
                                    result.xref_set_key(new["xref"], "A/Next", f"{action} 0 R")
                        for row in src_toc:
                            lvl, t, p = int(row[0]), str(row[1]), int(row[2])
                            dest = row[3]
                            action = focus_for(drawing, dest.get("xref"), sub_start)
                            sub_toc.append((lvl + 1, t, sub_start + max(1, p), dest, action))
            if len(result) > start:
                contents.append([1, title, start + 1])
                last_lvl = 1
                for lvl, t, p, dest, action in sub_toc:
                    lvl = max(2, min(lvl, last_lvl + 1))
                    last_lvl = lvl
                    entry = [lvl, t, p]
                    if action:
                        bookmark_actions[len(contents)] = action
                        entry.append(dict(dest, page=p - 1))
                    contents.append(entry)
        if not contents:
            raise ValueError("当前工程没有可导出的图纸。")
        # insert_pdf 会保留批注上的 /OC 引用但丢弃目录级的 /OCProperties，导致所有高亮层默认全亮；
        # 这里扫描合并后各页批注的 /OC 引用并重建 /OCProperties（默认全部 /OFF），保证合并 PDF 打开时干净无框。
        oc_xrefs = []
        oc_seen = set()
        for page in result:
            ann_type, ann_val = result.xref_get_key(page.xref, "Annots")
            if ann_type == "xref":
                ann_val = result.xref_object(int(ann_val.split()[0]))
            for ax_s in re.findall(r"(\d+)\s+0\s+R", ann_val or ""):
                ax = int(ax_s)
                sub_type, sub_val = result.xref_get_key(ax, "Subtype")
                if sub_val == "/Link":
                    _borderless_link(result, ax)
                oc_type, oc_val = result.xref_get_key(ax, "OC")
                if oc_type == "xref":
                    ox = int(oc_val.split()[0])
                    # 合并旧版导出文件时，也给应用生成的定位批注加上隐藏标志。
                    if result.xref_get_key(ox, "Name")[1].startswith("oc_focus_"):
                        kind, value = result.xref_get_key(ax, "F")
                        flags = int(value) if kind == "int" else 0
                        result.xref_set_key(ax, "F", str(flags | pymupdf.PDF_ANNOT_IS_HIDDEN))
                    if ox not in oc_seen:
                        oc_seen.add(ox)
                        oc_xrefs.append(ox)
        if oc_xrefs:
            refs = " ".join(f"{ox} 0 R" for ox in oc_xrefs)
            result.xref_set_key(
                result.pdf_catalog(), "OCProperties",
                f"<</OCGs [{refs}] /D <</ON [] /OFF [{refs}] /Order [{refs}] /RBGroups []>>>>",
            )
        result.set_toc(contents)
        for index, xref in enumerate(result.get_outline_xrefs()):
            if index in bookmark_actions:
                result.xref_set_key(xref, "A/Next", f"{bookmark_actions[index]} 0 R")
        try:
            result.set_pagemode("UseOutlines")
        except Exception:
            pass
        result.save(path, garbage=2, deflate=True)


def write_project_workbook(path, bom, wires, connections=()):
    from openpyxl import Workbook
    from .harness_window import write_harness_connection_sheet, write_harness_list_sheet
    from .schematic_tools import write_bom_sheets

    book = Workbook()
    write_harness_list_sheet(book.create_sheet(), wires, include_drawing=True)
    if connections:
        write_harness_connection_sheet(book.create_sheet(), connections)
    write_bom_sheets(book, bom)
    book.save(path)


def publish_project_files(staged, outputs):
    """Install both completed files, restoring any earlier exports on failure."""
    staged = [Path(path) for path in staged]
    outputs = [Path(path) for path in outputs]
    for path in outputs:
        if path.exists() and not path.is_file():
            raise OSError(f"无法写入项目资料，目标位置不是文件：{path}")
    backups = {}
    installed = []
    try:
        for src, dst in zip(staged, outputs):
            if dst.exists():
                backup = src.with_suffix(src.suffix + ".previous")
                dst.replace(backup)
                backups[dst] = backup
        for src, dst in zip(staged, outputs):
            src.replace(dst)
            installed.append(dst)
    except OSError:
        for dst in installed:
            if dst not in backups:
                dst.unlink()
        for dst, backup in backups.items():
            backup.replace(dst)
        raise
