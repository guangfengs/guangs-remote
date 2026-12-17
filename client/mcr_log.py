"""guang's 远程 — 滚动日志文件（排障用）。"""
import logging
import logging.handlers
import os
import sys
import threading


def log_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    d = os.path.join(base, "MCodeRemote", "logs")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        d = os.path.join(os.path.expanduser("~"), ".mcode-remote-logs")
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass
    return d


def init_logging(level=logging.INFO) -> str:
    """初始化滚动日志（最大 2MB × 3 份），返回日志文件路径。"""
    path = os.path.join(log_dir(), "client.log")
    root = logging.getLogger()
    if root.handlers:
        return path
    root.setLevel(level)
    try:
        fh = logging.handlers.RotatingFileHandler(path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(fh)
    except OSError:
        pass

    def excepthook(exc_type, exc, tb):
        root.error("未捕获异常", exc_info=(exc_type, exc, tb))
        if sys.__excepthook__:
            sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = excepthook

    def thread_excepthook(args):
        if args.exc_value is not None:
            root.error("线程 %s 未捕获异常", getattr(args.thread, "name", "?"), exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    threading.excepthook = thread_excepthook
    return path
