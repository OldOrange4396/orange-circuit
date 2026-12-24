"""Shared drawing exporters and optional production package assembly."""
from datetime import datetime
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from PySide6.QtCore import QByteArray, QBuffer, QMarginsF, QRect, QRectF, QSizeF, Qt
from PySide6.QtGui import QPageSize, QPainter, QPdfWriter
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from . import i18n
from .db import PARTS_DOC_FOLDER
from .export_target import check_export_target
from .harness_window import HarnessWindow
from .import_progress import ExportProgress


def export_documents(self, pdf_path, xlsx_path, *, report=None, run_bg=None, package=None,
                     render_db=None):
    render_db = self.db if render_db is None else render_db
    from .cabinet_layout import CabinetLayoutWindow
    from .harness_window import STATE_KEY
    from .hole_panel import build_assembly_views, export_assembly_pdf
    from .project_export import publish_project_files, write_project_pdf, write_project_workbook

    def update(percent, message, **fields):
        if report is not None:
            report(percent, i18n.trf(message, **fields) if fields else i18n.tr(message))

    for path in (pdf_path, xlsx_path):
        if path is not None:
            check_export_target(path, replace=True)

    pages = []
    for page in self.db.list_all_pages():
        if (page.get("folder_kind") == "parts_doc" or page.get("folder_name") == PARTS_DOC_FOLDER
                or page.get("name") == PARTS_DOC_FOLDER):
            if xlsx_path is not None:
                continue
            details = self.db.get_page(page["id"])
            if not details["elements"] and not details["wires"]:
                continue
        pages.append(page["id"])
    none_cabinet = self.db.get_none_cabinet_id()
    regular = [cab for cab in self.db.list_cabinets() if cab["id"] != none_cabinet]
    cabinets = [cab for cab in regular if all(float(cab.get(key) or 0) > 0 for key in ("w", "h", "d"))]
    notes = [f"{cab['name']} 缺少完整柜体尺寸，未生成该柜加工图及 STEP。" for cab in regular if cab not in cabinets]
    update(5, "正在整理零部件清单…")
    bom = self._project_bom_rows(by_cabinet=True) if xlsx_path is not None else None
    with TemporaryDirectory(prefix=".orange-export-", dir=Path(pdf_path).parent) as folder:
        staging = Path(folder)
        schematic = staging / "schematic.pdf"
        harness_pdf = staging / "harness.pdf"
        if pages:
            self._export_schematic_pdf_to(schematic, pages, on_page=lambda index, total:
                update(10 + 25 * (index - 1) // total, "正在导出原理图（{index}/{total}）…",
                       index=index, total=total))
            if package:
                shutil.copyfile(schematic, package / "原理图.pdf")
                if self.current_page_id is not None:
                    schematic_dxf(self, str(package / "原理图.dxf"),
                                  [{"id": pid} for pid in pages], DrawingProgress(update, run_bg))
        harness_rows = []
        harness_count = 0
        harness_connections = []
        if self.db.get_setting(STATE_KEY):
            update(35, "正在准备线束图…")
            harness = HarnessWindow(render_db, self, export_only=True)
            try:
                harness.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
                harness.show()
                harness_count, harness_rows = harness.export_project_harnesses(
                    harness_pdf, connection_rows=harness_connections, on_page=lambda index, total:
                    update(35 + 20 * index // total, "已导出线束图（{index}/{total}）…",
                           index=index, total=total))
                if package and harness_count:
                    shutil.copyfile(harness_pdf, package / "线束图.pdf")
                    entries = harness._doc["harnesses"]
                    paths = [str(package / f"线束-{n}-{harness._safe_dxf_name(h.get('name'), n)[:55]}.dxf")
                             for n, h in enumerate(entries, 1)]
                    harness._export_dxf_to(paths, [h["id"] for h in entries])
            finally:
                harness.close()
        holes, layouts = [], []
        if cabinets:
            update(55, "正在准备柜体图纸…")
            layout = CabinetLayoutWindow(render_db, cabinets[0]["id"], self)
            try:
                total = len(cabinets)
                for index, cabinet in enumerate(cabinets):
                    update(55 + 30 * index // total, "正在导出开孔图（{index}/{total}）…",
                           index=index + 1, total=total)
                    cid = cabinet["id"]
                    path = staging / f"holes-{index}.pdf"
                    views, width, height = build_assembly_views(layout.store, cid)
                    export_assembly_pdf(path, views, width, height, db=render_db)
                    holes.append(path)
                    update(55 + 30 * (2 * index + 1) // (2 * total),
                           "正在导出布局图（{index}/{total}）…", index=index + 1, total=total)
                    layout.current_cabinet_id = cid
                    path = staging / f"layout-{index}.pdf"
                    if layout.export_pdf_to(path, all_faces=True):
                        layouts.append(path)
                    if package:
                        from .hole_panel import export_assembly_dxf
                        from .cabinet_3d import build_scene, export_step
                        name = HarnessWindow._safe_dxf_name(cabinet["name"], cid)[:50]
                        folder = package / f"柜体-{index+1}-{name}"
                        folder.mkdir()
                        shutil.copyfile(holes[-1], folder / "开孔图.pdf")
                        export_assembly_dxf(str(folder / "开孔图.dxf"), views, width, height, db=self.db)
                        if path.exists():
                            shutil.copyfile(path, folder / "布局图.pdf")
                            layout.export_dxf_to(str(folder / "布局图.dxf"), all_faces=True)
                        update(55 + 30 * (2 * index + 1) // (2 * total), "正在生成柜体 STEP…")
                        scene = build_scene(self.db, layout.store, cid, door_open=0, show_dims=False,
                                            show_hole_text=False, show_labels=False)
                        _, _, approx, surfaces = (run_bg or (lambda fn: fn()))(
                            lambda: export_step(str(folder / "柜体.stp"), scene))
                        if approx:
                            notes.append(f"{name} 的 STEP 有 {approx} 个零件使用近似几何。")
                        if surfaces:
                            notes.append(f"{name} 的 STEP 包含开放曲面。")
                        del scene
            finally:
                layout.deleteLater()
        combined_pdf = staging / "project.pdf"
        combined_xlsx = staging / "project.xlsx"
        update(85, "正在合并 PDF 图纸…")
        sections = (
            (i18n.tr("原理图"), [schematic] if pages else []),
            (i18n.tr("线束图"), [harness_pdf] if harness_count else []),
            (i18n.tr("开孔图"), holes),
            (i18n.tr("布局图"), layouts),
        )
        write = run_bg or (lambda operation: operation())
        write(lambda: write_project_pdf(combined_pdf, sections))
        if xlsx_path is None:
            combined_pdf.replace(pdf_path)
            return notes
        update(93, "正在生成 Excel 清单…")
        write(lambda: write_project_workbook(combined_xlsx, bom, harness_rows, harness_connections))
        update(98, "正在保存项目资料…")
        publish_project_files((combined_pdf, combined_xlsx), (pdf_path, xlsx_path))
    update(100, "项目资料导出完成")
    return notes


def schematic_dxf(self, path, pages, progress):
    keep = self.current_page_id
    from PySide6.QtSvg import QSvgGenerator
    from . import canvas as _canvas
    from .drawing_export import write_drawing_dxf

    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QBuffer.OpenModeFlag.WriteOnly)
    writer = QPdfWriter(buffer)
    writer.setResolution(102)
    writer.setPageMargins(QMarginsF(0, 0, 0, 0))
    frame = self.scene.frame_rect
    writer.setPageSize(QPageSize(QSizeF(frame.width() / 4, frame.height() / 4),
                                 QPageSize.Unit.Millimeter))
    painter = QPainter(writer)
    old_dark = _canvas.DARK_CANVAS
    svg_pages = []
    try:
        check_export_target(path)
        _canvas.DARK_CANVAS = False
        self.scene.pdf_export_mode = True
        self.scene.refresh_remark_ink()
        for index, page in enumerate(pages):
            progress.stage(5 + 40 * index // len(pages), f"正在绘制原理图 {index + 1}/{len(pages)}…")
            if page["id"] != self.current_page_id:
                self._switch_page(page["id"], save_current=False)
            if index:
                writer.newPage()
            self.scene.clearSelection()
            target = QRect(0, 0, writer.width(), writer.height())
            self.scene.render(painter, QRectF(target), self.scene.frame_rect,
                              Qt.AspectRatioMode.IgnoreAspectRatio)
            # Keep Unicode from the painter before PDF font subsetting changes glyph IDs.
            svg = QByteArray()
            svg_buffer = QBuffer(svg)
            svg_buffer.open(QBuffer.OpenModeFlag.WriteOnly)
            generator = QSvgGenerator()
            generator.setOutputDevice(svg_buffer)
            generator.setResolution(writer.resolution())
            generator.setSize(target.size())
            generator.setViewBox(target)
            svg_painter = QPainter(generator)
            try:
                self.scene.render(svg_painter, QRectF(target), self.scene.frame_rect,
                                  Qt.AspectRatioMode.IgnoreAspectRatio)
            finally:
                svg_painter.end()
                svg_buffer.close()
            svg_pages.append(bytes(svg))
        painter.end()
        buffer.close()
        pdf = bytes(data)
        progress.stage(45, "正在转换 DXF…")
        progress.run_stage(lambda report: write_drawing_dxf(
            path, pdf, gap_mm=25, svg_pages=svg_pages, report=report))
    finally:
        if painter.isActive():
            painter.end()
        buffer.close()
        _canvas.DARK_CANVAS = old_dark
        self.scene.pdf_export_mode = False
        self.scene.refresh_remark_ink()
        if self.current_page_id != keep:
            self._switch_page(keep, save_current=False)
            self.page_tree.reload(keep)
        self.scene.update()


class DrawingProgress:
    def __init__(self, update, run_bg):
        self.update = update
        self.write = run_bg or (lambda fn: fn())

    def stage(self, value, message):
        self.update(35, message)

    def run_stage(self, fn):
        self.write(lambda: fn(None))


def deliver(window):
    from .project_health import write_report

    title = "一键生成生产资料"
    if not window._project_is_open() or window._archive_view is not None:
        QMessageBox.information(window, title, "请先打开工程并退出正式版查阅。")
        return
    root = QFileDialog.getExistingDirectory(window, title)
    if not root:
        return
    cover = window.center_stack.currentIndex() == 2
    name = window._project_file_stem() + datetime.now().strftime("_生产资料_%Y%m%d_%H%M%S")
    dest = Path(root) / name
    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        window._save_current_page()
        with TemporaryDirectory(dir=root, prefix=".delivery-") as temp, ExportProgress(window, title) as bar:
            folder = Path(temp) / name
            folder.mkdir()
            bar.stage(1, "正在检查工程…")
            stats = write_report(window.db, folder / "工程体检.txt")
            notes = export_documents(window, folder / "全套图纸.pdf", folder / "物料及接线清单.xlsx",
                                     package=folder, report=lambda n, msg: bar.stage(2 + n * 97 // 100, msg),
                                     run_bg=bar.write)
            if notes:
                (folder / "加工注意事项.txt").write_text("\n".join(notes), encoding="utf-8-sig")
            if dest.exists():
                raise FileExistsError(dest)
            folder.rename(dest)
    except Exception as exc:
        QMessageBox.warning(window, title, f"未生成生产资料包。\n{exc}")
        return
    finally:
        QApplication.restoreOverrideCursor()
        if cover:
            window.center_stack.setCurrentIndex(2)
            window.page_tree.select_cover()
    QMessageBox.information(window, title, f"已生成到 {dest}\n工程体检发现 {stats['errors']} 项错误、"
                            f"{stats['warnings']} 项警告，请在生产前核对报告。"
                            + ("\n请另查看《加工注意事项》。" if notes else ""))
