"""BuaaGetPPt 桌面应用（PyQt5）。

- 左侧：内嵌北航官方统一身份认证页面（就是官网本身，支持 Ctrl+滚轮缩放），
  登录后可勾选授权，将登录会话交给本软件用于提取；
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
from PyQt5.QtGui import QColor, QDesktopServices, QFont, QIcon, QPainter, QPixmap
from PyQt5.QtNetwork import QNetworkCookie
from PyQt5.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QSystemTrayIcon,
    QComboBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from PyQt5.QtWebEngineWidgets import QWebEngineProfile, QWebEngineView, QWebEnginePage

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

# 大字号 UI：基准字号 30px，其余尺寸同步放大
BASE_FONT_PX = 30

APP_QSS = """
QMainWindow { background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
    stop:0 #f2f6fc, stop:0.55 #e8f0fa, stop:1 #dcebf7); }
QFrame#card {
    background: #ffffff;
    border: 2px solid #e3eaf5;
    border-radius: 36px;
}
QLabel#appTitle { font-size: 66px; font-weight: 800; color: #1c2436; }
QLabel#appSub { font-size: 33px; color: #7a86a2; }
QLabel#cardTitle { font-size: 42px; font-weight: 700; color: #1c2436; }
QLabel#statusLabel { font-size: 33px; color: #6d7a99; }
QLabel#hint { font-size: 33px; color: #8b95ad; line-height: 150%; }
QLabel#resultOk { font-size: 33px; color: #1c2436; }
QLabel#resultErr { font-size: 33px; color: #dc2626; }
QLabel#badgeOk, QLabel#badgeNo {
    border-radius: 30px; padding: 15px 40px;
    font-size: 33px; font-weight: 700;
}
QLabel#badgeOk { background: #ecfdf5; color: #16a34a; border: 3px solid #bbf7d0; }
QLabel#badgeNo { background: #fef2f2; color: #dc2626; border: 3px solid #fecaca; }

QLineEdit {
    background: #f6f9ff; border: 3px solid #e0e8f4; border-radius: 24px;
    padding: 24px 30px; font-size: 38px; color: #1c2436;
    selection-background-color: #1a5ce5;
}
QLineEdit:focus { border-color: #1a5ce5; background: #ffffff; }
QLineEdit::placeholder { color: #a6b0c8; }

QPushButton {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #1a5ce5, stop:1 #0a9bf5);
    color: #ffffff; border: none; border-radius: 24px;
    padding: 22px 40px; font-size: 38px; font-weight: 600;
}
QPushButton:hover { background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
    stop:0 #2b6cf0, stop:1 #19a6ff); }
QPushButton:pressed { background: #1650c4; }
QPushButton:disabled { background: #b9c6dd; color: #eef2f9; }
QPushButton#ghost {
    background: #ffffff; color: #1a5ce5; border: 3px solid #cdd9ee;
    padding: 18px 34px; font-size: 33px;
}
QPushButton#ghost:hover { border-color: #1a5ce5; }
QPushButton#zoomBtn {
    background: #eef3fc; color: #1a5ce5; border: 3px solid #d5e0f2;
    border-radius: 18px; padding: 10px 28px;
    font-size: 36px; font-weight: 700; min-width: 60px;
}
QPushButton#zoomBtn:hover { background: #e0ebfd; }

QCheckBox { font-size: 33px; color: #46536e; spacing: 18px; }
QCheckBox::indicator {
    width: 46px; height: 46px; border: 3px solid #c2cee6;
    border-radius: 14px; background: #ffffff;
}
QCheckBox::indicator:hover { border-color: #1a5ce5; }
QCheckBox::indicator:checked {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 #1a5ce5, stop:1 #0a9bf5); border-color: #1a5ce5;
}

QProgressBar {
    background: #e6edf8; border: none; border-radius: 20px;
    max-height: 40px; text-align: center; color: transparent; font-size: 24px;
}
QProgressBar::chunk {
    border-radius: 20px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #1a5ce5, stop:1 #0a9bf5);
}

QTabWidget::pane {
    border: none; background: transparent; top: -1px;
}
QTabBar { background: transparent; }
QTabBar::tab {
    background: #e9f0fb; color: #7a86a2;
    padding: 20px 44px; margin-right: 14px;
    font-size: 33px; font-weight: 600;
    border-radius: 24px;
}
QTabBar::tab:selected { color: #1a5ce5; background: #ffffff;
    border: 2px solid #d8e3f5; }
QTabBar::tab:hover:!selected { color: #46536e; }

QPlainTextEdit#logView {
    background: #101827; color: #b7c8e4; border: none; border-radius: 24px;
    padding: 18px 24px; font-family: Consolas, "Courier New";
    font-size: 28px;
}

QScrollBar:vertical { background: transparent; width: 22px; margin: 4px; }
QScrollBar::handle:vertical { background: #c3d0e8; border-radius: 10px; min-height: 60px; }
QScrollBar::handle:vertical:hover { background: #a9bcdf; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 22px; margin: 4px; }
QScrollBar::handle:horizontal { background: #c3d0e8; border-radius: 10px; min-width: 60px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }

QMenu { background: #ffffff; border: 3px solid #e3eaf5; border-radius: 20px; padding: 12px; }
QMenu::item { padding: 16px 50px; border-radius: 14px; font-size: 30px; color: #1c2436; }
QMenu::item:selected { background: #eaf1fd; color: #1a5ce5; }
"""

APP_VERSION = "1.3.0"


def _app_icon() -> QIcon:
    pm = QPixmap(128, 128)
    pm.fill(QColor("transparent"))
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setBrush(QColor("#1a5ce5"))
    painter.setPen(Qt.NoPen)
    painter.drawRoundedRect(0, 0, 128, 128, 32, 32)
    painter.setPen(QColor("white"))
    painter.setFont(QFont("Microsoft YaHei", 56, QFont.Bold))
    painter.drawText(pm.rect(), Qt.AlignCenter, "B")
    painter.end()
    return QIcon(pm)


class EmbeddedPage(QWebEnginePage):
    """内嵌官网的页面类：把"新窗口"请求改到当前页面内打开。

    智学北航平台点击课程等元素时以新窗口方式打开，QWebEngineView 默认会
    静默丢弃这类请求，导致"点击没反应"；这里返回自身让内容在本视图加载。
    """

    def createWindow(self, _type):
        return self


class LoginView(QWebEngineView):
    """支持 Ctrl+滚轮缩放的内嵌官网视图。"""

    zoom_changed = pyqtSignal(float)

    def __init__(self):
        super().__init__()
        self.setPage(EmbeddedPage(self))
        self.setZoomFactor(1.2)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            delta = event.angleDelta().y()
            factor = self.zoomFactor() + (0.1 if delta > 0 else -0.1)
            self.setZoomFactor(max(0.6, min(3.0, factor)))
            self.zoom_changed.emit(self.zoomFactor())
            event.accept()
            return
        super().wheelEvent(event)


class ExtractWorker(QThread):
    stage = pyqtSignal(str)
    logline = pyqtSignal(str)
    progress = pyqtSignal(int, int)
    transcribing = pyqtSignal(int)
    finished_ok = pyqtSignal(str, str, str, int)  # 输出目录, PDF文件名, 标题, 字节数
    failed = pyqtSignal(str)

    def __init__(self, url: str, hd: bool, dedupe: bool, cookies: list[dict],
                 asr_minutes: int | None = None, asr_range=None):
        super().__init__()
        self.url = url
        self.hd = hd
        self.dedupe = dedupe
        self.cookies = cookies
        self.asr_minutes = asr_minutes
        self.asr_range = asr_range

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
                on_asr_progress=lambda pct: self.transcribing.emit(pct),
            )
            slides, title, out_dir = extractor.extract(
                url=self.url,
                out_dir=out_dir,
                login_timeout_s=900,
                keep_duplicates=not self.dedupe,
                on_progress=on_progress,
                asr_minutes=self.asr_minutes,
                asr_range=self.asr_range,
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


def _wrap_scroll(inner: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.NoFrame)
    area.setWidget(inner)
    return area


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("BuaaGetPPt · 回放PPT提取")
        self.setWindowIcon(_app_icon())
        self.resize(1440, 880)
        self.setMinimumSize(1100, 700)

        self.cookies: dict[tuple, dict] = {}
        self.logged_in = False
        self.last_clip_url = ""
        self.extract_worker: ExtractWorker | None = None
        self.polish_worker: PolishWorker | None = None
        self._pdf_path: Path | None = None
        self._out_dir: Path | None = None

        self._build_ui()
        self._build_tray()
        self._connect_clipboard()

    # ---- UI -------------------------------------------------------------

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(36, 28, 36, 24)
        root.setSpacing(24)

        header = QHBoxLayout()
        icon_label = QLabel()
        icon_label.setPixmap(_app_icon().pixmap(100, 100))
        header.addWidget(icon_label)
        title_box = QVBoxLayout()
        title_box.addWidget(self._label("BuaaGetPPt", "appTitle"))
        title_box.addWidget(self._label("智学北航课堂回放 · PPT 高清提取 与 讲稿整理", "appSub"))
        header.addLayout(title_box)
        header.addStretch(1)
        root.addLayout(header)

        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        root.addWidget(self.splitter, stretch=1)

        # 左卡：内嵌智学北航（登录 → 回放页）+ 授权，占约 3/4，可拖拽调整
        left = QFrame()
        left.setObjectName("card")
        lv = QVBoxLayout(left)
        lv.setContentsMargins(26, 24, 26, 24)
        lv.setSpacing(16)

        addr_row = QHBoxLayout()
        self.left_address = QLineEdit()
        self.left_address.setPlaceholderText("粘贴智学北航回放链接后点「打开」（未登录会先跳官方登录页）")
        self.left_address.returnPressed.connect(self._on_left_open)
        addr_row.addWidget(self.left_address, stretch=1)
        open_btn = QPushButton("打开")
        open_btn.setObjectName("ghost")
        open_btn.clicked.connect(self._on_left_open)
        addr_row.addWidget(open_btn)
        lv.addLayout(addr_row)

        toolbar = QHBoxLayout()
        toolbar.addWidget(self._label("智学北航（内嵌官网页面，Ctrl+滚轮缩放）", "cardTitle"))
        toolbar.addStretch(1)
        home_btn = QPushButton("主页")
        home_btn.setObjectName("ghost")
        home_btn.clicked.connect(lambda: self.login_view.load(
            QUrl("https://classroom.msa.buaa.edu.cn/")))
        back_btn = QPushButton("←")
        back_btn.setObjectName("zoomBtn")
        back_btn.clicked.connect(lambda: self.login_view.back())
        fwd_btn = QPushButton("→")
        fwd_btn.setObjectName("zoomBtn")
        fwd_btn.clicked.connect(lambda: self.login_view.forward())
        zoom_out = QPushButton("－")
        zoom_out.setObjectName("zoomBtn")
        zoom_out.clicked.connect(lambda: self.login_view.setZoomFactor(
            max(0.6, self.login_view.zoomFactor() - 0.1)))
        self.zoom_label = self._label("100%", "statusLabel")
        self.zoom_label.setMinimumWidth(90)
        self.zoom_label.setAlignment(Qt.AlignCenter)
        zoom_in = QPushButton("＋")
        zoom_in.setObjectName("zoomBtn")
        zoom_in.clicked.connect(lambda: self.login_view.setZoomFactor(
            min(3.0, self.login_view.zoomFactor() + 0.1)))
        refresh_btn = QPushButton("刷新")
        refresh_btn.setObjectName("ghost")
        refresh_btn.clicked.connect(self._on_left_open)
        release_btn = QPushButton("完成登录，释放资源")
        release_btn.setObjectName("ghost")
        release_btn.clicked.connect(self._release_login_page)
        toolbar.addWidget(zoom_out)
        toolbar.addWidget(self.zoom_label)
        toolbar.addWidget(zoom_in)
        toolbar.addWidget(refresh_btn)
        toolbar.addWidget(release_btn)
        lv.addLayout(toolbar)

        self.login_view = LoginView()
        self.login_view.load(QUrl("https://classroom.msa.buaa.edu.cn/"))
        lv.addWidget(self.login_view, stretch=1)

        auth_row = QHBoxLayout()
        self.auth_check = QCheckBox("授权本软件使用登录会话进行提取")
        self.auth_check.setEnabled(False)
        self.auth_check.toggled.connect(self._on_auth_toggled)
        auth_row.addWidget(self.auth_check, stretch=1)
        self.login_badge = self._label("未登录", "badgeNo")
        auth_row.addWidget(self.login_badge)
        lv.addLayout(auth_row)
        self.login_status = self._label("⏳ 打开回放链接后未登录会先跳转官方登录页，登录后自动回到回放页", "statusLabel")
        self.login_status.setWordWrap(True)
        lv.addWidget(self.login_status)

        extract_cur = QPushButton("提取左侧当前页面")
        extract_cur.setMinimumHeight(44)
        extract_cur.clicked.connect(self._extract_current_page)
        lv.addWidget(extract_cur)
        self.splitter.addWidget(left)

        # 右卡：标签页（内容可滚动，适配大字号）
        right = QFrame()
        right.setObjectName("card")
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(40)
        shadow.setOffset(0, 12)
        shadow.setColor(QColor(23, 43, 99, 38))
        right.setGraphicsEffect(shadow)
        rv = QVBoxLayout(right)
        rv.setContentsMargins(20, 18, 20, 20)
        self.tabs = QTabWidget()
        rv.addWidget(self.tabs, stretch=1)
        self._build_tab_pdf()
        self._build_tab_transcript()
        self.splitter.addWidget(right)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 1)
        left.setMinimumWidth(700)
        left.setMaximumWidth(1000)
        right.setMinimumWidth(430)
        self.splitter.setSizes([920, 448])

    @staticmethod
    def _label(text: str, role: str) -> QLabel:
        lab = QLabel(text)
        lab.setObjectName(role)
        if role == "hint":
            lab.setWordWrap(True)
        return lab

    def _build_tab_pdf(self):
        inner = QWidget()
        v = QVBoxLayout(inner)
        v.setContentsMargins(10, 14, 10, 10)
        v.setSpacing(18)
        v.addWidget(self._label("回放页地址（智学北航回放页链接，从浏览器地址栏整段复制）", "statusLabel"))
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("粘贴 livingroom 回放链接")
        v.addWidget(self.url_input)

        opts = QHBoxLayout()
        self.hd_check = QCheckBox("高清增强（裁黑边 + 锐化放大）")
        self.hd_check.setChecked(True)
        self.dedupe_check = QCheckBox("合并重复页面")
        self.dedupe_check.setChecked(True)
        opts.addWidget(self.hd_check)
        opts.addWidget(self.dedupe_check)
        opts.addStretch(1)
        v.addLayout(opts)

        asr_row = QHBoxLayout()
        self.asr_check = QCheckBox("离线语音转写（平台无转写时自动用本地识别）")
        self.asr_check.setChecked(True)
        asr_row.addWidget(self.asr_check, stretch=1)
        asr_row.addWidget(self._label("范围：", "statusLabel"))
        self.asr_mode = QComboBox()
        self.asr_mode.addItems(["最后 30 分钟", "最后 10 分钟", "最后 20 分钟", "整节课", "自定义范围"])
        self.asr_mode.setCurrentIndex(0)
        asr_row.addWidget(self.asr_mode)
        v.addLayout(asr_row)

        self.range_widget = QWidget()
        range_row = QHBoxLayout(self.range_widget)
        range_row.setContentsMargins(0, 0, 0, 0)
        range_row.addWidget(self._label("起始", "statusLabel"))
        self.asr_start = QLineEdit()
        self.asr_start.setPlaceholderText("00:00:00 或 12:30")
        range_row.addWidget(self.asr_start, stretch=1)
        range_row.addWidget(self._label("结束（留空=到结尾）", "statusLabel"))
        self.asr_end = QLineEdit()
        self.asr_end.setPlaceholderText("留空=到视频结尾")
        range_row.addWidget(self.asr_end, stretch=1)
        self.range_widget.setVisible(False)
        self.asr_mode.currentIndexChanged.connect(
            lambda i: self.range_widget.setVisible(self.asr_mode.itemText(i).find("自定义") >= 0))
        v.addWidget(self.range_widget)

        self.start_btn = QPushButton("开始提取")
        self.start_btn.setMinimumHeight(96)
        self.start_btn.clicked.connect(self._start_extract)
        v.addWidget(self.start_btn)

        self.stage_label = self._label("", "statusLabel")
        self.stage_label.setWordWrap(True)
        v.addWidget(self.stage_label)
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        v.addWidget(self.progress_bar)
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("logView")
        self.log_view.setReadOnly(True)
        self.log_view.setMinimumHeight(260)
        self.log_view.setVisible(False)
        v.addWidget(self.log_view)

        v.addSpacing(10)
        self.result_label = self._label("", "resultOk")
        self.result_label.setWordWrap(True)
        self.result_label_err = self._label("", "resultErr")
        self.result_label_err.setWordWrap(True)
        self.result_label_err.hide()
        v.addWidget(self.result_label)
        v.addWidget(self.result_label_err)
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
        v.addStretch(1)

        self.tabs.addTab(_wrap_scroll(inner), "📸  提取 PDF")

    def _build_tab_transcript(self):
        inner = QWidget()
        v = QVBoxLayout(inner)
        v.setContentsMargins(10, 14, 10, 10)
        v.setSpacing(18)
        note = self._label(
            "语音转写整理分两步：\n\n"
            "①  离线轻整理（本软件一键完成，无需联网）：\n"
            "     合并重复发言、按讲解间隔自动分段、\n"
            "     标注每段时间范围、补齐标点 —— 生成 讲稿_本地整理.md；\n\n"
            "②  深度润色与总结（ZCode lecture-summary 技能，LLM）：\n"
            "     修正语音识别错误、按主题重排成顺畅讲稿、\n"
            "     提炼核心要点与术语表 —— 需要更好效果时使用。",
            "statusLabel",
        )
        note.setWordWrap(True)
        v.addWidget(note)
        v.addSpacing(14)

        v.addWidget(self._label("转写文件（提取输出目录里的 transcript.md）", "statusLabel"))
        self.transcript_path_edit = QLineEdit()
        self.transcript_path_edit.setReadOnly(True)
        self.transcript_path_edit.setPlaceholderText("尚未选择")
        v.addWidget(self.transcript_path_edit)
        path_row = QHBoxLayout()
        pick = QPushButton("浏览…")
        pick.clicked.connect(self._pick_transcript)
        latest = QPushButton("定位最近一次提取的转写文件")
        path_row.addWidget(self.transcript_path_edit, stretch=1)
        path_row.addWidget(pick)
        path_row.addWidget(latest)
        v.addLayout(path_row)
        pick.clicked.connect(self._pick_transcript)
        latest.clicked.connect(self._pick_latest_transcript)

        self.polish_btn = QPushButton("离线整理排版")
        self.polish_btn.setMinimumHeight(96)
        self.polish_btn.setEnabled(False)
        self.polish_btn.clicked.connect(self._start_polish)
        v.addWidget(self.polish_btn)
        self.polish_status = self._label("", "statusLabel")
        self.polish_status.setWordWrap(True)
        v.addWidget(self.polish_status)
        v.addStretch(1)

        self.tabs.addTab(_wrap_scroll(inner), "📝  转写整理")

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
        self.login_view.zoom_changed.connect(
            lambda z: self.zoom_label.setText(f"{int(z * 100)}%"))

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
            self.login_badge.setObjectName("badgeOk")
            self.login_badge.setText("已授权")
            self.login_badge.style().unpolish(self.login_badge)
            self.login_badge.style().polish(self.login_badge)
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
                self.login_badge.setObjectName("badgeOk")
                self.login_badge.setText("已登录")
                self.login_badge.style().unpolish(self.login_badge)
                self.login_badge.style().polish(self.login_badge)
                self.auth_check.setEnabled(True)
                self.login_status.setText("✅ 检测到官网登录会话，勾选下方授权即可提取")
            # 左侧进入回放页时，自动把链接同步到右侧输入框
            if "livingroom" in u and "course_id=" in u:
                self.url_input.setText(u)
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
            # 右侧没填时，自动使用左侧内嵌页面当前打开的回放链接
            left = self.left_address.text().strip()
            if "livingroom" in left and "course_id=" in left:
                url = left
                self.url_input.setText(left)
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
        self.result_label_err.setText("")
        self.open_pdf_btn.setVisible(False)
        self.open_dir_btn.setVisible(False)
        mode = self.asr_mode.currentText()
        asr_minutes, asr_range = None, None
        if self.asr_check.isChecked():
            if mode == "自定义范围":
                def parse_time(s):
                    s = s.strip()
                    if not s:
                        return None
                    parts = [int(x) for x in s.split(":")]
                    while len(parts) < 3:
                        parts.insert(0, 0)
                    return parts[0] * 3600 + parts[1] * 60 + parts[2]
                try:
                    start = parse_time(self.asr_start.text())
                except ValueError:
                    QMessageBox.information(self, "提示", "起始时间格式应为 时:分:秒 或 分:秒")
                    return
                if start is None:
                    QMessageBox.information(self, "提示", "请填写自定义范围的起始时间")
                    return
                end_text = self.asr_end.text().strip()
                try:
                    end = parse_time(end_text) if end_text else None
                except ValueError:
                    QMessageBox.information(self, "提示", "结束时间格式应为 时:分:秒 或 分:秒")
                    return
                if end is not None and end <= start:
                    QMessageBox.information(self, "提示", "结束时间需要晚于起始时间")
                    return
                asr_range = (start, end)
            elif mode == "整节课":
                asr_minutes = 0
            else:
                # "最后 N 分钟"
                import re as _re
                mnum = _re.search(r"(\d+)", mode)
                asr_minutes = int(mnum.group(1)) if mnum else 30
        self.extract_worker = ExtractWorker(
            url, self.hd_check.isChecked(), self.dedupe_check.isChecked(),
            cookies, asr_minutes, asr_range,
        )
        self.extract_worker.stage.connect(self.stage_label.setText)
        self.extract_worker.logline.connect(self._append_log)
        self.extract_worker.progress.connect(self._on_progress)
        self.extract_worker.transcribing.connect(self._on_transcribing)
        self.extract_worker.finished_ok.connect(self._on_extract_ok)
        self.extract_worker.failed.connect(self._on_extract_failed)
        self.extract_worker.start()

    def _on_transcribing(self, pct: int):
        self.stage_label.setText(f"正在语音识别 {pct}%……")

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
        self.result_label.show()
        self.result_label_err.hide()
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
        self.result_label.setText("")
        self.result_label_err.setText("❌ " + msg)
        self.result_label_err.show()
        if "登录已过期" in msg or "登录会话" in msg:
            self.login_status.setText("⚠ 登录已过期，请在左侧官网页面重新登录")
            self.login_view.load(QUrl(SSO_URL))
        self.tray.showMessage("BuaaGetPPt · 提取失败", msg, QSystemTrayIcon.Warning, 5000)

    def _open_pdf(self):
        if self._pdf_path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._pdf_path)))

    def _open_out_dir(self):
        d = getattr(self, "_out_dir", OUTPUT_ROOT)
        if not d.exists():
            d = OUTPUT_ROOT
            d.mkdir(exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    # ---- 左侧内嵌页面 -----------------------------------------------------

    def _navigate_left(self, url: str):
        self.left_address.setText(url)
        self.login_view.load(QUrl(url))

    def _on_left_open(self):
        text = self.left_address.text().strip()
        if not text:
            return
        if not text.startswith(("http://", "https://")):
            text = "https://" + text
        self._navigate_left(text)
        if "livingroom" in text and "course_id=" in text:
            self.url_input.setText(text)

    def _release_login_page(self):
        """登录并授权完成后，把内嵌页面切到空白以释放回放页的视频/渲染负载。"""
        self.login_view.load(QUrl("about:blank"))
        self.login_status.setText("登录会话已保存，页面资源已释放；提取全程后台执行，不受页面负载影响")

    def _extract_current_page(self):
        """直接提取左侧内嵌页面当前打开的回放页。"""
        url = self.login_view.url().toString()
        if "livingroom" not in url or "course_id=" not in url:
            QMessageBox.information(
                self,
                "提示",
                "当前页面不是回放页。\n请先在左侧进入课程的回放（视频播放页），再点击本按钮。",
            )
            return
        self.url_input.setText(url)
        self.tabs.setCurrentIndex(0)
        self._start_extract()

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
        QApplication.clipboard().dataChanged.connect(self._on_clipboard_changed)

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
        self._navigate_left(url)
        self.tabs.setCurrentIndex(0)
        self.tray.showMessage(
            "BuaaGetPPt · 检测到回放链接", "开始自动提取……", QSystemTrayIcon.Information, 3000
        )
        self._start_extract()


def main():
    # 必须在创建 QApplication 前设置（QtWebEngine 要求共享 OpenGL 上下文）
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    app = QApplication(sys.argv)
    # 阻止内嵌官网页面自动播放视频：登录授权不需要视频，可显著降低 CPU/网络负载
    from PyQt5.QtWebEngineWidgets import QWebEngineSettings

    QWebEngineSettings.globalSettings().setAttribute(
        QWebEngineSettings.PlaybackRequiresUserGesture, True
    )
    app.setApplicationName("BuaaGetPPt")
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(BASE_FONT_PX)
    app.setFont(font)
    app.setStyleSheet(APP_QSS)
    app.setQuitOnLastWindowClosed(False)

    lock = QLockFile(str(Path(os.environ.get("TEMP", ".")) / "BuaaGetPPt.lock"))
    if not lock.tryLock():
        QMessageBox.information(None, "BuaaGetPPt", "软件已在运行（见右下角托盘图标）。")
        return

    win = MainWindow()
    win._connect_login()
    win.showMaximized()
    # 窗口布局稳定后再设置分栏比例，避免被尺寸提示重新分配
    QTimer.singleShot(200, lambda: win.splitter.setSizes([920, 448]))

    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
