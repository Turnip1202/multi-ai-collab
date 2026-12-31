#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Collab 的归档、清理、诊断与管理能力。"""

from __future__ import annotations

from .common import *

class MaintenanceMixin:
        def archive(self, before: str, agent: str = "system") -> dict:
            cutoff = parse_date_cutoff(before)
            if agent and agent != "system":
                self.load_agent(agent)
            archived, files = [], []
            with self.hold_lock("task-board", agent, f"归档 {before} 之前的已结束任务"):
                board = self.read_board()
                meta = board["meta"]
                remain, moved = [], []
                for task in board["tasks"]:
                    if task.get("status") not in DONE_TASK_STATUSES:
                        remain.append(task)
                        continue
                    dt = parse_iso(task.get("finished_at") or task.get("updated_at") or task.get("created_at"))
                    if dt is not None and dt < cutoff:
                        moved.append(task)
                    else:
                        remain.append(task)
                if moved:
                    stamp = now_iso()
                    board["tasks"] = remain
                    board["updated_at"] = stamp
                    self.archive_dir.mkdir(parents=True, exist_ok=True)
                    groups = {}
                    for task in moved:
                        dt = parse_iso(task.get("finished_at") or task.get("updated_at") or task.get("created_at")) or now()
                        q = (dt.month - 1) // 3 + 1
                        fname = f"{dt.year}-Q{q}.json"
                        archived_task = dict(task)
                        archived_task["archived_at"] = stamp
                        archived_task["archived_by"] = agent
                        groups.setdefault(fname, []).append(archived_task)
                    archived_map = meta.setdefault("archived_tasks", {})
                    for fname, tasks in sorted(groups.items()):
                        path = self.archive_dir / fname
                        if path.exists():
                            try:
                                existing = read_json(path)
                            except ProtocolError:
                                existing = {}
                            if isinstance(existing, dict) and isinstance(existing.get("tasks"), list):
                                existing["tasks"].extend(tasks)
                                existing["archived_at"] = stamp
                                existing["archived_by"] = agent
                                payload = existing
                            else:
                                payload = {"archived_at": stamp, "archived_by": agent, "tasks": tasks}
                        else:
                            payload = {"archived_at": stamp, "archived_by": agent, "tasks": tasks}
                        atomic_write_json(path, payload)
                        files.append(str(path))
                        for t in tasks:
                            tid = self.norm_tid(t.get("task_id"))
                            archived_map[tid] = {
                                "status": t.get("status"),
                                "title": t.get("title"),
                                "owner": t.get("owner"),
                                "finished_at": t.get("finished_at"),
                                "archived_at": stamp,
                                "archived_by": agent,
                                "archive_file": fname,
                            }
                    if len(archived_map) > ARCHIVED_TASKS_LIMIT:
                        ordered = sorted(
                            archived_map.items(),
                            key=lambda kv: (kv[1] or {}).get("archived_at") or "",
                        )
                        for tid, _ in ordered[: len(archived_map) - ARCHIVED_TASKS_LIMIT]:
                            archived_map.pop(tid, None)
                    self.write_board(board)
                    archived.extend(moved)
            self.log(agent, "INFO", f"归档任务 {len(archived)} 条（before={before}）：{', '.join(files) or '无'}")
            return {"before": before, "archived": len(archived), "task_ids": [t.get("task_id") for t in archived], "files": files}

        def archive_list(self, quarter=None):
            tasks = []
            for task in self.read_archived_task_files():
                fname = Path(task.get("_archive_file", "")).name
                if quarter and not fname.startswith(str(quarter).upper()):
                    continue
                tasks.append({
                    "task_id": task.get("task_id"),
                    "title": task.get("title"),
                    "owner": task.get("owner"),
                    "status": task.get("status"),
                    "finished_at": task.get("finished_at"),
                    "archived_at": task.get("_archived_at") or task.get("archived_at"),
                    "archive_file": task.get("_archive_file"),
                })
            tasks.sort(key=lambda t: (t.get("finished_at") or "", t.get("task_id") or ""))
            return {"quarter": quarter, "count": len(tasks), "tasks": tasks}

        def prune(self, logs_days=None, inbox_days=None, errors_max=None, agent: str = "system") -> dict:
            if logs_days is None and inbox_days is None and errors_max is None:
                raise ProtocolError("prune 至少需要 --logs-days / --inbox-days / --errors-max 之一")
            for name, val in (("logs_days", logs_days), ("inbox_days", inbox_days), ("errors_max", errors_max)):
                if val is not None and val < 0:
                    raise ProtocolError(f"--{name.replace('_', '-')} 不能为负数")
            if agent and agent != "system":
                self.load_agent(agent)
            result = {"logs_moved": [], "inbox_moved": [], "errors_trimmed": {}}
            now_ts = time.time()

            def unique_dst(dst: Path) -> Path:
                if not dst.exists():
                    return dst
                stamp = now().strftime("%Y%m%d-%H%M%S")
                cand = dst.with_name(f"{dst.stem}.{stamp}{dst.suffix}")
                i = 1
                while cand.exists():
                    cand = dst.with_name(f"{dst.stem}.{stamp}.{i}{dst.suffix}")
                    i += 1
                return cand

            def move_to_archive(src: Path, dst: Path):
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst = unique_dst(dst)
                try:
                    os.replace(src, dst)
                except OSError:
                    shutil.move(str(src), str(dst))
                return dst

            if logs_days is not None:
                cutoff = now_ts - logs_days * 86400
                if self.logs_dir.exists():
                    for p in sorted(self.logs_dir.glob("*.log")):
                        try:
                            if p.stat().st_mtime < cutoff:
                                dst = self.archive_dir / "logs" / f"{p.name}.{now().strftime('%Y%m%d-%H%M%S')}"
                                dst = unique_dst(dst)
                                move_to_archive(p, dst)
                                result["logs_moved"].append(str(dst))
                        except OSError:
                            continue
            if inbox_days is not None:
                cutoff = now_ts - inbox_days * 86400
                if self.inbox_dir.exists():
                    for agent_dir in sorted(self.inbox_dir.iterdir()):
                        if not agent_dir.is_dir():
                            continue
                        proc = agent_dir / "processed"
                        if not proc.exists():
                            continue
                        for p in sorted(proc.glob("*.json")):
                            try:
                                try:
                                    data = read_json(p)
                                except ProtocolError:
                                    data = {}
                                stamp = parse_iso(data.get("read_at") or data.get("created_at")) if isinstance(data, dict) else None
                                old = (stamp.timestamp() < cutoff) if stamp else (p.stat().st_mtime < cutoff)
                                if old:
                                    dst = self.archive_dir / "inbox" / agent_dir.name / p.name
                                    dst = move_to_archive(p, dst)
                                    result["inbox_moved"].append(str(dst))
                            except OSError:
                                continue
            if errors_max is not None and self.agents_dir.exists():
                for p in sorted(self.agents_dir.glob("*.json")):
                    try:
                        data = read_json(p)
                    except ProtocolError:
                        continue
                    target = data.get("agent_id")
                    if not isinstance(target, str) or not AGENT_RE.match(target):
                        continue
                    try:
                        with self.agent_file_lock(target, "prune errors"):
                            data = read_json(p)
                            errors = data.get("errors")
                            if isinstance(errors, list) and len(errors) > errors_max:
                                trimmed = len(errors) - errors_max
                                data["errors"] = errors[-errors_max:] if errors_max > 0 else []
                                self.write_agent(target, data)
                                result["errors_trimmed"][target] = trimmed
                    except (ProtocolError, OSError):
                        continue
            if agent and agent != "system":
                self.log(agent, "INFO", f"prune 完成：{json.dumps(result, ensure_ascii=False)}")
            self.log("system", "INFO", f"prune 完成：{json.dumps(result, ensure_ascii=False)}")
            return result

        def doctor(self) -> dict:
            issues, warnings = [], []
            details = {"python": sys.version.split()[0], "root": str(self.root), "workspace": str(self.workspace)}
            if sys.version_info < (3, 8):
                issues.append("Python 版本低于 3.8")
            details["board_exists"] = self.board_json.exists()
            if not self.board_json.exists():
                issues.append(f"协作目录尚未初始化: {self.board_json}")
            cfg = dict(DEFAULT_CONFIG)
            try:
                cfg = self.load_config()
            except ProtocolError as exc:
                issues.append(f"config.json 读取失败: {exc}")
            details["config"] = cfg
            try:
                if float(cfg["lock_ttl_seconds"]) <= 0:
                    issues.append("lock_ttl_seconds 必须 > 0")
                if float(cfg["lock_wait_seconds"]) < 0:
                    issues.append("lock_wait_seconds 不能为负")
                if float(cfg["lock_poll_seconds"]) <= 0:
                    issues.append("lock_poll_seconds 必须 > 0")
                if float(cfg["heartbeat_timeout_seconds"]) <= 0:
                    issues.append("heartbeat_timeout_seconds 必须 > 0")
            except (TypeError, ValueError):
                issues.append("config.json 中存在非数值参数")
            if str(cfg.get("read_write_conflict", "")).lower() not in ("block", "warn"):
                issues.append("read_write_conflict 只能是 block 或 warn")
            if str(cfg.get("auth_mode", "")).lower() not in ("off", "warn", "strict"):
                issues.append("auth_mode 只能是 off/warn/strict")
            candidates = set()
            bases = [Path.cwd(), package_parent_dir(), self.root.parent]
            cur = Path.cwd().resolve()
            for _ in range(3):
                bases.append(cur)
                parent = cur.parent
                if parent == cur:
                    break
                cur = parent
            for base in bases:
                cand = base / BOARD_DIR_NAME
                try:
                    if (cand / "task-board.json").exists():
                        candidates.add(str(cand.resolve()))
                except OSError:
                    pass
            unique = sorted(candidates)
            details["boards_found"] = unique
            if len(unique) > 1:
                warnings.append(f"发现多份任务板，可能造成分叉: {unique}")
            writable = True
            if self.root.exists():
                try:
                    probe = self.root / f".doctor-{os.getpid()}.tmp"
                    probe.write_text("ok", encoding="utf-8")
                    probe.unlink()
                except OSError as exc:
                    writable = False
                    issues.append(f"协作目录不可写: {exc}")
            else:
                parent = self.root.parent
                if not (parent.exists() and os.access(parent, os.W_OK)):
                    writable = False
                    issues.append(f"协作目录不存在且父目录不可写: {parent}")
            details["writable"] = writable
            try:
                locks = self.scan_locks()
                expired = [l["name"] for l in locks if l["expired"]]
                details["locks"] = locks
                if expired:
                    warnings.append(f"存在过期锁: {', '.join(expired)}（可运行 lock clean）")
            except Exception as exc:
                warnings.append(f"锁检查失败: {exc}")
            try:
                if self.board_json.exists():
                    details["tasks"] = len(self.read_board()["tasks"])
            except ProtocolError as exc:
                issues.append(f"任务板读取失败: {exc}")
            try:
                if self.agents_dir.exists():
                    stale, offline = [], []
                    for p in sorted(self.agents_dir.glob("*.json")):
                        try:
                            data = read_json(p)
                        except ProtocolError:
                            continue
                        if data.get("status") == "offline":
                            offline.append(data.get("agent_id"))
                        elif not self.agent_alive(data.get("agent_id"), cfg):
                            stale.append(data.get("agent_id"))
                    details["offline_agents"] = offline
                    details["stale_agents"] = stale
                    if stale:
                        warnings.append(f"心跳超时的 agent: {', '.join(str(x) for x in stale)}")
            except Exception as exc:
                warnings.append(f"agent 检查失败: {exc}")
            return {"ok": len(issues) == 0, "issues": issues, "warnings": warnings, "details": details, "checked_at": now_iso()}

        def agent_remove(self, actor: str, target: str, force: bool = False, reason=None) -> dict:
            self.load_agent(actor)
            self.require_agent_id(target)
            self.load_agent(target)
            state = {"released": [], "waiters": []}

            def mutate(board):
                for task in board["tasks"]:
                    if task.get("owner") == target and task.get("status") == "in_progress":
                        if not force:
                            raise ProtocolError(
                                f"agent {target} 仍有 in_progress 任务 {task.get('task_id')}；"
                                f"请先让其完成/下线，或加 --force 释放后移除"
                            )
                        task["status"] = "waiting"
                        task["wait_kind"] = "owner_offline"
                        task["blocked_reason"] = f"owner_removed:{target}: {reason or 'agent removed'}"
                        task["updated_at"] = now_iso()
                        state["released"].append(task.get("task_id"))
                state["waiters"] = self._collect_file_conflict_released(board)

            # 仅在需要释放任务/写板时持板锁；无任务也要记录日志
            has_board = self.board_json.exists()
            if has_board:
                self._board_apply(actor, f"移除 agent {target}", mutate)
            cred_p = self.credential_path(target)
            cred_removed = False
            if cred_p.exists():
                try:
                    cred_p.unlink()
                    cred_removed = True
                except OSError as exc:
                    self.log(actor, "WARN", f"删除 {target} 凭证失败: {exc}")
            with self.agent_file_lock(target, f"移除 agent {target}"):
                try:
                    self.agent_path(target).unlink()
                except OSError as exc:
                    self.log(actor, "WARN", f"删除 {target} 状态文件失败: {exc}")
            self.log("system", "WARN", f"{actor} 移除 agent {target}（force={force}, reason={reason or '无'}），释放任务={state['released']}")
            self.log(actor, "WARN", f"移除 agent {target}，释放任务={state['released']}")
            if state["waiters"]:
                self._notify_file_conflict_released(actor, state["waiters"])
            return {
                "removed": target,
                "credential_removed": cred_removed,
                "released_tasks": state["released"],
            }

        def broadcast(self, sender: str, subject: str, content: str, mtype="notice", task_id=None) -> dict:
            self.load_agent(sender)
            if not (subject or "").strip():
                raise ProtocolError("--subject 不能为空")
            recipients = []
            if self.agents_dir.exists():
                for p in sorted(self.agents_dir.glob("*.json")):
                    try:
                        data = read_json(p)
                    except ProtocolError:
                        continue
                    aid = data.get("agent_id")
                    if aid and aid != sender:
                        recipients.append(aid)
            sent, failed = [], []
            for rid in recipients:
                try:
                    msg = self.message_send(
                        sender, rid, subject=subject, content=content, mtype=mtype,
                        related_task_id=task_id,
                    )
                    sent.append({"to": rid, "message_id": msg.get("message_id")})
                except ProtocolError as exc:
                    failed.append({"to": rid, "error": str(exc)})
            self.log(sender, "INFO", f"广播消息给 {len(sent)} 个 agent: {subject.strip()}")
            return {"from": sender, "subject": subject.strip(), "sent": sent, "failed": failed}

        def onboard(self, agent: str) -> dict:
            data = self.load_agent(agent)
            cfg = self.load_config()
            board = self.read_board()
            alive = self.agent_alive(agent, cfg)
            open_tasks = []
            for t in board["tasks"]:
                if t.get("owner") == agent and t.get("status") not in DONE_TASK_STATUSES:
                    open_tasks.append({
                        "task_id": t.get("task_id"), "title": t.get("title"),
                        "status": t.get("status"), "wait_kind": t.get("wait_kind"),
                        "progress": t.get("progress"), "current_step": t.get("current_step"),
                        "next_action": t.get("next_action"), "blocked_reason": t.get("blocked_reason"),
                    })
            in_progress = []
            for t in board["tasks"]:
                if t.get("status") == "in_progress":
                    in_progress.append({
                        "task_id": t.get("task_id"), "owner": t.get("owner"),
                        "title": t.get("title"), "locked_files": t.get("locked_files") or [],
                        "read_files": t.get("read_files") or [],
                    })
            unread = []
            for m in self.message_list(agent, include_read=False):
                unread.append({
                    "message_id": m.get("message_id"), "from": m.get("from"),
                    "type": m.get("type"), "subject": m.get("subject"),
                    "created_at": m.get("created_at"), "related_task_id": m.get("related_task_id"),
                })
            warnings = []
            if not alive:
                warnings.append("本 agent 当前判定为离线/超时，可执行 init 或 agent heartbeat 恢复在线")
            expired_locks = [l["name"] for l in self.scan_locks() if l["expired"]]
            if expired_locks:
                warnings.append("存在过期锁（可执行 lock clean）: " + ", ".join(expired_locks))
            return {
                "agent": {
                    "agent_id": data.get("agent_id"), "display_name": data.get("display_name"),
                    "status": data.get("status"), "alive": alive,
                    "current_task_id": data.get("current_task_id"),
                    "current_step": data.get("current_step"),
                    "current_files": data.get("current_files") or [],
                    "last_heartbeat_at": data.get("last_heartbeat_at"),
                },
                "open_tasks": open_tasks,
                "in_progress_tasks": in_progress,
                "unread_messages": unread,
                "warnings": warnings,
                "board_updated_at": board.get("updated_at"),
                "checked_at": now_iso(),
            }
