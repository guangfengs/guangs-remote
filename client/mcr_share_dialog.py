"""guang's 远程 — 互传文件与文字对话框（Windows 客户端）。"""
import os
from datetime import datetime

from PySide6.QtCore import QEvent, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

SHARE_STYLE = """
QDialog { background: #14161a; }
QListWidget { background: #0f1115; border: 1px solid #333a45; border-radius: 8px; color: #e8eaed; padding: 4px; }
QListWidget::item { padding: 6px 8px; border-bottom: 1px solid #222831; }
QListWidget::item:selected { background: #2f4d8a; color: #ffffff; }
QPlainTextEdit { background: #0f1115; border: 1px solid #333a45; border-radius: 6px; color: #e8eaed; padding: 6px; }
QLabel#shareHint { color: #9aa4b2; }
"""

STATUS_TEXT = {"sending": "发送中…", "sent": "已发出", "delivered": "已送达", "failed": "发送失败"}


class ShareDialog(QDialog):
    sendText = Signal(str)
    sendFiles = Signal(list)
    copyStarted = Signal()

    def __init__(self, parent, store):
        super().__init__(parent)
        self.store = store
        self._online = False
        self._peer = ""
        self._entries = []
        self.setWindowTitle("互传文件与文字 · guang's 远程")
        self.resize(780, 580)
        self.setModal(False)
        self.setStyleSheet(SHARE_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        top = QHBoxLayout()
        self.status_lbl = QLabel("未连接")
        self.status_lbl.setObjectName("shareStatus")
        top.addWidget(self.status_lbl, 1)
        self.open_btn = QPushButton("打开保存文件夹")
        self.open_btn.setToolTip("打开收到的文字与文件所在文件夹")
        self.open_btn.clicked.connect(self._open_folder)
        top.addWidget(self.open_btn)
        self.copy_btn = QPushButton("复制选中文字")
        self.copy_btn.setToolTip("把选中的文字记录复制到 Windows 剪贴板（不参与 Mac / iPhone 剪贴板同步）")
        self.copy_btn.clicked.connect(self._copy_selected)
        top.addWidget(self.copy_btn)
        root.addLayout(top)

        self.list = QListWidget()
        self.list.setAlternatingRowColors(False)
        self.list.itemDoubleClicked.connect(lambda _item: self._copy_selected())
        root.addWidget(self.list, 1)

        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("输入要发到 Mac 的文字（可多行，Ctrl+Enter 发送）…")
        self.input.setFixedHeight(86)
        self.input.installEventFilter(self)
        root.addWidget(self.input)

        row = QHBoxLayout()
        self.send_text_btn = QPushButton("发送文字")
        self.send_text_btn.setObjectName("primary")
        self.send_text_btn.clicked.connect(self._send_text)
        row.addWidget(self.send_text_btn)
        self.send_file_btn = QPushButton("发送文件…")
        self.send_file_btn.clicked.connect(self._pick_files)
        row.addWidget(self.send_file_btn)
        self.send_dir_btn = QPushButton("发送文件夹…")
        self.send_dir_btn.clicked.connect(self._pick_dir)
        row.addWidget(self.send_dir_btn)
        self.hint_lbl = QLabel("")
        self.hint_lbl.setObjectName("shareHint")
        row.addWidget(self.hint_lbl, 1)
        root.addLayout(row)

        self._shortcut = QShortcut(QKeySequence("Ctrl+Return"), self)
        self._shortcut.activated.connect(self._send_text)
        self._shortcut2 = QShortcut(QKeySequence("Ctrl+Enter"), self)
        self._shortcut2.activated.connect(self._send_text)

        self._update_hint()
        self._apply_online()

    def eventFilter(self, obj, ev):
        if obj is self.input and ev.type() == QEvent.Type.KeyPress:
            if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and (ev.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier)):
                self._send_text()
                return True
        return super().eventFilter(obj, ev)

    def _update_hint(self):
        self.hint_lbl.setText(f"保存位置：{self.store.root}")
        self.hint_lbl.setToolTip(self.store.root)

    def set_online(self, online: bool, peer: str = ""):
        self._online = bool(online)
        self._peer = peer or "Mac"
        self._apply_online()

    def _apply_online(self):
        if self._online:
            self.status_lbl.setText(f"已连接：{self._peer}，可以互传文字 / 文件 / 文件夹")
        else:
            self.status_lbl.setText("未连接：连接 Mac 后即可互传")
        for w in (self.input, self.send_text_btn, self.send_file_btn, self.send_dir_btn):
            w.setEnabled(self._online)

    def _fmt(self, e):
        ts = float(e.get("ts") or 0)
        time_txt = datetime.fromtimestamp(ts).strftime("%m-%d %H:%M:%S")
        direction = e.get("dir", "in")
        peer = e.get("peer") or self._peer
        arrow = f"← 来自 {peer}" if direction == "in" else f"→ 发往 {peer}"
        status = STATUS_TEXT.get(str(e.get("status", "")), str(e.get("status", "")))
        if e.get("kind") == "text":
            text = str(e.get("text", "")).replace("\r\n", "\n").replace("\n", " ⏎ ")
            if len(text) > 150:
                text = text[:150] + "…"
            saved = ""
            if e.get("name"):
                saved = f"（已存为 {e['name']}）"
            return f"{time_txt}  {arrow} · 文字：{text}{saved} · {status}"
        names = ", ".join(str(n) for n in (e.get("names") or []))
        if len(names) > 150:
            names = names[:150] + "…"
        return f"{time_txt}  {arrow} · 文件：{names or '（空）'} · {status}"

    def refresh(self):
        entries = list(reversed(self.store.snapshot()))
        self._entries = entries
        self.list.clear()
        for e in entries:
            item = QListWidgetItem(self._fmt(e))
            item.setData(Qt.ItemDataRole.UserRole, e.get("id", ""))
            if e.get("kind") == "text":
                item.setToolTip(str(e.get("text", "")))
            else:
                item.setToolTip(", ".join(str(n) for n in (e.get("names") or [])))
            self.list.addItem(item)

    def _current_entry(self):
        row = self.list.currentRow()
        if row < 0 or row >= len(self._entries):
            return None
        return self._entries[row]

    def _open_folder(self):
        try:
            os.makedirs(self.store.root, exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.store.root))

    def _copy_selected(self):
        e = self._current_entry()
        if not e or e.get("kind") != "text":
            return
        text = str(e.get("text", ""))
        if text:
            # 先通知主窗口抑制本次剪贴板同步，再写入 Windows 剪贴板，避免互传文字进入 Mac / iPhone 剪贴板
            self.copyStarted.emit()
            QGuiApplication.clipboard().setText(text)
            self.hint_lbl.setText("已复制选中文字（仅 Windows 本机）")

    def _send_text(self):
        if not self._online:
            return
        text = self.input.toPlainText()
        if not text.strip():
            return
        self.sendText.emit(text)
        self.input.clear()

    def _pick_files(self):
        if not self._online:
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "选择要发送到 Mac 的文件", "", "所有文件 (*)")
        if paths:
            self.sendFiles.emit(paths)

    def _pick_dir(self):
        if not self._online:
            return
        d = QFileDialog.getExistingDirectory(self, "选择要发送到 Mac 的文件夹")
        if d:
            self.sendFiles.emit([d])
