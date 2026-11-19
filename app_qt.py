"""BuaaGetPPt 桌面应用（PyQt5）。

- 左侧：内嵌北航官方统一身份认证页面（就是官网本身），登录后可勾选授权，
  将登录会话交给本软件用于提取；
- 右侧上：粘贴回放链接 → 提取全部 PPT 并合成 PDF（后台无界面执行）；
- 右侧下：语音转写文字的离线轻量整理（深度润色交给 lecture-summary 技能）；
- 启动后常驻托盘：复制回放链接自动开始提取，关闭窗口只收进托盘。
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

from PyQt5.QtCore import QLockFile, QTimer, QThread, QUrl, pyqtSignal, Qt
from PyQt5.QtGui import QColor, QDesktopServices, QIcon, QPixmap, QPainter, QFont
from PyQt5.QtNetwork import QNetworkCookie
from PyQt5.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from PyQt5.QtWebEngineWidgets import QWebEngineProfile, QWebEngineView
from PyQt5.QtCore import QUrl as QCoreUrl

from buaa_ppt.extractor import SlideExtractor
from buaa_ppt.pdfgen import build_pdf
from buaa_ppt.polish import polish_transcript

if getattr(sys, "frozen", False):
    PROJECT_DIR = Path(sys.executable).resolve().parent
    RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", PROJECT_DIR))
else:
    PROJECT_DIR = Path(__file__).resolve().parent
    RESOURCE_DIR = PROJECT_DIR

OUTPUT_ROOT = PROJECT_DIR / "output"
COOKIE_FILE = PROJECT_DIR / "session_cookies.json"
SSO_URL = "https://sso.buaa.edu.cn/login"
CLIPBOARD_URL_RE = re.compile(
    r"https?://[^\s\"']*livingroom\?[^\s\"']*course_id=\d+[^\s\"']*", re.IGNORECASE
)


def _app_icon() -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(QColor("transparent"))
    painter = QPainter(pm)
    painter.setBrush(QColor("#1a5ce5"))
    painter.setPen(Qt.NoPen)
    painter.drawRoundedRect(0, 0, 64, 64, 14, 14)
    painter.setPen(QColor("white"))
    painter.setFont(QFont("Microsoft YaHei", 30, QFont.Bold))
    painter.drawText(pm.rect(), Qt.AlignCenter, "B")
    painter.end()
    return QIcon(pm)


class ExtractWorker(QThread):
    stage = pyqtSignal(str)
    logline = pyqtSignal(str)
    progress = pyqtSignal(int, int)
    finished_ok = pyqtSignal(str, str, str, int)  # 输出目录, PDF文件名, 标题, 字节数
    failed = pyqtSignal(str)

    def __init__(self, url: str, hd: bool, dedupe: bool, cookies: list[dict]):
        super().__init__()
        self.url = url
        self.hd = hd
        self.dedupe = dedupe
        self.cookies = cookies

    def run(self):
        try:
            out_dir = OUTPUT_ROOT / datetime.now().strftime("web_%Y%m%d_%H%M%S")

            def on_stage(msg):
                self.stage.emit(msg)

            def on_log(msg):
                self.logline.emit(msg)

            def on_progress(done, total):
                self.progress.emit(done, total)

            extractor = SlideExtractor(
                profile_dir=PROJECT_DIR / ".browser_profile",
                headless=True,
                cookies=self.cookies,
                log=on_log,
            )
            slides, title, out_dir = extractor.extract(
                url=self.url,
                out_dir=out_dir,
                login_timeout_s=900,
                keep_duplicates=not self.dedupe,
                on_progress=on_progress,
            )
            if not slides:
                raise RuntimeError("未提取到任何幻灯片，请检查链接与登录授权。")
            on_stage(f"正在合成 PDF（共 {len(slides)} 页）……")
            pdf = build_pdf(out_dir, slides, title, hd=self.hd)
            self.finished_ok.emit(str(out_dir), pdf.name, title, pdf.stat().st_size)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class PolishWorker(QThread):
    finished_ok = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, md_path: Path):
        super().__init__()
        self.md_path = md_path

    def run(self):
        try:
            out = polish_transcript(self.md_path)
            self.finished_ok.emit(str(out))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("BuaaGetPPt · 回放PPT提取")
        self.setWindowIcon(_app_icon())
        self.resize(1180, 780)

        self.cookies: dict[tuple, dict] = {}
        self.logged_in = False
        self.last_clip_url = ""
        self.extract_worker: ExtractWorker | None = None
        self.polish_worker: PolishWorker | None = None

        self._build_ui()
        self._build_tray()
        self._connect_clipboard()

    # ---- UI -------------------------------------------------------------

    def _build_ui(self):
        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(14)
        self.setCentralWidget(central)

        # 左：内嵌官网登录 + 授权
        left = QVBoxLayout()
        left.addWidget(QLabel("🔒 北航官方登录页（内嵌官网，直接登录）"))
        self.login_view = QWebEngineView()
        self.login_view.load(QUrl(SSO_URL))
        self.login_view.setMinimumSize(400, 480)
        left.addWidget(self.login_view, stretch=1)

        self.auth_check = QCheckBox("授权本软件使用登录会话进行提取（勾选即同意）")
        self.auth_check.setEnabled(False)
        self.auth_check.toggled.connect(self._on_auth_toggled)
        left.addWidget(self.auth_check)
        self.login_status = QLabel("⏳ 请在上方官网页面登录北航账号")
        left.addWidget(self.login_status)

        login_wrap = QWidget()
        login_wrap.setLayout(left)
        login_wrap.setFixedWidth(430)
        root.addWidget(login_wrap)

        # 右：两个标签页
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, stretch=1)
        self._build_tab_pdf()
        self._build_tab_transcript()

    def _build_tab_pdf(self):
        tab = QWidget()
        v = QVBoxLayout(tab)
        v.addWidget(QLabel("回放页地址（智学北航回放页链接）"))
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText(
            "https://classroom.msa.buaa.edu.cn/livingroom?course_id=...&sub_id=...&tenant_code=21"
        )
        v.addWidget(self.url_input)

        opts = QHBoxLayout()
        self.hd_check = QCheckBox("高清增强（裁黑边+锐化放大）")
        self.hd_check.setChecked(True)
        self.dedupe_check = QCheckBox("合并重复页面")
        self.dedupe_check.setChecked(True)
        opts.addWidget(self.hd_check)
        opts.addWidget(self.dedupe_check)
        opts.addStretch(1)
        v.addLayout(opts)

        self.start_btn = QPushButton("开始提取")
        self.start_btn.setMinimumHeight(38)
        self.start_btn.clicked.connect(self._start_extract)
        v.addWidget(self.start_btn)

        self.stage_label = QLabel("")
        v.addWidget(self.stage_label)
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        v.addWidget(self.progress_bar)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(160)
        self.log_view.setVisible(False)
        v.addWidget(self.log_view)

        v.addStretch(1)
        self.result_label = QLabel("")
        self.result_label.setWordWrap(True)
        v.addWidget(self.result_label)
        btns = QHBoxLayout()
        self.open_pdf_btn = QPushButton("打开 PDF")
        self.open_pdf_btn.setVisible(False)
        self.open_pdf_btn.clicked.connect(self._open_pdf)
        self.open_dir_btn = QPushButton("打开输出文件夹")
        self.open_dir_btn.setVisible(False)
        self.open_dir_btn.clicked.connect(self._open_out_dir)
        btns.addWidget(self.open_pdf_btn)
        btns.addWidget(self.open_dir_btn)
        btns.addStretch(1)
        v.addLayout(btns)

        self.tabs.addTab(tab, "📸 提取 PDF")

    def _build_tab_transcript(self):
        tab = QWidget()
        v = QVBoxLayout(tab)
        note = QLabel(
            "语音转写整理分两步：\n\n"
            "① 离线轻整理（本软件，无需联网）：合并重复、按讲解间隔分段、标注时间范围，\n"
            "    生成 讲稿_本地整理.md——适合快速浏览；\n\n"
            "② 深度润色与总结（ZCode lecture-summary 技能）：修正识别错误、润色成顺畅讲稿、\n"
            "    提炼要点与术语表——需要更好效果时使用。"
        )
        note.setWordWrap(True)
        v.addWidget(note)
        v.addSpacing(10)

        self.transcript_path_edit = QLineEdit()
        self.transcript_path_edit.setReadOnly(True)
        self.transcript_path_edit.setPlaceholderText("选择提取输出目录里的 transcript.md")
        v.addWidget(self.transcript_path_edit)
        pick = QPushButton("选择 transcript.md 文件")
        pick.clicked.connect(self._pick_transcript)
        v.addWidget(pick)
        self.polish_btn = QPushButton("离线整理排版")
        self.polish_btn.setMinimumHeight(34)
        self.polish_btn.clicked.connect(self._start_polish)
        self.polish_btn.setEnabled(False)
        v.addWidget(self.polish_btn)
        self.polish_status = QLabel("")
        self.polish_status.setWordWrap(True)
        v.addWidget(self.polish_status)
        v.addStretch(1)

        pick_latest = QPushButton("定位最近一次提取的转写文件")
        pick_latest.clicked.connect(self._pick_latest_transcript)
        v.addWidget(pick_latest)

        self.tabs.addTab(tab, "📝 转写整理")

    def _build_tray(self):
        self.tray = QSystemTrayIcon(_app_icon(), self)
        menu = QMenu()
        act_show = menu.addAction("显示主窗口")
        act_show.triggered.connect(self._show_main)
        act_out = menu.addAction("打开输出文件夹")
        act_out.triggered.connect(self._open_out_dir)
        menu.addSeparator()
        act_quit = menu.addAction("退出")
        act_quit.triggered.connect(self._really_quit)
        self.tray.setContextMenu(menu)
        self.tray.setToolTip("BuaaGetPPt · 复制回放链接自动提取")
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    # ---- 登录 / 会话 -----------------------------------------------------

    def _connect_login(self):
        profile = QWebEngineProfile.defaultProfile()
        store = profile.cookieStore()
        store.cookieAdded.connect(self._on_cookie_added)
        store.loadAllCookies()
        self.login_view.urlChanged.connect(self._on_login_url_changed)

    def _on_cookie_added(self, cookie: QNetworkCookie):
        name = bytes(cookie.name()).decode("utf-8", "replace")
        domain = cookie.domain()
        path = cookie.path()
        if "buaa.edu.cn" not in domain:
            return
        key = (name, domain, path)
        data = {
            "name": name,
            "value": bytes(cookie.value()).decode("utf-8", "replace"),
            "domain": domain,
            "path": path or "/",
            "httpOnly": cookie.isHttpOnly(),
            "secure": cookie.isSecure(),
            "expires": -1,
        }
        if not cookie.isSessionCookie() and cookie.expirationDate().isValid():
            data["expires"] = cookie.expirationDate().toSecsSinceEpoch()
        self.cookies[key] = data
        if self.auth_check.isChecked():
            QTimer.singleShot(300, self._save_cookies)

    def _on_auth_toggled(self, checked: bool):
        if checked:
            if not self.cookies:
                QMessageBox.information(
                    self,
                    "暂无可授权的会话",
                    "还没有检测到登录会话。\n请先在左侧官网页面完成登录，再勾选授权。",
                )
                self.auth_check.setChecked(False)
                return
            self._save_cookies()
            self.login_status.setText("✅ 已授权：软件将使用该登录会话进行提取")

    def _save_cookies(self):
        COOKIE_FILE.write_text(
            json.dumps(list(self.cookies.values()), ensure_ascii=False, indent=1),
            encoding="utf-8",
        )

    def _load_cookies(self) -> list[dict]:
        if COOKIE_FILE.exists():
            try:
                return json.loads(COOKIE_FILE.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                return []
        return []

    def _on_login_url_changed(self, url: QUrl):
        u = url.toString()
        if "sso.buaa.edu.cn" not in u and "buaa.edu.cn" in u:
            if not self.logged_in:
                self.logged_in = True
                self.login_status.setText("✅ 检测到官网登录会话")
            if self.auth_check.isChecked():
                QTimer.singleShot(300, self._save_cookies)

    # ---- 提取 ------------------------------------------------------------

    def _current_cookies(self) -> list[dict]:
        if self.auth_check.isChecked() and self.cookies:
            return list(self.cookies.values())
        return self._load_cookies()

    def _start_extract(self):
        url = self.url_input.text().strip()
        if not url:
            QMessageBox.information(self, "提示", "请先粘贴回放页链接")
            return
        cookies = self._current_cookies()
        if not cookies:
            QMessageBox.warning(
                self,
                "需要登录授权",
                "还没有可用的登录会话。\n请在左侧官网页面登录，并勾选「授权本软件使用登录会话」。",
            )
            return
        if self.extract_worker:
            return
        self.start_btn.setEnabled(False)
        self.start_btn.setText("提取中……")
        self.stage_label.setText("准备中……")
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.log_view.setVisible(True)
        self.log_view.clear()
        self.result_label.setText("")
        self.open_pdf_btn.setVisible(False)
        self.open_dir_btn.setVisible(False)
        self.extract_worker = ExtractWorker(url, self.hd_check.isChecked(), self.dedupe_check.isChecked(), cookies)
        self.extract_worker.stage.connect(self.stage_label.setText)
        self.extract_worker.logline.connect(self._append_log)
        self.extract_worker.progress.connect(self._on_progress)
        self.extract_worker.finished_ok.connect(self._on_extract_ok)
        self.extract_worker.failed.connect(self._on_extract_failed)
        self.extract_worker.start()

    def _append_log(self, msg: str):
        self.log_view.appendPlainText(msg)

    def _on_progress(self, done: int, total: int):
        self.progress_bar.setMaximum(max(total, 1))
        self.progress_bar.setValue(done)
        self.stage_label.setText(f"正在下载幻灯片 {done}/{total}")

    def _on_extract_ok(self, out_dir: str, pdf_name: str, title: str, size: int):
        self.extract_worker = None
        self.start_btn.setEnabled(True)
        self.start_btn.setText("开始提取")
        self.stage_label.setText("")
        self.progress_bar.setVisible(False)
        size_mb = max(size / 1048576, 0.1)
        self.result_label.setText(
            f"✅ 提取完成：《{title}》\n{pdf_name}（{size_mb:.1f} MB）\n保存位置：{out_dir}"
        )
        self._out_dir = Path(out_dir)
        self._pdf_path = Path(out_dir) / pdf_name
        self.open_pdf_btn.setVisible(True)
        self.open_dir_btn.setVisible(True)
        self.tray.showMessage(
            "BuaaGetPPt · 提取完成", f"{pdf_name} 已保存", QSystemTrayIcon.Information, 4000
        )

    def _on_extract_failed(self, msg: str):
        self.extract_worker = None
        self.start_btn.setEnabled(True)
        self.start_btn.setText("开始提取")
        self.progress_bar.setVisible(False)
        self.stage_label.setText("提取失败")
        self.result_label.setText("❌ " + msg)
        if "登录已过期" in msg or "登录会话" in msg:
            self.login_status.setText("⚠ 登录已过期，请在左侧官网页面重新登录")
            self.login_view.load(QUrl(SSO_URL))
        self.tray.showMessage("BuaaGetPPt · 提取失败", msg, QSystemTrayIcon.Warning, 5000)

    def _open_pdf(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._pdf_path)))

    def _open_out_dir(self):
        d = getattr(self, "_out_dir", OUTPUT_ROOT)
        if not d.exists():
            d = OUTPUT_ROOT
            d.mkdir(exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    # ---- 转写整理 --------------------------------------------------------

    def _pick_transcript(self):
        start_dir = str(OUTPUT_ROOT)
        path, _ = QFileDialog.getOpenFileName(
            self, "选择转写文件", start_dir, "转写文件 (transcript.md *.md)"
        )
        if path:
            self.transcript_path_edit.setText(path)
            self.polish_btn.setEnabled(True)

    def _pick_latest_transcript(self):
        files = sorted(OUTPUT_ROOT.glob("*/*/transcript.md"), key=lambda p: p.stat().st_mtime)
        if not files:
            QMessageBox.information(self, "提示", "还没有提取过转写文件，请先完成一次提取。")
            return
        self.transcript_path_edit.setText(str(files[-1]))
        self.polish_btn.setEnabled(True)

    def _start_polish(self):
        p = self.transcript_path_edit.text().strip()
        if not p or not Path(p).exists():
            QMessageBox.information(self, "提示", "请先选择 transcript.md 文件")
            return
        self.polish_btn.setEnabled(False)
        self.polish_status.setText("离线整理中……")
        self.polish_worker = PolishWorker(Path(p))
        self.polish_worker.finished_ok.connect(self._on_polish_ok)
        self.polish_worker.failed.connect(self._on_polish_failed)
        self.polish_worker.start()

    def _on_polish_ok(self, out_path: str):
        self.polish_btn.setEnabled(True)
        self.polish_status.setText(
            f"✅ 已生成：{out_path}\n初稿可快速浏览；需要修正识别错误并总结要点时，"
            "在 ZCode 里使用 lecture-summary 技能做深度整理。"
        )
        QDesktopServices.openUrl(QUrl.fromLocalFile(out_path))

    def _on_polish_failed(self, msg: str):
        self.polish_btn.setEnabled(True)
        self.polish_status.setText("❌ " + msg)

    # ---- 托盘 / 剪贴板 ---------------------------------------------------

    def _show_main(self):
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            if self.isVisible():
                self.hide()
            else:
                self._show_main()

    def closeEvent(self, event):
        if self.tray.isVisible():
            event.ignore()
            self.hide()
            self.tray.showMessage(
                "BuaaGetPPt",
                "软件已收进托盘，复制回放链接仍会自动提取；右键托盘图标可退出",
                QSystemTrayIcon.Information,
                3000,
            )
        else:
            event.accept()

    def _really_quit(self):
        self.tray.hide()
        QApplication.quit()

    def _connect_clipboard(self):
        clipboard = QApplication.clipboard()
        clipboard.dataChanged.connect(self._on_clipboard_changed)

    def _on_clipboard_changed(self):
        text = QApplication.clipboard().text() or ""
        match = CLIPBOARD_URL_RE.search(text)
        if not match or match.group(0) == self.last_clip_url:
            return
        self.last_clip_url = match.group(0)
        QTimer.singleShot(800, lambda: self._auto_extract(match.group(0)))

    def _auto_extract(self, url: str):
        if self.extract_worker:
            return
        if not (self.auth_check.isChecked() and self.cookies):
            return
        self.url_input.setText(url)
        self.tabs.setCurrentIndex(0)
        self.tray.showMessage(
            "BuaaGetPPt · 检测到回放链接", "开始自动提取……", QSystemTrayIcon.Information, 3000
        )
        self._start_extract()


def main():
    # 必须在创建 QApplication 前设置（QtWebEngine 要求共享 OpenGL 上下文）
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    app = QApplication(sys.argv)
    app.setAttribute(Qt.AA_ShareOpenGLContexts)
    app.setApplicationName("BuaaGetPPt")
    app.setQuitOnLastWindowClosed(False)

    lock = QLockFile(str(Path(os.environ.get("TEMP", ".")) / "BuaaGetPPt.lock"))
    if not lock.tryLock():
        QMessageBox.information(None, "BuaaGetPPt", "软件已在运行（见右下角托盘图标）。")
        return

    win = MainWindow()
    win._connect_login()
    win.show()

    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
