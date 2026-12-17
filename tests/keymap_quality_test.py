"""键位映射设置、画质档位（含帧率）与客户端渲染优化的隔离测试。

运行：MCR_TEST_PORT=47960 MCR_TEST_DATA_DIR=/tmp/mcr_keymap_quality_test client/.venv/bin/python tests/keymap_quality_test.py
"""
import json
import os
import signal
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_LOGGING_RULES", "qt.qpa.fonts=false")

PORT = int(os.environ.get("MCR_TEST_PORT", "47960"))
BASE_DATA = os.environ.get("MCR_TEST_DATA_DIR", "/tmp/mcr_keymap_quality_test")
HOST_DATA = os.path.join(BASE_DATA, "host")
CLIENT_DATA = os.path.join(BASE_DATA, "client")
LOG = os.environ.get("MCR_TEST_HOST_LOG", f"/tmp/mcr_keymap_quality_{PORT}.log")
HOST_BIN = os.environ.get("MCR_HOST_BIN", os.path.join(ROOT, "host", "build", "MCodeRemoteHost.app", "Contents", "MacOS", "MCodeRemoteHost"))
SHOT_DIR = os.environ.get("MCR_TEST_SHOT_DIR", "/tmp/mcr_shots")
os.environ["MCR_DATA_DIR"] = CLIENT_DATA

from PySide6.QtCore import QSettings, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from mcr_keymap import (  # noqa: E402
    DEFAULT_MODS, KeyCaptureButton, KeymapDialog, default_keymap, key_label,
    load_keymap, normalize_keymap, save_keymap,
)
from mcr_share_dialog import ShareDialog  # noqa: E402
from mcr_ui import STYLE, MainWindow  # noqa: E402
from mcr_workers import FrameStore  # noqa: E402

fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(extra)) if extra and not cond else ""))
    if not cond:
        fails.append(name)


def pump(app, ms):
    end = time.time() + ms / 1000.0
    while time.time() < end:
        time.sleep(0.01)
        app.processEvents()


def wait_until(pred, timeout=8.0, msg="", app=None):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if pred():
                return True
        except Exception:  # noqa: BLE001
            pass
        if app is not None:
            pump(app, 30)
        else:
            time.sleep(0.05)
    raise AssertionError("timeout: " + msg)


def log_text():
    try:
        return open(LOG, encoding="utf-8", errors="replace").read()
    except OSError:
        return ""


def start_host():
    subprocess.run(["rm", "-rf", BASE_DATA], check=False)
    try:
        os.remove(LOG)
    except OSError:
        pass
    os.makedirs(HOST_DATA, exist_ok=True)
    os.makedirs(CLIENT_DATA, exist_ok=True)
    env = os.environ.copy()
    for k in ("MCR_AUTO_APPROVE", "MCR_NO_PROMPT", "MCR_DEBUG", "MCR_LOG_FILE", "MCR_DATA_DIR", "MCR_PORT", "MCR_TEST_SHARE_HOOK"):
        env.pop(k, None)
    env.update({
        "MCR_PORT": str(PORT),
        "MCR_DATA_DIR": HOST_DATA,
        "MCR_DEBUG": "1",
        "MCR_LOG_FILE": LOG,
        "MCR_NO_PROMPT": "1",
        "MCR_AUTO_APPROVE": "1",
    })
    p = subprocess.Popen([HOST_BIN], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wait_until(lambda: "host started:" in log_text(), 10.0, "host started")
    time.sleep(1.0)
    return p


def stop_host(p):
    try:
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=5)
    except Exception:  # noqa: BLE001
        try:
            p.kill()
        except Exception:  # noqa: BLE001
            pass


def test_keymap_module(app):
    check("默认键位映射", normalize_keymap(None) == {"mods": dict(DEFAULT_MODS), "keys": {}})
    raw = {"mods": {"ctrl": "ctrl", "alt": "bad", "meta": "cmd"}, "keys": {"65": "66", "x": "y", "70": 70, "72": 73}}
    km = normalize_keymap(raw)
    check("非法修饰键回退默认、非法单键丢弃", km["mods"]["ctrl"] == "ctrl" and km["mods"]["alt"] == "opt" and km["mods"]["meta"] == "cmd" and km["keys"] == {"65": 66, "72": 73}, km)

    cap = KeyCaptureButton()
    cap.show()
    pump(app, 50)
    cap.click()
    pump(app, 30)
    QTest.keyClick(cap, Qt.Key.Key_F2)
    pump(app, 30)
    check("按键捕获按钮记录非修饰键", cap.key() == int(Qt.Key.Key_F2.value), (cap.key(), key_label(cap.key())))
    cap.close()

    dlg = KeymapDialog({"mods": {"ctrl": "ctrl", "alt": "opt", "meta": "cmd"}, "keys": {"65": 66}})
    dlg.show()
    pump(app, 80)
    check("键位对话框读取已存映射", dlg.mod_combos["ctrl"].currentData() == "ctrl" and dlg.mod_combos["meta"].currentData() == "cmd" and dlg.table.rowCount() == 1)
    dlg.mod_combos["ctrl"].setCurrentIndex(dlg.mod_combos["ctrl"].findData("cmd"))
    dlg.add_row(int(Qt.Key.Key_F13.value), int(Qt.Key.Key_F14.value))
    pump(app, 30)
    out = dlg.keymap()
    check("键位对话框导出映射", out["mods"]["ctrl"] == "cmd" and out["keys"].get(str(int(Qt.Key.Key_F13.value))) == int(Qt.Key.Key_F14.value) and out["keys"].get("65") == 66, out)
    dlg.resize(640, 500)
    pump(app, 60)
    dlg.grab().save(os.path.join(SHOT_DIR, "keymap_dialog.png"))
    dlg._reset()
    check("恢复默认键位", dlg.keymap() == {"mods": dict(DEFAULT_MODS), "keys": {}})
    dlg.close()

    # 用独立的 ini 文件验证读写，不碰真实用户设置
    ini = os.path.join(BASE_DATA, "test_settings.ini")
    st = QSettings(ini, QSettings.Format.IniFormat)
    saved = save_keymap(st, {"mods": {"ctrl": "ctrl", "alt": "opt", "meta": "shift"}, "keys": {"65": 66}})
    st.sync()
    loaded = load_keymap(QSettings(ini, QSettings.Format.IniFormat))
    check("键位映射保存后重新加载一致", saved == loaded and loaded["mods"]["ctrl"] == "ctrl" and loaded["keys"] == {"65": 66}, loaded)


def main():
    os.makedirs(SHOT_DIR, exist_ok=True)
    os.makedirs(CLIENT_DATA, exist_ok=True)
    host = start_host()
    app = QApplication(sys.argv)
    app.setOrganizationName("MCodeRemoteTest")
    app.setApplicationName("client")
    app.setStyleSheet(STYLE)
    win = MainWindow(QSettings(os.path.join(CLIENT_DATA, "settings.ini"), QSettings.Format.IniFormat))
    orig_settings = {}
    for k in ("quality", "keymap", "address", "invert_scroll", "audio_enabled", "mic_enabled", "clip_enabled"):
        orig_settings[k] = win.settings.value(k)
    try:
        test_keymap_module(app)

        # ---- 客户端键位映射 & 低画质连接 ----
        win.resize(1280, 820)
        win.show()
        pump(app, 200)
        win.grab().save(os.path.join(SHOT_DIR, "main_keymap_quality.png"))
        check("工具栏存在键位设置按钮", hasattr(win, "keymap_btn") and "键位" in win.keymap_btn.text())
        check("6 档画质可选且未连接也可设置", win.quality_combo.count() == 6 and win.quality_combo.isEnabled())

        custom_km = {"mods": {"ctrl": "ctrl", "alt": "opt", "meta": "cmd"}, "keys": {str(int(Qt.Key.Key_A.value)): int(Qt.Key.Key_B.value)}}
        win.keymap = normalize_keymap(custom_km)
        idx_low = win.quality_combo.findData("low")
        check("存在省流画质档", idx_low >= 0)
        win.quality_combo.setCurrentIndex(idx_low)
        pump(app, 60)
        check("选择画质后立即保存", win.settings.value("quality", "", type=str) == "low")

        win.addr_edit.setText(f"127.0.0.1:{PORT}")
        win._toggle_connect()
        wait_until(lambda: win.connected, 10.0, "connected", app)
        pump(app, 250)
        win.grab().save(os.path.join(SHOT_DIR, "main_connected_low.png"))
        v = win.welcome.get("video", {})
        check("低画质握手限制分辨率≤960", max(int(v.get("w", 0)), int(v.get("h", 0))) <= 960 and int(v.get("w", 0)) > 0, v)
        check("低画质握手帧率为 15", int(v.get("fps", 0)) == 15, v)
        check("画质提示显示当前传输规格", "当前传输" in win.quality_combo.toolTip() and "15fps" in win.quality_combo.toolTip(), win.quality_combo.toolTip())
        check("hello 携带键位映射并被被控端接收", "keymap applied from hello" in log_text())
        wait_until(lambda: win.current_frame() is not None, 12.0, "first frame low", app)
        fr = win.current_frame()
        check("低画质首帧分辨率与协商一致", fr is not None and fr.width() == int(v.get("w", -1)) and fr.height() == int(v.get("h", -1)), (fr.size() if fr is not None else None, v))

        # ---- 画质切换：帧率与最大边随档位变化，并都能收到新的视频帧 ----
        for key, want_fps in (("smooth", 20), ("balanced", 30), ("hd", 30), ("low", 15)):
            idx = win.quality_combo.findData(key)
            check(f"画质档位 {key} 存在", idx >= 0)
            win.quality_combo.setCurrentIndex(idx)
            wait_until(lambda: f"{want_fps}fps" in win._video_desc, 8.0, f"video config {key} fps={want_fps}", app)
            check(f"切换画质到 {key} 后实际传输 {want_fps}fps", f"{want_fps}fps" in win._video_desc, win._video_desc)
            wait_until(
                lambda: win.current_frame() is not None and f"{win.current_frame().width()}×{win.current_frame().height()} @ {want_fps}fps" == win._video_desc,
                12.0,
                f"frame after switch {key} ({win._video_desc})",
                app,
            )
            check(f"切换画质到 {key} 后新视频流首帧正常", win.current_frame() is not None and f"{win.current_frame().width()}×{win.current_frame().height()} @ {want_fps}fps" == win._video_desc, (win._video_desc, win.current_frame().size() if win.current_frame() is not None else None))
        # 均衡与高清在小窗口下都是 30fps 且按窗口缩小后参数相同，被控端会跳过重启，不再打印 q=hd
        lt = log_text()
        check("被控端日志记录多次画质切换", "q=smooth" in lt and "q=balanced" in lt and "q=low" in lt, lt[-400:])

        # ---- 窗口隐藏 / 最小化时暂停解码，恢复后继续 ----
        win.hide()
        pump(app, 180)
        check("隐藏窗口后暂停视频解码线程", win._video_worker is None and win._video_suspended)
        win.show()
        pump(app, 120)
        wait_until(lambda: (not win._video_suspended) and win._video_worker is not None and win.current_frame() is not None, 12.0, "video resume after show", app)
        check("恢复窗口后视频自动恢复", (not win._video_suspended) and win.current_frame() is not None)

        # ---- 运行中更新键位 ----
        new_km = {"mods": {"ctrl": "cmd", "alt": "opt", "meta": "cmd"}, "keys": {str(int(Qt.Key.Key_C.value)): int(Qt.Key.Key_D.value)}}
        win.control.send({"t": "keymap", "keymap": new_km})
        wait_until(lambda: "keymap updated" in log_text(), 5.0, "keymap updated log", app)
        check("连接中修改键位实时下发", "keymap updated" in log_text())

        # ---- 互传复制不触发剪贴板同步 ----
        class FakeStore:
            root = "/tmp"
            def snapshot(self):
                return []
        dlg = ShareDialog(win, FakeStore())
        dlg.copyStarted.connect(win._on_share_copy_started)
        before = win._suppress_clip_until
        dlg.copyStarted.emit()
        check("互传复制先抑制剪贴板同步", win._suppress_clip_until > before and win._suppress_clip_until > time.monotonic())
        dlg.close()

        # ---- 帧通知合并修复 ----
        fs = FrameStore(4, 4)
        q = QImage(4, 4, QImage.Format.Format_ARGB32)
        q.fill(QColor("red"))
        first = fs.set_frame(q, None)
        second = fs.set_frame(q, None)
        win.store = fs
        win._on_frame_ready()
        third = fs.set_frame(q, None)
        check("帧通知在整窗重绘时被消费，后续新帧可继续通知", first is True and second is False and third is True, (first, second, third))

        win._toggle_connect()
        pump(app, 300)
        check("断开连接", not win.connected)
    finally:
        try:
            if win.connected:
                win._toggle_connect()
                pump(app, 200)
        except Exception:  # noqa: BLE001
            pass
        try:
            win.shutdown()
        except Exception:  # noqa: BLE001
            pass
        for k, val in orig_settings.items():
            if val is None:
                win.settings.remove(k)
            else:
                win.settings.setValue(k, val)
        win.settings.sync()
        stop_host(host)
    print("\nRESULT:", "ALL PASS" if not fails else f"{len(fails)} FAILED: {fails}")
    sys.stdout.flush()
    os._exit(1 if fails else 0)


if __name__ == "__main__":
    main()
