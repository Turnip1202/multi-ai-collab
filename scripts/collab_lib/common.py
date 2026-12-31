#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""collab 协议的通用常量、异常与基础工具。"""

from __future__ import annotations

import argparse
import contextlib
import hmac
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))

DEFAULT_CONFIG = {
    "lock_ttl_seconds": 60,
    "lock_wait_seconds": 60,
    "lock_poll_seconds": 1.0,
    "heartbeat_timeout_seconds": 900,
    "read_write_conflict": "block",  # block | warn
    "auth_mode": "warn",             # off | warn | strict
}

TASK_STATUSES = (
    "pending", "in_progress", "waiting", "blocked",
    "completed", "failed", "cancelled",
)
ACTIVE_TASK_STATUSES = ("in_progress",)
DONE_TASK_STATUSES = ("completed", "failed", "cancelled")
PRIORITIES = ("low", "medium", "high", "urgent")
AGENT_STATUSES = ("idle", "working", "waiting", "blocked", "offline")
WAIT_KINDS = ("file_conflict", "dependency", "owner_offline", "stolen", "manual", "blocked", "external_input")
AGENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
TASK_RE = re.compile(r"^TASK-(\d+)$")
MSG_RE = re.compile(r"^MSG-(\d+)$")
MAX_TAKEOVER_FAILURES = 5
BOARD_DIR_NAME = "ai-collab-board"
DONE_RENDER_LIMIT = 20
ARCHIVED_TASKS_LIMIT = 2000
WAIT_HEARTBEAT_SECONDS = 60.0


class ProtocolError(Exception):
    exit_code = 2


class ConflictError(ProtocolError):
    exit_code = 3


class LockTimeoutError(ProtocolError):
    exit_code = 4


class DependencyError(ProtocolError):
    exit_code = 5


class WaitTimeoutError(ProtocolError):
    exit_code = 5


def now() -> datetime:
    return datetime.now(TZ)


def now_iso() -> str:
    return now().isoformat(timespec="seconds")


def parse_iso(value):
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt


def parse_date_cutoff(value: str):
    text = str(value or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", text):
        try:
            dt = datetime.strptime(text, "%Y-%m-%d")
        except ValueError:
            raise ProtocolError(f"非法日期: {value}（应为 YYYY-MM-DD）")
        return dt.replace(tzinfo=TZ)
    dt = parse_iso(text)
    if dt is None:
        raise ProtocolError(f"非法时间/日期: {value}")
    return dt


def canonical_path(value: str, workspace: Path) -> str:
    """规范化为相对共享工作目录的真实路径；目录外路径用绝对路径。"""
    raw = str(value or "").strip().replace("\\", "/")
    if not raw:
        return ""
    ws = os.path.realpath(str(workspace))
    try:
        if os.path.isabs(raw) or re.match(r"^[A-Za-z]:/", raw):
            resolved = os.path.realpath(raw)
        else:
            resolved = os.path.realpath(os.path.join(ws, raw))
    except OSError:
        resolved = raw
    try:
        rel = os.path.relpath(resolved, ws)
    except ValueError:
        rel = None
    if rel is not None and rel != ".." and not rel.startswith(".." + os.sep):
        text = rel.replace(os.sep, "/")
    else:
        text = resolved.replace("\\", "/")
    if text.startswith("./"):
        text = text[2:]
    if os.name == "nt":
        text = text.lower()
    return text


def paths_overlap(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    a2, b2 = a.rstrip("/"), b.rstrip("/")
    return a2.startswith(b2 + "/") or b2.startswith(a2 + "/")


def package_parent_dir() -> Path:
    """返回 collab_lib/ 的上一级，也就是部署时 collab.py 所在目录。"""
    return Path(__file__).resolve().parent.parent


def read_json(path: Path, retries: int = 3, delay: float = 0.05):
    path = Path(path)
    last_exc = None
    for attempt in range(retries + 1):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            raise ProtocolError(f"文件不存在: {path}")
        except (PermissionError, OSError, json.JSONDecodeError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(delay)
    if isinstance(last_exc, json.JSONDecodeError):
        raise ProtocolError(f"JSON 解析失败: {path} ({last_exc})")
    raise ProtocolError(f"读取失败: {path} ({last_exc})")


def atomic_write_text(path: Path, text: str):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        last_exc = None
        for _ in range(10):
            try:
                os.replace(tmp, path)
                return
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.05)
        if last_exc is not None:
            raise last_exc
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def atomic_write_json(path: Path, data):
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _md_cell(value) -> str:
    if value is None:
        return "-"
    text = str(value).replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()
    return text or "-"


def _md_table(headers, rows) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_md_cell(c) for c in row) + " |")
    return "\n".join(lines)
