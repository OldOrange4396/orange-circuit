"""DOCX 只读预览与免安装内置阅读器。

四级自动兼容策略：
1. Microsoft Word（Word.Application COM 转 PDF）
2. WPS Office（KWPS.Application / WPS.Application COM 转 PDF）
3. LibreOffice（soffice --headless 转 PDF）
4. 纯 Python 内置 DOCX 解析器（零外部依赖，直接解析段落/标题/表格/内嵌图片为富文本 HTML）
"""
import base64
from html import escape
import io
import mimetypes
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
import zipfile

from PySide6.QtCore import QCoreApplication, QObject, QProcess, QProcessEnvironment, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QPushButton, QTextBrowser, QVBoxLayout,
)

from . import i18n


_WORD_TO_PDF = r"""
$ErrorActionPreference = 'Stop'
$script:converterFound = $false

function Try-ComExport([string]$progId) {
    $app = $null
    $doc = $null
    try {
        if ($null -eq [type]::GetTypeFromProgID($progId)) { return $false }
        $script:converterFound = $true
        $app = New-Object -ComObject $progId
        try { $app.Visible = $false } catch {}
        try { $app.DisplayAlerts = 0 } catch {}
        $prevSec = $null
        $prevUpd = $null
        try { $prevSec = $app.AutomationSecurity; $app.AutomationSecurity = 3 } catch {}
        try { $prevUpd = $app.Options.UpdateLinksAtOpen; $app.Options.UpdateLinksAtOpen = $false } catch {}
        try {
            $doc = $app.Documents.Open($env:OC_DOCX_SOURCE, $false, $true, $false)
        } finally {
            try { if ($null -ne $prevSec) { $app.AutomationSecurity = $prevSec } } catch {}
            try { if ($null -ne $prevUpd) { $app.Options.UpdateLinksAtOpen = $prevUpd } } catch {}
        }
        $doc.ExportAsFixedFormat($env:OC_DOCX_PREVIEW, 17)
        return (Test-Path -LiteralPath $env:OC_DOCX_PREVIEW)
    } catch {
        return $false
    } finally {
        if ($null -ne $doc) { try { $doc.Close(0) } catch {} }
        if ($null -ne $app) { try { $app.Quit(0) } catch {} }
    }
}

# PowerShell variable names are case-insensitive and $PID is read-only.
foreach ($officeProgId in @('Word.Application', 'KWPS.Application', 'WPS.Application')) {
    if (Try-ComExport $officeProgId) { exit 0 }
}

$sofficeCandidates = @(
    (Get-Command soffice -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
    (Join-Path $env:ProgramFiles 'LibreOffice\program\soffice.exe'),
    (Join-Path ${env:ProgramFiles(x86)} 'LibreOffice\program\soffice.exe')
) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }

foreach ($soffice in $sofficeCandidates) {
    $script:converterFound = $true
    try {
        $outDir = Split-Path -Parent $env:OC_DOCX_PREVIEW
        $proc = Start-Process -FilePath $soffice -ArgumentList @('--headless', '--convert-to', 'pdf', '--outdir', $outDir, $env:OC_DOCX_SOURCE) -Wait -PassThru -WindowStyle Hidden
        $gen = Join-Path $outDir ([IO.Path]::GetFileNameWithoutExtension($env:OC_DOCX_SOURCE) + '.pdf')
        if ($proc.ExitCode -eq 0 -and (Test-Path -LiteralPath $gen)) {
            Move-Item -LiteralPath $gen -Destination $env:OC_DOCX_PREVIEW -Force
            exit 0
        }
    } catch {}
}

if ($script:converterFound) { exit 2 }
exit 3
"""

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_R_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def render_docx_html(data, *, banner=""):
    """纯 Python 解析 .docx（段落、标题、加粗/斜体、表格、内嵌图片）为 HTML。"""
    if not data:
        return ""
    try:
        zf = zipfile.ZipFile(io.BytesIO(bytes(data)))
    except (zipfile.BadZipFile, OSError):
        return ""

    with zf:
        if "word/document.xml" not in zf.namelist():
            return ""
        # 读取图片关系映射 rId -> data URI
        rel_images = {}
        if "word/_rels/document.xml.rels" in zf.namelist():
            try:
                rels_root = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
                for rel in rels_root.findall(f"{_REL_NS}Relationship"):
                    rid = rel.attrib.get("Id") or ""
                    target = (rel.attrib.get("Target") or "").lstrip("/")
                    if not target:
                        continue
                    member = target if target.startswith("word/") else f"word/{target}"
                    if member in zf.namelist() and any(
                        member.lower().endswith(ext)
                        for ext in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp")
                    ):
                        mime, _ = mimetypes.guess_type(member)
                        b64 = base64.b64encode(zf.read(member)).decode("ascii")
                        rel_images[rid] = f"data:{mime or 'image/png'};base64,{b64}"
            except ET.ParseError:
                pass

        try:
            root = ET.fromstring(zf.read("word/document.xml"))
        except ET.ParseError:
            return ""

    body = root.find(f"{_W_NS}body")
    if body is None:
        return ""

    def _render_paragraph(p_el):
        pstyle = ""
        ppr = p_el.find(f"{_W_NS}pPr")
        if ppr is not None:
            ps = ppr.find(f"{_W_NS}pStyle")
            if ps is not None:
                pstyle = str(ps.attrib.get(f"{_W_NS}val") or "")
        chunks = []
        for child in p_el:
            tag = child.tag
            if tag == f"{_W_NS}r":
                chunks.append(_render_run(child))
            elif tag == f"{_W_NS}hyperlink":
                for sub in child.findall(f"{_W_NS}r"):
                    chunks.append(_render_run(sub))
        inner = "".join(chunks)
        if not inner.strip():
            return "<p style='margin:4px 0;'>&nbsp;</p>"
        low = pstyle.lower()
        if "heading1" in low or low in ("1", "title", "标题1"):
            return f"<h2 style='margin:12px 0 6px 0;'>{inner}</h2>"
        if "heading2" in low or low in ("2", "subtitle", "标题2"):
            return f"<h3 style='margin:10px 0 4px 0;'>{inner}</h3>"
        if "heading3" in low or low in ("3", "标题3"):
            return f"<h4 style='margin:8px 0 4px 0;'>{inner}</h4>"
        return f"<p style='margin:4px 0; line-height:1.55;'>{inner}</p>"

    def _render_run(r_el):
        rpr = r_el.find(f"{_W_NS}rPr")
        bold = italic = underline = False
        if rpr is not None:
            bold = rpr.find(f"{_W_NS}b") is not None
            italic = rpr.find(f"{_W_NS}i") is not None
            underline = rpr.find(f"{_W_NS}u") is not None
        parts = []
        for node in r_el:
            if node.tag == f"{_W_NS}t" and node.text:
                parts.append(escape(node.text))
            elif node.tag == f"{_W_NS}tab":
                parts.append("&nbsp;&nbsp;&nbsp;&nbsp;")
            elif node.tag == f"{_W_NS}br":
                parts.append("<br/>")
            elif node.tag == f"{_W_NS}drawing":
                for blip in node.iter(f"{_A_NS}blip"):
                    rid = blip.attrib.get(f"{_R_NS}embed") or ""
                    if rid in rel_images:
                        parts.append(f"<div style='margin:6px 0;'><img src='{rel_images[rid]}' width='480'/></div>")
        html_txt = "".join(parts)
        if not html_txt:
            return ""
        if bold:
            html_txt = f"<b>{html_txt}</b>"
        if italic:
            html_txt = f"<i>{html_txt}</i>"
        if underline:
            html_txt = f"<u>{html_txt}</u>"
        # Inherit the browser palette for all runs, including headings and cells.
        return html_txt

    def _render_table(tbl_el):
        rows_html = []
        for tr in tbl_el.findall(f"{_W_NS}tr"):
            cells_html = []
            for tc in tr.findall(f"{_W_NS}tc"):
                cell_parts = []
                for sub in tc:
                    if sub.tag == f"{_W_NS}p":
                        cell_parts.append(_render_paragraph(sub))
                    elif sub.tag == f"{_W_NS}tbl":
                        cell_parts.append(_render_table(sub))
                cells_html.append(
                    "<td style='border:1px solid #999; padding:4px 8px; vertical-align:top;'>"
                    + ("".join(cell_parts) or "&nbsp;")
                    + "</td>"
                )
            rows_html.append("<tr>" + "".join(cells_html) + "</tr>")
        return (
            "<table cellspacing='0' cellpadding='0' "
            "style='border-collapse:collapse; margin:8px 0; width:100%;'>"
            + "".join(rows_html)
            + "</table>"
        )

    blocks = []
    if banner:
        blocks.append(
            f"<div style='font-weight:bold; padding:6px 10px; "
            f"border-radius:4px; margin-bottom:10px; font-size:12px;'>{escape(banner)}</div>"
        )
    for child in body:
        if child.tag == f"{_W_NS}p":
            blocks.append(_render_paragraph(child))
        elif child.tag == f"{_W_NS}tbl":
            blocks.append(_render_table(child))
    return (
        "<html><body style='font-family:\"Microsoft YaHei UI\", sans-serif; "
        "font-size:13px; padding:10px 14px;'>"
        + "".join(blocks)
        + "</body></html>"
    )


class DocxViewerDialog(QDialog):
    """系统未安装 Word/WPS 时的内置 DOCX 独立阅读窗口。"""

    def __init__(self, title, data, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title or i18n.tr("文档查看器"))
        self.resize(860, 680)
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel(i18n.tr("内置文档查看器（无需安装 Word / WPS）")))
        top.addStretch(1)
        b_out = QPushButton("-")
        b_out.setFixedWidth(30)
        b_in = QPushButton("+")
        b_in.setFixedWidth(30)
        top.addWidget(b_out)
        top.addWidget(b_in)
        lay.addLayout(top)

        self.browser = QTextBrowser(self)
        self.browser.setOpenExternalLinks(False)
        html = render_docx_html(data)
        self.browser.setHtml(html or f"<p>{escape(i18n.tr('无法解析此 DOCX 文档内容。'))}</p>")
        b_out.clicked.connect(lambda: self.browser.zoomOut(1))
        b_in.clicked.connect(lambda: self.browser.zoomIn(1))
        lay.addWidget(self.browser, 1)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        btns.rejected.connect(self.accept)
        lay.addWidget(btns)


class WordPreviewJob(QObject):
    """后台依次尝试 Word / WPS / LibreOffice 将 DOCX 转为只读 PDF；全部不可用时通知界面降级到内置阅读器。"""

    completed = Signal(bytes, str)

    def __init__(self, data):
        super().__init__(QCoreApplication.instance())
        self.data = data
        self._directory = None
        self._process = QProcess(self)
        self._process.finished.connect(self._finished)
        self._process.errorOccurred.connect(self._process_error)
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(self._expire)
        self._timed_out = False

    def start(self):
        if os.name != "nt":
            self._complete(b"", "unavailable")
            return
        try:
            self._directory = TemporaryDirectory(prefix="oc_docx_", ignore_cleanup_errors=True)
            directory = Path(self._directory.name)
            source = directory / "source.docx"
            source.write_bytes(self.data)
            self._output = directory / "preview.pdf"
        except OSError:
            self._complete(b"", "failed")
            return

        env = QProcessEnvironment.systemEnvironment()
        env.insert("OC_DOCX_SOURCE", str(source))
        env.insert("OC_DOCX_PREVIEW", str(self._output))
        self._process.setProcessEnvironment(env)
        system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        shell = system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        self._timeout.start(45000)
        self._process.start(str(shell), [
            "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-STA", "-Command", _WORD_TO_PDF,
        ])

    def _expire(self):
        self._timed_out = True
        self._process.kill()

    def _process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self._complete(b"", "failed")

    def _finished(self, code, status):
        if self._timed_out:
            self._complete(b"", "timeout")
        elif code == 3:
            self._complete(b"", "unavailable")
        elif code != 0 or status != QProcess.ExitStatus.NormalExit:
            self._complete(b"", "failed")
        else:
            try:
                rendered = self._output.read_bytes()
            except OSError:
                rendered = b""
            self._complete(rendered, "" if rendered else "failed")

    def _complete(self, rendered, error):
        self._timeout.stop()
        if self._directory is not None:
            self._directory.cleanup()
        self.completed.emit(rendered, error)
        self.deleteLater()
