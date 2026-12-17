"""GUI 冒烟测试（offscreen 平台）：驱动客户端连接本机被控端，验证界面、输入消息、剪贴板双向同步。
运行前提：被控端以 MCR_NO_PROMPT=1 MCR_AUTO_APPROVE=1 在本机运行；测试仅适用于 macOS 本机自测。
"""
import os, sys, time, subprocess, tempfile, shutil
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_LOGGING_RULES", "qt.qpa.fonts=false")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))

from PySide6.QtCore import QPoint, QPointF, Qt, QMimeData, QUrl, QBuffer, QIODevice, QEvent, QSettings
from PySide6.QtGui import QGuiApplication, QImage, QColor, QWheelEvent, QInputMethodEvent, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from mcr_ui import STYLE, MainWindow

HOST = os.environ.get("MCR_TEST_HOST", "127.0.0.1:47800")
SHOT_DIR = os.environ.get("MCR_TEST_SHOT_DIR", "/tmp")

# 隔离 QSettings：测试的开关（如剪贴板同步）不写入、也不读取用户正式设置
SETTINGS_INI = os.path.join(tempfile.mkdtemp(prefix="mcr_smoke_settings_"), "settings.ini")

app = QApplication(sys.argv)
app.setOrganizationName("MCodeRemoteTest")
app.setApplicationName("client")
app.setStyleSheet(STYLE)
font = app.font(); font.setFamilies(["PingFang SC", "Microsoft YaHei UI"]); app.setFont(font)

def pump(ms):
    """处理 Qt 事件的同时真正释放 GIL（QTest.qWait 在 busy 循环里会饿死后台线程）。"""
    end = time.time() + ms / 1000.0
    while time.time() < end:
        time.sleep(0.01)
        app.processEvents()

win = MainWindow(QSettings(SETTINGS_INI, QSettings.Format.IniFormat))
win.resize(1280, 820)
win.show()
pump(200)
win.grab().save(os.path.join(SHOT_DIR, "mcr_ui_idle.png"))

def wait_until(pred, timeout=6.0, msg=""):
    end = time.time() + timeout
    while time.time() < end:
        if pred(): return True
        pump(30)
    raise AssertionError("timeout waiting: " + msg)

def osa(script):
    return subprocess.run(["osascript", "-e", script], capture_output=True, text=True)

def mac_clipboard_info():
    return osa("clipboard info").stdout.strip()

failures = []
def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(extra)) if extra and not cond else ""))
    if not cond: failures.append(name)

# ---- connect ----
win.addr_edit.setText(HOST)
win._toggle_connect()
wait_until(lambda: win.connected, 8, "connected")
check("连接成功", win.connected and win.keys is not None)
wait_until(lambda: win.current_frame() is not None, 6, "first frame")
pump(600)
win.grab().save(os.path.join(SHOT_DIR, "mcr_ui_connected.png"))
check("界面已显示远端画面", win.current_frame() is not None)
check("状态栏有帧率统计", "fps" in win.stats_lbl.text() or "静止" in win.stats_lbl.text(), win.stats_lbl.text())

# ---- input message capture ----
captured = []
orig_send = win.control.send
def spy(obj):
    captured.append(obj)
    return orig_send(obj)
win.control.send = spy

video = win.video
video.setFocus()
pump(50)
center = QPoint(video.width() // 2, video.height() // 2)

QTest.mouseMove(video, center)
pump(30)
check("鼠标移动发送 mm 归一化坐标", any(m.get("t") == "mm" for m in captured), captured[-3:])

captured.clear()
QTest.mouseClick(video, Qt.LeftButton, Qt.NoModifier, center)
pump(50)
mb = [m for m in captured if m.get("t") == "mb"]
check("左键单击产生 down/up", len(mb) == 2 and mb[0]["down"] is True and mb[1]["down"] is False and mb[0]["b"] == "l" and mb[0]["clicks"] == 1, mb)

captured.clear()
pump(600)  # 超过 0.5s 双击判定窗口后，两次快速点击应被识别为双击
QTest.mouseClick(video, Qt.LeftButton, Qt.NoModifier, center)
pump(60)
QTest.mouseClick(video, Qt.LeftButton, Qt.NoModifier, center)
pump(50)
mb = [m for m in captured if m.get("t") == "mb"]
check("双击第二下 clicks=2 且抬起也为 2", any(m["down"] and m["clicks"] == 2 for m in mb) and any((not m["down"]) and m["clicks"] == 2 for m in mb), mb)

captured.clear()
QTest.mouseClick(video, Qt.RightButton, Qt.NoModifier, center)
QTest.mouseClick(video, Qt.MiddleButton, Qt.NoModifier, center)
pump(50)
mb = [m for m in captured if m.get("t") == "mb"]
check("右键/中键事件", [m["b"] for m in mb if m["down"]] == ["r", "m"], mb)

captured.clear()
ev = QWheelEvent(QPointF(center), QPointF(video.mapToGlobal(center)), QPoint(0, 0), QPoint(0, 120), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
QApplication.sendEvent(video, ev)
pump(30)
sc = [m for m in captured if m.get("t") == "scroll"]
check("滚轮向前发送 dy=3 行", len(sc) == 1 and abs(sc[0]["dy"] - 3.0) < 1e-6 and sc[0]["px"] is False, sc)

captured.clear()
QTest.keyClick(video, Qt.Key_C, Qt.ControlModifier)
pump(40)
keys = [m for m in captured if m.get("t") == "key"]
check("Ctrl+C 发送 key C + mods=[ctrl]", len(keys) == 2 and keys[0]["key"] == int(Qt.Key_C) and "ctrl" in keys[0]["mods"] and keys[0]["action"] == "down" and keys[1]["action"] == "up", keys)

captured.clear()
ime = QInputMethodEvent()
ime.setCommitString("你好，远程")
QApplication.sendEvent(video, ime)
pump(30)
tx = [m for m in captured if m.get("t") == "text"]
check("输入法提交文字发送 text", len(tx) == 1 and tx[0]["text"] == "你好，远程", tx)

# ---- Tab / Shift+Tab 必须发给远端，不能被本地焦点切换吞掉 ----
captured.clear()
video.setFocus()
pump(40)
QTest.keyClick(video, Qt.Key_Tab)
pump(40)
tk = [m for m in captured if m.get("t") == "key"]
check("Tab 发送给远端且焦点留在画面", len(tk) == 2 and tk[0]["key"] == int(Qt.Key_Tab) and tk[0]["action"] == "down" and tk[1]["action"] == "up" and video.hasFocus(), (tk, video.hasFocus()))
captured.clear()
QTest.keyClick(video, Qt.Key_Backtab, Qt.ShiftModifier)
pump(40)
tk = [m for m in captured if m.get("t") == "key"]
check("Shift+Tab 发送给远端且焦点留在画面", len(tk) == 2 and tk[0]["key"] == int(Qt.Key_Backtab) and "shift" in tk[0]["mods"] and video.hasFocus(), (tk, video.hasFocus()))

# ---- fullscreen overlay & F11 ----
captured.clear()
video.setFocus()
pump(40)
QTest.keyClick(video, Qt.Key_F11)
pump(120)
ov = win._fs_overlay
check("F11 进入全屏并隐藏工具栏/状态栏", win.isFullScreen() and not win._toolbar.isVisible() and not win.statusBar().isVisible())
check("全屏时右上角悬浮层可见", ov.isVisible() and ov.parent() is video, (ov.isVisible(), ov.parent()))
geom = ov.geometry()
check("悬浮层位于右上角", 0 < geom.y() <= 24 and abs(video.width() - geom.x() - ov.width() - 16) <= 2, (geom, video.width()))
check("F11 不转发给远端", not any(m.get("t") == "key" for m in captured), captured)

# 悬浮层自动隐藏；鼠标划过右上角热区才重新出现
pump(2800)
check("全屏悬浮层自动隐藏", not ov.isVisible())
QTest.mouseMove(video, QPoint(video.width() - 80, 30))
pump(120)
check("鼠标划过右上角热区显示悬浮层", ov.isVisible())
QTest.mouseMove(video, QPoint(200, 300))
pump(950)
check("鼠标移开后悬浮层再次自动隐藏", not ov.isVisible())

QTest.keyClick(video, Qt.Key_F11)
pump(120)
check("再按 F11 退出全屏并隐藏悬浮层", (not win.isFullScreen()) and (not ov.isVisible()))
check("退出全屏恢复工具栏/状态栏", win._toolbar.isVisible() and win.statusBar().isVisible())
win.toggle_fullscreen()
pump(120)
QTest.mouseClick(ov.findChild(QPushButton, "fsExit"), Qt.LeftButton)
pump(120)
check("点击悬浮层「退出全屏」可退出", (not win.isFullScreen()) and (not ov.isVisible()))
pump(500)

# ---- local clipboard -> Mac ----
cb = QGuiApplication.clipboard()
captured.clear()
cb.setText("客户端→Mac 文字测试 123")
pump(200)
check("本地复制文字发往 Mac", any(m.get("t") == "clipboard" and m.get("kind") == "text" for m in captured), captured)
pump(300)
check("Mac 剪贴板收到文字", subprocess.run(["pbpaste"], capture_output=True, text=True).stdout == "客户端→Mac 文字测试 123", subprocess.run(["pbpaste"], capture_output=True, text=True).stdout)

# image upload
img = QImage(240, 150, QImage.Format_RGB32)
img.fill(QColor(220, 60, 40))
cb.setImage(img)
wait_until(lambda: "PNGf" in mac_clipboard_info(), 5, "Mac clipboard PNG")
check("本地复制图片 → Mac 剪贴板收到图片", "PNGf" in mac_clipboard_info(), mac_clipboard_info()[:120])

# file upload
tmpdir = tempfile.mkdtemp(prefix="mcr_smoke_")
fp = os.path.join(tmpdir, "smoke上传.txt")
with open(fp, "w", encoding="utf-8") as fh:
    fh.write("来自 Windows 的剪贴板文件")
mime = QMimeData(); mime.setUrls([QUrl.fromLocalFile(fp)])
captured.clear()
cb.setMimeData(mime)
wait_until(lambda: "furl" in mac_clipboard_info(), 6, "Mac clipboard furl")
check("本地复制文件 → Mac 剪贴板收到文件 URL", "furl" in mac_clipboard_info(), mac_clipboard_info()[:120])
pump(300)

# ---- Mac clipboard -> local ----
osa('set the clipboard to "Mac→Windows 文字测试 ✓"')
wait_until(lambda: cb.text() == "Mac→Windows 文字测试 ✓", 5, "local clipboard text from Mac")
check("Mac 复制文字 → 本地剪贴板收到", cb.text() == "Mac→Windows 文字测试 ✓", cb.text())

# Mac image -> local
src_png = os.path.join(tmpdir, "mac_src.png")
img2 = QImage(300, 180, QImage.Format_RGB32); img2.fill(QColor(40, 160, 90)); img2.save(src_png, "PNG")
osa(f'set the clipboard to (read (POSIX file "{src_png}") as «class PNGf»)')
wait_until(lambda: not cb.image().isNull() and cb.image().width() == 300, 6, "local clipboard image from Mac")
check("Mac 复制图片 → 本地剪贴板收到", (not cb.image().isNull()) and cb.image().width() == 300, (cb.image().width(), cb.image().height()))

# Mac files -> local
fdir = os.path.join(tmpdir, "mac文件夹")
os.makedirs(os.path.join(fdir, "sub"), exist_ok=True)
with open(os.path.join(fdir, "说明.txt"), "w", encoding="utf-8") as fh: fh.write("Mac→Windows 文件")
with open(os.path.join(fdir, "sub", "bin.dat"), "wb") as fh: fh.write(os.urandom(400 * 1024))
osa(f'set the clipboard to (POSIX file "{fdir}")')
def local_has_mac_folder():
    md = cb.mimeData()
    if md is None or not md.hasUrls(): return False
    for u in md.urls():
        p = u.toLocalFile()
        if os.path.isfile(os.path.join(p, "说明.txt")) and os.path.isfile(os.path.join(p, "sub", "bin.dat")):
            return True
    return False
wait_until(local_has_mac_folder, 8, "local clipboard files from Mac")
check("Mac 复制文件夹 → 本地剪贴板收到并落盘", local_has_mac_folder())
for u in cb.mimeData().urls():
    p = u.toLocalFile()
    if os.path.isdir(p):
        check("文件内容一致", open(os.path.join(p, "说明.txt"), encoding="utf-8").read() == "Mac→Windows 文件" and os.path.getsize(os.path.join(p, "sub", "bin.dat")) == 400 * 1024)

# final screenshot with remote frame
pump(300)
fr = win.current_frame()
if fr is not None:
    print("final frame:", fr.size(), "px(100,100):", fr.pixelColor(100, 100).name(), "px(1024,429):", fr.pixelColor(1024, 429).name())
win.grab().save(os.path.join(SHOT_DIR, "mcr_ui_final.png"))

win._toggle_connect()
pump(400)
check("断开连接", not win.connected)
win.close()
shutil.rmtree(tmpdir, ignore_errors=True)
print("\nRESULT:", "ALL PASS" if not failures else f"{len(failures)} FAILED: {failures}")
sys.stdout.flush()
os._exit(1 if failures else 0)
