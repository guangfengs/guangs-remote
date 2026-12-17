"""guang's 远程 — Windows 主控端入口。

用法: python main.py（或双击打包好的 MCodeRemote.exe）
开发/自动化测试环境变量（可选）:
  MCR_AUTOCONNECT  启动后自动连接的地址，如 127.0.0.1:47800
  MCR_TEST_SHOT    延时后把窗口截图保存到该路径
  MCR_TEST_SHOT_DELAY  截图延时秒数
  MCR_TEST_QUIT    延时后自动退出（秒）
"""
import logging
import os
import sys

log = logging.getLogger("mcr.main")


def apply_dark_title_bar(win):
    """Windows 10/11：把系统标题栏切到深色模式，与界面主题保持一致。"""
    if os.name != "nt":
        return
    try:
        import ctypes

        hwnd = int(win.winId())
        value = ctypes.c_int(1)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE：Win10 20H1+ 为 20，旧版为 19
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                break
    except Exception:  # noqa: BLE001
        pass


def main():
    from mcr_log import init_logging

    log_path = init_logging()
    log.info("client starting; log=%s python=%s frozen=%s", log_path, sys.version.split()[0], getattr(sys, "frozen", False))

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from mcr_ui import STYLE, MainWindow, app_icon

    app = QApplication(sys.argv)
    app.setOrganizationName("MCodeRemote")
    app.setApplicationName("client")
    app.setApplicationDisplayName("guang's 远程")
    app.setStyle("Fusion")  # 统一各平台控件基线，避免原生亮色控件混在深色界面里
    ic = app_icon()
    if not ic.isNull():
        app.setWindowIcon(ic)
    app.setStyleSheet(STYLE)
    font = app.font()
    font.setFamilies(["Microsoft YaHei UI", "PingFang SC", "Segoe UI", "Helvetica Neue"])
    # 字号统一由 STYLE 里的 px 控制（原先 setPointSize 会被 QSS 的 px 覆盖，实际字号偏小）
    app.setFont(font)

    win = MainWindow()
    win.show()
    apply_dark_title_bar(win)

    auto = os.environ.get("MCR_AUTOCONNECT", "").strip()
    if auto:
        win.addr_edit.setText(auto)
        QTimer.singleShot(500, win._toggle_connect)

    shot = os.environ.get("MCR_TEST_SHOT", "").strip()
    quit_after = float(os.environ.get("MCR_TEST_QUIT", "0") or 0)
    if shot:
        delay = float(os.environ.get("MCR_TEST_SHOT_DELAY", str(max(2.0, quit_after - 0.5) if quit_after else 3.0)))

        def do_shot():
            win.grab().save(shot)

        QTimer.singleShot(int(delay * 1000), do_shot)
    if quit_after > 0:
        QTimer.singleShot(int(quit_after * 1000), app.quit)

    rc = app.exec()
    # 关闭窗口触发 closeEvent 清理（发送 bye、停止解码/文件/控制线程）
    try:
        win.shutdown()
    except Exception:  # noqa: BLE001
        pass
    # PySide6 在进程正常退出、析构剪贴板 QMimeData 包装对象时会段错误（Qt/Shiboken 已知问题），
    # 用 os._exit 直接结束进程，避免退出瞬间触发系统的“意外退出”崩溃提示。
    try:
        if sys.stdout:
            sys.stdout.flush()
        if sys.stderr:
            sys.stderr.flush()
        logging.shutdown()
    except Exception:  # noqa: BLE001
        pass
    os._exit(rc)


if __name__ == "__main__":
    main()
