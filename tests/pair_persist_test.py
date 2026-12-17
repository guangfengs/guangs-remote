"""跨重启配对保留测试（隔离数据目录与端口，不触碰正式配对记录）。

流程：
  1. 启动被控端（MCR_TEST_AUTO_ALLOW_PAIRING=1 自动放行本机弹窗），客户端核对两端 SAS 一致后发 pair_confirm；
  2. 检查双方磁盘上都写入了 hostId / deviceId / secret；
  3. 新设备在端上取消配对时被拒绝；
  4. 重启被控端 + 重新实例化客户端 DeviceStore（模拟两台程序都重启）；
  5. 客户端直接带 proof 重连：不再弹出配对，welcome 校验 host_proof 通过。
用法：MCR_TEST_PORT=47900 MCR_TEST_DATA_DIR=/tmp/mcr_pair_persist client/.venv/bin/python tests/pair_persist_test.py
"""
import json
import os
import re
import signal
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))

PORT = int(os.environ.get("MCR_TEST_PORT", "47900"))
DATA = os.environ.get("MCR_TEST_DATA_DIR", "/tmp/mcr_pair_persist_data")
LOG = os.environ.get("MCR_TEST_HOST_LOG", f"/tmp/mcr_pair_persist_{PORT}.log")
HOST_BIN = os.environ.get("MCR_HOST_BIN", "/Applications/MCodeRemoteHost.app/Contents/MacOS/MCodeRemoteHost")

os.environ["MCR_DATA_DIR"] = DATA
from mcr_proto import open_control, finalize_welcome, pair_sas  # noqa: E402
from mcr_devices import DeviceStore  # noqa: E402


def log_text():
    try:
        return open(LOG, encoding="utf-8", errors="replace").read()
    except OSError:
        return ""


def wait_log(pattern, timeout=6.0, start=0):
    end = time.time() + timeout
    while time.time() < end:
        m = re.findall(pattern, log_text()[start:])
        if m:
            return m[-1]
        time.sleep(0.1)
    raise AssertionError(f"log timeout: {pattern}")


def start_host():
    env = os.environ.copy()
    for k in ("MCR_AUTO_APPROVE", "MCR_NO_PROMPT", "MCR_DEBUG", "MCR_LOG_FILE", "MCR_DATA_DIR", "MCR_PORT", "MCR_TEST_PAIR_CODE_LOG", "MCR_TEST_AUTO_ALLOW_PAIRING"):
        env.pop(k, None)
    env.update({
        "MCR_PORT": str(PORT),
        "MCR_DATA_DIR": DATA,
        "MCR_DEBUG": "1",
        "MCR_LOG_FILE": LOG,
        "MCR_NO_PROMPT": "1",
        "MCR_TEST_AUTO_ALLOW_PAIRING": "1",  # 测试跳过本机点「允许连接」；正式运行不设此变量
        "MCR_TEST_PAIR_CODE_LOG": "1",  # 测试需从日志核对被控端 SAS；正式运行不设此变量
    })
    p = subprocess.Popen([HOST_BIN], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # 等被控端打印 host started 并完成显示器枚举
    wait_log(r"host started:.*", timeout=8.0)
    time.sleep(1.0)
    return p


def stop_host(p):
    try:
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=5)
    except Exception:  # noqa: BLE001
        try:
            p.kill()
        except Exception:  # noqa: BLE001
            pass


def main():
    subprocess.run(["rm", "-rf", DATA], check=False)
    try:
        os.remove(LOG)
    except OSError:
        pass
    os.makedirs(DATA, exist_ok=True)

    print("== 第一次启动：新设备配对 ==")
    host = start_host()
    try:
        store = DeviceStore()
        assert store.path == os.path.join(DATA, "devices.json"), store.path
        host_id_before = store.self_id
        ch, info = open_control("127.0.0.1", PORT, "持久化测试机", device_id=store.self_id, secret_lookup=store.secret_for)
        msg = ch.recv_json()
        assert msg.get("t") == "pair" and msg.get("need") is True and msg.get("v") == 3, msg
        sas = pair_sas(info["session_bytes"], info["salt"])
        assert len(sas) == 6 and sas.isdigit(), sas
        host_sas = wait_log(r"sas=(\d{6})", timeout=4.0)
        assert host_sas == sas, f"两端 SAS 不一致：host={host_sas} client={sas}"
        ch.send_json({"t": "pair_confirm"})
        m3 = ch.recv_json()
        assert m3.get("t") == "welcome" and m3.get("ok") is True and m3.get("paired") is True, m3
        keys, new_secret = finalize_welcome(m3, info)
        assert new_secret is not None
        assert "token" not in m3, "welcome 不应再下发明文 token"
        assert len(keys["video_auth_key"]) == 32 and len(keys["file_auth_key"]) == 32, keys.keys()
        store.remember(info["host_device_id"], m3.get("name", "Mac"), new_secret, "127.0.0.1", PORT)
        ch.send_json({"t": "bye"})
        ch.close()
        time.sleep(0.5)

        # 新设备在客户端取消配对：被控端返回 denied 且不写入任何配对记录
        time.sleep(3.2)  # 等同一 IP 的 3 秒配对冷却结束
        chx, infox = open_control("127.0.0.1", PORT, "取消测试机", device_id="", quality="native")
        mx = chx.recv_json()
        assert mx.get("t") == "pair" and mx.get("v") == 3, mx
        chx.send_json({"t": "pair_cancel"})
        mdeny = chx.recv_json()
        assert mdeny.get("t") == "welcome" and mdeny.get("ok") is False and mdeny.get("reason") == "denied", mdeny
        chx.close()
        time.sleep(3.2)  # 等同一 IP 的 3 秒配对冷却结束，避免影响后续重启后的测试

        # 双方磁盘都持久化了
        with open(os.path.join(DATA, "trusted_devices.json"), encoding="utf-8") as fh:
            host_disk = json.load(fh)
        assert host_disk["hostId"] == info["host_device_id"], host_disk
        assert store.self_id in host_disk["devices"], list(host_disk["devices"])
        assert host_disk["devices"][store.self_id]["secret"] == new_secret
        with open(store.path, encoding="utf-8") as fh:
            client_disk = json.load(fh)
        assert client_disk["self_id"] == host_id_before
        assert client_disk["devices"][info["host_device_id"]]["secret"] == new_secret
        assert oct(os.stat(store.path).st_mode & 0o777) == "0o600"
        assert oct(os.stat(os.path.join(DATA, "trusted_devices.json")).st_mode & 0o777) == "0o600"
        print("PASS 配对信息已写入双方磁盘（hostId / self_id / secret 持久化，权限 0600）")
    finally:
        stop_host(host)
        time.sleep(0.4)

    print("== 重启被控端与客户端：免配对码重连 ==")
    host = start_host()
    try:
        log_start = len(log_text())
        store2 = DeviceStore()  # 重新从磁盘加载，模拟客户端重启
        assert store2.self_id == host_id_before, "client self_id 未保留"
        assert store2.secret_for(info["host_device_id"]) == bytes.fromhex(new_secret), "client 未读到已保存密钥"
        ch2, info2 = open_control("127.0.0.1", PORT, "持久化测试机", device_id=store2.self_id, secret_lookup=store2.secret_for)
        m4 = ch2.recv_json()
        assert m4.get("t") == "welcome" and m4.get("ok") is True, m4
        assert m4.get("paired") is False, "已配对设备不应再次下发新配对"
        keys2, new_secret2 = finalize_welcome(m4, info2)
        assert new_secret2 is None and "host_proof" in m4
        assert "auth: trusted device" in log_text()[log_start:], "被控端未走已信任设备路径"
        ch2.send_json({"t": "bye"})
        ch2.close()
        print("PASS 双端重启后免配对码直连，双向 HMAC 校验通过")
    finally:
        stop_host(host)

    print("== 损坏的客户端凭据文件先备份再重建（不静默丢弃） ==")
    tmp_path = os.path.join(DATA, "corrupt_devices.json")
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write("{not valid json")
    s3 = DeviceStore(path=tmp_path)
    assert os.path.exists(tmp_path + ".corrupt"), "损坏文件未备份"
    assert len(s3.self_id) == 32
    print("PASS 损坏文件已备份为 .corrupt 并重建")

    print("PAIR PERSIST TEST PASS")


if __name__ == "__main__":
    main()
