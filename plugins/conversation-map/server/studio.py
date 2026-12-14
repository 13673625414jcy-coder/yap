"""按工作区和地图根会话保存 Yap 工作台。只存用户确认的本地记录。"""

from contextlib import contextmanager
import json
from math import isfinite
import os
from pathlib import Path
import re
import tempfile


SECTIONS = ("mistakes", "decisions", "evidence", "tasks", "templates")
MAX_BYTES = 256 * 1024
MAX_INTEGER = 2 ** 53 - 1
INVALID_KEYS = {"__proto__", "constructor", "prototype"}


def valid_value(value, depth=0):
    if depth > 12:
        return False
    if isinstance(value, dict):
        return all(key not in INVALID_KEYS and valid_value(child, depth + 1) for key, child in value.items())
    if isinstance(value, list):
        return all(valid_value(child, depth + 1) for child in value)
    if type(value) is int:
        return abs(value) <= MAX_INTEGER
    if type(value) is float:
        return isfinite(value)
    return value is None or isinstance(value, (str, bool))


def valid_record(record):
    if not isinstance(record, dict) or set(record) != {"revision", "data"}:
        return False
    revision, data = record["revision"], record["data"]
    if type(revision) is not int or not 0 <= revision <= MAX_INTEGER:
        return False
    if not isinstance(data, dict) or set(data) != set(SECTIONS):
        return False
    return all(isinstance(rows, list) and all(isinstance(row, dict) for row in rows)
               for rows in data.values()) and valid_value(data)


def read_record(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("工作台记录路径无效。")
    try:
        with path.open("rb") as file:
            raw = file.read(MAX_BYTES + 1)
        if len(raw) <= MAX_BYTES:
            record = json.loads(raw.decode("utf-8"))
            if valid_record(record):
                return record
    except FileNotFoundError:
        return {"revision": 0, "data": {section: [] for section in SECTIONS}}
    except (ValueError, RecursionError):
        pass
    # 文件受损不能当成空记录，否则一次保存会覆盖原来的笔记。
    raise ValueError("工作台本地记录无法读取，已停止写入并保留原文件。")


@contextmanager
def record_lock(path):
    # 锁定固定的旁路文件，防止原子替换后另一个进程锁到不同的文件。
    lock = path.with_suffix(".lock")
    if lock.is_symlink():
        raise ValueError("工作台写入锁无效。")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def studio_records(arguments):
    root = Path(os.environ.get("PLUGIN_DATA", ""))
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("工作台存储不可用，请在 Codex 的 Yap 页签中打开。")
    key, thread = arguments.get("workspaceKey"), arguments.get("threadId")
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{24}", key):
        raise ValueError("工作区标识无效，请重新载入地图。")
    if not isinstance(thread, str) or not re.fullmatch(r"(?i)[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", thread):
        raise ValueError("地图根会话标识无效。")
    directory = root / "studio-v1"
    if directory.is_symlink():
        raise ValueError("工作台存储路径无效。")
    path = directory / f"{key}-{thread.lower()}.json"
    if "data" not in arguments and "revision" not in arguments:
        return read_record(path)
    record = {"revision": arguments.get("revision"), "data": arguments.get("data")}
    if not valid_record(record) or record["revision"] >= MAX_INTEGER:
        raise ValueError("工作台保存参数无效，请重新载入工作台后再试。")
    record["revision"] += 1
    encoded = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_BYTES:
        raise ValueError("本张地图的工作台记录已超过 256 KB，请缩短内容或清理不再需要的记录。")
    directory.mkdir(mode=0o700, exist_ok=True)
    with record_lock(path):
        if read_record(path)["revision"] != arguments["revision"]:
            raise ValueError("其他页签已更新，请重新载入工作台后再试。")
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".studio-", delete=False) as file:
            temporary = Path(file.name)
            try:
                file.write(encoded)
                file.close()
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
    return record
