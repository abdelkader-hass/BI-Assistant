"""Runs `claude.exe -p` for the chat window and streams its output as Qt signals."""
import subprocess

from PyQt6.QtCore import QObject, pyqtSignal

from app.engine.run import kill_tree, start_process


class ClaudeRunner(QObject):
    line = pyqtSignal(str)        # one stdout line (stream-json)
    errline = pyqtSignal(str)     # one stderr line
    finished = pyqtSignal(int, bool)  # exit code, stopped by user

    def __init__(self):
        super().__init__()
        self.proc: subprocess.Popen | None = None
        self._stopped = False

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, args: list[str], cwd: str, prompt: str, env: dict):
        if self.running:
            raise RuntimeError("A request is already running")
        self._stopped = False
        self.proc = start_process(args, cwd, env, prompt, self.line.emit, self.errline.emit,
                                  lambda code: self.finished.emit(code, self._stopped))

    def stop(self):
        if not self.running:
            return
        self._stopped = True
        kill_tree(self.proc)
