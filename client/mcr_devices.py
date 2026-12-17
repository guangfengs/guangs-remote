"""guang's 远程 — 本机设备 ID 与已配对设备（被控端）凭证存储。"""
import json
import os
import threading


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
            self.devices = {k: v for k, v in devs.items() if isinstance(v, dict)}
        if need_save:
            self._save()

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"self_id": self.self_id, "devices": self.devices}, fh, ensure_ascii=False, indent=2)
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
