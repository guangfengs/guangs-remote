"""客户端单实例保护测试（offscreen）：重复启动不开启第二个实例，并唤起已有窗口；崩溃残留锁可恢复。

运行：client/.venv/bin/python tests/single_instance_test.py
"""
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = os.path.join(ROOT, "client", "main.py")
PY = sys.executable

tmp = tempfile.mkdtemp(prefix="mcr_single_")
env = os.environ.copy()
env["QT_QPA_PLATFORM"] = "offscreen"
env["QT_LOGGING_RULES"] = "qt.qpa.fonts=false"
env["XDG_STATE_HOME"] = os.path.join(tmp, "state")
for k in ("MCR_AUTOCONNECT", "MCR_TEST_SHOT", "MCR_TEST_QUIT", "LOCALAPPDATA", "MCR_TEST_SHOT_DELAY"):
    env.pop(k, None)
LOG = os.path.join(env["XDG_STATE_HOME"], "MCodeRemote", "logs", "client.log")

fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(extra)) if extra and not cond else ""))
    if not cond:
        fails.append(name)


def log_text():
    try:
        return open(LOG, encoding="utf-8", errors="replace").read()
    except OSError:
        return ""


def wait_until(pred, timeout=12.0, msg=""):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    raise AssertionError("timeout waiting: " + msg)


p1 = subprocess.Popen([PY, MAIN], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    wait_until(lambda: "作为主实例启动" in log_text(), 15, "primary started")
    check("首个实例正常启动并持有单实例锁", p1.poll() is None)

    t0 = time.time()
    p2 = subprocess.run([PY, MAIN], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    elapsed = time.time() - t0
    check("再次启动直接退出，不重复运行", p2.returncode == 10 and elapsed < 12, (p2.returncode, round(elapsed, 2)))
    check("日志记录阻止了重复启动", "已有客户端实例在运行，本次启动直接退出" in log_text())
    wait_until(lambda: "收到再次启动通知" in log_text(), 6, "activation notified")
    check("已有实例收到唤起窗口通知", "收到再次启动通知" in log_text())
    check("首个实例仍在运行", p1.poll() is None)
finally:
    try:
        p1.kill()
        p1.wait(timeout=5)
    except Exception:  # noqa: BLE001
        pass

# 模拟异常退出留下锁文件：新实例应能识别旧 PID 已结束并正常作为主实例启动
env3 = dict(env)
env3["MCR_TEST_QUIT"] = "2"
p3 = subprocess.Popen([PY, MAIN], env=env3, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    wait_until(lambda: log_text().count("作为主实例启动") >= 2, 15, "stale lock recovered")
    check("崩溃残留锁可自动恢复", log_text().count("作为主实例启动") >= 2)
    p3.wait(timeout=15)
    check("恢复后的新实例正常退出", p3.returncode == 0, p3.returncode)
finally:
    if p3.poll() is None:
        p3.kill()
        p3.wait(timeout=5)

print("\nRESULT:", "ALL PASS" if not fails else f"{len(fails)} FAILED: {fails}")
sys.stdout.flush()
os._exit(1 if fails else 0)
