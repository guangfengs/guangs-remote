"""guang's 远程 — 互传文件与文字：本地持久化存储（文字按条保存为独立 txt，文件单独落盘）。"""
import json
import logging
import os
import threading
import time
from datetime import datetime

log = logging.getLogger("mcr.share")


def share_root() -> str:
    env = os.environ.get("MCR_DATA_DIR")
    if env:
        return os.path.join(env, "share")
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "MCodeRemote", "share")
    base = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
    return os.path.join(base, "MCodeRemote", "share")


class ShareStore:
    """互传历史与落盘：texts/ 每条收到的文字一个独立 txt；files/ 收到的文件；history.json 索引。"""

    def __init__(self, root: str = None):
        self.root = root or share_root()
        self.texts_dir = os.path.join(self.root, "texts")
        self.files_dir = os.path.join(self.root, "files")
        self.history_path = os.path.join(self.root, "history.json")
        self._lock = threading.Lock()
        self.entries = []
        try:
            os.makedirs(self.texts_dir, exist_ok=True)
            os.makedirs(self.files_dir, exist_ok=True)
        except OSError as exc:
            log.warning("create share dirs failed: %s", exc)
        self._load()

    def _load(self):
        try:
            with open(self.history_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            entries = data.get("entries") if isinstance(data, dict) else data
            if isinstance(entries, list):
                self.entries = [e for e in entries if isinstance(e, dict)]
        except (OSError, ValueError):
            pass

    def _save_locked(self):
        try:
            tmp = self.history_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"entries": self.entries}, fh, ensure_ascii=False)
            os.replace(tmp, self.history_path)
            try:
                os.chmod(self.history_path, 0o600)
            except OSError:
                pass
        except OSError as exc:
            log.warning("save share history failed: %s", exc)

    @staticmethod
    def _stamp(ts: float) -> str:
        return datetime.fromtimestamp(ts).strftime("%Y%m%d-%H%M%S")

    @staticmethod
    def unique_name(directory: str, name: str) -> str:
        name = os.path.basename(name) or "item"
        base, ext = os.path.splitext(name)
        cand = name
        i = 1
        while os.path.exists(os.path.join(directory, cand)):
            cand = f"{base} ({i}){ext}"
            i += 1
        return cand

    def snapshot(self):
        with self._lock:
            return [dict(e) for e in self.entries]

    def add_text(self, direction, peer, text, msg_id=None, ts=None, status="delivered", save_file=None):
        msg_id = msg_id or os.urandom(8).hex()
        ts = float(ts if ts is not None else time.time())
        if save_file is None:
            save_file = direction == "in"
        saved_name = None
        saved_path = None
        if save_file:
            with self._lock:
                base = f"{self._stamp(ts)}-{msg_id[:8]}.txt"
                name = self.unique_name(self.texts_dir, base)
                path = os.path.join(self.texts_dir, name)
                try:
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write(text)
                    saved_name, saved_path = name, path
                except OSError as exc:
                    log.warning("save received text failed: %s", exc)
        entry = {
            "id": msg_id,
            "kind": "text",
            "dir": direction,
            "peer": peer or "",
            "text": text,
            "ts": ts,
            "status": status,
        }
        if saved_name:
            entry["name"] = saved_name
            entry["path"] = saved_path
        with self._lock:
            self.entries.append(entry)
            if len(self.entries) > 2000:
                del self.entries[:-2000]
            self._save_locked()
        return dict(entry)

    def add_file(self, direction, peer, names, msg_id=None, ts=None, status="delivered", paths=None):
        msg_id = msg_id or os.urandom(8).hex()
        ts = float(ts if ts is not None else time.time())
        entry = {
            "id": msg_id,
            "kind": "file",
            "dir": direction,
            "peer": peer or "",
            "names": list(names or []),
            "ts": ts,
            "status": status,
        }
        if paths:
            entry["paths"] = list(paths)
        with self._lock:
            self.entries.append(entry)
            if len(self.entries) > 2000:
                del self.entries[:-2000]
            self._save_locked()
        return dict(entry)

    def update_status(self, msg_id, status):
        if not msg_id:
            return
        with self._lock:
            changed = False
            for e in reversed(self.entries):
                if e.get("id") == msg_id:
                    e["status"] = status
                    changed = True
                    break
            if changed:
                self._save_locked()
