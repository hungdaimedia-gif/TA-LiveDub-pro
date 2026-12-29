"""Lưu và mở dự án HDS-Play (.hdsplay, định dạng JSON nhẹ, ghi atomic)."""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

PROJECT_VERSION = 1
RECENT_MAX = 10


def _recent_file(data_dir: str | Path) -> Path:
    return Path(data_dir) / "projects" / "_recent.json"


def load_recent(data_dir: str | Path) -> list[str]:
    """Trả về danh sách file .hdsplay gần đây còn tồn tại."""
    rf = _recent_file(data_dir)
    if not rf.exists():
        return []
    try:
        items = json.loads(rf.read_text(encoding="utf-8"))
        if not isinstance(items, list):
            return []
        return [str(p) for p in items if isinstance(p, str) and Path(p).exists()]
    except Exception:  # noqa: BLE001
        return []


def record_recent(data_dir: str | Path, path: str | Path) -> list[str]:
    """Đưa đường dẫn dự án lên đầu danh sách gần đây (ghi atomic)."""
    rf = _recent_file(data_dir)
    rf.parent.mkdir(parents=True, exist_ok=True)
    p_str = str(Path(path).resolve())
    items = [x for x in load_recent(data_dir) if str(Path(x).resolve()) != p_str]
    items.insert(0, p_str)
    items = items[:RECENT_MAX]
    tmp = rf.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, rf)
    return items


def sanitize_filename(name: str, fallback: str = "du_an") -> str:
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", (name or "").strip())
    clean = re.sub(r"\s+", " ", clean).strip(" ._")
    return (clean[:80] if clean else fallback)


def save_project(path: str | Path, data: dict[str, Any]) -> Path:
    """Ghi dự án ra file .hdsplay theo kiểu atomic (.tmp -> replace) để không hỏng file khi mất điện."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": PROJECT_VERSION,
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        **data,
    }
    tmp = target.with_suffix(target.suffix + ".tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, target)
    return target


def load_project(path: str | Path) -> dict[str, Any]:
    """Đọc file .hdsplay và kiểm tra cấu trúc cơ bản."""
    p = Path(path)
    with open(p, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or "version" not in data:
        raise ValueError("File dự án .hdsplay không hợp lệ.")
    return data

