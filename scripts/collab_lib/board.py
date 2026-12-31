#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Collab 的任务板读写、依赖与冲突判定。"""

from __future__ import annotations

from .common import *
from .common import _md_table

class BoardMixin:
        def _hydrate_task(self, task: dict):
            if not isinstance(task, dict):
                return task
            task.setdefault("errors", [])
            task.setdefault("depends_on", [])
            task.setdefault("assign_history", [])
            task.setdefault("wait_kind", None)
            task.setdefault("request_id", None)
            task["locked_files"] = self.canon_files(task.get("locked_files") or [])
            if "read_files" in task:
                read = self.canon_files(task.get("read_files") or [])
            else:
                read = self.canon_files(task.get("related_files") or [])
            task["read_files"] = read
            task["related_files"] = read
            task["depends_on"] = [self.norm_tid(x) for x in (task.get("depends_on") or []) if self.norm_tid(x)]
            return task

        def _hydrate_board_meta(self, board: dict):
            meta = board.get("meta")
            if not isinstance(meta, dict):
                meta = {}
            max_no = 0
            for task in board["tasks"]:
                m = TASK_RE.match(str(task.get("task_id") or "").upper())
                if m:
                    max_no = max(max_no, int(m.group(1)))
            if not isinstance(meta.get("request_index"), dict):
                meta["request_index"] = {}
            for task in board["tasks"]:
                rid = task.get("request_id")
                if rid and rid not in meta["request_index"]:
                    meta["request_index"][rid] = task.get("task_id")
            if not isinstance(meta.get("archived_tasks"), dict):
                meta["archived_tasks"] = {}
            # 旧版升级兼容：无 meta.archived_tasks 但 archive/ 已有历史文件时补扫编号与幂等映射
            if not meta["archived_tasks"] and self.archive_dir.exists():
                for archived in self.read_archived_task_files():
                    tid = self.norm_tid(archived.get("task_id"))
                    m = TASK_RE.match(tid)
                    if m:
                        max_no = max(max_no, int(m.group(1)))
                    rid = archived.get("request_id")
                    if rid and rid not in meta["request_index"]:
                        meta["request_index"][rid] = tid
                    if tid:
                        meta["archived_tasks"][tid] = {
                            "status": archived.get("status"),
                            "title": archived.get("title"),
                            "owner": archived.get("owner"),
                            "finished_at": archived.get("finished_at"),
                            "archived_at": archived.get("_archived_at") or archived.get("archived_at"),
                        }
            try:
                seq = int(meta.get("next_task_seq", 1))
            except (TypeError, ValueError):
                seq = 1
            meta["next_task_seq"] = max(seq, max_no + 1)
            board["meta"] = meta
            return board

        def read_board(self) -> dict:
            if not self.board_json.exists():
                raise ProtocolError(f"任务板不存在: {self.board_json}，请先运行 python collab.py init")
            board = read_json(self.board_json)
            if not isinstance(board, dict) or not isinstance(board.get("tasks"), list):
                raise ProtocolError("task-board.json 结构非法：缺少 tasks 数组")
            board.setdefault("version", 1)
            board.setdefault("updated_at", now_iso())
            for task in board["tasks"]:
                self._hydrate_task(task)
            self._hydrate_board_meta(board)
            return board

        def write_board(self, board: dict):
            atomic_write_json(self.board_json, board)
            self.write_board_md(board)

        def _agent_health(self, data: dict, cfg) -> str:
            if (data.get("status") or "") == "offline":
                return "离线"
            hb = parse_iso(data.get("last_heartbeat_at"))
            if hb is None:
                return "疑似离线/超时"
            return "正常" if (now() - hb).total_seconds() <= float(cfg["heartbeat_timeout_seconds"]) else "疑似离线/超时"

        def write_board_md(self, board: dict):
            agents = []
            if self.agents_dir.exists():
                for p in sorted(self.agents_dir.glob("*.json")):
                    try:
                        agents.append(read_json(p))
                    except ProtocolError:
                        continue
            cfg = self.load_config()
            active = [t for t in board["tasks"] if t.get("status") not in DONE_TASK_STATUSES]
            status_order = {"in_progress": 0, "blocked": 1, "waiting": 2, "pending": 3}
            active.sort(key=lambda t: (status_order.get(t.get("status"), 9), t.get("task_id") or ""))
            done = [t for t in board["tasks"] if t.get("status") in DONE_TASK_STATUSES]
            done.sort(
                key=lambda t: (
                    t.get("finished_at") or t.get("updated_at") or t.get("created_at") or "",
                    t.get("task_id") or "",
                ),
                reverse=True,
            )
            shown_done = done[:DONE_RENDER_LIMIT]
            lines = [
                "# 任务板",
                "",
                f"> 更新时间：{board.get('updated_at')}",
                "> 本文件由 `collab.py` 自动生成，请勿手工编辑；结构化数据见 `task-board.json`。",
                "",
                "## 进行中 / 待办",
                "",
            ]
            if active:
                rows = [
                    [
                        t.get("task_id"), t.get("title"), t.get("owner"), t.get("status"),
                        f"{t.get('progress', 0)}%", t.get("current_step"), t.get("next_action"),
                        ", ".join(t.get("locked_files") or []), ", ".join(t.get("read_files") or []),
                        t.get("wait_kind"), t.get("blocked_reason"), t.get("updated_at"),
                    ]
                    for t in active
                ]
                lines.append(_md_table(
                    ["任务", "标题", "负责人", "状态", "进度", "当前步骤", "下一步", "写占用", "读依赖", "等待类型", "阻塞原因", "更新时间"],
                    rows,
                ))
            else:
                lines.append("（无）")
            lines += ["", "## 已结束", ""]
            if shown_done:
                rows = [
                    [t.get("task_id"), t.get("title"), t.get("owner"), t.get("status"), t.get("result") or t.get("blocked_reason"), t.get("finished_at")]
                    for t in shown_done
                ]
                lines.append(_md_table(["任务", "标题", "负责人", "状态", "结果 / 原因", "完成时间"], rows))
                if len(done) > DONE_RENDER_LIMIT:
                    lines.append("")
                    lines.append(f"> 已结束任务共 {len(done)} 条，仅显示最近 {DONE_RENDER_LIMIT} 条；其余见 `archive/` 或 `task list --status ...`。")
            else:
                lines.append("（无）")
            lines += ["", "## AI 状态", ""]
            if agents:
                rows = [
                    [
                        a.get("agent_id"), a.get("display_name"), a.get("status"),
                        a.get("current_task_id"), a.get("current_step"),
                        ", ".join(a.get("current_files") or []), a.get("last_heartbeat_at"),
                        self._agent_health(a, cfg),
                    ]
                    for a in agents
                ]
                lines.append(_md_table(["Agent", "名称", "状态", "当前任务", "当前步骤", "操作文件", "最近心跳", "心跳判定"], rows))
            else:
                lines.append("（尚未注册任何 agent）")
            lines.append("")
            atomic_write_text(self.board_md, "\n".join(lines))

        def _board_apply(self, agent: str, purpose: str, fn):
            with self.hold_lock("task-board", agent, purpose):
                board = self.read_board()
                result = fn(board)
                board["updated_at"] = now_iso()
                self.write_board(board)
                return result

        @staticmethod
        def find_task(board: dict, task_id: str, required: bool = True):
            tid = str(task_id or "").strip().upper()
            for task in board["tasks"]:
                if str(task.get("task_id") or "").strip().upper() == tid:
                    return task
            if required:
                raise ProtocolError(f"任务不存在: {task_id}")
            return None

        @staticmethod
        def _require_owner(task: dict, agent: str, allow_unowned: bool = False):
            owner = task.get("owner")
            if owner is None and not allow_unowned:
                raise ProtocolError(f"任务 {task.get('task_id')} 无 owner，请先执行 task claim 或 task assign")
            if owner and owner != agent:
                raise ProtocolError(f"任务 {task.get('task_id')} 属于 {owner}，{agent} 无权修改")

        def _next_task_id(self, board: dict) -> str:
            self._hydrate_board_meta(board)
            meta = board["meta"]
            max_no = 0
            for task in board["tasks"]:
                m = TASK_RE.match(str(task.get("task_id") or ""))
                if m:
                    max_no = max(max_no, int(m.group(1)))
            seq = max(int(meta.get("next_task_seq", 1)), max_no + 1)
            meta["next_task_seq"] = seq + 1
            return f"TASK-{seq:03d}"

        def _archived_task_status(self, board, task_id: str):
            tid = self.norm_tid(task_id)
            meta = board.get("meta") or {}
            info = (meta.get("archived_tasks") or {}).get(tid)
            if isinstance(info, dict):
                return info.get("status")
            if isinstance(info, str):
                return info
            archived = self.find_archived_task(tid)
            if archived:
                return archived.get("status")
            return None

        def _validate_depends(self, board, task_id, depends_on):
            deps, seen = [], set()
            for item in depends_on or []:
                dep = self.norm_tid(item)
                if not dep or dep in seen:
                    continue
                if task_id and dep == self.norm_tid(task_id):
                    raise ProtocolError(f"任务 {task_id} 不能依赖自身")
                if not self.find_task(board, dep, required=False) and self._archived_task_status(board, dep) is None:
                    raise ProtocolError(f"依赖任务不存在: {dep}")
                seen.add(dep)
                deps.append(dep)
            if task_id:
                tid = self.norm_tid(task_id)
                graph = {
                    self.norm_tid(t.get("task_id")): [self.norm_tid(x) for x in (t.get("depends_on") or [])]
                    for t in board["tasks"]
                }
                graph[tid] = deps
                stack, visited = list(deps), set()
                while stack:
                    cur = stack.pop()
                    if cur == tid:
                        raise ProtocolError(f"依赖关系存在环: {tid} -> ... -> {tid}")
                    if cur in visited:
                        continue
                    visited.add(cur)
                    stack.extend(graph.get(cur, []))
            return deps

        def _unmet_dependencies(self, board, task):
            unmet = []
            for dep_id in task.get("depends_on") or []:
                dep = self.find_task(board, dep_id, required=False)
                if dep is not None:
                    if dep.get("status") != "completed":
                        unmet.append(f"{dep_id}({dep.get('status')})")
                    continue
                archived_status = self._archived_task_status(board, dep_id)
                if archived_status == "completed":
                    continue
                if archived_status:
                    unmet.append(f"{dep_id}(archived:{archived_status})")
                else:
                    unmet.append(f"{dep_id}(missing)")
            return unmet

        def _overlap(self, a_list, b_list):
            out = set()
            for a in a_list:
                for b in b_list:
                    if paths_overlap(a, b):
                        out.add(a)
                        out.add(b)
            return sorted(out)

        def find_file_conflicts(self, board, agent, write_files=None, read_files=None, exclude_task_id=None):
            want_w = self.canon_files(write_files)
            want_r = self.canon_files(read_files)
            cfg = self.load_config()
            alive_cache = {}
            conflicts = []
            exclude = self.norm_tid(exclude_task_id) if exclude_task_id else None
            for task in board["tasks"]:
                if task.get("status") not in ACTIVE_TASK_STATUSES:
                    continue
                if exclude and self.norm_tid(task.get("task_id")) == exclude:
                    continue
                owner = task.get("owner")
                their_w = self.canon_files(task.get("locked_files") or [])
                their_r = self.canon_files(task.get("read_files") or task.get("related_files") or [])
                kinds, files = [], set()
                ww = set(self._overlap(want_w, their_w))
                if ww:
                    kinds.append("write-write")
                    files |= ww
                wr = set(self._overlap(want_w, their_r))
                if wr:
                    kinds.append("write-read")
                    files |= wr
                rw = set(self._overlap(want_r, their_w))
                if rw:
                    kinds.append("read-write")
                    files |= rw
                if not kinds:
                    continue
                if owner and owner != agent:
                    if owner not in alive_cache:
                        alive_cache[owner] = self.agent_alive(owner, cfg)
                    alive = alive_cache[owner]
                else:
                    alive = True
                conflicts.append({
                    "task_id": task.get("task_id"), "owner": owner, "title": task.get("title"),
                    "files": sorted(files), "kinds": kinds, "owner_alive": alive,
                })
            return conflicts

        def split_conflicts(self, conflicts):
            mode = str(self.load_config().get("read_write_conflict", "block")).lower()
            blocking, warnings = [], []
            for c in conflicts:
                if mode == "warn" and "write-write" not in c.get("kinds", []):
                    warnings.append(c)
                else:
                    blocking.append(c)
            return blocking, warnings

        @staticmethod
        def _conflict_text(conflicts) -> str:
            parts, stale = [], []
            for c in conflicts:
                label = f"{c['task_id']}({c['owner'] or '未认领'})"
                if not c.get("owner_alive", True):
                    label += " 心跳超时/疑似离线"
                    stale.append(c)
                kinds = "/".join(c.get("kinds") or [])
                parts.append(f"{label}: {','.join(c['files'])}" + (f" [{kinds}]" if kinds else ""))
            text = "; ".join(parts)
            if stale:
                hints = " 或 ".join(f"task steal --task {c['task_id']} --reason '确认对方已停止'" for c in stale)
                text += f"（疑似僵尸占用；确认对方已停止可执行: {hints}）"
            return text

        def _collect_file_conflict_released(self, board):
            """返回当前等待文件冲突但已无阻塞（可 resume）的任务列表。"""
            released = []
            for task in board["tasks"]:
                if task.get("status") != "waiting" or task.get("wait_kind") != "file_conflict":
                    continue
                conflicts = self.find_file_conflicts(
                    board,
                    task.get("owner") or "",
                    task.get("locked_files"),
                    task.get("read_files"),
                    exclude_task_id=task.get("task_id"),
                )
                blocking, _ = self.split_conflicts(conflicts)
                if not blocking:
                    released.append({
                        "task_id": task.get("task_id"),
                        "owner": task.get("owner"),
                        "title": task.get("title"),
                    })
            return released

        def _refresh_dependency_waiters(self, board, ended_tid: str, outcome: str):
            """上游进入终态后刷新下游 blocked_reason；completed 时释放等待中的下游。"""
            ended_tid = self.norm_tid(ended_tid)
            released, notices = [], []
            for t in board["tasks"]:
                if t.get("status") in DONE_TASK_STATUSES:
                    continue
                tid = self.norm_tid(t.get("task_id"))
                if tid == ended_tid or ended_tid not in (t.get("depends_on") or []):
                    continue
                unmet = self._unmet_dependencies(board, t)
                if outcome == "completed" and not unmet and t.get("status") == "waiting" and t.get("wait_kind") == "dependency":
                    t["status"] = "pending"
                    t["wait_kind"] = None
                    t["blocked_reason"] = None
                    t["updated_at"] = now_iso()
                    released.append(dict(t))
                else:
                    if t.get("status") == "waiting" and t.get("wait_kind") == "dependency" and unmet:
                        t["blocked_reason"] = "前置任务未完成: " + ", ".join(unmet)
                        t["updated_at"] = now_iso()
                    if outcome in ("failed", "cancelled"):
                        notices.append({
                            "task_id": t.get("task_id"),
                            "owner": t.get("owner"),
                            "title": t.get("title"),
                            "ended_tid": ended_tid,
                            "ended_status": outcome,
                            "unmet": unmet,
                        })
            return released, notices

        def _notify_file_conflict_released(self, sender: str, watchers):
            for w in watchers or []:
                owner = w.get("owner")
                if not owner or owner == sender:
                    continue
                if not self.load_agent(owner, required=False):
                    continue
                try:
                    self.message_send(
                        sender, owner,
                        subject=f"文件冲突已解除：可执行 task resume --task {w['task_id']}",
                        content=(
                            f"等待中的任务 {w['task_id']}（{w.get('title')}）当前已无阻塞冲突，"
                            f"可执行 task resume --agent {owner} --task {w['task_id']}。"
                        ),
                        mtype="file_conflict_released",
                        related_task_id=w["task_id"],
                    )
                except ProtocolError as exc:
                    self.log(sender, "WARN", f"通知 {owner} 冲突解除失败: {exc}")

        def _notify_dependency_failed(self, sender: str, notices):
            for n in notices or []:
                owner = n.get("owner")
                if not owner or not self.load_agent(owner, required=False):
                    continue
                try:
                    self.message_send(
                        sender, owner,
                        subject=f"前置任务{('失败' if n['ended_status'] == 'failed' else '取消')}：{n['ended_tid']}",
                        content=(
                            f"任务 {n['ended_tid']} 已 {n['ended_status']}，依赖它的任务 {n['task_id']}（{n.get('title')}）"
                            f"当前仍未满足前置: {', '.join(n.get('unmet') or []) or '无'}。"
                            f"请评估是否取消、重开上游（task reopen）或经确认后 task start --force。"
                        ),
                        mtype="dependency_failed",
                        related_task_id=n["task_id"],
                    )
                except ProtocolError as exc:
                    self.log(sender, "WARN", f"通知 {owner} 依赖失败失败: {exc}")

        def read_archived_task_files(self):
            """返回所有归档任务（每条附带 _archive_file / _archived_at）。"""
            out = []
            if not self.archive_dir.exists():
                return out
            for p in sorted(self.archive_dir.glob("*.json")):
                if p.name.startswith("."):
                    continue
                try:
                    data = read_json(p)
                except ProtocolError:
                    continue
                tasks = data.get("tasks") if isinstance(data, dict) else data
                if not isinstance(tasks, list):
                    continue
                for task in tasks:
                    if isinstance(task, dict):
                        item = dict(task)
                        item["_archive_file"] = str(p)
                        item["_archived_at"] = data.get("archived_at") if isinstance(data, dict) else None
                        out.append(item)
            return out

        def find_archived_task(self, task_id: str):
            tid = self.norm_tid(task_id)
            for task in self.read_archived_task_files():
                if self.norm_tid(task.get("task_id")) == tid:
                    return task
            return None

        def status_data(self) -> dict:
            cfg = self.load_config()
            board = self.read_board()
            agents = []
            if self.agents_dir.exists():
                for p in sorted(self.agents_dir.glob("*.json")):
                    try:
                        data = read_json(p)
                    except ProtocolError:
                        continue
                    hb = parse_iso(data.get("last_heartbeat_at"))
                    data["heartbeat_age_seconds"] = int((now() - hb).total_seconds()) if hb else None
                    data["alive"] = self.agent_alive(data.get("agent_id"), cfg)
                    data["offline"] = data.get("status") == "offline"
                    agents.append(data)
            unread = {}
            if self.inbox_dir.exists():
                for p in sorted(self.inbox_dir.iterdir()):
                    if p.is_dir() and AGENT_RE.match(p.name):
                        unread[p.name] = len(list(p.glob("*.json")))
            return {
                "collected_at": now_iso(), "root": str(self.root), "config": cfg,
                "board": board, "agents": agents, "locks": self.scan_locks(),
                "unread_messages": unread,
            }
