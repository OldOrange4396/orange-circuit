"""Combine project drawing exports and parts lists for delivery."""

from pathlib import Path


def write_project_pdf(path, sections):
    import pymupdf

    with pymupdf.open() as result:
        contents = []
        for title, sources in sections:
            start = len(result)
            for source in sources:
                with pymupdf.open(source) as drawing:
                    if len(drawing):
                        result.insert_pdf(drawing, links=True)
            if len(result) > start:
                contents.append([1, title, start + 1])
        if not contents:
            raise ValueError("当前工程没有可导出的图纸。")
        result.set_toc(contents)
        result.save(path, garbage=3, deflate=True)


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
