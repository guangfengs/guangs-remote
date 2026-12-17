"""guang's 远程 — 客户端单实例保护。

再次双击 exe / 运行 main.py 时：
1. 先用 QLockFile 判断是否已有实例在运行（同时通过 PID 检测清理崩溃残留的锁文件）；
2. 已有实例则通过本地套接字通知它把窗口带到前台（含托盘 / 最小化状态），本进程直接退出，
   不再启动第二个客户端（避免重复解码、重复占用视频/控制连接和托盘图标）。
"""
import getpass
import logging
import os

from PySide6.QtCore import QDir, QLockFile
from PySide6.QtNetwork import QLocalServer, QLocalSocket

log = logging.getLogger("mcr.single")


def _user_suffix() -> str:
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001
        user = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    safe = "".join(ch for ch in user if ch.isalnum()) or "user"
    return safe.lower()


class SingleInstanceGuard:
    """保证同一台电脑上只运行一个客户端实例。"""

    def __init__(self, on_activate=None):
        self.on_activate = on_activate
        suffix = _user_suffix()
        self._lock_path = os.path.join(QDir.tempPath(), f"guangs-remote-client-{suffix}.lock")
        self._server_name = f"guangs-remote-client-{suffix}"
        self._lock = None
        self._server = None

    def acquire(self) -> bool:
        """返回 True 表示本进程是唯一的主实例；False 表示已有实例在运行（已尝试唤起它）。"""
        lock = QLockFile(self._lock_path)
        # 只按进程是否存活判断锁是否失效，不按时间；默认 30 秒会让长时间运行的实例被误判过期
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            log.info("已有客户端实例在运行（锁文件 %s），本次启动不重复运行", self._lock_path)
            self._notify_existing()
            return False
        self._lock = lock
        self._start_server()
        return True

    def _notify_existing(self):
        """通知已运行的实例显示窗口；即使通知失败也绝不启动第二个实例。"""
        for _ in range(3):
            sock = QLocalSocket()
            sock.connectToServer(self._server_name)
            if sock.waitForConnected(300):
                try:
                    sock.write(b"show\n")
                    sock.flush()
                    sock.waitForBytesWritten(300)
                    sock.disconnectFromServer()
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    sock.abort()
                log.info("已通知已有客户端实例显示窗口")
                return
            sock.abort()
        log.warning("已有客户端实例在运行，但未能连接到它的本地通知通道（可能仍在启动）；本次启动仍直接退出")

    def _start_server(self):
        try:
            QLocalServer.removeServer(self._server_name)
            srv = QLocalServer()
            try:
                srv.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
            except Exception:  # noqa: BLE001
                pass
            if not srv.listen(self._server_name):
                log.warning("单实例通知通道监听失败：%s（仍由锁文件保证不重复运行）", srv.errorString())
                return
            srv.newConnection.connect(self._on_new_connection)
            self._server = srv
        except Exception as exc:  # noqa: BLE001
            log.warning("单实例通知通道创建失败：%s（仍由锁文件保证不重复运行）", exc)

    def _on_new_connection(self):
        srv = self._server
        if srv is None:
            return
        while srv.hasPendingConnections():
            conn = srv.nextPendingConnection()
            if conn is None:
                break
            try:
                conn.waitForReadyRead(200)
                data = bytes(conn.readAll()).strip()
                conn.disconnectFromServer()
            except Exception:  # noqa: BLE001
                data = b""
            finally:
                conn.deleteLater()
            if data == b"show" and self.on_activate is not None:
                try:
                    self.on_activate()
                except Exception:  # noqa: BLE001
                    log.exception("唤起已有窗口失败")

    def close(self):
        if self._server is not None:
            try:
                self._server.close()
            except Exception:  # noqa: BLE001
                pass
            self._server = None
        if self._lock is not None:
            try:
                self._lock.unlock()
            except Exception:  # noqa: BLE001
                pass
            self._lock = None
