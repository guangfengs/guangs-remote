"""guang's 远程 — 主界面（PySide6）。"""
import logging
import os
import platform
import socket
import sys
import threading
import time
import uuid

from PySide6.QtCore import QBuffer, QEvent, QIODevice, QMimeData, QPoint, QPointF, QRectF, QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QColor, QCursor, QFont, QGuiApplication, QIcon, QImage, QKeySequence, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QStatusBar,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from mcr_audio import AudioPlayer, AudioWorker, MicCapture
from mcr_devices import DeviceStore
from mcr_discover import discover
from mcr_keymap import KeymapDialog, load_keymap, save_keymap
from mcr_proto import BASE_PORT
from mcr_share import ShareStore
from mcr_share_dialog import ShareDialog
from mcr_workers import Bridge, ControlWorker, FileWorker, FrameStore, VideoWorker

log = logging.getLogger("mcr.ui")

STYLE = """
QMainWindow, QWidget { background: #14161a; color: #e8eaed; font-size: 13px; }
QFrame#toolbar { background: #1c1f25; border-bottom: 1px solid #2a2f38; }
QLabel#brand { font-size: 15px; font-weight: 700; color: #ffffff; }
QLabel#badge { color: #c9d1d9; padding-left: 6px; }
QLineEdit { background: #0f1115; border: 1px solid #333a45; border-radius: 6px; padding: 5px 8px; color: #e8eaed; selection-background-color: #2f6fed; }
QLineEdit:disabled { color: #7d8590; background: #171a1f; }
QLineEdit:focus { border: 1px solid #4c8dff; }
QPushButton { background: #252a33; border: 1px solid #363d49; border-radius: 6px; padding: 5px 12px; color: #e8eaed; }
QPushButton:hover { background: #2d333e; }
QPushButton:pressed { background: #20242c; }
QPushButton:disabled { color: #8b95a1; }
QPushButton#primary { background: #2f6fed; border: 1px solid #2f6fed; color: white; font-weight: 600; }
QPushButton#primary:hover { background: #4480ff; }
QPushButton:checked { background: #2f4d8a; border-color: #4c8dff; color: #ffffff; }
QComboBox { background: #0f1115; border: 1px solid #333a45; border-radius: 6px; padding: 4px 8px; color: #e8eaed; }
QComboBox:disabled { color: #7d8590; background: #171a1f; }
QComboBox QAbstractItemView { background: #1c1f25; color: #e8eaed; selection-background-color: #2f6fed; }
QCheckBox { spacing: 6px; color: #e8eaed; }
QCheckBox:disabled { color: #8b95a1; }
QCheckBox::indicator { width: 15px; height: 15px; border: 1px solid #4a5361; border-radius: 4px; background: #0f1115; }
QCheckBox::indicator:hover { border-color: #4c8dff; }
QCheckBox::indicator:checked { background: #2f6fed; border-color: #6ea8ff; }
QCheckBox::indicator:checked:hover { background: #4480ff; }
QCheckBox::indicator:disabled { border-color: #2a2f38; background: #171a1f; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: #333a45; border-radius: 5px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: #465062; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 0; }
QScrollBar::handle:horizontal { background: #333a45; border-radius: 5px; min-width: 28px; }
QScrollBar::handle:horizontal:hover { background: #465062; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }
QMenu { background: #1c1f25; border: 1px solid #2a2f38; padding: 4px; }
QMenu::item { padding: 5px 18px; border-radius: 4px; }
QMenu::item:selected { background: #2f4d8a; }
QMenu::item:disabled { color: #8b95a1; }
QMenu::separator { height: 1px; background: #2a2f38; margin: 4px 8px; }
QToolTip { background: #1c1f25; color: #e8eaed; border: 1px solid #2a2f38; padding: 4px 6px; }
QDialog { background: #14161a; }
QStatusBar { background: #1c1f25; border-top: 1px solid #2a2f38; color: #aeb7c2; }
QStatusBar::item { border: none; }
QLabel { background: transparent; }
QFrame#fsOverlay { background: rgba(20, 22, 26, 232); border: 1px solid #3a4250; border-radius: 10px; }
QFrame#fsOverlay QLabel { color: #cfd6df; font-size: 12px; }
QPushButton#fsExit { background: #2f6fed; border: 1px solid #4c8dff; color: #ffffff; font-weight: 600; padding: 4px 14px; }
QPushButton#fsExit:hover { background: #4480ff; }
"""

MOD_KEYS = {
    Qt.Key.Key_Shift,
    Qt.Key.Key_Control,
    Qt.Key.Key_Meta,
    Qt.Key.Key_Alt,
    Qt.Key.Key_AltGr,
    Qt.Key.Key_Super_L,
    Qt.Key.Key_Super_R,
    Qt.Key.Key_Mode_switch,
}

BUTTON_MAP = {Qt.MouseButton.LeftButton: "l", Qt.MouseButton.RightButton: "r", Qt.MouseButton.MiddleButton: "m"}

# 与被控端 handleUpload 的配额保持一致，超限时在客户端提前拦下，避免白传大文件
MAX_UPLOAD_BYTES = 4 * 1024 ** 3
MAX_UPLOAD_FILES = 5000


def asset_path(name: str) -> str:
    bases = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bases.append(os.path.join(meipass, "assets"))
    here = os.path.dirname(os.path.abspath(__file__))
    bases.append(os.path.join(here, "assets"))
    bases.append(os.path.join(os.path.dirname(here), "assets"))
    for b in bases:
        p = os.path.join(b, name)
        if os.path.exists(p):
            return p
    return ""


def app_icon() -> QIcon:
    for n in ("icon.ico", "logo_256.png", "logo.png"):
        p = asset_path(n)
        if p:
            ic = QIcon(p)
            if not ic.isNull():
                return ic
    return QIcon()


def logo_pixmap(size: int = 22) -> QPixmap:
    p = asset_path("logo_64.png") or asset_path("logo.png")
    if p:
        pm = QPixmap(p)
        if not pm.isNull():
            return pm.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    return QPixmap()


class VideoWidget(QWidget):
    """显示远端的画面，并把鼠标、键盘、滚轮、输入法提交的文字发给被控端。"""

    def __init__(self, controller):
        super().__init__()
        self.ctrl = controller
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setMinimumSize(640, 400)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._mouse_pos = None
        self._last_down = None
        self._clicks = 1
        self._held_button = None
        self.smooth_scale = True
        self._last_move_sent = 0.0
        self._pending_move = None
        self._move_timer = QTimer(self)
        self._move_timer.setSingleShot(True)
        self._move_timer.setInterval(12)
        self._move_timer.timeout.connect(self._flush_move)

    # ---------- painting ----------

    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#0b0c0f"))
        pair = self.ctrl.current_pair()
        if pair is not None:
            img, arr = pair  # arr 是 QImage 的像素内存持有者，整个过程保持在作用域内
            if not img.isNull():
                r = self._image_rect(img)
                near_native = abs(r.width() - img.width()) <= 1.01 and abs(r.height() - img.height()) <= 1.01
                if near_native:
                    p.drawImage(QPoint(int(round(r.x())), int(round(r.y()))), img)
                else:
                    if self.ctrl.connected and self.smooth_scale:
                        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                    p.drawImage(r, img)
                if self.ctrl.connected and self._mouse_pos is not None:
                    if self.hasFocus():
                        self._draw_cursor(p)
                if self.ctrl.connected and self.hasFocus():
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(QColor(76, 141, 255, 110), 1))
                    p.drawRect(self.rect().adjusted(0, 0, -1, -1))
            else:
                self._draw_placeholder(p)
        else:
            self._draw_placeholder(p)
        p.end()

    def _image_rect(self, img):
        if img is None or img.isNull():
            return QRectF()
        ww, wh = self.width(), self.height()
        iw, ih = img.width(), img.height()
        if iw <= 0 or ih <= 0 or ww <= 0 or wh <= 0:
            return QRectF()
        scale = min(ww / iw, wh / ih)
        dw, dh = iw * scale, ih * scale
        return QRectF((ww - dw) / 2.0, (wh - dh) / 2.0, dw, dh)

    def _draw_cursor(self, p):
        pos = self._mouse_pos
        pts = [
            QPointF(0, 0), QPointF(0, 17), QPointF(4.2, 13.2), QPointF(7.2, 19.6),
            QPointF(9.8, 18.4), QPointF(6.8, 12.2), QPointF(12.0, 12.2),
        ]
        poly = QPolygonF([pos + pt for pt in pts])
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(QPen(QColor("#000000"), 2.2))
        p.setBrush(QColor("#ffffff"))
        p.drawPolygon(poly)
        p.setPen(QPen(QColor("#ffffff"), 1.0))
        p.drawPolygon(poly)
        p.restore()

    def _draw_placeholder(self, p):
        w, h = self.width(), self.height()
        ctrl = self.ctrl
        accent = QColor("#e8eaed")
        last_error = getattr(ctrl, "_last_error", "")
        disconnected_reason = getattr(ctrl, "_disconnected_reason", "")
        if ctrl.connecting or ctrl.reconnecting:
            main_text = "正在重连 Mac…" if ctrl.reconnecting else "正在连接 Mac…"
            if ctrl.reconnecting:
                sub = "网络恢复后会自动重新连接；点击「断开」可取消"
            else:
                sub = "首次连接时 Mac 和这台电脑会各自算出同一组 6 位数字，核对一致后在两端分别点确认即可配对"
        elif ctrl.connected:
            main_text = "正在等待画面…"
            sub = "首次连接需要 1~2 秒获取画面"
        elif last_error:
            main_text = "连接失败"
            sub = last_error
            accent = QColor("#ff9b8a")
        elif disconnected_reason:
            main_text = disconnected_reason
            sub = "点击上方「连接」可重新连接；局域网内的 Mac 会每 4 秒自动刷新"
            accent = QColor("#ffd08a")
        else:
            main_text = "guang's 远程"
            sub = "在 Mac 上启动「guang's 远程被控端」后，直接点上方「发现设备」里自动搜到的 Mac（新设备需核对 Mac 屏幕上显示的 6 位数字并确认）；也可以手动输入地址后点「连接」"

        p.setPen(accent)
        f = QFont(self.font())
        f.setPixelSize(30)
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(40, h / 2 - 110, w - 80, 52), Qt.AlignmentFlag.AlignCenter, main_text)

        p.setPen(QColor("#9aa3ad"))
        f2 = QFont(self.font())
        f2.setPixelSize(15)
        p.setFont(f2)
        sub_w = min(w - 120, 600)
        p.drawText(QRectF((w - sub_w) / 2, h / 2 - 46, sub_w, 112), Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap, sub)

        if not (ctrl.connecting or ctrl.reconnecting) and not ctrl.connected and not last_error and not disconnected_reason:
            p.setPen(QColor("#8b95a1"))
            f3 = QFont(self.font())
            f3.setPixelSize(13)
            p.setFont(f3)
            tag_w = min(w - 120, 600)
            p.drawText(
                QRectF((w - tag_w) / 2, h / 2 + 76, tag_w, 30),
                Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap,
                "局域网直连 · 多档画质 · 剪贴板文字 / 图片 / 文件互通 · 双向声音 · F11 全屏",
            )

    # ---------- coordinate helpers ----------

    def _norm(self, pos):
        pair = self.ctrl.current_pair()
        if pair is None:
            return None
        r = self._image_rect(pair[0])
        if r.isEmpty():
            return None
        nx = (pos.x() - r.x()) / r.width()
        ny = (pos.y() - r.y()) / r.height()
        return max(0.0, min(1.0, nx)), max(0.0, min(1.0, ny))

    # ---------- mouse ----------

    def _cursor_rect(self, pos):
        return QRectF(pos.x() - 4, pos.y() - 4, 20, 28).toAlignedRect()

    def _update_cursor_regions(self, old_pos, new_pos):
        if not self.hasFocus():
            return
        rect = None
        for pos in (old_pos, new_pos):
            if pos is None:
                continue
            r = self._cursor_rect(pos)
            rect = r if rect is None else rect.united(r)
        if rect is not None:
            self.update(rect)

    def _flush_move(self):
        if not self.ctrl.connected:
            self._pending_move = None
            return
        n = self._pending_move
        if n is None:
            return
        self._pending_move = None
        self._last_move_sent = time.monotonic()
        self.ctrl.send_input({"t": "mm", "x": n[0], "y": n[1]})

    def mouseMoveEvent(self, ev):
        pos = ev.position()
        cb = getattr(self.ctrl, "_on_video_pointer_move", None)
        if cb is not None:
            cb(pos)
        if self.ctrl.connected:
            old = self._mouse_pos
            self._mouse_pos = pos
            # 只重绘旧/新光标小区域，避免鼠标移动时重绘整幅远端画面
            self._update_cursor_regions(old, pos)
            n = self._norm(pos)
            if n is not None:
                self._pending_move = n
                now = time.monotonic()
                if now - self._last_move_sent >= 0.012:
                    self._flush_move()
                elif not self._move_timer.isActive():
                    self._move_timer.start(12)
        ev.accept()

    def enterEvent(self, ev):
        if self.ctrl.connected:
            self.setCursor(Qt.CursorShape.BlankCursor)
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._mouse_pos = None
        self._pending_move = None
        self._move_timer.stop()
        self.update()
        super().leaveEvent(ev)

    def _mouse_down(self, ev):
        if not self.ctrl.connected:
            return
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        pos = ev.position()
        self._mouse_pos = pos
        b = BUTTON_MAP.get(ev.button())
        if b is None:
            return
        now = time.monotonic()
        clicks = 1
        if (
            self._last_down is not None
            and self._last_down[0] == b
            and (now - self._last_down[1]) < 0.5
            and (pos - self._last_down[2]).manhattanLength() < 8
        ):
            clicks = 2
        self._last_down = (b, now, QPointF(pos))
        self._clicks = clicks
        self._held_button = b
        n = self._norm(pos)
        if n is not None:
            self.ctrl.send_input({"t": "mb", "b": b, "down": True, "clicks": clicks, "x": n[0], "y": n[1]})
        self.update()
        ev.accept()

    def mousePressEvent(self, ev):
        self._mouse_down(ev)

    def mouseDoubleClickEvent(self, ev):
        self._mouse_down(ev)

    def mouseReleaseEvent(self, ev):
        if self.ctrl.connected:
            pos = ev.position()
            self._mouse_pos = pos
            b = BUTTON_MAP.get(ev.button())
            if b is not None:
                n = self._norm(pos)
                clicks = self._clicks if self._held_button == b else 1
                if n is not None:
                    self.ctrl.send_input({"t": "mb", "b": b, "down": False, "clicks": clicks, "x": n[0], "y": n[1]})
                self._held_button = None
                self.update()
        ev.accept()

    def wheelEvent(self, ev):
        if not self.ctrl.connected:
            return
        pos = ev.position()
        self._mouse_pos = pos
        n = self._norm(pos)
        if n is None:
            return
        sign = -1.0 if self.ctrl.invert_scroll else 1.0
        pixel = ev.pixelDelta()
        angle = ev.angleDelta()
        if not pixel.isNull() and (pixel.x() != 0 or pixel.y() != 0):
            dx, dy, px = pixel.x() * sign, pixel.y() * sign, True
        elif not angle.isNull() and (angle.x() != 0 or angle.y() != 0):
            dx, dy, px = angle.x() / 120.0 * 3.0 * sign, angle.y() / 120.0 * 3.0 * sign, False
        else:
            return
        self.ctrl.send_input({"t": "scroll", "dx": dx, "dy": dy, "px": px, "x": n[0], "y": n[1]})
        ev.accept()

    # ---------- keyboard ----------

    @staticmethod
    def _mods(m):
        out = []
        if m & Qt.KeyboardModifier.ShiftModifier:
            out.append("shift")
        if m & Qt.KeyboardModifier.ControlModifier:
            out.append("ctrl")
        if m & Qt.KeyboardModifier.AltModifier:
            out.append("alt")
        if m & Qt.KeyboardModifier.MetaModifier:
            out.append("meta")
        return out

    def event(self, ev):
        if ev.type() == QEvent.Type.ShortcutOverride and self.ctrl.connected:
            # 连接后键盘输入全部由本控件接管（含 F11：本地切换全屏，不转发给远端）
            ev.accept()
            return True
        return super().event(ev)

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key.Key_F11:
            self.ctrl.toggle_fullscreen()
            ev.accept()
            return
        if not self.ctrl.connected:
            ev.ignore()
            return
        if ev.key() in MOD_KEYS:
            ev.accept()
            return
        self.ctrl.send_input({
            "t": "key",
            "action": "down",
            "key": int(ev.key().value) if hasattr(ev.key(), "value") else int(ev.key()),
            "mods": self._mods(ev.modifiers()),
            "auto": bool(ev.isAutoRepeat()),
        })
        ev.accept()

    def keyReleaseEvent(self, ev):
        if ev.key() == Qt.Key.Key_F11:
            ev.accept()
            return
        if not self.ctrl.connected:
            ev.ignore()
            return
        if ev.key() in MOD_KEYS or ev.isAutoRepeat():
            ev.accept()
            return
        self.ctrl.send_input({
            "t": "key",
            "action": "up",
            "key": int(ev.key().value) if hasattr(ev.key(), "value") else int(ev.key()),
            "mods": self._mods(ev.modifiers()),
            "auto": False,
        })
        ev.accept()

    def inputMethodEvent(self, ev):
        if self.ctrl.connected:
            commit = ev.commitString()
            if commit:
                self.ctrl.send_input({"t": "text", "text": commit})
        ev.accept()

    def focusNextPrevChild(self, next):
        # 连接期间 Tab / Shift+Tab 必须发给远端，不能被 Qt 当成窗口内焦点切换
        if self.ctrl.connected:
            return False
        return super().focusNextPrevChild(next)

    def focusOutEvent(self, ev):
        super().focusOutEvent(ev)
        self.update()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        cb = getattr(self.ctrl, "_schedule_video_config", None)
        if cb is not None:
            cb()
        pos = getattr(self.ctrl, "_position_fs_overlay", None)
        if pos is not None:
            pos()


class PairConfirmDialog(QDialog):
    """首次配对确认：显示本端由握手密钥算出的 6 位 SAS 数字，与 Mac 屏幕上的数字核对后确认。"""

    def __init__(self, parent, sas):
        super().__init__(parent)
        self.setWindowTitle("配对确认 · guang's 远程")
        self.setModal(True)
        self.setFixedWidth(400)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)
        tip = QLabel("请把这台 Windows 上显示的 6 位数字，与 Mac 屏幕「配对确认」窗口里的数字比对：")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        code_lbl = QLabel(str(sas))
        code_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        code_lbl.setStyleSheet(
            "QLabel { font-size: 34px; font-weight: 700; letter-spacing: 8px; color: #ffffff; "
            "background: #0f1115; border: 1px solid #333a45; border-radius: 8px; padding: 12px; }"
        )
        code_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(code_lbl)
        warn = QLabel("如果 Mac 上显示的不是这 6 位数字，请点「取消」——可能有人在中间转发连接。")
        warn.setWordWrap(True)
        warn.setStyleSheet("color: #ffd08a;")
        lay.addWidget(warn)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        ok = QPushButton("数字一致，继续")
        ok.setObjectName("primary")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        row.addWidget(ok)
        lay.addLayout(row)


class MainWindow(QMainWindow):
    QUALITIES = [
        ("省流 960·15fps", "low"),
        ("流畅 1280·20fps", "smooth"),
        ("均衡 1600·30fps", "balanced"),
        ("高清 1920·30fps", "hd"),
        ("原画 · 按窗口", "native"),
        ("原画 · 全分辨率", "full"),
    ]
    DEFAULT_QUALITY = "balanced"
    RECONNECT_DELAYS = [0.6, 1.2, 2.0, 3.0, 5.0, 8.0]
    MAX_RECONNECT = 30

    def __init__(self, settings=None):
        super().__init__()
        self.settings = settings if settings is not None else QSettings("MCodeRemote", "client")
        self.keymap = load_keymap(self.settings)
        self._video_desc = ""
        self.device_store = DeviceStore()
        self.share_store = ShareStore()
        self.share_dialog = None
        self.host_name = "Mac"
        self.bridge = Bridge(self)
        self.connected = False
        self.connecting = False
        self.reconnecting = False
        self._auto_reconnect = False
        self._user_wanted_connect = False
        self._reconnect_attempts = 0
        self._connect_target = None
        self._last_error = ""
        self._disconnected_reason = ""
        self._force_quit = False
        self._tray_min_notified = False
        self._discovering = False
        self.control = None
        self._video_worker = None
        self.file_worker = None
        self.audio_worker = None
        self.audio_player = AudioPlayer(self)
        self.mic_capture = MicCapture(self)
        self.keys = None
        self.welcome = None
        self.store = None
        self.base_port = BASE_PORT
        self.invert_scroll = self.settings.value("invert_scroll", False, type=bool)
        self._suppress_clip_until = 0.0
        self._rtt = None
        self._video_cfg = None
        self._video_suspended = False

        self._ping_timer = QTimer(self)
        self._ping_timer.setInterval(1000)
        self._ping_timer.timeout.connect(self._on_ping_timer)
        self._stats_timer = QTimer(self)
        self._stats_timer.setInterval(500)
        self._stats_timer.timeout.connect(self._update_stats)
        self._clear_transfer_timer = QTimer(self)
        self._clear_transfer_timer.setSingleShot(True)
        self._clear_transfer_timer.timeout.connect(self._clear_transfer_if_idle)
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(350)
        self._resize_timer.timeout.connect(self._send_video_config)
        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setSingleShot(True)
        self._reconnect_timer.timeout.connect(self._reconnect_tick)
        self._discover_timer = QTimer(self)
        self._discover_timer.setInterval(4000)
        self._discover_timer.timeout.connect(self._auto_discover)

        self.setWindowTitle("guang's 远程 · Windows 控制 Mac")
        ic = app_icon()
        if not ic.isNull():
            self.setWindowIcon(ic)
        self.resize(1280, 820)
        scr = QGuiApplication.primaryScreen()
        if scr is not None:
            avail = scr.availableGeometry()
            # 默认窗口不超出当前屏幕可用区域（1366×768 等笔记本上 820 高会超出屏幕）
            self.setMinimumSize(min(960, avail.width()), min(600, avail.height()))
            self.resize(max(640, min(1280, int(avail.width() * 0.92))), max(480, min(820, int(avail.height() * 0.92))))
        self._build_ui()
        self._update_quality_tooltip()
        self._wire_bridge()
        self._setup_tray()
        self._mic_ok, self._mic_msg = MicCapture.availability()
        self.mic_chk.setEnabled(self._mic_ok)
        self.mic_chk.setToolTip(("把 Windows 麦克风送到 Mac 播放（" + self._mic_msg + "）") if self._mic_ok else self._mic_msg)
        QGuiApplication.clipboard().dataChanged.connect(self._on_clipboard_changed)
        self._discover_timer.start()
        QTimer.singleShot(300, self._auto_discover)

    # ---------- UI ----------

    def _build_ui(self):
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        bar = QFrame()
        bar.setObjectName("toolbar")
        self._toolbar = bar
        bar_v = QVBoxLayout(bar)
        bar_v.setContentsMargins(10, 6, 10, 6)
        bar_v.setSpacing(5)

        # ---- row 1: 品牌 / 发现设备 / 地址 / 连接 / 滚轮 / 全屏 ----
        row1 = QHBoxLayout()
        row1.setSpacing(7)
        pm = logo_pixmap(22)
        if not pm.isNull():
            logo_lbl = QLabel()
            logo_lbl.setPixmap(pm)
            logo_lbl.setFixedSize(24, 24)
            row1.addWidget(logo_lbl)
        title = QLabel("guang's 远程")
        title.setObjectName("brand")
        row1.addWidget(title)
        row1.addSpacing(4)

        row1.addWidget(QLabel("发现设备"))
        self.discover_combo = QComboBox()
        self.discover_combo.setMinimumWidth(210)
        self.discover_combo.setMaximumWidth(260)
        self.discover_combo.addItem("正在搜索局域网内的 Mac…", None)
        self.discover_combo.activated.connect(self._on_discover_activated)
        row1.addWidget(self.discover_combo)
        self.search_btn = QPushButton("搜索")
        self.search_btn.setFixedWidth(56)
        self.search_btn.setToolTip("广播搜索同一局域网内正在运行的 guang's 远程被控端")
        self.search_btn.clicked.connect(self._on_search_clicked)
        row1.addWidget(self.search_btn)

        row1.addSpacing(4)
        row1.addWidget(QLabel("Mac 地址"))
        self.addr_edit = QLineEdit(self.settings.value("address", "192.168.1.100:47800", type=str))
        self.addr_edit.setPlaceholderText("IP:47800（例如 192.168.2.111:47800）")
        self.addr_edit.setFixedWidth(170)
        self.addr_edit.returnPressed.connect(self._toggle_connect)
        row1.addWidget(self.addr_edit)

        self.connect_btn = QPushButton("连接")
        self.connect_btn.setObjectName("primary")
        self.connect_btn.setFixedWidth(80)
        self.connect_btn.clicked.connect(self._toggle_connect)
        row1.addWidget(self.connect_btn)

        row1.addStretch(1)

        self.scroll_btn = QPushButton("滚轮反向")
        self.scroll_btn.setCheckable(True)
        self.scroll_btn.setChecked(self.invert_scroll)
        self.scroll_btn.setToolTip("如果滚轮滚动方向与预期相反，点亮此按钮")
        self.scroll_btn.toggled.connect(self._on_scroll_invert_toggled)
        row1.addWidget(self.scroll_btn)

        self.fs_btn = QPushButton("全屏 F11")
        self.fs_btn.clicked.connect(self.toggle_fullscreen)
        row1.addWidget(self.fs_btn)
        bar_v.addLayout(row1)

        # ---- row 2: 显示器 / 画质 / 剪贴板 / 声音 ----
        row2 = QHBoxLayout()
        row2.setSpacing(7)
        row2.addWidget(QLabel("显示器"))
        self.display_combo = QComboBox()
        self.display_combo.setEnabled(False)
        self.display_combo.setMinimumWidth(150)
        self.display_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.display_combo.setMinimumContentsLength(14)
        self.display_combo.currentIndexChanged.connect(self._on_video_setting_changed)
        row2.addWidget(self.display_combo)

        row2.addWidget(QLabel("画质"))
        self.quality_combo = QComboBox()
        self.quality_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        for label, key in self.QUALITIES:
            self.quality_combo.addItem(label, key)
        saved_q = self.settings.value("quality", self.DEFAULT_QUALITY, type=str)
        if self.quality_combo.findData(saved_q) < 0:
            saved_q = self.DEFAULT_QUALITY
        idx = self.quality_combo.findData(saved_q)
        self.quality_combo.setCurrentIndex(max(0, idx))
        self.quality_combo.currentIndexChanged.connect(self._on_video_setting_changed)
        row2.addWidget(self.quality_combo)

        row2.addSpacing(4)
        self.keymap_btn = QPushButton("键位…")
        self.keymap_btn.setToolTip("自定义 Windows → Mac 键位映射（Ctrl / Alt / Win 修饰键与单键映射）")
        self.keymap_btn.clicked.connect(self._open_keymap_dialog)
        row2.addWidget(self.keymap_btn)

        self.clip_chk = QCheckBox("同步剪贴板")
        self.clip_chk.setChecked(self.settings.value("clip_enabled", True, type=bool))
        self.clip_chk.setToolTip("文字、图片、文件在 Windows 与 Mac 剪贴板之间双向同步")
        self.clip_chk.toggled.connect(self._on_clip_toggled)
        row2.addWidget(self.clip_chk)

        row2.addSpacing(4)
        self.audio_chk = QCheckBox("Mac 声音")
        self.audio_chk.setChecked(self.settings.value("audio_enabled", True, type=bool))
        self.audio_chk.setToolTip("把 Mac 的系统声音传回来在 Windows 上播放")
        self.audio_chk.toggled.connect(self._on_audio_toggled)
        row2.addWidget(self.audio_chk)

        self.mic_chk = QCheckBox("麦克风")
        self.mic_chk.setChecked(self.settings.value("mic_enabled", False, type=bool))
        self.mic_chk.setToolTip("把 Windows 麦克风的声音送到 Mac 播放")
        self.mic_chk.toggled.connect(self._on_mic_toggled)
        row2.addWidget(self.mic_chk)

        row2.addSpacing(4)
        self.share_btn = QPushButton("互传")
        self.share_btn.setToolTip("与 Mac 互传文件、文件夹和文字（收到的文字按条保存）")
        self.share_btn.clicked.connect(self._open_share_dialog)
        row2.addWidget(self.share_btn)

        row2.addStretch(1)
        bar_v.addLayout(row2)

        root.addWidget(bar)

        self.video = VideoWidget(self)
        self.video.smooth_scale = self.quality_combo.currentData() not in ("low", "smooth")
        root.addWidget(self.video, 1)
        self._build_fs_overlay()

        sb = QStatusBar()
        sb.setSizeGripEnabled(False)
        self.setStatusBar(sb)
        self.state_lbl = QLabel("未连接")
        self.state_lbl.setObjectName("badge")
        sb.addWidget(self.state_lbl)
        self.transfer_lbl = QLabel("")
        sb.addWidget(self.transfer_lbl, 1)
        self.stats_lbl = QLabel("— fps · — Mbps · — ms")
        sb.addPermanentWidget(self.stats_lbl)

        self._fs_action = QAction(self)
        self._fs_action.setShortcut(QKeySequence("F11"))
        self._fs_action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self._fs_action.triggered.connect(self.toggle_fullscreen)
        self.addAction(self._fs_action)

    def _setup_tray(self):
        self.tray = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(app_icon(), self)
        tray.setToolTip("guang's 远程")
        menu = QMenu(self)
        act_show = menu.addAction("显示主窗口")
        act_show.triggered.connect(self._show_from_tray)
        self._tray_conn = menu.addAction("连接 / 断开")
        self._tray_conn.triggered.connect(self._toggle_connect)
        menu.addSeparator()
        act_quit = menu.addAction("退出")
        act_quit.triggered.connect(self._quit_app)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self.tray = tray

    def _update_tray_menu(self):
        if self.tray is None:
            return
        try:
            self._tray_conn.setText("断开连接" if (self.connected or self.connecting or self.reconnecting) else "连接")
        except Exception:  # noqa: BLE001
            pass

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self._show_from_tray()

    def _show_from_tray(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _quit_app(self):
        self._force_quit = True
        QApplication.instance().quit()

    def _wire_bridge(self):
        self.bridge.connected.connect(self._on_connected)
        self.bridge.connectFailed.connect(self._on_connect_failed)
        self.bridge.disconnected.connect(self._on_disconnected)
        self.bridge.pairRequired.connect(self._on_pair_required)
        self.bridge.clipOffer.connect(self._on_clip_offer)
        self.bridge.videoConfig.connect(self._on_video_config)
        self.bridge.pong.connect(self._on_pong)
        self.bridge.status.connect(self._on_status)
        self.bridge.transfer.connect(self._on_transfer)
        self.bridge.applyClipboard.connect(self._on_apply_clipboard)
        self.bridge.frameReady.connect(self._on_frame_ready)
        self.bridge.discovered.connect(self._on_discovered)
        self.bridge.shareText.connect(self._on_share_text)
        self.bridge.shareOffer.connect(self._on_share_offer)
        self.bridge.shareAck.connect(self._on_share_ack)
        self.bridge.shareUpdated.connect(self._on_share_updated)

    def _set_state(self, text):
        self.state_lbl.setText(text)

    def _on_frame_ready(self):
        # 消费合并标记后再安排整窗重绘；只在收到新帧信号时做，避免鼠标局部重绘误吞新帧
        if self.store is not None:
            self.store.take_pending()
        self.video.update()

    def current_pair(self):
        if self.store is None:
            return None
        return self.store.current_pair()

    def current_frame(self):
        if self.store is None:
            return None
        return self.store.current()

    def send_input(self, msg):
        c = self.control
        if c is not None:
            c.send(msg)

    # ---------- LAN discovery ----------

    def _auto_discover(self):
        if self._discovering or self.connected or self.connecting:
            return
        if not self.isVisible() and not self.isMinimized():
            return
        self._discovering = True
        threading.Thread(target=self._discover_worker, daemon=True, name="mcr.discover").start()

    def _discover_worker(self):
        try:
            found = discover(timeout=1.3, base_port=BASE_PORT)
        except Exception as exc:  # noqa: BLE001
            log.debug("discover failed: %s", exc)
            found = []
        try:
            self.bridge.discovered.emit(found)
        except RuntimeError:
            pass

    def _on_search_clicked(self):
        if self._discovering:
            return
        self._discovering = True
        self.search_btn.setText("搜索中…")
        self.search_btn.setEnabled(False)
        threading.Thread(target=self._discover_worker, daemon=True, name="mcr.discover").start()

    def _on_discovered(self, found):
        self._discovering = False
        self.search_btn.setText("搜索")
        self.search_btn.setEnabled(True)
        if self.connected or self.connecting:
            return
        prev = self.discover_combo.currentData()
        prev_addr = prev.get("addr") if isinstance(prev, dict) else None
        self.discover_combo.blockSignals(True)
        self.discover_combo.clear()
        selected = 0
        if not found:
            self.discover_combo.addItem("未发现局域网内的 Mac（可手动输入地址）", None)
        else:
            for i, d in enumerate(found):
                paired = self.device_store.is_paired(d.get("device", ""))
                known = self.device_store.devices.get(d.get("device", "")) if hasattr(self.device_store, "devices") else None
                suffix = "已配对" if paired else "新设备·需确认"
                label = f"{d['name']} · {d['ip']}（{suffix}）"
                item = {
                    "addr": f"{d['ip']}:{d['port']}",
                    "device": d.get("device", ""),
                    "name": d.get("name", "Mac"),
                    "ip": d.get("ip", ""),
                    "port": d.get("port", BASE_PORT),
                }
                self.discover_combo.addItem(label, item)
                self.discover_combo.setItemData(i, label, Qt.ItemDataRole.ToolTipRole)
                if prev_addr and prev_addr == item["addr"]:
                    selected = i
        self.discover_combo.setCurrentIndex(selected)
        self.discover_combo.blockSignals(False)

    def _on_discover_activated(self, idx):
        item = self.discover_combo.itemData(idx)
        if not isinstance(item, dict):
            return
        self.addr_edit.setText(item["addr"])
        self.settings.setValue("address", item["addr"])
        if self.connected or self.connecting:
            return
        self._start_connect(item["addr"])

    # ---------- connect / disconnect / reconnect ----------

    @staticmethod
    def _parse_addr(text):
        text = text.strip()
        if text.startswith("mcr://"):
            text = text[6:]
        if ":" in text:
            host, p = text.rsplit(":", 1)
            try:
                return host.strip(), int(p)
            except ValueError:
                return text, BASE_PORT
        return text, BASE_PORT

    def _fit_size(self):
        dpr = self.video.devicePixelRatioF() if hasattr(self.video, "devicePixelRatioF") else 1.0
        w = int(self.video.width() * dpr)
        h = int(self.video.height() * dpr)
        return [max(64, w), max(64, h)]

    def _toggle_connect(self):
        if self.connected or self.connecting or self.reconnecting:
            self._cancel_reconnect_timer()
            self._disconnect("已断开连接")
            return
        text = self.addr_edit.text().strip()
        if not text:
            self._last_error = "请输入 Mac 的地址，或从「发现设备」里选择"
            self._set_state(self._last_error)
            self.video.update()
            return
        self.settings.setValue("address", text)
        self._start_connect(text)

    def _start_connect(self, text):
        host, port = self._parse_addr(text)
        if not host:
            self._last_error = "地址格式不正确，应为 IP:端口"
            self._set_state(self._last_error)
            self.video.update()
            return
        self._connect_target = (host, port)
        self._reconnect_attempts = 0
        self._user_wanted_connect = True
        self.reconnecting = False
        self._last_error = ""
        self._disconnected_reason = ""
        self._connect_once()

    def _connect_once(self):
        if self._connect_target is None:
            return
        host, port = self._connect_target
        self.connecting = True
        if not self.reconnecting:
            self._set_state("正在连接…")
        self.connect_btn.setText("断开")
        self.addr_edit.setEnabled(False)
        self.video.setCursor(Qt.CursorShape.ArrowCursor)
        self.video.update()
        client_name = socket.gethostname() or platform.node() or "Windows"
        self.control = ControlWorker(
            self.bridge,
            host,
            port,
            client_name,
            device_store=self.device_store,
            quality=self.quality_combo.currentData() or self.DEFAULT_QUALITY,
            fit=self._fit_size(),
            keymap=self.keymap,
        )
        self.control.start()

    def _on_pair_required(self, sas):
        ctrl = self.control
        if ctrl is None:
            return
        dlg = PairConfirmDialog(self, sas)
        ctrl.answer_pair(dlg.exec() == QDialog.DialogCode.Accepted)

    def _on_connected(self, welcome):
        self.connecting = False
        self.reconnecting = False
        self._reconnect_attempts = 0
        self.connected = True
        self._auto_reconnect = True
        self._user_wanted_connect = True
        self.welcome = welcome
        self.host_name = str(welcome.get("name") or "Mac")
        self.keys = self.control.keys if self.control else None
        if self.keys is None or self.control is None:
            self._disconnect("连接已断开")
            return
        self.base_port = int(welcome.get("portBase", self.control.port if self.control.port >= BASE_PORT else BASE_PORT))
        self._last_error = ""
        self._discover_timer.stop()
        self.file_worker = FileWorker(
            self.bridge,
            self.control.host,
            self.base_port + 2,
            self.keys["file_auth_key"],
            self.keys["c2f_key"],
            self.keys["h2f_key"],
            share_store=self.share_store,
        )
        self.file_worker.peer_name = self.host_name
        self.file_worker.start()

        self.display_combo.blockSignals(True)
        self.display_combo.clear()
        for d in welcome.get("displays", []):
            self.display_combo.addItem(f"{d.get('name', '显示器')} ({d.get('width')}×{d.get('height')})", int(d.get("index", 0)))
            if d.get("main"):
                self.display_combo.setCurrentIndex(self.display_combo.count() - 1)
        self.display_combo.blockSignals(False)
        self.display_combo.setEnabled(self.display_combo.count() > 1)
        self.quality_combo.setEnabled(True)
        self.video.smooth_scale = self.quality_combo.currentData() not in ("low", "smooth")
        self.connect_btn.setText("断开")
        self.addr_edit.setEnabled(False)
        self.discover_combo.setEnabled(False)
        self.search_btn.setEnabled(False)

        v = welcome.get("video", {})
        self._update_quality_tooltip(int(v.get("w", 0)), int(v.get("h", 0)), int(v.get("fps", 30)))
        self._start_video(int(v.get("w", 0)), int(v.get("h", 0)), int(v.get("fps", 30)))
        self._start_audio()
        self._ping_timer.start()
        self._stats_timer.start()

        if welcome.get("accessibility") is False:
            self._set_state("已连接（被控端未授权「辅助功能」：能看画面，但鼠标键盘不会生效）")
        else:
            self._set_state("已连接 · 点击画面后即可操作")
        self.video.setFocus()
        if self.share_dialog is not None:
            self.share_dialog.set_online(True, self.host_name)
        log.info("connected to %s (%s)", self.control.host, welcome.get("name", ""))

    def _on_connect_failed(self, reason):
        self.connecting = False
        self.control = None
        if self.reconnecting:
            self._schedule_reconnect(reason)
            return
        self._user_wanted_connect = False
        self._last_error = reason
        self._disconnected_reason = ""
        self.connect_btn.setText("连接")
        self.addr_edit.setEnabled(True)
        self.discover_combo.setEnabled(True)
        self.search_btn.setEnabled(True)
        self._set_state(reason)
        self.video.update()
        log.warning("connect failed: %s", reason)

    def _on_disconnected(self, reason, host_initiated):
        if not (self.connected or self.connecting or self.reconnecting):
            return
        self._teardown_session()
        if host_initiated:
            self._disconnect("连接已断开：被 Mac 端主动断开")
            return
        if not self._auto_reconnect or not self._user_wanted_connect:
            self._disconnect("连接已断开：" + reason)
            return
        self._begin_reconnect(reason)

    def _cancel_reconnect_timer(self):
        self._reconnect_timer.stop()

    def _begin_reconnect(self, reason):
        self.reconnecting = True
        self.connected = False
        self.connecting = False
        self._reconnect_attempts = 0
        self.connect_btn.setText("断开")
        self.addr_edit.setEnabled(False)
        self.display_combo.setEnabled(False)
        self.transfer_lbl.setText("")
        self.stats_lbl.setText("— fps · — Mbps · — ms")
        self.video.setCursor(Qt.CursorShape.ArrowCursor)
        self.video._mouse_pos = None
        self.video.update()
        if self.share_dialog is not None:
            self.share_dialog.set_online(False)
        self._schedule_reconnect(reason)

    def _schedule_reconnect(self, reason=""):
        if not self.reconnecting:
            return
        n = self._reconnect_attempts
        if n >= self.MAX_RECONNECT:
            self.reconnecting = False
            self._disconnect("连接已断开，自动重连失败，请检查被控端后手动重新连接")
            return
        delay = self.RECONNECT_DELAYS[min(n, len(self.RECONNECT_DELAYS) - 1)]
        self._reconnect_attempts = n + 1
        self._set_state(f"连接中断，{delay:.1f} 秒后自动重连…（第 {n + 1} 次）" + (f"：{reason}" if reason and n == 0 else ""))
        self._reconnect_timer.start(int(delay * 1000))

    def _reconnect_tick(self):
        if not self.reconnecting or self.connected or self.connecting:
            return
        self._connect_once()

    def _teardown_session(self):
        """停掉所有连接相关线程与状态（不动界面按钮与连接目标）。"""
        self.connected = False
        self.connecting = False
        self._ping_timer.stop()
        self._stats_timer.stop()
        self._resize_timer.stop()
        self._stop_audio()
        self._stop_video()
        if self.file_worker is not None:
            fw = self.file_worker
            self.file_worker = None
            fw.stop()
        if self.control is not None:
            cw = self.control
            self.control = None
            cw.stop()
        self.store = None
        self._video_cfg = None
        self._video_suspended = False
        self.keys = None
        self.welcome = None

    def _disconnect(self, state_text):
        self._auto_reconnect = False
        self._user_wanted_connect = False
        self.reconnecting = False
        self._cancel_reconnect_timer()
        self._teardown_session()
        self._last_error = ""
        self._disconnected_reason = state_text or ""
        self.connect_btn.setText("连接")
        self.addr_edit.setEnabled(True)
        self.discover_combo.setEnabled(True)
        self.search_btn.setEnabled(True)
        self.display_combo.setEnabled(False)
        self.transfer_lbl.setText("")
        self.stats_lbl.setText("— fps · — Mbps · — ms")
        self._video_desc = ""
        self._update_quality_tooltip()
        self.video.setCursor(Qt.CursorShape.ArrowCursor)
        self.video._mouse_pos = None
        self.video.update()
        if self.share_dialog is not None:
            self.share_dialog.set_online(False)
        self._set_state(state_text)
        if self.isFullScreen():
            self.showNormal()
        self._set_fullscreen_chrome(True)
        if not self._discover_timer.isActive() and not self._force_quit:
            self._discover_timer.start()

    # ---------- video ----------

    def _start_video(self, w, h, fps):
        self._video_cfg = (w, h, fps)
        self._stop_video()
        if w <= 0 or h <= 0 or self.keys is None or self.control is None:
            return
        # 窗口最小化或隐藏到托盘时暂停解码，避免后台空耗 Windows CPU
        if not self.isVisible() or self.isMinimized():
            self._video_suspended = True
            return
        self._video_suspended = False
        self.store = FrameStore(w, h)
        self._video_worker = VideoWorker(
            self.bridge,
            self.control.host,
            self.base_port + 1,
            self.keys["video_auth_key"],
            self.keys["video_key"],
            w,
            h,
            self.store,
        )
        self._video_worker.start()
        self.video.update()

    def _stop_video(self):
        w = self._video_worker
        self._video_worker = None
        if w is not None:
            w.stop()
            w.join(timeout=0.6)

    def _on_video_config(self, w, h, fps):
        if not self.connected:
            return
        self._update_quality_tooltip(w, h, fps)
        self._start_video(w, h, fps)

    def _suspend_video(self):
        if not self.connected:
            return
        self._video_suspended = True
        self._stop_video()

    def _resume_video_if_needed(self):
        if not self.connected or not self._video_suspended:
            return
        if not self.isVisible() or self.isMinimized():
            return
        cfg = self._video_cfg
        if not cfg or self._video_worker is not None or self.keys is None or self.control is None:
            return
        self._video_suspended = False
        self._start_video(*cfg)

    def showEvent(self, ev):
        super().showEvent(ev)
        self._resume_video_if_needed()

    def hideEvent(self, ev):
        self._suspend_video()
        super().hideEvent(ev)

    def changeEvent(self, ev):
        super().changeEvent(ev)
        if ev.type() == QEvent.Type.WindowStateChange:
            if self.isMinimized():
                self._suspend_video()
            else:
                self._resume_video_if_needed()
            if getattr(self, "_toolbar", None) is not None:
                self._set_fullscreen_chrome(not self.isFullScreen())

    def _update_quality_tooltip(self, w=0, h=0, fps=0):
        if w and h:
            self._video_desc = f"{w}×{h} @ {fps}fps"
        base = "画质越低，Mac 编码压力与 Windows 解码 / 渲染占用越少；卡顿时选「省流」或「流畅」。"
        if getattr(self, "_video_desc", ""):
            self.quality_combo.setToolTip(f"当前传输：{self._video_desc}\n{base}")
        else:
            self.quality_combo.setToolTip(base)

    def _prompt_video_config(self):
        """界面变化后（窗口大小 / 显示器 / 画质）通知被控端按新尺寸出图。"""
        if not self.connected or self.control is None:
            return
        idx = self.display_combo.currentData()
        self.control.send({
            "t": "video_config",
            "quality": self.quality_combo.currentData(),
            "display": int(idx) if idx is not None else 0,
            "fit": self._fit_size(),
        })

    def _send_video_config(self):
        if not self.connected:
            return
        self._prompt_video_config()

    def _schedule_video_config(self):
        if not self.connected:
            return
        self._resize_timer.start()

    def _on_video_setting_changed(self, *_):
        q = self.quality_combo.currentData() or self.DEFAULT_QUALITY
        self.settings.setValue("quality", q)
        self.video.smooth_scale = q not in ("low", "smooth")
        self._update_quality_tooltip()
        if not self.connected or self.control is None:
            return
        self._prompt_video_config()

    def _open_keymap_dialog(self):
        dlg = KeymapDialog(self.keymap, self)
        if not dlg.exec():
            return
        self.keymap = save_keymap(self.settings, dlg.result_keymap())
        if self.connected and self.control is not None:
            self.control.send({"t": "keymap", "keymap": self.keymap})
        self._on_transfer("键位映射已保存" + ("，已生效" if self.connected else "，连接后生效"))

    # ---------- audio ----------

    def _start_audio(self):
        self._stop_audio()
        if not self.connected or self.keys is None or self.control is None:
            return
        if not self.audio_chk.isChecked():
            return
        if not self.welcome or not self.welcome.get("audio"):
            return
        if not self.audio_player.is_supported():
            self._on_transfer(f"声音：{self.audio_player.error or '系统没有可用的音频输出设备'}")
            return
        if not self.audio_player.start():
            self._on_transfer(f"声音：{self.audio_player.error}")
            return
        aw = AudioWorker(
            self.bridge,
            self.control.host,
            self.base_port + 3,
            self.keys["audio_auth_key"],
            self.keys["audio_send_key"],
            self.keys["audio_recv_key"],
            self.audio_player.buffer,
        )
        self.audio_worker = aw
        aw.start()
        if self.mic_chk.isChecked() and self.mic_chk.isEnabled():
            aw.enable_mic(True)
            ok, msg = self.mic_capture.start(aw.feed_mic)
            if not ok:
                self._on_transfer(f"麦克风：{msg}")
                self.mic_chk.blockSignals(True)
                self.mic_chk.setChecked(False)
                self.mic_chk.blockSignals(False)

    def _stop_audio(self):
        self.mic_capture.stop()
        aw = self.audio_worker
        self.audio_worker = None
        if aw is not None:
            aw.stop()
            aw.join(timeout=0.4)
        self.audio_player.stop()

    def _on_audio_toggled(self, checked):
        self.settings.setValue("audio_enabled", checked)
        if not self.connected:
            return
        if checked:
            self._start_audio()
        else:
            # 关闭 Mac 声音会同时停掉依赖音频通道的麦克风发送
            self._stop_audio()
            if self.mic_chk.isChecked():
                self.mic_chk.blockSignals(True)
                self.mic_chk.setChecked(False)
                self.mic_chk.blockSignals(False)

    def _on_mic_toggled(self, checked):
        self.settings.setValue("mic_enabled", checked)
        if not self.connected:
            return
        if checked:
            if not self._mic_ok:
                self._on_transfer(f"麦克风：{self._mic_msg}")
                self.mic_chk.blockSignals(True)
                self.mic_chk.setChecked(False)
                self.mic_chk.blockSignals(False)
                return
            if not self.audio_chk.isChecked():
                self.audio_chk.setChecked(True)  # 触发 _start_audio，其中会同时启动麦克风
                return
            aw = self.audio_worker
            if aw is None:
                self._start_audio()
                return
            aw.enable_mic(True)
            ok, msg = self.mic_capture.start(aw.feed_mic)
            if not ok:
                self._on_transfer(f"麦克风：{msg}")
                self.mic_chk.blockSignals(True)
                self.mic_chk.setChecked(False)
                self.mic_chk.blockSignals(False)
        else:
            aw = self.audio_worker
            if aw is not None:
                aw.enable_mic(False)
            self.mic_capture.stop()

    # ---------- stats / ping ----------

    def _on_ping_timer(self):
        if self.connected and self.control is not None:
            self.control.ping()

    def _on_pong(self, rtt):
        self._rtt = rtt

    def _update_stats(self):
        if self.store is None:
            return
        st = self.store.pop_stats()
        if st is None:
            return
        fps, mbps = st
        rtt = f"{self._rtt:.0f} ms" if self._rtt is not None else "— ms"
        fps_txt = "画面静止" if fps < 0.5 else f"{fps:.0f} fps"
        self.stats_lbl.setText(f"{fps_txt} · {mbps:.1f} Mbps · {rtt}")

    # ---------- clipboard (remote -> local) ----------

    def _on_clip_offer(self, msg):
        if not self.connected or not self.clip_chk.isChecked():
            return
        kind = msg.get("kind")
        if kind == "text":
            text = str(msg.get("text", ""))
            if text:
                self._suppress_clip_until = time.monotonic() + 0.45
                QGuiApplication.clipboard().setText(text)
                self._on_transfer("已同步 Mac 的文字到剪贴板")
        elif kind in ("image", "files") and self.file_worker is not None:
            self.file_worker.submit(("download", str(msg.get("id", ""))))

    def _on_apply_clipboard(self, kind, payload):
        if not self.connected or not self.clip_chk.isChecked():
            return
        cb = QGuiApplication.clipboard()
        self._suppress_clip_until = time.monotonic() + 0.45
        if kind == "image":
            img = QImage(str(payload))
            if not img.isNull():
                cb.setImage(img)
            else:
                self._on_status("接收到的图片无法解码")
        elif kind == "files":
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(p) for p in payload])
            cb.setMimeData(mime)

    # ---------- clipboard (local -> remote) ----------

    def _on_share_copy_started(self):
        # 互传窗口复制文字只留在 Windows 本机，不向 Mac / iPhone 剪贴板同步
        self._suppress_clip_until = time.monotonic() + 0.8

    def _on_clipboard_changed(self):
        if not self.connected or not self.clip_chk.isChecked():
            return
        if self.control is None or self.file_worker is None:
            return
        if time.monotonic() < self._suppress_clip_until:
            return
        dlg = self.share_dialog
        fw = QApplication.focusWidget()
        if dlg is not None and dlg.isVisible() and fw is not None and (fw is dlg or dlg.isAncestorOf(fw)):
            # 在互传窗口内选中文字按 Ctrl+C 也不参与剪贴板同步
            return
        cb = QGuiApplication.clipboard()
        mime = cb.mimeData()
        if mime is None:
            return
        if mime.hasUrls():
            paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()]
            paths = [p for p in paths if p and os.path.exists(p)]
            if paths:
                self._upload_paths(paths)
                return
        if mime.hasImage():
            img = cb.image()
            if not img.isNull():
                buf = QBuffer()
                buf.open(QIODevice.OpenModeFlag.WriteOnly)
                ok = img.save(buf, "PNG")
                png = bytes(buf.data())
                buf.close()
                if ok and png:
                    self.file_worker.submit(("upload", "image", [{"rel": "clip.png", "data": png}]))
                    self._on_transfer("正在发送剪贴板图片到 Mac…")
                return
        if mime.hasText():
            text = mime.text()
            if text and len(text.encode("utf-8")) <= 4 * 1024 * 1024:
                self.control.send({"t": "clipboard", "kind": "text", "text": text})

    def _upload_paths(self, paths):
        entries = []
        total = 0
        for p in paths:
            if os.path.isfile(p):
                try:
                    sz = os.path.getsize(p)
                except OSError:
                    continue
                entries.append({"rel": os.path.basename(p), "abspath": p, "size": sz})
                total += sz
            elif os.path.isdir(p):
                base = p.rstrip("\\/")
                root_name = os.path.basename(base) or "folder"
                for dp, dn, fn in os.walk(base, followlinks=False):
                    dn[:] = [d for d in dn if not os.path.islink(os.path.join(dp, d))]
                    for f in fn:
                        fp = os.path.join(dp, f)
                        if not os.path.isfile(fp) or os.path.islink(fp):
                            continue
                        try:
                            sz = os.path.getsize(fp)
                        except OSError:
                            continue
                        rel_in = os.path.relpath(fp, base)
                        parts = [root_name] + rel_in.replace(os.sep, "/").split("/")
                        entries.append({"rel": "/".join(parts), "abspath": fp, "size": sz})
                        total += sz
        if not entries:
            self._on_transfer("剪贴板中的文件夹为空，未发送")
            return
        if total > MAX_UPLOAD_BYTES or len(entries) > MAX_UPLOAD_FILES:
            self._on_transfer(f"内容超过单次上传上限（最多 4GB / {MAX_UPLOAD_FILES} 个文件），未发送")
            return
        if total > 2 * 1024 ** 3:
            ans = QMessageBox.question(
                self,
                "发送大文件",
                f"剪贴板中有 {len(entries)} 个文件，共 {total / (1024 ** 3):.2f} GB，确定发送到 Mac 吗？",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        self.file_worker.submit(("upload", "files", entries))
        self._on_transfer(f"正在发送 {len(entries)} 个文件到 Mac…")

    def _on_clip_toggled(self, checked):
        self.settings.setValue("clip_enabled", checked)
        if not checked:
            self._on_transfer("已暂停剪贴板同步")

    # ---------- 互传（文件 / 文件夹 / 文字） ----------

    def _open_share_dialog(self):
        if self.share_dialog is None:
            self.share_dialog = ShareDialog(self, self.share_store)
            self.share_dialog.sendText.connect(self._on_send_share_text)
            self.share_dialog.sendFiles.connect(self._on_send_share_files)
            self.share_dialog.copyStarted.connect(self._on_share_copy_started)
        self.share_dialog.set_online(bool(self.connected), self.host_name)
        self.share_dialog.refresh()
        self.share_dialog.show()
        self.share_dialog.raise_()
        self.share_dialog.activateWindow()

    def _on_share_text(self, msg):
        if not isinstance(msg, dict):
            return
        text = str(msg.get("text", ""))
        if not text:
            return
        peer = str(msg.get("from") or self.host_name or "Mac")
        self.share_store.add_text(
            "in",
            peer,
            text,
            msg_id=str(msg.get("id", "") or "") or None,
            ts=msg.get("ts"),
            status="delivered",
            save_file=True,
        )
        if self.share_dialog is not None:
            self.share_dialog.refresh()
        if getattr(self, "tray", None) is not None:
            preview = text.replace("\n", " ")[:64]
            self.tray.showMessage("收到 Mac 发来的文字", preview, QSystemTrayIcon.MessageIcon.Information, 4000)

    def _on_share_offer(self, msg):
        if not isinstance(msg, dict):
            return
        offer_id = str(msg.get("id", "") or "")
        if not offer_id:
            return
        if not self.connected or self.file_worker is None:
            self.share_store.update_status(offer_id, "failed")
            self._on_share_updated()
            return
        self.file_worker.submit(("download_share", offer_id))

    def _on_share_ack(self, msg):
        if not isinstance(msg, dict):
            return
        mid = str(msg.get("id", "") or "")
        ok = bool(msg.get("ok"))
        self.share_store.update_status(mid, "delivered" if ok else "failed")
        self._on_share_updated()

    def _on_share_updated(self):
        if self.share_dialog is not None:
            self.share_dialog.refresh()

    def _on_send_share_text(self, text):
        text = str(text)
        if not text.strip():
            return
        if not self.connected or self.control is None:
            return
        mid = uuid.uuid4().hex
        ts = time.time()
        self.share_store.add_text("out", self.host_name, text, msg_id=mid, ts=ts, status="sending", save_file=False)
        ok = self.control.send({"t": "share_text", "id": mid, "text": text, "ts": ts})
        if not ok:
            self.share_store.update_status(mid, "failed")
        if self.share_dialog is not None:
            self.share_dialog.refresh()

    def _build_share_entries(self, paths):
        entries = []
        for p in paths:
            if os.path.isfile(p):
                entries.append({"rel": os.path.basename(p), "abspath": p})
            elif os.path.isdir(p):
                base = p.rstrip("\\/")
                root_name = os.path.basename(base) or "folder"
                for dp, dn, fn in os.walk(base, followlinks=False):
                    dn[:] = [d for d in dn if not os.path.islink(os.path.join(dp, d))]
                    for f in fn:
                        fp = os.path.join(dp, f)
                        if not os.path.isfile(fp) or os.path.islink(fp):
                            continue
                        rel_in = os.path.relpath(fp, base).replace(os.sep, "/")
                        entries.append({"rel": f"{root_name}/{rel_in}", "abspath": fp})
        return entries

    def _on_send_share_files(self, paths):
        paths = [p for p in (paths or []) if p and os.path.exists(p)]
        if not paths:
            return
        if not self.connected or self.file_worker is None:
            if self.share_dialog is not None:
                self.share_dialog.hint_lbl.setText("未连接，无法发送")
            return
        entries = self._build_share_entries(paths)
        if not entries:
            if self.share_dialog is not None:
                self.share_dialog.hint_lbl.setText("选中的文件夹为空，未发送")
            return
        total = 0
        for e in entries:
            try:
                total += os.path.getsize(e["abspath"])
            except OSError:
                pass
        if total > MAX_UPLOAD_BYTES or len(entries) > MAX_UPLOAD_FILES:
            msg = f"内容超过单次上传上限（最多 4GB / {MAX_UPLOAD_FILES} 个文件），未发送"
            if self.share_dialog is not None:
                self.share_dialog.hint_lbl.setText(msg)
            self._on_transfer(msg)
            return
        if total > 2 * 1024 ** 3:
            ans = QMessageBox.question(
                self,
                "发送大文件",
                f"选中的内容共 {len(entries)} 个文件，约 {total / (1024 ** 3):.2f} GB，确定发送到 Mac 吗？",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        names = []
        for p in paths:
            base = os.path.basename(p.rstrip("\\/"))
            names.append(base or "item")
        mid = uuid.uuid4().hex
        ts = time.time()
        self.share_store.add_file("out", self.host_name, names, msg_id=mid, ts=ts, status="sending")
        self.file_worker.submit(("upload", "share", entries, mid))
        if self.share_dialog is not None:
            self.share_dialog.refresh()
        self._on_transfer(f"正在发送 {'、'.join(names[:2])}{' 等' if len(names) > 2 else ''} 到 Mac…")

    # ---------- misc slots ----------

    def _on_scroll_invert_toggled(self, checked):
        self.invert_scroll = checked
        self.settings.setValue("invert_scroll", checked)

    def _on_status(self, text):
        # 断开/重连过程中后台线程可能补发延迟的状态消息，别覆盖当前状态文案
        if not (self.connected or self.connecting or self.reconnecting):
            return
        if self.reconnecting and not self.connected:
            return
        self._set_state(text)

    def _on_transfer(self, text):
        self.transfer_lbl.setText(text)
        self._transfer_last = text
        self._clear_transfer_timer.start(7000)

    def _clear_transfer_if_idle(self):
        if self.transfer_lbl.text() == getattr(self, "_transfer_last", None):
            self.transfer_lbl.setText("")

    def _build_fs_overlay(self):
        """全屏时右上角的最高层悬浮层（挂在视频控件内并 raise_，始终盖在画面之上）。"""
        ov = QFrame(self.video)
        ov.setObjectName("fsOverlay")
        ov.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        lay = QHBoxLayout(ov)
        lay.setContentsMargins(12, 5, 7, 5)
        lay.setSpacing(8)
        tip = QLabel("全屏中 · F11 也可切换")
        tip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        lay.addWidget(tip)
        btn = QPushButton("退出全屏")
        btn.setObjectName("fsExit")
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setToolTip("退出全屏（也可以按 F11）")
        btn.clicked.connect(self.toggle_fullscreen)
        lay.addWidget(btn)
        ov.adjustSize()
        ov.hide()
        self._fs_overlay = ov
        self._fs_overlay_timer = QTimer(self)
        self._fs_overlay_timer.setSingleShot(True)
        self._fs_overlay_timer.timeout.connect(self._on_fs_overlay_timeout)

    FS_OVERLAY_AUTOHIDE_MS = 2600
    FS_OVERLAY_HOT_W = 300
    FS_OVERLAY_HOT_H = 92

    def _position_fs_overlay(self):
        ov = getattr(self, "_fs_overlay", None)
        if ov is None:
            return
        ov.adjustSize()
        x = max(8, self.video.width() - ov.width() - 16)
        ov.move(x, 14)
        ov.raise_()

    def _show_fs_overlay(self, auto_hide_ms=None):
        ov = getattr(self, "_fs_overlay", None)
        timer = getattr(self, "_fs_overlay_timer", None)
        if ov is None or timer is None or not self.isFullScreen():
            return
        if not ov.isVisible():
            self._position_fs_overlay()
            ov.show()
            ov.raise_()
        if auto_hide_ms is not None:
            timer.start(int(auto_hide_ms))

    def _hide_fs_overlay(self):
        timer = getattr(self, "_fs_overlay_timer", None)
        if timer is not None:
            timer.stop()
        ov = getattr(self, "_fs_overlay", None)
        if ov is not None:
            ov.hide()

    def _fs_overlay_hot(self, pos):
        """鼠标位置（video 坐标）是否在全屏退出悬浮层的热区：右上角区域或悬浮层本身。"""
        ov = getattr(self, "_fs_overlay", None)
        if ov is None or pos.x() < 0 or pos.y() < 0 or pos.x() > self.video.width() or pos.y() > self.video.height():
            return False
        if ov.isVisible() and QRectF(ov.geometry().adjusted(-8, -8, 8, 8)).contains(pos):
            return True
        return pos.x() >= self.video.width() - self.FS_OVERLAY_HOT_W and pos.y() <= self.FS_OVERLAY_HOT_H

    def _on_video_pointer_move(self, pos):
        if not self.isFullScreen():
            return
        ov = getattr(self, "_fs_overlay", None)
        timer = getattr(self, "_fs_overlay_timer", None)
        if ov is None or timer is None:
            return
        if self._fs_overlay_hot(pos):
            # 划过右上角热区时显示，并重新计时自动隐藏
            self._show_fs_overlay(self.FS_OVERLAY_AUTOHIDE_MS)
        elif ov.isVisible() and timer.isActive() and timer.remainingTime() > 650:
            # 离开热区后很快自动收起
            timer.start(650)

    def _on_fs_overlay_timeout(self):
        ov = getattr(self, "_fs_overlay", None)
        if ov is not None and self.isFullScreen():
            # 鼠标正停在悬浮层上（准备点击按钮）时保持可见，避免点不到
            p = self.video.mapFromGlobal(QCursor.pos())
            if ov.geometry().adjusted(-4, -4, 4, 4).contains(p):
                self._fs_overlay_timer.start(1200)
                return
        self._hide_fs_overlay()

    def _set_fullscreen_chrome(self, visible):
        self._toolbar.setVisible(visible)
        sb = self.statusBar()
        if sb is not None:
            sb.setVisible(visible)
        ov = getattr(self, "_fs_overlay", None)
        if ov is not None:
            if visible:
                self._hide_fs_overlay()
            else:
                # 进入全屏先短暂显示约 2.6 秒提示位置，之后自动隐藏，划过右上角热区才再出现
                self._position_fs_overlay()
                self._show_fs_overlay(self.FS_OVERLAY_AUTOHIDE_MS)

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
            self._set_fullscreen_chrome(True)
        else:
            self.showFullScreen()
            self._set_fullscreen_chrome(False)
            # 全屏几何尺寸在事件循环里才稳定，下一轮再摆一次右上角悬浮层
            QTimer.singleShot(0, self._position_fs_overlay)
        self.video.setFocus()
        self._schedule_video_config()

    def shutdown(self):
        """真正退出前的清理（发 bye、停线程、隐藏托盘）。"""
        self._force_quit = True
        self._discover_timer.stop()
        self._cancel_reconnect_timer()
        try:
            self._disconnect("已断开连接")
        except Exception:  # noqa: BLE001
            pass
        try:
            QGuiApplication.clipboard().dataChanged.disconnect(self._on_clipboard_changed)
        except Exception:  # noqa: BLE001
            pass
        if self.tray is not None:
            try:
                self.tray.hide()
            except Exception:  # noqa: BLE001
                pass

    def closeEvent(self, ev):
        if self.tray is not None and not self._force_quit:
            ev.ignore()
            self.hide()
            if not self._tray_min_notified:
                self._tray_min_notified = True
                try:
                    self.tray.showMessage("guang's 远程", "已最小化到托盘；点击托盘图标可恢复窗口，右键可退出。", QSystemTrayIcon.MessageIcon.Information, 3000)
                except Exception:  # noqa: BLE001
                    pass
            return
        self.shutdown()
        super().closeEvent(ev)
