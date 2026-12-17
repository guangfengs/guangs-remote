"""guang's 远程 — 键位映射设置（Windows 客户端）。

映射在 Mac 被控端生效：修饰键可改映射到 Command / Control / Option / Shift / 不映射，
单键映射可把 Windows 上的某个按键当作另一个按键发送。配置保存在客户端 QSettings，
连接时随握手发送给被控端，并在修改后实时下发。
"""
import json

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
)

DEFAULT_MODS = {"ctrl": "cmd", "alt": "opt", "meta": "ctrl"}
MOD_CHOICES = [
    ("Command (⌘)", "cmd"),
    ("Control (⌃)", "ctrl"),
    ("Option (⌥)", "opt"),
    ("Shift (⇧)", "shift"),
    ("不映射", "none"),
]
MODIFIER_KEYS = {
    Qt.Key.Key_Shift,
    Qt.Key.Key_Control,
    Qt.Key.Key_Meta,
    Qt.Key.Key_Alt,
    Qt.Key.Key_AltGr,
    Qt.Key.Key_Super_L,
    Qt.Key.Key_Super_R,
    Qt.Key.Key_Mode_switch,
}


def default_keymap():
    return {"mods": dict(DEFAULT_MODS), "keys": {}}


def normalize_keymap(raw):
    """把设置里的 JSON / dict 规整为合法键位配置；非法项丢弃。"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else None
        except ValueError:
            raw = None
    mods = dict(DEFAULT_MODS)
    keys = {}
    if isinstance(raw, dict):
        m = raw.get("mods")
        if isinstance(m, dict):
            for k in ("ctrl", "alt", "meta"):
                v = m.get(k)
                if v in ("cmd", "ctrl", "opt", "shift", "none"):
                    mods[k] = v
        kv = raw.get("keys")
        if isinstance(kv, dict):
            for src, dst in kv.items():
                try:
                    s = int(src)
                    d = int(dst)
                except (TypeError, ValueError):
                    continue
                if s > 0 and d > 0 and s != d:
                    keys[str(s)] = d
    return {"mods": mods, "keys": keys}


def load_keymap(settings):
    try:
        return normalize_keymap(settings.value("keymap", "", type=str))
    except Exception:  # noqa: BLE001
        return default_keymap()


def save_keymap(settings, keymap):
    km = normalize_keymap(keymap)
    settings.setValue("keymap", json.dumps(km, ensure_ascii=False, separators=(",", ":")))
    return km


def key_label(qt_key):
    if not qt_key:
        return "点击后按键…"
    try:
        text = QKeySequence(int(qt_key)).toString(QKeySequence.SequenceFormat.NativeText)
    except Exception:  # noqa: BLE001
        text = ""
    return text or f"Key {int(qt_key)}"


class KeyCaptureButton(QPushButton):
    """点击后按下任意非修饰键即可捕获键值。"""

    captured = Signal(int)

    def __init__(self, placeholder="点击后按键…", parent=None):
        super().__init__(placeholder, parent)
        self._key = None
        self._capturing = False
        self._placeholder = placeholder
        self.setAutoDefault(False)
        self.setDefault(False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip("点击后按下要设置的按键")
        self.clicked.connect(self._begin_capture)

    def _begin_capture(self):
        self._capturing = True
        self.setText("请按键…")
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def key(self):
        return self._key

    def set_key(self, key):
        try:
            self._key = int(key) if key is not None else None
        except (TypeError, ValueError):
            self._key = None
        self._capturing = False
        self.setText(key_label(self._key) if self._key else self._placeholder)

    def keyPressEvent(self, ev):
        if not self._capturing:
            super().keyPressEvent(ev)
            return
        k = ev.key()
        if k in MODIFIER_KEYS:
            ev.accept()
            return
        val = int(k.value) if hasattr(k, "value") else int(k)
        if val <= 0:
            ev.accept()
            return
        self._key = val
        self._capturing = False
        self.setText(key_label(val))
        self.captured.emit(val)
        ev.accept()

    def focusOutEvent(self, ev):
        if self._capturing:
            self._capturing = False
            self.setText(key_label(self._key) if self._key else self._placeholder)
        super().focusOutEvent(ev)


class KeymapDialog(QDialog):
    def __init__(self, keymap=None, parent=None):
        super().__init__(parent)
        self._result = normalize_keymap(keymap)
        self.setWindowTitle("键位设置 · guang's 远程")
        self.resize(640, 500)
        self.setMinimumSize(560, 420)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 12)
        root.setSpacing(10)

        tip = QLabel(
            "修饰键映射决定 Windows 的 Ctrl / Alt / Win 在 Mac 上对应哪个修饰键；"
            "单键映射把左边按下的键当作右边选中的 Mac 按键发送。F11 保留给全屏切换。"
        )
        tip.setWordWrap(True)
        tip.setObjectName("keymapTip")
        root.addWidget(tip)

        mod_box = QGroupBox("修饰键映射")
        grid = QGridLayout(mod_box)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        grid.addWidget(QLabel("Windows 按键"), 0, 0)
        grid.addWidget(QLabel("在 Mac 上映射为"), 0, 1)
        self.mod_combos = {}
        rows = [("Windows Ctrl", "ctrl"), ("Windows Alt", "alt"), ("Windows Win", "meta")]
        for r, (label, key) in enumerate(rows, start=1):
            grid.addWidget(QLabel(label), r, 0)
            combo = QComboBox()
            for text, val in MOD_CHOICES:
                combo.addItem(text, val)
            idx = combo.findData(self._result["mods"].get(key, DEFAULT_MODS[key]))
            combo.setCurrentIndex(max(0, idx))
            self.mod_combos[key] = combo
            grid.addWidget(combo, r, 1)
        grid.setColumnStretch(1, 1)
        root.addWidget(mod_box)

        key_box = QGroupBox("单键映射（可选）")
        kb = QVBoxLayout(key_box)
        kb.setSpacing(6)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Windows 按键", "映射为 Mac 按键", ""])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        kb.addWidget(self.table, 1)
        self.add_btn = QPushButton("＋ 添加单键映射")
        self.add_btn.clicked.connect(lambda: self.add_row())
        kb.addWidget(self.add_btn, 0, Qt.AlignmentFlag.AlignLeft)
        root.addWidget(key_box, 1)

        for src, dst in sorted(self._result["keys"].items(), key=lambda kv: int(kv[0])):
            self.add_row(int(src), int(dst))

        bottom = QHBoxLayout()
        reset = QPushButton("恢复默认")
        reset.clicked.connect(self._reset)
        bottom.addWidget(reset)
        bottom.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        bottom.addWidget(cancel)
        ok = QPushButton("保存")
        ok.setObjectName("primary")
        ok.setDefault(True)
        ok.clicked.connect(self._save)
        bottom.addWidget(ok)
        root.addLayout(bottom)

        self.setStyleSheet(
            "QGroupBox { border: 1px solid #333a45; border-radius: 8px; margin-top: 10px; padding: 10px 8px 8px 8px; }"
            "QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #c9d1d9; }"
            "QLabel#keymapTip { color: #9aa4b2; }"
            "QTableWidget { background: #0f1115; border: 1px solid #333a45; border-radius: 6px; color: #e8eaed; gridline-color: #262c35; }"
            "QHeaderView::section { background: #1c1f25; color: #c9d1d9; border: none; border-bottom: 1px solid #333a45; padding: 5px 6px; }"
        )

    def add_row(self, src=None, dst=None):
        row = self.table.rowCount()
        self.table.insertRow(row)
        sb = KeyCaptureButton()
        if src:
            sb.set_key(src)
        tb = KeyCaptureButton()
        if dst:
            tb.set_key(dst)
        self.table.setCellWidget(row, 0, sb)
        self.table.setCellWidget(row, 1, tb)
        db = QPushButton("删除")
        db.setAutoDefault(False)
        db.clicked.connect(lambda _=False, btn=db: self._remove_row_button(btn))
        self.table.setCellWidget(row, 2, db)
        self.table.setRowHeight(row, 38)
        return row

    def _remove_row_button(self, btn):
        for r in range(self.table.rowCount()):
            if self.table.cellWidget(r, 2) is btn:
                self.table.removeRow(r)
                return

    def _reset(self):
        for key, combo in self.mod_combos.items():
            idx = combo.findData(DEFAULT_MODS[key])
            combo.setCurrentIndex(max(0, idx))
        self.table.setRowCount(0)

    def keymap(self):
        mods = {k: (combo.currentData() or DEFAULT_MODS[k]) for k, combo in self.mod_combos.items()}
        keys = {}
        for r in range(self.table.rowCount()):
            sb = self.table.cellWidget(r, 0)
            tb = self.table.cellWidget(r, 1)
            if isinstance(sb, KeyCaptureButton) and isinstance(tb, KeyCaptureButton):
                src, dst = sb.key(), tb.key()
                if src and dst and src != dst:
                    keys[str(src)] = dst
        return normalize_keymap({"mods": mods, "keys": keys})

    def _save(self):
        self._result = self.keymap()
        self.accept()

    def result_keymap(self):
        return self._result
