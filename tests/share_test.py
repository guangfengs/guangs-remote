"""互传（文字 / 文件 / 文件夹，双向）端到端测试（隔离端口与数据目录）。

覆盖：
  - 客户端 → Mac：多行 Unicode 文字（按条独立保存为 txt）、同名文件重名保留、文件夹；
  - Mac → 客户端：文字（独立 txt）、文件、同名文件、文件夹；
  - 全程关闭剪贴板同步，确认互传独立于剪贴板；
  - 记录持久化（重新加载 ShareStore / 重读 history.json）；
  - 异常上传：不完整文件不落盘、路径穿越被拒绝、不留 .part 残留。
运行：MCR_TEST_PORT=47910 MCR_TEST_DATA_DIR=/tmp/mcr_share_test_data client/.venv/bin/python tests/share_test.py
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_LOGGING_RULES", "qt.qpa.fonts=false")

PORT = int(os.environ.get("MCR_TEST_PORT", "47910"))
BASE_DATA = os.environ.get("MCR_TEST_DATA_DIR", "/tmp/mcr_share_test_data")
HOST_DATA = os.path.join(BASE_DATA, "host")
CLIENT_DATA = os.path.join(BASE_DATA, "client")
LOG = os.environ.get("MCR_TEST_HOST_LOG", f"/tmp/mcr_share_test_{PORT}.log")
HOOK = os.environ.get("MCR_TEST_SHARE_HOOK", f"/tmp/mcr_share_hook_{PORT}.json")
HOST_BIN = os.environ.get("MCR_HOST_BIN", os.path.join(ROOT, "host", "build", "MCodeRemoteHost.app", "Contents", "MacOS", "MCodeRemoteHost"))
SHOT_DIR = os.environ.get("MCR_TEST_SHOT_DIR", "/tmp/mcr_shots")
os.environ["MCR_DATA_DIR"] = CLIENT_DATA

from PySide6.QtCore import QSettings, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from mcr_proto import open_control, finalize_welcome, FileChannel  # noqa: E402
from mcr_share import ShareStore  # noqa: E402
from mcr_ui import STYLE, MainWindow  # noqa: E402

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
    for path in (HOOK, HOOK + ".result"):
        try:
            os.remove(path)
        except OSError:
            pass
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
        "MCR_TEST_SHARE_HOOK": HOOK,
    })
    p = subprocess.Popen([HOST_BIN], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wait_until(lambda: "host started:" in log_text(), 8.0, "host started")
    time.sleep(1.2)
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


def host_history():
    try:
        with open(os.path.join(HOST_DATA, "share", "history.json"), encoding="utf-8") as fh:
            return json.load(fh).get("entries", [])
    except (OSError, ValueError):
        return []


def txt_files():
    d = os.path.join(HOST_DATA, "share", "texts")
    return sorted(os.listdir(d)) if os.path.isdir(d) else []


def read_text(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def hook_call(obj, timeout=6.0):
    for path in (HOOK + ".result",):
        try:
            os.remove(path)
        except OSError:
            pass
    with open(HOOK + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)
    os.replace(HOOK + ".tmp", HOOK)
    wait_until(lambda: os.path.exists(HOOK + ".result"), timeout, "hook result")
    with open(HOOK + ".result", encoding="utf-8") as fh:
        return json.load(fh)


def main():
    os.makedirs(SHOT_DIR, exist_ok=True)
    subprocess.run(["rm", "-rf", BASE_DATA], check=False)
    try:
        os.remove(LOG)
    except OSError:
        pass
    os.makedirs(HOST_DATA, exist_ok=True)
    os.makedirs(CLIENT_DATA, exist_ok=True)
    src_root = tempfile.mkdtemp(prefix="mcr_share_src_")

    host = start_host()
    app = QApplication(sys.argv)
    app.setOrganizationName("MCodeRemoteTest")
    app.setApplicationName("client")
    app.setStyleSheet(STYLE)
    win = MainWindow(QSettings(os.path.join(CLIENT_DATA, "settings.ini"), QSettings.Format.IniFormat))
    win.resize(1280, 820)
    win.show()
    pump(app, 250)

    try:
        # ---- 连接隔离测试被控端（autoApprove） ----
        win.addr_edit.setText(f"127.0.0.1:{PORT}")
        win._toggle_connect()
        wait_until(lambda: win.connected, 8.0, "connected", app)
        win.clip_chk.setChecked(False)
        check("剪贴板同步已关闭，开始验证互传独立工作", win.clip_chk.isChecked() is False)

        win._open_share_dialog()
        pump(app, 200)
        dlg = win.share_dialog
        check("打开互传窗口且显示在线", dlg is not None and dlg._online and "已连接" in dlg.status_lbl.text(), dlg.status_lbl.text() if dlg else "")

        # ---- 文字：客户端 → Mac，两条多行 Unicode 分别保存 ----
        text1 = "互传测试第一行 ✓\n第二行：你好，Mac 🚀"
        text2 = "第二条文字（单独保存）"
        dlg.input.setPlainText(text1)
        dlg.send_text_btn.click()
        wait_until(lambda: len(txt_files()) >= 1 and len(host_history()) >= 1, 8.0, "text1 saved on host", app)
        tfiles = txt_files()
        check("Mac 收到第 1 条文字并保存为独立 txt", len(tfiles) == 1 and read_text(os.path.join(HOST_DATA, "share", "texts", tfiles[0])) == text1, tfiles)
        wait_until(lambda: any(e.get("kind") == "text" and e.get("dir") == "out" and e.get("text") == text1 and e.get("status") == "delivered" for e in win.share_store.snapshot()), 6.0, "text1 delivered ack", app)
        check("客户端显示第 1 条文字已送达", True)

        dlg.input.setPlainText(text2)
        dlg.send_text_btn.click()
        wait_until(lambda: len(txt_files()) >= 2, 8.0, "text2 saved on host", app)
        tfiles = txt_files()
        contents = [read_text(os.path.join(HOST_DATA, "share", "texts", n)) for n in tfiles]
        check("两条文字各自成文件、内容不合并", len(tfiles) == 2 and text1 in contents and text2 in contents, tfiles)
        hents = host_history()
        check("Mac 历史记录含两条文字（in）", len([e for e in hents if e.get("kind") == "text" and e.get("dir") == "in"]) == 2)

        # ---- 文件：客户端 → Mac，同名不覆盖 ----
        a_dir = os.path.join(src_root, "a")
        b_dir = os.path.join(src_root, "b")
        os.makedirs(a_dir)
        os.makedirs(b_dir)
        fa = os.path.join(a_dir, "报告.txt")
        fb = os.path.join(b_dir, "报告.txt")
        with open(fa, "w", encoding="utf-8") as fh:
            fh.write("A版本")
        with open(fb, "w", encoding="utf-8") as fh:
            fh.write("B版本")
        win._on_send_share_files([fa])
        host_fa = os.path.join(HOST_DATA, "share", "files", "报告.txt")
        wait_until(lambda: os.path.exists(host_fa) and read_text(host_fa) == "A版本", 8.0, "file A on host", app)
        wait_until(lambda: any(e.get("kind") == "file" and e.get("dir") == "out" and "报告.txt" in (e.get("names") or []) and e.get("status") == "delivered" for e in win.share_store.snapshot()), 6.0, "file A delivered", app)
        check("客户端 → Mac 文件发送成功并收到确认", True)

        win._on_send_share_files([fb])
        host_fb = os.path.join(HOST_DATA, "share", "files", "报告 (1).txt")
        wait_until(lambda: os.path.exists(host_fb) and read_text(host_fb) == "B版本", 8.0, "duplicate file renamed on host", app)
        check("同名文件自动改名保留两份", read_text(host_fa) == "A版本" and read_text(host_fb) == "B版本", os.listdir(os.path.join(HOST_DATA, "share", "files")))

        # ---- 文件夹：客户端 → Mac ----
        folder_src = os.path.join(src_root, "资料夹")
        sub = os.path.join(folder_src, "子目录")
        os.makedirs(sub)
        with open(os.path.join(sub, "说明.txt"), "w", encoding="utf-8") as fh:
            fh.write("文件夹内容")
        win._on_send_share_files([folder_src])
        host_folder_file = os.path.join(HOST_DATA, "share", "files", "资料夹", "子目录", "说明.txt")
        wait_until(lambda: os.path.exists(host_folder_file) and read_text(host_folder_file) == "文件夹内容", 8.0, "folder on host", app)
        wait_until(lambda: any(e.get("kind") == "file" and e.get("dir") == "out" and "资料夹" in (e.get("names") or []) and e.get("status") == "delivered" for e in win.share_store.snapshot()), 6.0, "folder delivered", app)
        check("客户端 → Mac 文件夹发送成功", True)

        # ---- 文字：Mac → 客户端 ----
        mac_text = "来自 Mac 的文字\n第二行 ✓"
        r = hook_call({"op": "text", "text": mac_text})
        check("Mac 端发送文字接口成功", r.get("ok") is True, r)
        wait_until(lambda: any(e.get("kind") == "text" and e.get("dir") == "in" and e.get("text") == mac_text for e in win.share_store.snapshot()), 8.0, "mac text received on client", app)
        client_in_texts = [e for e in win.share_store.snapshot() if e.get("kind") == "text" and e.get("dir") == "in"]
        saved_ok = False
        if client_in_texts and client_in_texts[-1].get("path"):
            try:
                saved_ok = read_text(client_in_texts[-1]["path"]) == mac_text
            except OSError:
                saved_ok = False
        check("客户端收到 Mac 文字并按条保存为 txt", len(client_in_texts) == 1 and saved_ok, client_in_texts[-1] if client_in_texts else None)
        wait_until(lambda: any(e.get("kind") == "text" and e.get("dir") == "out" and e.get("text") == mac_text and e.get("status") == "delivered" for e in host_history()), 6.0, "host text delivered ack")

        # ---- 文件 / 文件夹：Mac → 客户端 ----
        mac_file = os.path.join(src_root, "Mac发来的.bin")
        payload = os.urandom(120 * 1024)
        with open(mac_file, "wb") as fh:
            fh.write(payload)
        r = hook_call({"op": "files", "paths": [mac_file]})
        check("Mac 端发送文件接口成功", r.get("ok") is True, r)
        dst1 = os.path.join(CLIENT_DATA, "share", "files", "Mac发来的.bin")
        wait_until(lambda: os.path.exists(dst1) and open(dst1, "rb").read() == payload, 10.0, "mac file on client", app)
        check("Mac → 客户端文件内容一致", True)
        wait_until(lambda: any(e.get("kind") == "file" and e.get("dir") == "out" and "Mac发来的.bin" in (e.get("names") or []) and e.get("status") == "delivered" for e in host_history()), 6.0, "host file delivered ack")

        r = hook_call({"op": "files", "paths": [mac_file]})
        dst2 = os.path.join(CLIENT_DATA, "share", "files", "Mac发来的 (1).bin")
        wait_until(lambda: os.path.exists(dst2) and open(dst2, "rb").read() == payload, 10.0, "duplicate mac file renamed on client", app)
        check("Mac → 客户端同名文件不覆盖", os.path.exists(dst1) and os.path.exists(dst2))

        mac_folder = os.path.join(src_root, "Mac文件夹")
        os.makedirs(mac_folder)
        with open(os.path.join(mac_folder, "里面.txt"), "w", encoding="utf-8") as fh:
            fh.write("Mac 文件夹内容")
        r = hook_call({"op": "files", "paths": [mac_folder]})
        dst_folder_file = os.path.join(CLIENT_DATA, "share", "files", "Mac文件夹", "里面.txt")
        wait_until(lambda: os.path.exists(dst_folder_file) and read_text(dst_folder_file) == "Mac 文件夹内容", 10.0, "mac folder on client", app)
        check("Mac → 客户端文件夹接收成功", True)

        # ---- 历史与文件持久化（重新加载） ----
        before = win.share_store.snapshot()
        reloaded = ShareStore()
        after = reloaded.snapshot()
        check("重启加载后互传记录保留", len(after) == len(before) and len(after) >= 8, (len(before), len(after)))
        check("文字文件仍保留在磁盘", all(os.path.exists(e.get("path", "")) for e in after if e.get("kind") == "text" and e.get("dir") == "in" and e.get("path")), [e.get("path") for e in after if e.get("path")][:3])

        # ---- 截图 ----
        dlg.refresh()
        pump(app, 300)
        dlg.grab().save(os.path.join(SHOT_DIR, "share_dialog.png"))
        win.grab().save(os.path.join(SHOT_DIR, "main_with_share_btn.png"))
        r = hook_call({"op": "open_share"})
        time.sleep(0.4)
        mac_shot = os.path.join(SHOT_DIR, "mac_share_window.png")
        r = hook_call({"op": "snapshot_share", "path": mac_shot})
        wait_until(lambda: os.path.exists(mac_shot), 4.0, "mac share window snapshot")
        check("Mac 互传窗口已生成截图", os.path.exists(mac_shot) and os.path.getsize(mac_shot) > 1000)
        check("历史中已包含双向互传记录", any(e.get("dir") == "in" for e in after) and any(e.get("dir") == "out" for e in after))

        win._toggle_connect()
        pump(app, 500)
        check("断开连接", not win.connected)
    finally:
        win.shutdown()

    # ---- 异常上传：不完整文件 / 路径穿越 ----
    try:
        ch, info = open_control("127.0.0.1", PORT, "异常测试", device_id="", quality="native")
        msg = ch.recv_json()
        assert msg.get("t") == "welcome" and msg.get("ok"), msg
        keys, _ = finalize_welcome(msg, info)
        fc = FileChannel("127.0.0.1", PORT + 2, keys["file_auth_key"], keys["c2f_key"], keys["h2f_key"])

        def upload_ack_of():
            while True:
                typ, payload = fc.recv_message()
                if typ == "J" and payload.get("op") == "upload_ack":
                    return payload

        fc.send_json({"op": "upload_begin", "kind": "share", "id": "bad1"})
        fc.send_json({"op": "entry", "path": "坏文件.txt", "size": 100})
        fc.send_data(b"short")
        fc.send_json({"op": "entry_end"})
        fc.send_json({"op": "upload_end"})
        ack = upload_ack_of()
        check("不完整文件被拒绝（大小校验）", ack.get("ok") is False and "不完整" in str(ack.get("msg")), ack)
        files_dir = os.path.join(HOST_DATA, "share", "files")
        leftover = [n for n in os.listdir(files_dir) if n.startswith(".part-")]
        check("不完整文件不落盘且无 .part 残留", not os.path.exists(os.path.join(files_dir, "坏文件.txt")) and not leftover, leftover)

        fc.send_json({"op": "upload_begin", "kind": "share", "id": "bad2"})
        fc.send_json({"op": "entry", "path": "../逃逸.txt", "size": 3})
        fc.send_data(b"abc")
        fc.send_json({"op": "entry_end"})
        fc.send_json({"op": "upload_end"})
        ack2 = upload_ack_of()
        check("路径穿越文件名被拒绝", ack2.get("ok") is False and "非法" in str(ack2.get("msg")), ack2)
        escaped = os.path.exists(os.path.join(HOST_DATA, "逃逸.txt")) or os.path.exists(os.path.join(HOST_DATA, "share", "逃逸.txt"))
        check("没有文件被写到目标目录之外", not escaped)
        hist_ids = {e.get("id") for e in host_history()}
        check("失败传输不会写入历史", "bad1" not in hist_ids and "bad2" not in hist_ids)
        fc.close()
        ch.send_json({"t": "bye"})
        ch.close()
    except Exception as exc:  # noqa: BLE001
        check("异常上传协议测试", False, repr(exc))

    stop_host(host)
    shutil.rmtree(src_root, ignore_errors=True)
    print("\nRESULT:", "ALL PASS" if not fails else f"{len(fails)} FAILED: {fails}")
    sys.stdout.flush()
    os._exit(1 if fails else 0)


if __name__ == "__main__":
    main()
