"""guang's 远程 — 协议层：握手、加密帧通道、视频/文件/音频通道基础类。"""
import hashlib
import hmac
import ipaddress
import json
import os
import select
import socket
import struct
import threading

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

BASE_PORT = 47800
DISCOVERY_OFFSET = 99
MAX_FRAME = 64 * 1024 * 1024
CHUNK_SIZE = 256 * 1024


def derive_key(ikm: bytes, salt: bytes, info: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info.encode("utf-8")).derive(ikm)


def hmac_hex(key: bytes, data: bytes) -> str:
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def client_proof(secret: bytes, nonces: bytes) -> str:
    return hmac_hex(secret, b"mcr-client-v1" + nonces)


def host_proof(secret: bytes, nonces: bytes) -> str:
    return hmac_hex(secret, b"mcr-host-v1" + nonces)


def pair_sas(session_bytes: bytes, salt: bytes) -> str:
    """由本次握手的会话密钥派生的 6 位短认证数字（SAS）。

    两端各自计算并显示；若存在中间人，两侧会话密钥不同，显示的数字大概率不一致。
    """
    raw = derive_key(session_bytes, salt, "pair-sas")
    return f"{int.from_bytes(raw[:4], 'big') % 1_000_000:06d}"


class ChannelClosed(Exception):
    pass


def _recv_exact_buf(sock, buf: bytearray, n: int) -> bytes:
    while len(buf) < n:
        chunk = sock.recv(max(65536, n - len(buf)))
        if not chunk:
            raise ChannelClosed("连接已断开")
        buf.extend(chunk)
    out = bytes(buf[:n])
    del buf[:n]
    return out


class SecureChannel:
    """长度前缀 + ChaCha20-Poly1305 加密帧通道，nonce = 4 字节 0 + 8 字节大端计数器。"""

    def __init__(self, sock: socket.socket, send_key: bytes, recv_key: bytes):
        self.sock = sock
        self._send_aead = ChaCha20Poly1305(send_key)
        self._recv_aead = ChaCha20Poly1305(recv_key)
        self._send_counter = 0
        self._recv_counter = 0
        self._send_lock = threading.Lock()
        self._recv_lock = threading.Lock()
        self._recv_buf = bytearray()

    @staticmethod
    def _nonce(counter: int) -> bytes:
        return b"\x00\x00\x00\x00" + counter.to_bytes(8, "big")

    def send_plain(self, data: bytes) -> None:
        with self._send_lock:
            self._send_counter += 1
            ct = self._send_aead.encrypt(self._nonce(self._send_counter), data, None)
            self.sock.sendall(struct.pack(">I", len(ct)) + ct)

    def send_json(self, obj: dict) -> None:
        self.send_plain(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    def recv_plain(self) -> bytes:
        with self._recv_lock:
            head = _recv_exact_buf(self.sock, self._recv_buf, 4)
            ln = struct.unpack(">I", head)[0]
            if ln <= 16 or ln > MAX_FRAME:
                raise ChannelClosed("数据帧长度异常")
            ct = _recv_exact_buf(self.sock, self._recv_buf, ln)
            self._recv_counter += 1
            try:
                return self._recv_aead.decrypt(self._nonce(self._recv_counter), ct, None)
            except Exception as exc:  # noqa: BLE001
                raise ChannelClosed("解密失败") from exc

    def recv_json(self) -> dict:
        return json.loads(self.recv_plain().decode("utf-8"))

    def close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def tcp_connect(host: str, port: int, timeout: float = 8.0, recv_buf: int | None = None) -> socket.socket:
    def _set_buf(s):
        if recv_buf:
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, int(recv_buf))
            except OSError:
                pass

    # 数字 IP 直接走 connect，避免每次连接都做 getaddrinfo（某些系统上会卡数秒）
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        sock = socket.create_connection((host, port), timeout=timeout)
        _set_buf(sock)
    else:
        family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        _set_buf(sock)
        try:
            sock.connect((host, port))
        except Exception:
            sock.close()
            raise
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sock.settimeout(None)
    return sock


def open_control(host: str, port: int, name: str, device_id: str = "", secret_lookup=None, quality: str = "native", fit=None, keymap=None):
    """连接控制端口并完成 v3 握手，发送 hello。

    返回 (SecureChannel, info)。info 包含：
      client_nonce, host_nonce, salt, secret(字节或 None), host_device_id, host_name
    之后调用方读取被控端的下一条消息：可能是 {"t":"pair"} 或 {"t":"welcome"}。
    """
    sock = tcp_connect(host, port)
    try:
        priv = X25519PrivateKey.generate()
        pub = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        client_nonce = os.urandom(16)
        sock.sendall(b"MCR2" + pub + client_nonce)
        resp = _recv_exact_buf(sock, bytearray(), 68)
        if resp[:4] != b"MCS2":
            raise ChannelClosed("被控端版本过旧或握手响应无效（请更新被控端）")
        host_pub = resp[4:36]
        host_nonce = resp[36:52]
        host_device_id = resp[52:68].hex()
        shared = priv.exchange(X25519PublicKey.from_public_bytes(host_pub))
        salt = client_nonce + host_nonce
        session_bytes = HKDF(algorithm=hashes.SHA256(), length=64, salt=salt, info=b"mcode-remote-v1").derive(shared)
        c2h, h2c = session_bytes[:32], session_bytes[32:]
        ch = SecureChannel(sock, c2h, h2c)
        secret = None
        if secret_lookup is not None and host_device_id:
            secret = secret_lookup(host_device_id)
        hello = {"t": "hello", "name": name[:60], "version": 3, "device": device_id, "quality": quality}
        if fit:
            hello["fit"] = [int(fit[0]), int(fit[1])]
        if keymap:
            hello["keymap"] = keymap
        if secret:
            hello["proof"] = client_proof(secret, salt)
        ch.send_json(hello)
        info = {
            "session_bytes": session_bytes,
            "salt": salt,
            "client_nonce": client_nonce,
            "host_nonce": host_nonce,
            "secret": secret,
            "host_device_id": host_device_id,
        }
        return ch, info
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise


def finalize_welcome(welcome: dict, info: dict):
    """校验被控端返回的 welcome（含 host_proof 双向验证），返回 (keys, new_secret_hex_or_None)。"""
    if not welcome.get("ok"):
        reason = welcome.get("reason", "unknown")
        raise ChannelClosed({
            "denied": "被控端拒绝了连接",
            "busy": "被控端正被其他设备控制",
            "no-display": "被控端没有可用的显示器",
            "pair-timeout": "配对超时（2 分钟内未在两端确认数字）",
            "pair-busy": "被控端正在处理另一个配对请求，请稍后再试",
            "version": "被控端版本过旧，请先更新 Mac 被控端再配对",
        }.get(reason, f"连接被拒绝（{reason}）"))
    session_bytes = info["session_bytes"]
    salt = info["salt"]
    secret = info.get("secret")
    new_secret = None
    pair_secret_hex = welcome.get("pair_secret")
    if pair_secret_hex:
        try:
            new_secret = bytes.fromhex(pair_secret_hex)
        except ValueError:
            raise ChannelClosed("被控端返回的配对凭证无效")
        if len(new_secret) != 32:
            raise ChannelClosed("被控端返回的配对凭证无效")
    proof = welcome.get("host_proof")
    verify_secret = secret or new_secret
    if verify_secret is not None:
        expected = host_proof(verify_secret, salt)
        if not isinstance(proof, str) or not hmac.compare_digest(expected, proof):
            raise ChannelClosed("被控端身份校验失败（可能有人冒充被控端）")
    elif proof:
        raise ChannelClosed("被控端身份校验失败")
    keys = {
        "session_bytes": session_bytes,
        "salt": salt,
        "video_key": derive_key(session_bytes, salt, "video-h2c"),
        "h2f_key": derive_key(session_bytes, salt, "file-h2c"),
        "c2f_key": derive_key(session_bytes, salt, "file-c2h"),
        "audio_send_key": derive_key(session_bytes, salt, "audio-c2h"),
        "audio_recv_key": derive_key(session_bytes, salt, "audio-h2c"),
        # 辅助通道认证密钥：用于挑战应答，不再在网络上传输可重放的会话 token
        "video_auth_key": derive_key(session_bytes, salt, "video-auth"),
        "audio_auth_key": derive_key(session_bytes, salt, "audio-auth"),
        "file_auth_key": derive_key(session_bytes, salt, "file-auth"),
    }
    return keys, (pair_secret_hex if new_secret is not None else None)


def client_handshake(host: str, port: int, name: str):
    """兼容旧调用方式（测试/脚本用）：自动完成握手并读取 welcome。"""
    ch, info = open_control(host, port, name)
    while True:
        msg = ch.recv_json()
        if msg.get("t") == "pair":
            try:
                ch.send_json({"t": "pair_cancel"})
            except Exception:  # noqa: BLE001
                pass
            ch.close()
            raise ChannelClosed("被控端要求核对配对数字（请使用客户端界面连接）")
        if msg.get("t") == "welcome":
            keys, _ = finalize_welcome(msg, info)
            return ch, msg, keys


class EncryptedStream:
    """单向加密流（视频、文件通道），计数器从 1 开始。"""

    def __init__(self, sock: socket.socket, key: bytes):
        self.sock = sock
        self._aead = ChaCha20Poly1305(key)
        self._counter = 0
        self._buf = bytearray()
        self._lock = threading.Lock()

    @staticmethod
    def _nonce(counter: int) -> bytes:
        return b"\x00\x00\x00\x00" + counter.to_bytes(8, "big")

    def send_frame(self, data: bytes) -> None:
        with self._lock:
            self._counter += 1
            ct = self._aead.encrypt(self._nonce(self._counter), data, None)
            self.sock.sendall(struct.pack(">I", len(ct)) + ct)

    def recv_frame(self) -> bytes:
        with self._lock:
            head = _recv_exact_buf(self.sock, self._buf, 4)
            ln = struct.unpack(">I", head)[0]
            if ln <= 16 or ln > MAX_FRAME:
                raise ChannelClosed("数据帧长度异常")
            ct = _recv_exact_buf(self.sock, self._buf, ln)
            self._counter += 1
            try:
                return self._aead.decrypt(self._nonce(self._counter), ct, None)
            except Exception as exc:  # noqa: BLE001
                raise ChannelClosed("解密失败") from exc


def aux_handshake(sock: socket.socket, magic: bytes, auth_key: bytes) -> bytes:
    """辅助通道挑战应答认证，成功返回 conn_salt。

    客户端先发 magic+clientNonce，被控端回 connSalt，客户端回 MAC，
    被控端再回 MAC 证明自己也知道 auth_key；攻击者无法重放旧握手或冒充任一端。
    """
    client_nonce = os.urandom(16)
    sock.sendall(magic + client_nonce)
    conn_salt = _recv_exact_buf(sock, bytearray(), 16)
    client_mac = hmac.new(auth_key, magic + client_nonce + conn_salt, hashlib.sha256).digest()
    sock.sendall(client_mac)
    host_mac = _recv_exact_buf(sock, bytearray(), 32)
    expect = hmac.new(auth_key, magic + conn_salt + client_nonce, hashlib.sha256).digest()
    if not hmac.compare_digest(host_mac, expect):
        raise ChannelClosed("被控端辅助通道身份校验失败")
    return conn_salt


class VideoReceiver:
    """连接被控端视频端口并逐块解密 H.264 Annex-B 数据。每条连接使用独立派生密钥。"""

    def __init__(self, host: str, port: int, auth_key: bytes, key: bytes):
        # 视频通道限制接收缓冲：解码跟不上时让 TCP 窗口尽快收紧，由被控端背压丢帧，
        # 避免画面延迟在系统缓冲区里越积越大（打字/操作反馈越来越滞后）
        self.sock = tcp_connect(host, port, recv_buf=128 * 1024)
        try:
            conn_salt = aux_handshake(self.sock, b"MCV1", auth_key)
            conn_key = derive_key(key, conn_salt, "video-conn")
            self.stream = EncryptedStream(self.sock, conn_key)
        except Exception:
            self._close_sock()
            raise

    def _close_sock(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def recv_chunk(self) -> bytes:
        return self.stream.recv_frame()

    def has_pending(self, timeout: float = 0.0) -> bool:
        """套接字上是否已有可读数据（用于把已到达的旧帧一起取出、只转换最新一帧）。"""
        try:
            r, _, _ = select.select([self.sock], [], [], timeout)
            return bool(r)
        except (OSError, ValueError):
            return False

    def close(self) -> None:
        self._close_sock()


class FileChannel:
    """文件通道：双向加密帧；J=JSON 控制帧，D=二进制数据块。每条连接使用独立派生密钥。"""

    def __init__(self, host: str, port: int, auth_key: bytes, send_key: bytes, recv_key: bytes):
        self.sock = tcp_connect(host, port, timeout=10.0)
        try:
            conn_salt = aux_handshake(self.sock, b"MCF1", auth_key)
            self.sender = EncryptedStream(self.sock, derive_key(send_key, conn_salt, "file-c2h-conn"))
            self.receiver = EncryptedStream(self.sock, derive_key(recv_key, conn_salt, "file-h2c-conn"))
        except Exception:
            self._close_sock()
            raise

    def _close_sock(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def send_json(self, obj: dict) -> None:
        self.sender.send_frame(b"J" + json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    def send_data(self, data: bytes) -> None:
        self.sender.send_frame(b"D" + data)

    def recv_message(self):
        """返回 ("J", dict) 或 ("D", bytes)。"""
        plain = self.receiver.recv_frame()
        if not plain:
            raise ChannelClosed("空数据帧")
        kind = plain[0:1]
        if kind == b"J":
            return "J", json.loads(plain[1:].decode("utf-8"))
        return "D", plain[1:]

    def close(self) -> None:
        self._close_sock()


class AudioChannel:
    """音频通道（双向）：SecureChannel，发送=麦克风 PCM，接收=被控端系统声音 PCM。"""

    def __init__(self, host: str, port: int, auth_key: bytes, send_key: bytes, recv_key: bytes):
        self.sock = tcp_connect(host, port)
        try:
            conn_salt = aux_handshake(self.sock, b"MCA1", auth_key)
            sk = derive_key(send_key, conn_salt, "audio-c2h-conn")
            rk = derive_key(recv_key, conn_salt, "audio-h2c-conn")
            self.ch = SecureChannel(self.sock, sk, rk)
        except Exception:
            try:
                self.sock.close()
            except OSError:
                pass
            raise

    def send_plain(self, data: bytes) -> None:
        self.ch.send_plain(data)

    def recv_plain(self) -> bytes:
        return self.ch.recv_plain()

    def close(self) -> None:
        self.ch.close()


_WIN_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
_WIN_BAD_CHARS = set('<>:"/\\|?*')


def sanitize_filename(name: str, windows: bool = False) -> str:
    """净化单个文件/目录名（去掉 NUL；windows=True 时同时满足 Windows 命名规则）。"""
    name = name.replace("\x00", "")
    if windows:
        name = "".join("_" if ch in _WIN_BAD_CHARS or ord(ch) < 32 else ch for ch in name)
        # Windows 会静默去掉末尾的点和空格，可能与其他文件撞名
        name = name.rstrip(" .")
        if not name:
            name = "file"
        if name.split(".", 1)[0].upper() in _WIN_RESERVED_NAMES:
            name = "_" + name
    else:
        name = name.replace("/", "_")
        if name in ("", ".", ".."):
            name = "file"
    # 限制单段长度（按 UTF-8 字节计，尽量保留扩展名）
    if len(name.encode("utf-8")) > 240:
        root, ext = os.path.splitext(name)
        ext_bytes = ext.encode("utf-8")
        if len(ext_bytes) > 40:
            ext, ext_bytes = "", b""
        budget = max(1, 240 - len(ext_bytes))
        stem = root.encode("utf-8")[:budget].decode("utf-8", "ignore") or "file"
        name = stem + ext
    return name


def unique_rel_path(parts, used, case_insensitive: bool = False):
    """在同一批接收文件内避免重名覆盖（如 "a.txt" → "a (2).txt"）；记录到 used。"""
    base = list(parts)
    root, ext = os.path.splitext(base[-1])
    n = 1
    while True:
        key = "/".join(base)
        if case_insensitive:
            key = key.lower()
        if key not in used:
            used.add(key)
            return base
        n += 1
        base = parts[:-1] + [f"{root} ({n}){ext}"]


def sanitize_rel_path(rel: str):
    """把对端传来的相对路径拆成安全的分段；含 .. 或空则返回 None。"""
    rel = rel.replace("\\", "/")
    parts = []
    for p in rel.split("/"):
        if p in ("", "."):
            continue
        if p == ".." or "\x00" in p:
            return None
        if len(p.encode("utf-8")) > 240:
            return None
        parts.append(p)
    if not parts:
        return None
    if len("/".join(parts).encode("utf-8")) > 900:
        return None
    return parts
