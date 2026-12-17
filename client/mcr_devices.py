"""guang's 远程 — 本机设备 ID 与已配对设备（被控端）凭证存储。

Windows 上用 DPAPI（CryptProtectData，当前用户范围）加密已配对密钥后再落盘；
非 Windows 保持原有 hex 明文存储（文件权限 0600）。
"""
import base64
import ctypes
import json
import os
import threading


def _dpapi_call(fn_name: str, data: bytes):
    """调用 crypt32 DPAPI 加/解密；非 Windows 或失败返回 None。"""
    if os.name != "nt":
        return None
    try:
        from ctypes import wintypes

        class _Blob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        fn = getattr(crypt32, fn_name)
        fn.argtypes = [
            ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob),
        ]
        fn.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        buf = ctypes.create_string_buffer(data, len(data))
        blob_in = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
        blob_out = _Blob()
        CRYPTPROTECT_UI_FORBIDDEN = 0x1
        ok = fn(ctypes.byref(blob_in), None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out))
        if not ok:
            return None
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))
    except Exception:  # noqa: BLE001
        return None


def _default_path() -> str:
    env = os.environ.get("MCR_DATA_DIR")
    if env:
        os.makedirs(env, exist_ok=True)
        return os.path.join(env, "devices.json")
    base = os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    if os.name != "nt" and not os.environ.get("XDG_CONFIG_HOME"):
        base = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
    d = os.path.join(base, "MCodeRemote")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "devices.json")


class DeviceStore:
    """客户端持久化：自己的 device_id（随机 16 字节）与每台已配对 Mac 的共享密钥。"""

    def __init__(self, path: str = None):
        self.path = path or _default_path()
        self._lock = threading.Lock()
        self.self_id = ""
        self.devices = {}
        self._load()

    def _load(self):
        existed = os.path.exists(self.path)
        data = {}
        need_save = not existed
        if existed:
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                if not isinstance(loaded, dict):
                    raise ValueError("invalid devices file")
                data = loaded
            except ValueError:
                # 文件损坏：先留备份再重建，绝不悄悄丢掉旧内容
                try:
                    os.replace(self.path, self.path + ".corrupt")
                except OSError:
                    pass
                data = {}
                need_save = True
            except OSError:
                # 暂时读不了（权限等）时不要覆盖，避免抹掉已配对信息
                data = {}
                need_save = False
        self.self_id = data.get("self_id") or ""
        if not isinstance(self.self_id, str) or len(self.self_id) != 32:
            self.self_id = os.urandom(16).hex()
            need_save = True
        devs = data.get("devices")
        if isinstance(devs, dict):
            for k, v in devs.items():
                if not isinstance(v, dict):
                    continue
                entry = dict(v)
                if entry.get("secret"):
                    if os.name == "nt":
                        # 旧版明文密钥：本次加载后重写为 DPAPI 密文
                        need_save = True
                elif entry.get("secret_dpapi") and os.name == "nt":
                    try:
                        raw = _dpapi_call("CryptUnprotectData", base64.b64decode(entry["secret_dpapi"]))
                    except Exception:  # noqa: BLE001
                        raw = None
                    if raw:
                        entry["secret"] = raw.decode("ascii", "ignore")
                    # 解密失败（换机/换用户等）时该条目等同未配对，等待用户重新配对
                self.devices[k] = entry
        if need_save:
            self._save()

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            out = {}
            for k, v in self.devices.items():
                entry = dict(v)
                if os.name == "nt":
                    secret = entry.pop("secret", None)
                    if secret:
                        protected = _dpapi_call("CryptProtectData", str(secret).encode("ascii", "ignore"))
                        if protected is not None:
                            entry["secret_dpapi"] = base64.b64encode(protected).decode("ascii")
                        else:
                            entry["secret"] = secret  # DPAPI 不可用时回退明文
                out[k] = entry
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"self_id": self.self_id, "devices": out}, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except OSError:
            pass

    def secret_for(self, host_device_id: str):
        if not host_device_id:
            return None
        with self._lock:
            d = self.devices.get(host_device_id)
            if not d:
                return None
            try:
                s = bytes.fromhex(d.get("secret", ""))
            except ValueError:
                return None
            return s if len(s) == 32 else None

    def is_paired(self, host_device_id: str) -> bool:
        return self.secret_for(host_device_id) is not None

    def remember(self, host_device_id: str, name: str, secret_hex: str, ip: str = "", port: int = 0):
        if not host_device_id or not secret_hex:
            return
        with self._lock:
            self.devices[host_device_id] = {"name": name or "Mac", "secret": secret_hex, "ip": ip, "port": port}
            self._save()

    def update_address(self, host_device_id: str, ip: str, port: int):
        if not host_device_id:
            return
        with self._lock:
            d = self.devices.get(host_device_id)
            if d is not None:
                d["ip"] = ip
                d["port"] = port
                self._save()

    def forget(self, host_device_id: str):
        with self._lock:
            if self.devices.pop(host_device_id, None) is not None:
                self._save()

    def paired_count(self) -> int:
        with self._lock:
            return len(self.devices)
