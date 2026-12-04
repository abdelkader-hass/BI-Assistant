"""Entry point: PyQt window hosting the HTML/CSS/JS interface."""
import os
import sys

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWebChannel import QWebChannel
from PyQt6.QtWebEngineCore import QWebEnginePage
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QApplication, QMainWindow, QMenu, QMessageBox, QSystemTrayIcon

from app import APP_ID, APP_NAME, config
from app.bridge import Bridge
from app.server import ReportServer

SERVER_NAME = f"{APP_ID}_{os.environ.get('USERNAME', 'user')}"
MSGBOX_STYLE = (
    "QMessageBox { background: #ffffff; } QLabel { color: #0f2a3d; font: 10pt 'Segoe UI'; }"
    "QPushButton { background: #0ea5e9; color: white; border: none; border-radius: 8px;"
    " padding: 6px 22px; font: bold 10pt 'Segoe UI'; } QPushButton:hover { background: #0284c7; }")


class Page(QWebEnginePage):
    """Opens links in the system browser instead of inside the app."""

    def acceptNavigationRequest(self, url, nav_type, is_main_frame):
        if nav_type == QWebEnginePage.NavigationType.NavigationTypeLinkClicked:
            from PyQt6.QtGui import QDesktopServices
            QDesktopServices.openUrl(url)
            return False
        return super().acceptNavigationRequest(url, nav_type, is_main_frame)


class MainWindow(QMainWindow):
    def __init__(self, app: QApplication):
        super().__init__()
        self.app = app
        self.really_quit = False
        self.setWindowTitle(APP_NAME)
        self.icon = QIcon(str(config.icon_path()))
        self.setWindowIcon(self.icon)
        self.resize(1180, 820)
        self.setMinimumSize(760, 560)

        self.view = QWebEngineView(self)
        self.view.setPage(Page(self.view))
        self.setCentralWidget(self.view)

        self.bridge = Bridge(self)
        self.bridge.close_handler = self.on_close_choice
        self.bridge.runFinished.connect(self.on_run_finished)
        self.channel = QWebChannel(self.view.page())
        self.channel.registerObject("bridge", self.bridge)
        self.view.page().setWebChannel(self.channel)
        self.view.load(QUrl.fromLocalFile(str(config.web_dir() / "index.html")))

        self._make_tray()

        # Local server for the PBI Assistant panel placed inside Power BI reports.
        self.server = ReportServer(self.bridge)
        self.bridge.server = self.server
        self.server.stateChanged.connect(self.bridge.push_state)
        self.server.jobFinished.connect(self.on_panel_finished)
        self.server.pickRequested.connect(self.on_pick_folder)
        if self.server.enabled:
            self.server.start()
        self.bridge.trayModeChanged.connect(self.on_tray_mode)

    # ---------- tray ----------
    def _make_tray(self):
        self.tray = QSystemTrayIcon(self.icon, self)
        self.tray.setToolTip(APP_NAME)
        menu = QMenu()
        self.act_show = QAction("Show", menu)
        self.act_show.triggered.connect(self.show_front)
        self.act_server = QAction("", menu)
        self.act_server.setEnabled(False)
        quit_ = QAction("Exit", menu)
        quit_.triggered.connect(self.quit_app)
        menu.addAction(self.act_show)
        menu.addAction(self.act_server)
        menu.addSeparator()
        menu.addAction(quit_)
        menu.aboutToShow.connect(self._refresh_tray_menu)
        self._menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda r: self.show_front() if r in (QSystemTrayIcon.ActivationReason.Trigger,
                                                 QSystemTrayIcon.ActivationReason.DoubleClick) else None)
        self.tray.messageClicked.connect(self.show_front)
        self.tray.show()

    @property
    def tray_only(self) -> bool:
        return self.bridge.tray_only()[0]

    def _refresh_tray_menu(self):
        # Tray-only mode: no chat window, the window only shows the settings.
        self.act_show.setText("Settings…" if self.tray_only else "Show")
        info = self.server.info()
        self.act_server.setText("Report panel server: " + (
            "running" if info["running"] else ("error" if info["error"] else "off")))

    def on_tray_mode(self, on: bool):
        if on and self.isVisible():
            self.tray.showMessage(APP_NAME, "Tray only: closing this window keeps the app in the tray. "
                                  "Right-click the tray icon for Settings or Exit.", self.icon, 5000)

    def show_front(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def on_run_finished(self, ok: bool):
        if self.bridge.settings.get("notify") == "0":
            return
        if not self.isVisible() or self.isMinimized() or not self.isActiveWindow():
            self.tray.showMessage(APP_NAME, "Request finished." if ok else "Request ended (stopped or error).",
                                  self.icon, 6000)

    def on_panel_finished(self, ok: bool):
        if self.bridge.settings.get("notify") != "0":
            self.tray.showMessage(APP_NAME, "Report panel request finished." if ok
                                  else "Report panel request ended (stopped or error).", self.icon, 6000)

    def on_pick_folder(self, req_id: str, start: str):
        """A report panel asks for its project folder: folder window on top of Power BI Desktop."""
        from PyQt6.QtWidgets import QFileDialog
        dlg = QFileDialog(None, "Select the Power BI project folder of the report (the folder with the .pbip file)",
                          start or self.bridge.project or "")
        dlg.setWindowIcon(self.icon)
        dlg.setFileMode(QFileDialog.FileMode.Directory)
        # The Qt dialog (not the Windows one) can stay on top of Power BI Desktop, which has the focus.
        dlg.setOptions(QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.DontUseNativeDialog)
        dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        dlg.resize(820, 520)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        path = dlg.selectedFiles()[0] if dlg.exec() and dlg.selectedFiles() else ""
        self.server.resolve_pick(req_id, path)

    # ---------- close ----------
    def closeEvent(self, e):
        if self.really_quit:
            e.accept()
            return
        e.ignore()
        if self.tray_only:
            self.hide()   # tray-only: the window is only the settings, the app stays in the tray
            return
        mode = self.bridge.settings.get("close_mode") or "ask"
        running = self.bridge.runner.running or self.server.busy
        if mode == "background":
            self.on_close_choice("background")
        elif mode == "quit" and not running:
            self.quit_app()
        else:
            self.bridge.askClose.emit(running)

    def on_close_choice(self, choice: str, remember: bool = False):
        if remember and choice in ("quit", "background"):
            self.bridge.settings.set("close_mode", choice)
        if choice == "quit":
            self.quit_app()
        elif choice == "background":
            self.hide()
            self.tray.showMessage(APP_NAME, "Still running in the background. Click the tray icon to open it.",
                                  self.icon, 4000)

    def quit_app(self):
        self.bridge.runner.stop()
        self.server.stop()
        self.bridge.providers.shutdown()
        self.bridge.delete_attachments(all_chats=True)
        self.really_quit = True
        self.tray.hide()
        self.close()
        self.app.quit()


def _clean_old_temp():
    """One-file build: remove our own unpack folders left in %TEMP% by a crash or a forced kill."""
    me = getattr(sys, "_MEIPASS", None)
    if not getattr(sys, "frozen", False) or not me:
        return
    import shutil
    from pathlib import Path
    for d in Path(me).parent.glob("_MEI*"):
        if d.is_dir() and str(d) != me and (d / "kit" / ".claude").is_dir() and (d / "web" / "index.html").is_file():
            shutil.rmtree(d, ignore_errors=True)  # a folder still in use simply stays


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)

    # Single instance: a second launch asks the first one to show itself.
    sock = QLocalSocket()
    sock.connectToServer(SERVER_NAME)
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(300)
        box = QMessageBox(QMessageBox.Icon.Information, APP_NAME,
                          f"{APP_NAME} is already open.\n\nThe open window has been brought to the front "
                          "(if it was in the background, look for its icon in the system tray).")
        box.setWindowIcon(QIcon(str(config.icon_path())))
        box.setStyleSheet(MSGBOX_STYLE)
        box.exec()
        return 0
    _clean_old_temp()
    QLocalServer.removeServer(SERVER_NAME)
    server = QLocalServer()
    server.listen(SERVER_NAME)

    win = MainWindow(app)
    server.newConnection.connect(lambda: (server.nextPendingConnection(), win.show_front()))
    if win.tray_only:
        win.tray.showMessage(APP_NAME, "Running in the tray. Right-click the icon for Settings or Exit.",
                             win.icon, 5000)
    else:
        win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
