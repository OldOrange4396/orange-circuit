"""Render a read-only DOCX preview with Word's own layout engine."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QCoreApplication, QObject, QProcess, QProcessEnvironment, QTimer, Signal


_WORD_TO_PDF = r"""
$ErrorActionPreference = 'Stop'
$word = $null
$document = $null
$exitCode = 0
try {
    if ($null -eq [type]::GetTypeFromProgID('Word.Application')) {
        exit 3
    }
    $word = New-Object -ComObject Word.Application
    $word.Visible = $false
    $word.DisplayAlerts = 0
    $previousSecurity = $word.AutomationSecurity
    $previousLinks = $word.Options.UpdateLinksAtOpen
    try {
        $word.AutomationSecurity = 3
        $word.Options.UpdateLinksAtOpen = $false
        $document = $word.Documents.Open($env:OC_DOCX_SOURCE, $false, $true, $false)
    }
    finally {
        $word.AutomationSecurity = $previousSecurity
        $word.Options.UpdateLinksAtOpen = $previousLinks
    }
    $document.ExportAsFixedFormat($env:OC_DOCX_PREVIEW, 17)
}
catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    $exitCode = 1
}
finally {
    if ($null -ne $document) {
        try { $document.Close(0) } catch {}
    }
    if ($null -ne $word) {
        try { $word.Quit(0) } catch {}
    }
}
exit $exitCode
"""


class WordPreviewJob(QObject):
    """Generate a PDF in the background, without touching the original attachment."""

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
            self._complete(b"", "unavailable")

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
