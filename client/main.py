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

# 已有实例在运行时本进程的退出码（run.bat 据此判断不是启动失败）
ALREADY_RUNNING_EXIT_CODE = 10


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


def activate_existing_window(win):
    """把已存在的主窗口带到前台（兼容最小化到托盘 / 被其他窗口遮挡的情况）。"""
    try:
        if not win.isVisible() or win.isMinimized():
            win._show_from_tray()
        else:
            win.raise_()
            win.activateWindow()
    except Exception:  # noqa: BLE001
        pass
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.SetForegroundWindow(int(win.winId()))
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

    # 单实例：exe / main.py 再次启动前先检查是否已有实例在运行；有则唤起已有窗口后直接退出
    from mcr_single_instance import SingleInstanceGuard

    guard = SingleInstanceGuard()
    if not guard.acquire():
        log.info("已有客户端实例在运行，本次启动直接退出")
        try:
            if sys.stdout:
                sys.stdout.flush()
            if sys.stderr:
                sys.stderr.flush()
            logging.shutdown()
        except Exception:  # noqa: BLE001
            pass
        # 专用退出码：让 run.bat 区分「已有实例，不重复运行」和真正的启动失败
        os._exit(ALREADY_RUNNING_EXIT_CODE)
    log.info("单实例锁已获取，作为主实例启动")

    win = MainWindow()

    def _on_second_launch():
        log.info("收到再次启动通知，显示已有窗口")
        activate_existing_window(win)

    guard.on_activate = _on_second_launch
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
    guard.close()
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
