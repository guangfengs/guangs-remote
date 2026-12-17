"""guang's 远程 — 客户端后台线程：控制通道、视频解码、文件通道。"""
import logging
import os
import queue
import shutil
import socket
import tempfile
import threading
import time
import uuid

import av
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage

from mcr_proto import (
    BASE_PORT,
    CHUNK_SIZE,
    ChannelClosed,
    FileChannel,
    VideoReceiver,
    finalize_welcome,
    open_control,
    sanitize_rel_path,
)

log = logging.getLogger("mcr.workers")


class Bridge(QObject):
    """后台线程 → 界面线程 的信号桥。"""

    connected = Signal(dict)
    connectFailed = Signal(str)
    disconnected = Signal(str, bool)  # reason, hostInitiated
    pairRequired = Signal(bool, int)  # wrong, attemptsLeft
    clipOffer = Signal(dict)
    videoConfig = Signal(int, int, int)
    pong = Signal(float)
    status = Signal(str)
    transfer = Signal(str)
    applyClipboard = Signal(str, object)
    frameReady = Signal()
    discovered = Signal(object)


class FrameStore:
    """线程安全地保存最新解码帧和统计信息（不做每帧像素拷贝）。"""

    def __init__(self, width: int, height: int):
        self.lock = threading.Lock()
        self.width = width
        self.height = height
        self._pair = None  # (QImage, ndarray)：ndarray 持有内存，必须与 QImage 一起保活
        self._pending = False
        self.frames = 0
        self.bytes = 0
        self._win_frames = 0
        self._win_bytes = 0
        self._win_t = time.monotonic()

    def set_frame(self, qimg, arr) -> bool:
        """保存新帧；返回 True 表示界面还没有消化上一帧（可合并重绘信号）。"""
        with self.lock:
            self._pair = (qimg, arr)
            self.frames += 1
            emit = not self._pending
            self._pending = True
            return emit

    def take_pending(self) -> bool:
        with self.lock:
            was = self._pending
            self._pending = False
            return was

    def add_bytes(self, n: int):
        with self.lock:
            self.bytes += n

    def current_pair(self):
        with self.lock:
            return self._pair

    def current(self):
        pair = self.current_pair()
        return pair[0] if pair is not None else None

    def pop_stats(self):
        now = time.monotonic()
        with self.lock:
            dt = now - self._win_t
            if dt < 0.3:
                return None
            fps = (self.frames - self._win_frames) / dt
            mbps = (self.bytes - self._win_bytes) * 8 / dt / 1e6
            self._win_frames = self.frames
            self._win_bytes = self.bytes
            self._win_t = now
            return fps, mbps


class ControlWorker(threading.Thread):
    def __init__(self, bridge: Bridge, host: str, port: int, client_name: str, device_store=None, quality: str = "native", fit=None):
        super().__init__(daemon=True, name="mcr.control")
        self.bridge = bridge
        self.host = host
        self.port = port
        self.client_name = client_name
        self.device_store = device_store
        self.quality = quality
        self.fit = fit
        self.ch = None
        self.keys = None
        self.welcome = None
        self.host_device_id = ""
        self.host_name = ""
        self.closed_by_host = False
        self._stop_evt = threading.Event()
        self._pair_q = queue.Queue()

    def answer_pair(self, code):
        """主线程弹框拿到配对码后交回给等待中的控制线程；None 表示取消。"""
        self._pair_q.put(code)

    def run(self):
        try:
            ch, info = open_control(
                self.host,
                self.port,
                self.client_name,
                device_id=self.device_store.self_id if self.device_store is not None else "",
                secret_lookup=self.device_store.secret_for if self.device_store is not None else None,
                quality=self.quality,
                fit=self.fit,
            )
        except ChannelClosed as exc:
            self.bridge.connectFailed.emit(str(exc))
            return
        except ConnectionRefusedError:
            self.bridge.connectFailed.emit(f"连接被拒绝：{self.host}:{self.port} 上没有运行被控端（或地址 / 端口不对）")
            return
        except (socket.timeout, TimeoutError):
            self.bridge.connectFailed.emit(f"连接超时：{self.host}:{self.port} 没有响应（确认两台电脑在同一个 Wi‑Fi / 局域网，且 Mac 上的被控端在运行）")
            return
        except ConnectionResetError:
            self.bridge.connectFailed.emit(f"连接被对方重置：{self.host}:{self.port}")
            return
        except OSError as exc:
            msg = exc.strerror or str(exc)
            self.bridge.connectFailed.emit(f"无法连接到 {self.host}:{self.port}（{msg}）")
            return
        except Exception as exc:  # noqa: BLE001
            self.bridge.connectFailed.emit(f"连接失败：{exc}")
            return
        if self._stop_evt.is_set():
            ch.close()
            return
        self.ch = ch

        welcome = None
        try:
            while not self._stop_evt.is_set():
                msg = ch.recv_json()
                t = msg.get("t")
                if t == "pair":
                    wrong = bool(msg.get("wrong"))
                    left = int(msg.get("left", 3))
                    self._pair_q = queue.Queue()
                    self.bridge.pairRequired.emit(wrong, left)
                    try:
                        code = self._pair_q.get(timeout=125.0)
                    except queue.Empty:
                        code = None
                    if self._stop_evt.is_set():
                        ch.close()
                        return
                    if code is None:
                        try:
                            ch.send_json({"t": "pair_cancel"})
                        except Exception:  # noqa: BLE001
                            pass
                        self.bridge.connectFailed.emit("已取消配对")
                        ch.close()
                        return
                    ch.send_json({"t": "pair_code", "code": str(code)})
                    continue
                if t == "welcome":
                    welcome = msg
                    break
            if welcome is None:
                ch.close()
                if not self._stop_evt.is_set():
                    self.bridge.connectFailed.emit("连接已断开")
                return
            keys, new_secret_hex = finalize_welcome(welcome, info)
        except ChannelClosed as exc:
            ch.close()
            if not self._stop_evt.is_set():
                self.bridge.connectFailed.emit(str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            ch.close()
            if not self._stop_evt.is_set():
                self.bridge.connectFailed.emit(f"连接失败：{exc}")
            return
        if self._stop_evt.is_set():
            ch.close()
            return
        self.keys = keys
        self.welcome = welcome
        self.host_device_id = info.get("host_device_id", "")
        self.host_name = str(welcome.get("name") or "Mac")
        if self.device_store is not None and self.host_device_id:
            if new_secret_hex:
                self.device_store.remember(self.host_device_id, self.host_name, new_secret_hex, self.host, self.port)
                log.info("paired with %s (%s)", self.host_name, self.host_device_id)
            else:
                self.device_store.update_address(self.host_device_id, self.host, self.port)
        self.bridge.connected.emit(welcome)
        reason = "连接已断开"
        try:
            while not self._stop_evt.is_set():
                msg = ch.recv_json()
                t = msg.get("t")
                if t == "clipboard":
                    self.bridge.clipOffer.emit(msg)
                elif t == "video":
                    self.bridge.videoConfig.emit(int(msg.get("w", 0)), int(msg.get("h", 0)), int(msg.get("fps", 30)))
                elif t == "pong":
                    ts = msg.get("ts")
                    if isinstance(ts, (int, float)):
                        self.bridge.pong.emit(time.time() * 1000.0 - ts)
                elif t == "error":
                    self.bridge.status.emit(str(msg.get("msg", "被控端报错")))
                elif t == "bye":
                    if msg.get("reason") == "host-disconnect":
                        self.closed_by_host = True
                        reason = "已被 Mac 端断开连接"
                    break
        except ChannelClosed as exc:
            reason = str(exc)
        except OSError:
            reason = "网络连接中断"
        except Exception as exc:  # noqa: BLE001
            reason = f"控制通道异常：{exc}"
        finally:
            try:
                ch.close()
            except Exception:  # noqa: BLE001
                pass
            if not self._stop_evt.is_set():
                self.bridge.disconnected.emit(reason, self.closed_by_host)

    def send(self, obj: dict) -> bool:
        ch = self.ch
        if ch is None:
            return False
        try:
            ch.send_json(obj)
            return True
        except Exception:  # noqa: BLE001
            return False

    def ping(self):
        self.send({"t": "ping", "ts": time.time() * 1000.0})

    def stop(self):
        self._stop_evt.set()
        try:
            self._pair_q.put_nowait(None)
        except Exception:  # noqa: BLE001
            pass
        ch = self.ch
        if ch is not None:
            ch.close()


class VideoWorker(threading.Thread):
    def __init__(self, bridge: Bridge, host: str, port: int, token: bytes, key: bytes, width: int, height: int, store: FrameStore):
        super().__init__(daemon=True, name="mcr.video")
        self.bridge = bridge
        self.host = host
        self.port = port
        self.token = token
        self.key = key
        self.width = width
        self.height = height
        self.store = store
        self._stop_evt = threading.Event()
        self._vr = None
        self._lock = threading.Lock()

    def run(self):
        warned = False
        while not self._stop_evt.is_set():
            vr = None
            try:
                vr = VideoReceiver(self.host, self.port, self.token, self.key)
                with self._lock:
                    self._vr = vr
                if self._stop_evt.is_set():
                    vr.close()
                    return
                codec = av.CodecContext.create("h264", "r")
                try:
                    codec.options = {"flags": "low_delay"}
                except Exception:  # noqa: BLE001
                    pass
                codec.thread_count = 1
                codec.open()
                while not self._stop_evt.is_set():
                    chunk = vr.recv_chunk()
                    self.store.add_bytes(len(chunk))
                    for packet in codec.parse(chunk):
                        for frame in codec.decode(packet):
                            arr = frame.to_ndarray(format="bgra")
                            h, w = arr.shape[0], arr.shape[1]
                            if w != self.width or h != self.height:
                                continue
                            qimg = QImage(arr.data, w, h, arr.strides[0], QImage.Format.Format_ARGB32)
                            if self.store.set_frame(qimg, arr):
                                self.bridge.frameReady.emit()
                try:
                    vr.close()
                except Exception:  # noqa: BLE001
                    pass
                return
            except Exception as exc:  # noqa: BLE001
                if vr is not None:
                    try:
                        vr.close()
                    except Exception:  # noqa: BLE001
                        pass
                with self._lock:
                    self._vr = None
                if self._stop_evt.is_set():
                    return
                if not warned:
                    warned = True
                    self.bridge.status.emit(f"视频流连接中断，正在重连…（{exc}）")
                time.sleep(0.4)

    def stop(self):
        self._stop_evt.set()
        with self._lock:
            vr = self._vr
        if vr is not None:
            try:
                vr.close()
            except Exception:  # noqa: BLE001
                pass


class FileWorker(threading.Thread):
    """串行处理剪贴板文件/图片的下载与上传任务。"""

    def __init__(self, bridge: Bridge, host: str, port: int, token: bytes, send_key: bytes, recv_key: bytes):
        super().__init__(daemon=True, name="mcr.files")
        self.bridge = bridge
        self.host = host
        self.port = port
        self.token = token
        self.send_key = send_key
        self.recv_key = recv_key
        self._tasks = queue.Queue()
        self._stop_evt = threading.Event()
        self._fc = None
        self._lock = threading.Lock()
        self._recv_root = os.path.join(tempfile.gettempdir(), "MCodeRemote")
        os.makedirs(self._recv_root, exist_ok=True)
        self._cleanup_old_recv()

    def _cleanup_old_recv(self):
        """清理 1 天前接收的剪贴板临时文件。"""
        try:
            cutoff = time.time() - 24 * 3600
            for name in os.listdir(self._recv_root):
                if not name.startswith("recv-"):
                    continue
                path = os.path.join(self._recv_root, name)
                try:
                    if os.path.getmtime(path) < cutoff:
                        shutil.rmtree(path, ignore_errors=True)
                except OSError:
                    pass
        except OSError:
            pass

    def submit(self, task):
        self._tasks.put(task)

    def stop(self):
        self._stop_evt.set()
        self._tasks.put(None)
        with self._lock:
            fc = self._fc
        if fc is not None:
            try:
                fc.close()
            except Exception:  # noqa: BLE001
                pass

    def _ensure_fc(self):
        if self._fc is not None:
            return self._fc
        fc = FileChannel(self.host, self.port, self.token, self.send_key, self.recv_key)
        self._fc = fc
        return fc

    def _drop_fc(self):
        with self._lock:
            fc = self._fc
            self._fc = None
        if fc is not None:
            try:
                fc.close()
            except Exception:  # noqa: BLE001
                pass

    def run(self):
        while not self._stop_evt.is_set():
            task = self._tasks.get()
            if task is None:
                break
            try:
                if task[0] == "download":
                    self._do_download(task[1])
                elif task[0] == "upload":
                    self._do_upload(task[1], task[2])
            except ChannelClosed as exc:
                self._drop_fc()
                self.bridge.status.emit(f"文件通道断开：{exc}")
            except OSError as exc:
                self._drop_fc()
                self.bridge.status.emit(f"文件传输失败：{exc}")
            except Exception as exc:  # noqa: BLE001
                self._drop_fc()
                self.bridge.status.emit(f"文件传输异常：{exc}")
        self._drop_fc()

    # --- downloads: from host clipboard offer ---

    def _do_download(self, offer_id: str):
        self.bridge.transfer.emit("正在接收剪贴板内容…")
        fc = self._ensure_fc()
        fc.send_json({"op": "get", "id": offer_id})
        dest = os.path.join(self._recv_root, "recv-" + uuid.uuid4().hex[:10])
        kind = None
        cur_fh = None
        cur_path = None
        files = []
        total_bytes = 0
        last_emit = 0.0
        try:
            while True:
                typ, payload = fc.recv_message()
                if typ == "J":
                    op = payload.get("op")
                    if op == "bundle_begin":
                        kind = payload.get("kind", "files")
                        os.makedirs(dest, exist_ok=True)
                    elif op == "entry":
                        parts = sanitize_rel_path(str(payload.get("path", "")))
                        if parts is None:
                            cur_fh = None
                            cur_path = None
                            continue
                        cur_path = os.path.join(dest, *parts)
                        os.makedirs(os.path.dirname(cur_path), exist_ok=True)
                        cur_fh = open(cur_path, "wb")
                        self.bridge.transfer.emit(f"正在接收 {payload.get('path', '')}…")
                    elif op == "entry_error":
                        self.bridge.status.emit(f"被控端无法读取文件：{payload.get('path', '')}")
                    elif op == "entry_end":
                        if cur_fh is not None:
                            cur_fh.close()
                            cur_fh = None
                            files.append(cur_path)
                    elif op == "bundle_end":
                        break
                    elif op == "error":
                        self.bridge.status.emit(f"接收失败：{payload.get('msg', '')}")
                        return
                else:
                    if cur_fh is not None:
                        cur_fh.write(payload)
                        total_bytes += len(payload)
                        now = time.monotonic()
                        if now - last_emit > 0.2:
                            last_emit = now
                            self.bridge.transfer.emit(f"正在接收文件 {total_bytes / 1e6:.1f} MB…")
        finally:
            if cur_fh is not None:
                try:
                    cur_fh.close()
                except Exception:  # noqa: BLE001
                    pass

        if kind == "image":
            if files:
                self.bridge.applyClipboard.emit("image", files[0])
            self.bridge.transfer.emit("已同步图片到剪贴板")
        elif kind == "files":
            if files:
                tops = []
                seen = set()
                for p in files:
                    rel = os.path.relpath(p, dest)
                    top = rel.split(os.sep)[0]
                    if top not in seen:
                        seen.add(top)
                        tops.append(os.path.join(dest, top))
                self.bridge.applyClipboard.emit("files", tops)
                names = ", ".join(os.path.basename(t) for t in tops[:3])
                if len(tops) > 3:
                    names += " 等"
                self.bridge.transfer.emit(f"已同步文件：{names}")
            else:
                self.bridge.transfer.emit("没有可接收的文件")

    # --- uploads: local clipboard → host ---

    def _do_upload(self, kind: str, entries):
        fc = self._ensure_fc()
        fc.send_json({"op": "upload_begin", "kind": kind})
        sent = 0
        last_emit = 0.0

        def report(rel, force=False):
            nonlocal last_emit
            now = time.monotonic()
            if force or now - last_emit > 0.2:
                last_emit = now
                self.bridge.transfer.emit(f"正在发送 {rel}… {sent / 1e6:.1f} MB")

        for e in entries:
            rel = e["rel"]
            if e.get("data") is not None:
                data = e["data"]
                fc.send_json({"op": "entry", "path": rel, "size": len(data)})
                for i in range(0, len(data), CHUNK_SIZE):
                    fc.send_data(data[i:i + CHUNK_SIZE])
                    sent += min(CHUNK_SIZE, len(data) - i)
                    report(rel)
                fc.send_json({"op": "entry_end"})
                report(rel, force=True)
            else:
                path = e["abspath"]
                size = os.path.getsize(path)
                fc.send_json({"op": "entry", "path": rel, "size": size})
                with open(path, "rb") as fh:
                    while True:
                        chunk = fh.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        fc.send_data(chunk)
                        sent += len(chunk)
                        report(rel)
                fc.send_json({"op": "entry_end"})
                report(rel, force=True)
        fc.send_json({"op": "upload_end"})
        while True:
            typ, payload = fc.recv_message()
            if typ == "J" and payload.get("op") == "upload_ack":
                if payload.get("ok"):
                    self.bridge.transfer.emit("已同步到 Mac 剪贴板")
                else:
                    self.bridge.status.emit(f"同步到 Mac 失败：{payload.get('msg', '')}")
                return
