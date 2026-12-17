"""guang's 远程 — 局域网 UDP 广播发现被控端。"""
import json
import socket
import time
import uuid

from mcr_proto import BASE_PORT, DISCOVERY_OFFSET


def broadcast_targets():
    targets = {"255.255.255.255"}
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip.startswith("127."):
                continue
            parts = ip.split(".")
            if len(parts) == 4:
                targets.add(".".join(parts[:3] + ["255"]))
    except OSError:
        pass
    return list(targets)


def discover(timeout: float = 1.4, base_port: int = BASE_PORT):
    """广播探测局域网内的 guang's 远程被控端。返回按名称排序的设备列表：
    [{"device": host_id, "name": 显示名, "host": 主机名, "ip": "...", "port": 47800}]
    """
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    except OSError:
        return []
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    except OSError:
        pass
    try:
        sock.bind(("", 0))
    except OSError:
        sock.close()
        return []
    sock.settimeout(0.15)
    nonce = uuid.uuid4().hex
    payload = json.dumps({"mcr": "discover", "v": 2, "nonce": nonce}).encode("utf-8")
    dport = base_port + DISCOVERY_OFFSET
    for _ in range(2):
        for t in broadcast_targets():
            try:
                sock.sendto(payload, (t, dport))
            except OSError:
                pass
    found = {}
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            data, addr = sock.recvfrom(4096)
        except socket.timeout:
            continue
        except OSError:
            break
        try:
            obj = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if obj.get("mcr") != "announce" or obj.get("nonce") != nonce:
            continue
        port = int(obj.get("port") or base_port)
        ip = obj.get("ip") or addr[0]
        if not ip or ip.startswith("127."):
            ip = addr[0]
        dev = obj.get("device") or f"{ip}:{port}"
        found[dev] = {
            "device": str(dev),
            "name": str(obj.get("name") or "Mac"),
            "host": str(obj.get("host") or ""),
            "ip": ip,
            "port": port,
        }
    sock.close()
    return sorted(found.values(), key=lambda d: (d["name"], d["ip"]))
