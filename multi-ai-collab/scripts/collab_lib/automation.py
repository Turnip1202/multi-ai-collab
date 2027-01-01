#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Collab 的自动化聚合查询（P0）。

本模块只做「读取、计算、建议」：
- agent_list：已注册 agent 与在线/任务/未读汇总
- task_next：当前 agent 最应该执行的下一步
- inbox_summary：未读消息与关联任务建议
- recover_suggestions：僵尸任务/离线占用的恢复建议（不自动接管）
- onboard_auto：可选自动注册后输出接入摘要

除 onboard_auto 在 agent 不存在时执行首次注册外，其余方法不修改任何状态，
也不会自动 start/resume/steal/complete/read 消息。
"""

from __future__ import annotations

from .common import *

# task_next 的建议动作优先级（数字越小越优先）
_RANK_CONTINUE = 10
_RANK_RESUME_READY = 20
_RANK_START_READY = 30
_RANK_RECOVER = 40
_RANK_CONFLICT_WAIT = 50
_RANK_DEPENDENCY_WAIT = 60
_RANK_INSPECT = 70
_RANK_INBOX = 75
_RANK_WAIT_EXTERNAL = 80
_RANK_NONE = 100

_TERMINAL = DONE_TASK_STATUSES


class AutomationMixin:
    # ------------------------------------------------------------------
    # 小工具
    # ------------------------------------------------------------------
    def _unread_count(self, agent: str) -> int:
        try:
            box = self.inbox_dir / self.require_agent_id(agent)
        except ProtocolError:
            return 0
        if not box.exists():
            return 0
        return len([p for p in box.glob("*.json") if p.is_file()])

    @staticmethod
    def _shell_command(*parts) -> str:
        return "python collab.py " + " ".join(str(x) for x in parts)

    def _task_ref(self, task: dict) -> dict:
        return {
            "task_id": task.get("task_id"),
            "title": task.get("title"),
            "status": task.get("status"),
            "wait_kind": task.get("wait_kind"),
            "owner": task.get("owner"),
            "priority": task.get("priority"),
            "progress": task.get("progress"),
            "current_step": task.get("current_step"),
            "next_action": task.get("next_action"),
            "blocked_reason": task.get("blocked_reason"),
            "depends_on": task.get("depends_on") or [],
            "locked_files": task.get("locked_files") or [],
            "read_files": task.get("read_files") or [],
            "updated_at": task.get("updated_at"),
        }

    def _readiness(self, board: dict, task: dict, agent: str):
        """返回 (unmet_dependencies, blocking_conflicts)；只读计算，不落库。"""
        unmet = self._unmet_dependencies(board, task)
        blocking = []
        if not unmet:
            conflicts = self.find_file_conflicts(
                board,
                agent,
                task.get("locked_files") or [],
                task.get("read_files") or [],
                exclude_task_id=task.get("task_id"),
            )
            blocking, _warnings = self.split_conflicts(conflicts)
        return unmet, blocking

    # ------------------------------------------------------------------
    # agent list
    # ------------------------------------------------------------------
    def agent_list(self, status_filter=None) -> dict:
        cfg = self.load_config()
        board = self.read_board()
        in_progress: dict[str, list] = {}
        for t in board.get("tasks", []):
            if t.get("status") == "in_progress" and t.get("owner"):
                in_progress.setdefault(t["owner"], []).append(t.get("task_id"))

        agents = []
        if self.agents_dir.exists():
            for p in sorted(self.agents_dir.glob("*.json")):
                try:
                    data = read_json(p)
                except ProtocolError:
                    continue
                aid = data.get("agent_id") or p.stem
                hb = parse_iso(data.get("last_heartbeat_at"))
                age = int((now() - hb).total_seconds()) if hb else None
                explicit_offline = data.get("status") == "offline"
                alive = self.agent_alive(aid, cfg)
                item = {
                    "agent_id": aid,
                    "display_name": data.get("display_name"),
                    "status": data.get("status"),
                    "alive": alive,
                    "online": alive,
                    "explicit_offline": explicit_offline,
                    "last_heartbeat_at": data.get("last_heartbeat_at"),
                    "heartbeat_age_seconds": age,
                    "current_task_id": data.get("current_task_id"),
                    "current_step": data.get("current_step"),
                    "current_files": data.get("current_files") or [],
                    "in_progress_tasks": in_progress.get(aid, []),
                    "in_progress_count": len(in_progress.get(aid, [])),
                    "unread_messages": self._unread_count(aid),
                    "credential_exists": self.credential_path(aid).exists(),
                }
                if status_filter == "online" and not alive:
                    continue
                if status_filter == "offline" and alive:
                    continue
                agents.append(item)

        online = sum(1 for a in agents if a["alive"])
        busy = sum(1 for a in agents if a["in_progress_count"] > 0)
        return {
            "collected_at": now_iso(),
            "agents": agents,
            "summary": {
                "total": len(agents),
                "online": online,
                "offline": len(agents) - online,
                "busy": busy,
            },
        }

    # ------------------------------------------------------------------
    # task next
    # ------------------------------------------------------------------
    def _classify_next(self, board: dict, task: dict, agent: str, include_blocked: bool):
        """返回 (rank, action, reason, command, extra)。"""
        status = task.get("status")
        wk = task.get("wait_kind")
        tid = task.get("task_id")
        unmet, conflicts = self._readiness(board, task, agent)
        conflict_files = sorted({f for c in conflicts for f in (c.get("files") or [])})

        extra = {
            "dependency_ready": not unmet,
            "file_conflict": bool(conflicts),
            "unmet_dependencies": unmet,
            "blocking_conflicts": conflicts,
        }

        if status == "in_progress":
            return (
                _RANK_CONTINUE, "continue", "task_in_progress",
                self._shell_command("task progress", "--agent", agent, "--task", tid),
                extra,
            )

        if status in ("waiting", "blocked"):
            if wk == "dependency":
                if not unmet and not conflicts:
                    return (
                        _RANK_RESUME_READY, "resume", "dependency_ready_and_no_conflict",
                        self._shell_command("task resume", "--agent", agent, "--task", tid),
                        extra,
                    )
                return (
                    _RANK_DEPENDENCY_WAIT, "await", "waiting_dependency",
                    self._shell_command("task await", "--agent", agent, "--task", tid, "--timeout", "300"),
                    extra,
                )
            if wk == "file_conflict":
                if not conflicts:
                    return (
                        _RANK_RESUME_READY, "resume", "file_conflict_released",
                        self._shell_command("task resume", "--agent", agent, "--task", tid),
                        extra,
                    )
                extra["conflict_files"] = conflict_files
                return (
                    _RANK_CONFLICT_WAIT, "wait_conflict", "file_conflict",
                    self._shell_command("task await", "--agent", agent, "--task", tid, "--timeout", "300"),
                    extra,
                )
            if wk == "owner_offline":
                return (
                    _RANK_RECOVER, "recover", "owner_offline",
                    self._shell_command("task recover", "--agent", agent, "--task", tid),
                    extra,
                )
            if wk == "stolen":
                return (
                    _RANK_INSPECT, "inspect", "task_was_stolen",
                    self._shell_command("task show", "--task", tid),
                    extra,
                )
            # manual / blocked / external_input / None
            rank = _RANK_WAIT_EXTERNAL if include_blocked else _RANK_NONE
            return (
                rank, "wait_external", f"waiting_{wk or 'manual'}",
                None, extra,
            )

        if status == "pending":
            owner = task.get("owner")
            unowned = owner is None
            if not unmet and not conflicts:
                if unowned:
                    return (
                        _RANK_START_READY, "claim_or_start", "unowned_ready",
                        self._shell_command("task claim", "--agent", agent, "--task", tid),
                        extra,
                    )
                return (
                    _RANK_START_READY, "start", "ready_to_start",
                    self._shell_command("task start", "--agent", agent, "--task", tid),
                    extra,
                )
            if conflicts:
                extra["conflict_files"] = conflict_files
                return (
                    _RANK_CONFLICT_WAIT, "wait_conflict", "pending_file_conflict",
                    self._shell_command("task await", "--agent", agent, "--task", tid, "--timeout", "300"),
                    extra,
                )
            return (
                _RANK_DEPENDENCY_WAIT, "await", "pending_dependency_unmet",
                self._shell_command("task await", "--agent", agent, "--task", tid, "--timeout", "300"),
                extra,
            )

        return None

    def task_next(self, agent: str, limit: int = 10, include_blocked: bool = False) -> dict:
        self.load_agent(agent)
        board = self.read_board()
        limit = max(1, min(int(limit or 10), 100))
        priority_rank = {p: i for i, p in enumerate(PRIORITIES)}

        candidates = []
        best = None  # (rank, task_id, action, reason, command, extra)
        for task in board.get("tasks", []):
            status = task.get("status")
            if status in _TERMINAL:
                continue
            owner = task.get("owner")
            if owner != agent and owner is not None:
                continue
            classified = self._classify_next(board, task, agent, include_blocked)
            if classified is None:
                continue
            rank, action, reason, command, extra = classified
            item = self._task_ref(task)
            item.update({
                "action": action,
                "reason": reason,
                "command": command,
            })
            item.update(extra)
            candidates.append(item)
            if rank < _RANK_NONE and (best is None or rank < best[0]):
                best = (rank, task.get("task_id"), action, reason, command, extra)

        # 候选排序：建议优先级 → 任务优先级 → 更新时间 → ID
        action_order = {
            "continue": 0, "resume": 1, "start": 2, "claim_or_start": 2,
            "recover": 3, "wait_conflict": 4, "await": 5, "inspect": 6,
            "read_inbox": 7, "wait_external": 8, "idle": 9,
        }
        candidates.sort(key=lambda t: (
            action_order.get(t.get("action"), 9),
            priority_rank.get(t.get("priority"), len(PRIORITIES)),
            t.get("updated_at") or "",
            t.get("task_id") or "",
        ))
        candidates = candidates[:limit]

        unread = self._unread_count(agent)
        warnings = []
        recommendation = {
            "action": "idle",
            "task_id": None,
            "reason": "no_actionable_task",
            "ready": False,
            "command": None,
        }

        if best is not None:
            _rank, tid, action, reason, command, extra = best
            recommendation = {
                "action": action,
                "task_id": tid,
                "reason": reason,
                "ready": action in ("continue", "resume", "start", "claim_or_start"),
                "command": command,
            }
            if extra.get("unmet_dependencies"):
                warnings.append(f"{tid} 依赖未满足: {', '.join(extra['unmet_dependencies'])}")
            if extra.get("file_conflict"):
                files = sorted({f for c in extra.get("blocking_conflicts", []) for f in (c.get("files") or [])})
                warnings.append(f"{tid} 存在文件冲突: {', '.join(files)}")
        elif unread > 0:
            recommendation = {
                "action": "read_inbox",
                "task_id": None,
                "reason": "unread_messages",
                "ready": True,
                "command": self._shell_command("inbox", "--agent", agent),
            }
            warnings.append(f"有 {unread} 条未读消息，可能包含阻塞回复或交接信息")

        return {
            "agent_id": agent,
            "checked_at": now_iso(),
            "recommendation": recommendation,
            "candidates": candidates,
            "unread_messages": unread,
            "warnings": warnings,
        }

    # ------------------------------------------------------------------
    # inbox
    # ------------------------------------------------------------------
    def inbox_summary(self, agent: str, include_read: bool = False,
                      task_id: str = None, limit: int = 20) -> dict:
        self.load_agent(agent)
        board = self.read_board()
        limit = max(1, min(int(limit or 20), 200))
        tid_filter = self.norm_tid(task_id) if task_id else None

        messages = self.message_list(agent, include_read=include_read)
        items = []
        for m in messages:
            related = m.get("related_task_id")
            if tid_filter and self.norm_tid(related) != tid_filter:
                continue
            task = None
            if related:
                t = self.find_task(board, related, required=False)
                if t is not None:
                    task = {
                        "task_id": t.get("task_id"),
                        "title": t.get("title"),
                        "status": t.get("status"),
                        "wait_kind": t.get("wait_kind"),
                        "owner": t.get("owner"),
                        "blocked_reason": t.get("blocked_reason"),
                    }
            wk = (task or {}).get("wait_kind")
            if task and task.get("status") in ("waiting", "blocked") and wk in ("manual", "external_input", "blocked"):
                suggested = "read_and_reply"
            elif m.get("type") in ("dependency_failed", "task_stolen", "task_assigned"):
                suggested = "read_and_decide"
            else:
                suggested = "read"
            items.append({
                "message_id": m.get("message_id"),
                "from": m.get("from"),
                "to": m.get("to"),
                "subject": m.get("subject"),
                "content": m.get("content"),
                "type": m.get("type"),
                "task_id": related,
                "created_at": m.get("created_at"),
                "status": m.get("status"),
                "related_task": task,
                "suggested_action": suggested,
                "commands": [
                    self._shell_command("message read", "--agent", agent, "--message", m.get("message_id")),
                ] + ([self._shell_command("task show", "--task", related)] if related else []),
            })

        items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
        shown = items[:limit]
        return {
            "agent_id": agent,
            "checked_at": now_iso(),
            "unread_count": self._unread_count(agent),
            "total": len(items),
            "messages": shown,
            "truncated": len(items) > limit,
            "note": "inbox 不会自动标记已读；处理后请执行 message read",
        }

    # ------------------------------------------------------------------
    # task recover（只读建议，不自动接管）
    # ------------------------------------------------------------------
    def _newest_file_age(self, task: dict):
        newest = None
        for rel in (task.get("locked_files") or []) + (task.get("read_files") or []):
            try:
                p = self.workspace / str(rel)
                if p.exists():
                    ts = p.stat().st_mtime
                    newest = ts if newest is None else max(newest, ts)
            except OSError:
                continue
        if newest is None:
            return None
        return max(0.0, time.time() - newest)

    def recover_suggestions(self, agent: str = None, task_id: str = None,
                           stale_after: float = None) -> dict:
        cfg = self.load_config()
        timeout = float(stale_after) if stale_after is not None else float(cfg["heartbeat_timeout_seconds"])
        board = self.read_board()
        tid_filter = self.norm_tid(task_id) if task_id else None

        recoveries = []
        for task in board.get("tasks", []):
            if task.get("status") != "in_progress":
                continue
            tid = task.get("task_id")
            if tid_filter and self.norm_tid(tid) != tid_filter:
                continue
            owner = task.get("owner")
            odata = self.load_agent(owner, required=False) if owner else None
            hb = parse_iso((odata or {}).get("last_heartbeat_at"))
            hb_age = int((now() - hb).total_seconds()) if hb else None
            explicit_offline = (odata or {}).get("status") == "offline"
            alive = self.agent_alive(owner, cfg) if owner else False
            file_age = self._newest_file_age(task)

            if agent and owner == agent:
                recommendation = "self_running"
                reason = "task_owned_by_caller"
                risk = "这是当前 agent 自己的 in_progress 任务，应继续 progress 或显式结束"
                required_command = self._shell_command("task progress", "--agent", owner, "--task", tid)
            elif explicit_offline:
                recommendation = "review_and_steal"
                reason = "owner_explicitly_offline"
                risk = "owner 已显式 offline，任务占用仍未释放；接管前仍建议确认无遗留进程"
                required_command = self._shell_command(
                    "task steal", "--agent", agent or "<your-agent>", "--task", tid,
                    "--reason", "确认 owner 已下线且会话结束",
                )
            elif alive:
                recommendation = "owner_active"
                reason = "heartbeat_fresh"
                risk = "owner 心跳正常，可能正在执行；不要接管"
                required_command = None
            elif file_age is not None and file_age <= timeout:
                recommendation = "wait_and_observe"
                reason = "heartbeat_stale_but_recent_file_activity"
                risk = "心跳超时但文件近期仍有变化，原会话可能在长时间计算；接管可能造成双写"
                required_command = None
            else:
                recommendation = "confirm_and_steal"
                reason = "heartbeat_timeout_and_no_recent_file_activity"
                risk = "心跳超时且声明文件长时间无变化，但这不能证明进程已退出；接管前必须人工确认"
                required_command = self._shell_command(
                    "task steal", "--agent", agent or "<your-agent>", "--task", tid,
                    "--reason", "确认原会话已结束且无文件活动",
                )

            recoveries.append({
                "task_id": tid,
                "title": task.get("title"),
                "owner": owner,
                "status": task.get("status"),
                "wait_kind": task.get("wait_kind"),
                "heartbeat_age_seconds": hb_age,
                "owner_explicitly_offline": explicit_offline,
                "owner_alive": alive,
                "newest_file_age_seconds": int(file_age) if file_age is not None else None,
                "stale_after_seconds": timeout,
                "recommendation": recommendation,
                "reason": reason,
                "risk": risk,
                "required_command": required_command,
            })

        expired_locks = [
            {"name": l["name"], "holder": (l.get("holder") or {}).get("agent_id")}
            for l in self.scan_locks() if l.get("expired")
        ]
        return {
            "viewer": agent,
            "checked_at": now_iso(),
            "stale_after_seconds": timeout,
            "recoveries": recoveries,
            "expired_locks": expired_locks,
            "note": "本命令只给建议，不会自动 steal、释放占用或清理锁；接管需显式执行 task steal",
        }

    # ------------------------------------------------------------------
    # onboard --auto-register
    # ------------------------------------------------------------------
    def onboard_auto(self, agent: str, name: str = None) -> dict:
        self.require_agent_id(agent)
        created = False
        token = None
        existing = self.load_agent(agent, required=False)
        if existing is None:
            reg = self.init(agent=agent, display_name=name)
            created = True
            token = reg.get("token")

        result = self.onboard(agent)
        result["auto_register"] = True
        result["created"] = created
        if token:
            result["token"] = token
        try:
            nxt = self.task_next(agent)
            result["next_action"] = nxt["recommendation"]
        except ProtocolError as exc:
            result["next_action"] = {
                "action": "error",
                "reason": "task_next_failed",
                "message": str(exc),
                "command": None,
            }
        return result
