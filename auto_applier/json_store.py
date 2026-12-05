"""Crash-safe JSON persistence for the auto-applier's state files.

atomic_write_json: write to a temp file, fsync, keep the previous good version as <file>.bak,
then os.replace() so a crash or a concurrent reader never sees a half-written file.

load_json: read <file>, falling back to <file>.bak. A file that exists but can't be parsed is
copied aside to <file>.corrupt-<timestamp> (never silently overwritten) before falling back.
"""
import copy
import json
import os
import shutil
import threading
import time
from typing import Any


def _parses(path: str) -> bool:
    try:
        with open(path, "r", encoding="utf-8") as f:
            json.load(f)
        return True
    except Exception:
        return False


def atomic_write_json(path: str, data: Any, indent: int = 2) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp_path = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=indent)
            f.flush()
            os.fsync(f.fileno())
        if os.path.exists(path) and _parses(path):
            shutil.copy2(path, path + ".bak")
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def load_json(path: str, default: Any) -> Any:
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            try:
                shutil.copy2(path, f"{path}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}")
            except OSError:
                pass
    bak = path + ".bak"
    if os.path.exists(bak):
        try:
            with open(bak, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return copy.deepcopy(default)
