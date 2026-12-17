"""guang's 远程 — 音频：播放被控端系统声音（主线程 QAudioSink）、采集本地麦克风发送到被控端。"""
import logging
import threading
import time

import numpy as np
from PySide6.QtCore import QObject
from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QAudioSource, QMediaDevices

from mcr_proto import AudioChannel, ChannelClosed

log = logging.getLogger("mcr.audio")

RATE = 48000
CHANNELS = 2
FRAME_BYTES = 4  # 16-bit stereo


class AudioBuffer:
    """线程安全 PCM 缓冲（带上限，超出丢最旧数据以保持低延迟）。"""

    def __init__(self, max_seconds: float = 0.6):
        self.max_bytes = int(RATE * FRAME_BYTES * max_seconds)
        self._buf = bytearray()
        self._lock = threading.Lock()
        self.dropped = 0

    def append(self, data: bytes):
        if not data:
            return
        with self._lock:
            self._buf.extend(data)
            if len(self._buf) > self.max_bytes:
                over = len(self._buf) - self.max_bytes
                # 按帧对齐丢弃
                over -= over % FRAME_BYTES
                del self._buf[:over]
                self.dropped += over

    def take(self, max_bytes: int) -> bytes:
        if max_bytes <= 0:
            return b""
        with self._lock:
            if not self._buf:
                return b""
            n = min(max_bytes, len(self._buf))
            n -= n % FRAME_BYTES
            if n <= 0:
                return b""
            out = bytes(self._buf[:n])
            del self._buf[:n]
            return out

    def clear(self):
        with self._lock:
            self._buf.clear()

    def available(self) -> int:
        with self._lock:
            return len(self._buf)


class AudioPlayer(QObject):
    """主线程音频播放：QAudioSink 推模式 + 10ms 定时器从 AudioBuffer 灌数据。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.fmt = QAudioFormat()
        self.fmt.setSampleRate(RATE)
        self.fmt.setChannelCount(CHANNELS)
        self.fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        self.buffer = AudioBuffer(0.6)
        self._device = QMediaDevices.defaultAudioOutput()
        self._sink = None
        self._io = None
        self.error = ""
        from PySide6.QtCore import QTimer

        self._timer = QTimer(self)
        self._timer.setInterval(10)
        self._timer.timeout.connect(self._pump)

    def is_supported(self) -> bool:
        try:
            return self._device is not None and not self._device.isNull() and self._device.isFormatSupported(self.fmt)
        except Exception:  # noqa: BLE001
            return False

    def start(self) -> bool:
        self.stop()
        if not self.is_supported():
            self.error = "系统没有可用的音频输出设备"
            return False
        try:
            self._sink = QAudioSink(self._device, self.fmt)
            try:
                self._sink.setBufferSize(int(RATE * FRAME_BYTES * 0.25))
            except Exception:  # noqa: BLE001
                pass
            self._io = self._sink.start()
        except Exception as exc:  # noqa: BLE001
            self.error = f"音频播放启动失败：{exc}"
            self._sink = None
            self._io = None
            return False
        if self._io is None:
            self.error = "音频播放启动失败"
            self.stop()
            return False
        self.buffer.clear()
        self._timer.start()
        return True

    def feed(self, pcm: bytes):
        self.buffer.append(pcm)

    def _pump(self):
        sink = self._sink
        io = self._io
        if sink is None or io is None:
            return
        try:
            free = int(sink.bytesFree())
            if free <= 0:
                return
            data = self.buffer.take(min(free, 16384))
            if data:
                io.write(data)
        except Exception as exc:  # noqa: BLE001
            log.debug("audio pump error: %s", exc)

    def stop(self):
        self._timer.stop()
        self.buffer.clear()
        sink = self._sink
        self._sink = None
        self._io = None
        if sink is not None:
            try:
                sink.stop()
            except Exception:  # noqa: BLE001
                pass


def pcm_to_s16_48k_stereo(data: bytes, rate: int, channels: int, sample_format) -> bytes:
    """把任意常见 PCM 格式转成 48kHz 立体声 Int16LE 交错（被控端播放格式）。"""
    if not data or rate <= 0 or channels <= 0:
        return b""
    try:
        if sample_format == QAudioFormat.SampleFormat.Int16:
            arr = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
        elif sample_format == QAudioFormat.SampleFormat.Float:
            arr = np.frombuffer(data, dtype="<f4").astype(np.float32)
        elif sample_format == QAudioFormat.SampleFormat.Int32:
            arr = np.frombuffer(data, dtype="<i4").astype(np.float32) / 2147483648.0
        elif sample_format == QAudioFormat.SampleFormat.UInt8:
            arr = (np.frombuffer(data, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        else:
            return b""
    except Exception:  # noqa: BLE001
        return b""
    usable = (len(arr) // channels) * channels
    if usable <= 0:
        return b""
    arr = arr[:usable].reshape(-1, channels)
    if channels == 1:
        arr = np.repeat(arr, 2, axis=1)
    elif channels > 2:
        arr = arr[:, :2]
    n = arr.shape[0]
    if rate != RATE and n > 1:
        new_n = max(1, int(round(n * RATE / rate)))
        x_old = np.linspace(0.0, 1.0, n, endpoint=False)
        x_new = np.linspace(0.0, 1.0, new_n, endpoint=False)
        arr = np.stack([np.interp(x_new, x_old, arr[:, c]) for c in range(2)], axis=1)
    out = (np.clip(arr, -1.0, 1.0) * 32767.0).astype("<i2")
    return out.tobytes()


class MicCapture(QObject):
    """主线程抓取默认麦克风 → 转成 48kHz 立体声 Int16LE → feeder(pcm)。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._source = None
        self._io = None
        self._fmt = None
        self._feeder = None
        self.device_name = ""

    @staticmethod
    def availability():
        try:
            dev = QMediaDevices.defaultAudioInput()
        except Exception:  # noqa: BLE001
            return False, "音频设备不可用"
        if dev is None or dev.isNull():
            return False, "未检测到麦克风"
        return True, dev.description()

    def start(self, feeder):
        self.stop()
        dev = QMediaDevices.defaultAudioInput()
        if dev is None or dev.isNull():
            return False, "未检测到麦克风"
        fmt = QAudioFormat()
        fmt.setSampleRate(RATE)
        fmt.setChannelCount(CHANNELS)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        if not dev.isFormatSupported(fmt):
            fmt = dev.preferredFormat()
            if fmt.sampleRate() <= 0 or fmt.channelCount() <= 0:
                return False, "麦克风格式不受支持"
        try:
            src = QAudioSource(dev, fmt)
            try:
                src.setBufferSize(int(fmt.sampleRate() * 4 * 0.2))
            except Exception:  # noqa: BLE001
                pass
            io = src.start()
        except Exception as exc:  # noqa: BLE001
            log.warning("mic start failed: %s", exc)
            return False, f"麦克风启动失败：{exc}"
        if io is None:
            return False, "麦克风启动失败"
        self._source = src
        self._io = io
        self._fmt = fmt
        self._feeder = feeder
        self.device_name = dev.description()
        try:
            io.readyRead.connect(self._on_ready)
        except Exception:  # noqa: BLE001
            pass
        log.info("mic capture started device=%s fmt=%s/%s/%s", self.device_name, fmt.sampleRate(), fmt.channelCount(), fmt.sampleFormat())
        return True, self.device_name

    def _on_ready(self):
        io = self._io
        if io is None or self._fmt is None or self._feeder is None:
            return
        try:
            data = bytes(io.readAll())
        except Exception:  # noqa: BLE001
            return
        if not data:
            return
        pcm = pcm_to_s16_48k_stereo(data, self._fmt.sampleRate(), self._fmt.channelCount(), self._fmt.sampleFormat())
        if pcm:
            try:
                self._feeder(pcm)
            except Exception:  # noqa: BLE001
                pass

    def stop(self):
        io = self._io
        self._io = None
        if io is not None:
            try:
                io.readyRead.disconnect(self._on_ready)
            except Exception:  # noqa: BLE001
                pass
        src = self._source
        self._source = None
        if src is not None:
            try:
                src.stop()
            except Exception:  # noqa: BLE001
                pass
        self._fmt = None
        self._feeder = None


class AudioWorker(threading.Thread):
    """音频通道线程：接收被控端 PCM → 写入 AudioBuffer；把麦克风缓冲按 20ms 分帧发往被控端。"""

    CHUNK = int(RATE * FRAME_BYTES * 0.02)  # 20ms = 3840 字节
    MIC_MAX = int(RATE * FRAME_BYTES * 0.3)

    def __init__(self, bridge, host: str, port: int, auth_key: bytes, send_key: bytes, recv_key: bytes, play_buffer: AudioBuffer):
        super().__init__(daemon=True, name="mcr.audio")
        self.bridge = bridge
        self.host = host
        self.port = port
        self.auth_key = auth_key
        self.send_key = send_key
        self.recv_key = recv_key
        self.play_buffer = play_buffer
        self._stop_evt = threading.Event()
        self._mic_lock = threading.Lock()
        self._mic_buf = bytearray()
        self._mic_enabled = False
        self._ac = None
        self.frames_recv = 0
        self.bytes_sent = 0

    def enable_mic(self, on: bool):
        with self._mic_lock:
            self._mic_enabled = bool(on)
            if not on:
                self._mic_buf.clear()

    def feed_mic(self, pcm: bytes):
        if not pcm:
            return
        with self._mic_lock:
            if not self._mic_enabled:
                return
            self._mic_buf.extend(pcm)
            if len(self._mic_buf) > self.MIC_MAX:
                over = len(self._mic_buf) - self.MIC_MAX
                over -= over % FRAME_BYTES
                del self._mic_buf[:over]

    def run(self):
        try:
            ac = AudioChannel(self.host, self.port, self.auth_key, self.send_key, self.recv_key)
        except Exception as exc:  # noqa: BLE001
            log.warning("audio channel connect failed: %s", exc)
            if not self._stop_evt.is_set():
                self.bridge.status.emit(f"音频通道连接失败：{exc}")
            return
        self._ac = ac
        sender = threading.Thread(target=self._send_loop, daemon=True, name="mcr.audio.mic")
        sender.start()
        log.info("audio channel connected")
        try:
            while not self._stop_evt.is_set():
                pcm = ac.recv_plain()
                self.frames_recv += 1
                self.play_buffer.append(pcm)
        except Exception as exc:  # noqa: BLE001
            if not self._stop_evt.is_set():
                log.info("audio channel ended: %s", exc)
        finally:
            try:
                ac.close()
            except Exception:  # noqa: BLE001
                pass
            self._ac = None

    def _send_loop(self):
        while not self._stop_evt.is_set():
            ac = self._ac
            if ac is None:
                return
            data = b""
            with self._mic_lock:
                if self._mic_enabled and len(self._mic_buf) >= self.CHUNK:
                    data = bytes(self._mic_buf[:self.CHUNK])
                    del self._mic_buf[:self.CHUNK]
            if data:
                try:
                    ac.send_plain(data)
                    self.bytes_sent += len(data)
                except Exception as exc:  # noqa: BLE001
                    log.info("mic send failed: %s", exc)
                    return
            else:
                time.sleep(0.008)

    def stop(self):
        self._stop_evt.set()
        ac = self._ac
        if ac is not None:
            try:
                ac.close()
            except Exception:  # noqa: BLE001
                pass
