#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Collab 的消息信箱能力。"""

from __future__ import annotations

from .common import *

class MessagesMixin:
        def _inbox(self, agent: str) -> Path:
            return self.inbox_dir / self.require_agent_id(agent)

        def _archived_inbox_files(self, recipient: str):
            proc_dir = self.archive_dir / "inbox" / self.require_agent_id(recipient)
            if not proc_dir.exists():
                return []
            return sorted(proc_dir.rglob("*.json"))

        def message_send(
            self, sender, recipient, subject, content, mtype="notice",
            related_task_id=None, request_id=None, allow_unregistered=False,
        ):
            self.load_agent(sender)
            self.require_agent_id(recipient)
            if not allow_unregistered:
                self.load_agent(recipient)
            if not (subject or "").strip():
                raise ProtocolError("--subject 不能为空")
            rid = str(request_id).strip() if request_id is not None else None
            if rid == "":
                raise ProtocolError("--request-id 不能为空")
            box = self._inbox(recipient)
            proc = box / "processed"
            seq_path = box / ".seq"
            idempotent, archived, msg, mid = False, False, None, None
            with self.hold_lock(f"inbox-{recipient}", sender, f"向 {recipient} 发送消息"):
                box.mkdir(parents=True, exist_ok=True)
                proc.mkdir(parents=True, exist_ok=True)
                archived_files = self._archived_inbox_files(recipient)
                if rid:
                    candidates = list(box.glob("*.json")) + list(proc.glob("*.json")) + archived_files
                    for p in candidates:
                        try:
                            existing = read_json(p)
                        except ProtocolError:
                            continue
                        if isinstance(existing, dict) and existing.get("request_id") == rid:
                            msg = dict(existing)
                            msg["_idempotent"] = True
                            if p in archived_files:
                                msg["_archived"] = True
                                archived = True
                            idempotent = True
                            break
                if not idempotent:
                    max_no = 0
                    try:
                        max_no = max(0, int(seq_path.read_text(encoding="utf-8").strip()) - 1)
                    except (OSError, ValueError):
                        max_no = 0
                    for p in list(box.glob("*.json")) + list(proc.glob("*.json")):
                        m = MSG_RE.match(p.stem)
                        if m:
                            max_no = max(max_no, int(m.group(1)))
                    for p in archived_files:
                        try:
                            data = read_json(p)
                            m = MSG_RE.match(str((data or {}).get("message_id") or ""))
                            if m:
                                max_no = max(max_no, int(m.group(1)))
                        except ProtocolError:
                            continue
                    next_no = max_no + 1
                    atomic_write_text(seq_path, f"{next_no + 1}\n")
                    mid = f"MSG-{next_no:03d}"
                    msg = {
                        "message_id": mid, "from": sender, "to": recipient, "created_at": now_iso(),
                        "type": mtype, "subject": subject.strip(), "content": content or "",
                        "related_task_id": self.norm_tid(related_task_id) if related_task_id else None,
                        "status": "unread", "request_id": rid,
                    }
                    atomic_write_json(box / f"{mid}.json", msg)
            if idempotent:
                return msg
            self.update_agent(sender, last_completed_action=f"发送消息 {mid} 给 {recipient}")
            self.log(sender, "INFO", f"发送消息 {mid} 给 {recipient}: {subject.strip()}")
            return msg

        def message_status(self, agent: str, message_id: str) -> dict:
            self.require_agent_id(agent)
            mid = str(message_id or "").strip().upper()
            if not MSG_RE.match(mid):
                raise ProtocolError(f"非法消息 ID: {message_id}")
            box = self._inbox(agent)
            proc = box / "processed"
            candidates = [
                ("inbox", box / f"{mid}.json"),
                ("processed", proc / f"{mid}.json"),
            ]
            for location, path in candidates:
                if path.exists():
                    data = read_json(path)
                    return {
                        "message_id": mid, "agent": agent, "location": location,
                        "status": data.get("status") or ("unread" if location == "inbox" else "read"),
                        "from": data.get("from"), "to": data.get("to"),
                        "created_at": data.get("created_at"), "read_at": data.get("read_at"),
                        "path": str(path),
                    }
            for path in self._archived_inbox_files(agent):
                try:
                    data = read_json(path)
                except ProtocolError:
                    continue
                if isinstance(data, dict) and self.norm_tid(data.get("message_id")) == mid:
                    return {
                        "message_id": mid, "agent": agent, "location": "archive",
                        "status": data.get("status") or "archived",
                        "from": data.get("from"), "to": data.get("to"),
                        "created_at": data.get("created_at"), "read_at": data.get("read_at"),
                        "path": str(path),
                    }
            raise ProtocolError(f"消息不存在: {mid}（agent={agent}，未读/已读/归档中均未找到）")

        def message_list(self, agent: str, include_read: bool = False):
            self.require_agent_id(agent)
            box = self._inbox(agent)
            paths = []
            if box.exists():
                paths.extend(sorted(box.glob("*.json")))
            proc = box / "processed"
            if include_read and proc.exists():
                paths.extend(sorted(proc.glob("*.json")))
            messages = []
            for p in paths:
                try:
                    data = read_json(p)
                except ProtocolError:
                    continue
                if isinstance(data, dict):
                    messages.append(data)
            messages.sort(key=lambda m: (m.get("created_at") or "", m.get("message_id") or ""))
            return messages

        def message_read(self, agent: str, message_id: str):
            self.load_agent(agent)
            mid = str(message_id or "").strip().upper()
            if not MSG_RE.match(mid):
                raise ProtocolError(f"非法消息 ID: {message_id}")
            box = self._inbox(agent)
            proc = box / "processed"
            proc.mkdir(parents=True, exist_ok=True)
            src, dst = box / f"{mid}.json", proc / f"{mid}.json"
            if not src.exists():
                if dst.exists():
                    raise ProtocolError(f"消息 {mid} 已读取（位于 processed/）")
                raise ProtocolError(f"消息不存在: {mid}")
            data = read_json(src)
            data["status"] = "read"
            data["read_at"] = now_iso()
            atomic_write_json(src, data)
            os.replace(src, dst)
            self.update_agent(agent, last_completed_action=f"读取消息 {mid}")
            self.log(agent, "INFO", f"读取消息 {mid}: {data.get('subject')}")
            return data

        def message_wait(self, agent: str, timeout: float = 300.0, sender_filter=None, interval: float = 1.0):
            self.load_agent(agent)
            deadline = time.monotonic() + max(0.0, float(timeout))
            interval = max(0.05, float(interval))
            last_beat = 0.0
            while True:
                now_mono = time.monotonic()
                if last_beat == 0.0 or now_mono - last_beat >= WAIT_HEARTBEAT_SECONDS:
                    try:
                        self.update_agent(agent, heartbeat=True)
                    except ProtocolError:
                        pass
                    last_beat = now_mono
                messages = [
                    m for m in self.message_list(agent, include_read=False)
                    if not sender_filter or m.get("from") == sender_filter
                ]
                if messages:
                    return messages
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise WaitTimeoutError(
                        f"等待消息超时（{float(timeout):g}s）"
                        + (f"，仅等待来自 {sender_filter} 的消息" if sender_filter else "")
                    )
                time.sleep(min(interval, remaining))
