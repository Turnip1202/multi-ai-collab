#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Collab 的流程自动化增强（P1/P2）。

设计边界：
- 不改变既有任务状态机、锁、依赖传播与通知语义；本模块只做编排、快照、
  产物/交接落盘、会话收尾建议与维护预览。
- 快照与漂移检测是“事后审计”，不是操作系统级文件拦截。
- 不自动 steal、不自动判定业务完成、不自动删除未读消息。
- 所有附加 IO（快照/交接/事件）失败都不能让主状态变更失败，只记录警告。
"""

from __future__ import annotations

import hashlib
import secrets
import time

from .common import *
from .common import _md_table

FLOW_DEFAULTS = {
    "snapshot_enabled": True,
    "snapshot_hash_max_bytes": 20 * 1024 * 1024,
    "event_log_enabled": True,
}

# 允许通过自动化元数据接口写回任务的字段白名单
_TASK_META_FIELDS = (
    "artifacts", "snapshot_refs", "handoff_file",
    "drift_summary", "completion_warnings",
)

_WORKSPACE_SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv",
    "ai-collab-board", ".idea", ".vscode", "dist", "build",
}


class FlowMixin:
    # ------------------------------------------------------------------
    # 配置与路径
    # ------------------------------------------------------------------
    def _flow_cfg(self) -> dict:
        cfg = self.load_config()
        out = dict(FLOW_DEFAULTS)
        for k in FLOW_DEFAULTS:
            if k in cfg:
                out[k] = cfg[k]
        return out

    def snapshots_dir(self, task_id: str) -> Path:
        return self.root / "snapshots" / self.norm_tid(task_id)

    def handoffs_dir(self) -> Path:
        return self.root / "handoffs"

    def events_dir(self) -> Path:
        return self.root / "events"

    def _fs_path(self, rel: str) -> Path:
        text = str(rel or "")
        p = Path(text)
        if p.is_absolute():
            return p
        return self.workspace / text

    def _hash_file(self, path: Path, max_bytes: int):
        try:
            size = path.stat().st_size
            if size > max_bytes:
                return None
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(chunk)
            return "sha256:" + h.hexdigest()
        except OSError:
            return None

    def _file_stat(self, rel: str, hash_max: int) -> dict:
        path = self._fs_path(rel)
        try:
            st = path.stat()
            return {
                "exists": True,
                "size": st.st_size,
                "mtime": st.st_mtime,
                "sha256": self._hash_file(path, hash_max),
            }
        except OSError:
            return {"exists": False, "size": None, "mtime": None, "sha256": None}

    # ------------------------------------------------------------------
    # 结构化事件（最佳努力，只追加）
    # ------------------------------------------------------------------
    def record_event(self, event_type: str, agent: str = None,
                     task_id: str = None, details: dict = None) -> dict:
        event = {
            "event_id": f"EVT-{now().strftime('%H%M%S')}-{secrets.token_hex(3)}",
            "timestamp": now_iso(),
            "event_type": event_type,
            "agent_id": agent,
            "task_id": self.norm_tid(task_id) if task_id else None,
            "details": details or {},
        }
        try:
            if not self._flow_cfg().get("event_log_enabled", True):
                return event
            edir = self.events_dir()
            edir.mkdir(parents=True, exist_ok=True)
            day = now().strftime("%Y-%m-%d")
            line = json.dumps(event, ensure_ascii=False) + "\n"
            with open(edir / f"{day}.jsonl", "a", encoding="utf-8", newline="\n") as f:
                f.write(line)
        except Exception as exc:  # noqa: BLE001 - 事件不能影响主流程
            try:
                self.log("system", "WARN", f"写入事件 {event_type} 失败: {exc}")
            except Exception:
                pass
        return event

    def events_list(self, limit: int = 100, event_type: str = None) -> dict:
        limit = max(1, min(int(limit or 100), 1000))
        events = []
        edir = self.events_dir()
        if edir.exists():
            for p in sorted(edir.glob("*.jsonl"), reverse=True):
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        for line in f:
                            line = line.strip()
                            if not line:
                                continue
                            try:
                                ev = json.loads(line)
                            except json.JSONDecodeError:
                                continue
                            if event_type and ev.get("event_type") != event_type:
                                continue
                            events.append(ev)
                except OSError:
                    continue
        events.sort(key=lambda e: e.get("timestamp") or "", reverse=True)
        return {"events": events[:limit], "total_returned": min(len(events), limit)}

    # ------------------------------------------------------------------
    # 任务自动化元数据（白名单字段，短锁内读改写）
    # ------------------------------------------------------------------
    def attach_task_meta(self, task_id: str, **fields) -> dict:
        tid = self.norm_tid(task_id)
        allowed = {k: v for k, v in fields.items() if k in _TASK_META_FIELDS}
        if not allowed:
            return {}

        def mutate(board):
            task = self.find_task(board, tid)
            for k, v in allowed.items():
                task[k] = v
            task["updated_at"] = now_iso()
            return dict(task)

        return self._board_apply("system", f"写入自动化元数据 {tid}", mutate)

    # ------------------------------------------------------------------
    # P1: 开始快照与完成漂移
    # ------------------------------------------------------------------
    def create_start_snapshot(self, task: dict, trigger: str = "start") -> dict:
        cfg = self._flow_cfg()
        tid = self.norm_tid(task.get("task_id"))
        files = sorted(set(
            self.canon_files(task.get("locked_files") or [])
            + self.canon_files(task.get("read_files") or [])
        ))
        hash_max = int(cfg.get("snapshot_hash_max_bytes", 20 * 1024 * 1024))
        snapshot = {
            "task_id": tid,
            "agent_id": task.get("owner"),
            "created_at": now_iso(),
            "trigger": trigger,
            "workspace_root": str(self.workspace),
            "declared_read_files": task.get("read_files") or [],
            "declared_write_files": task.get("locked_files") or [],
            "files": {rel: self._file_stat(rel, hash_max) for rel in files},
            "workspace_scan": False,
        }
        sdir = self.snapshots_dir(tid)
        sdir.mkdir(parents=True, exist_ok=True)
        existing = sorted(sdir.glob("start-*.json"))
        seq = len(existing) + 1
        path = sdir / f"start-{seq:03d}.json"
        atomic_write_json(path, snapshot)
        rel_path = str(path.relative_to(self.root)).replace("\\", "/")
        refs = list(task.get("snapshot_refs") or [])
        if rel_path not in refs:
            refs.append(rel_path)
        try:
            self.attach_task_meta(tid, snapshot_refs=refs)
        except ProtocolError:
            pass
        snapshot["_path"] = rel_path
        return snapshot

    def _latest_start_snapshot(self, task_id: str):
        sdir = self.snapshots_dir(task_id)
        if not sdir.exists():
            return None, None
        starts = sorted(sdir.glob("start-*.json"))
        if not starts:
            return None, None
        path = starts[-1]
        try:
            return read_json(path), path
        except ProtocolError:
            return None, path

    @staticmethod
    def _file_changed(before: dict, after: dict) -> bool:
        if not before:
            return True
        if before.get("exists") != after.get("exists"):
            return True
        if not after.get("exists"):
            return False
        if before.get("sha256") and after.get("sha256"):
            return before["sha256"] != after["sha256"]
        if before.get("size") != after.get("size"):
            return True
        bm, am = before.get("mtime"), after.get("mtime")
        if bm is not None and am is not None and abs(bm - am) > 1.0:
            return True
        return False

    def compute_drift(self, task: dict, snapshot: dict = None, artifacts=None) -> dict:
        cfg = self._flow_cfg()
        hash_max = int(cfg.get("snapshot_hash_max_bytes", 20 * 1024 * 1024))
        before_files = (snapshot or {}).get("files") or {}

        writes = self.canon_files(task.get("locked_files") or [])
        reads = self.canon_files(task.get("read_files") or [])
        all_paths = sorted(set(writes + reads) | set(before_files.keys()))

        declared_write_changed, declared_write_unchanged = [], []
        declared_read_changed = []
        current = {}
        for rel in all_paths:
            after = self._file_stat(rel, hash_max)
            current[rel] = after
            changed = self._file_changed(before_files.get(rel), after)
            if rel in writes:
                (declared_write_changed if changed else declared_write_unchanged).append(rel)
            elif rel in reads and changed:
                declared_read_changed.append(rel)

        artifact_records, missing_artifacts = [], []
        for rel in self.canon_files(artifacts or []):
            st = self._file_stat(rel, hash_max)
            rec = {"path": rel, "exists": st["exists"], "size": st["size"], "sha256": st["sha256"]}
            artifact_records.append(rec)
            if not st["exists"]:
                missing_artifacts.append(rel)

        return {
            "snapshot_created_at": (snapshot or {}).get("created_at"),
            "declared_write_changed": sorted(declared_write_changed),
            "declared_write_unchanged": sorted(declared_write_unchanged),
            "declared_read_changed_during_run": sorted(declared_read_changed),
            "undeclared_modified": [],
            "undeclared_created": [],
            "undeclared_deleted": [],
            "workspace_scan": False,
            "artifacts": artifact_records,
            "missing_artifacts": sorted(missing_artifacts),
        }

    def _render_handoff(self, task: dict, drift: dict, downstream, warnings) -> str:
        tid = task.get("task_id")
        lines = [
            f"# {tid} 交接：{task.get('title')}",
            "",
            f"- 状态：{task.get('status')}",
            f"- Owner：{task.get('owner')}",
            f"- 完成时间：{task.get('finished_at') or now_iso()}",
            f"- 进度：{task.get('progress')}%",
            "",
            "## 结果",
            "",
            task.get("result") or "（未填写 result）",
            "",
            "## 输入（读依赖）",
            "",
        ]
        lines += [f"- {p}" for p in (task.get("read_files") or [])] or ["- 无"]
        lines += ["", "## 产物", ""]
        arts = drift.get("artifacts") or []
        lines += [f"- {a['path']}" + ("" if a["exists"] else "（缺失）") for a in arts] or ["- 未登记产物"]
        lines += ["", "## 文件变化（相对开始快照）", ""]
        lines.append(f"- 已声明写入且发生变化：{', '.join(drift.get('declared_write_changed') or []) or '无'}")
        lines.append(f"- 已声明写入但未变化：{', '.join(drift.get('declared_write_unchanged') or []) or '无'}")
        lines.append(f"- 执行期间被修改的读依赖：{', '.join(drift.get('declared_read_changed_during_run') or []) or '无'}")
        if drift.get("missing_artifacts"):
            lines.append(f"- 缺失产物：{', '.join(drift['missing_artifacts'])}")
        lines += ["", "## 下游任务", ""]
        if downstream:
            for d in downstream:
                lines.append(f"- {d['task_id']} [{d['status']}] {d.get('title')} owner={d.get('owner')}")
        else:
            lines.append("- 无")
        lines += ["", "## 待确认 / 警告", ""]
        if warnings:
            lines += [f"- {w}" for w in warnings]
        else:
            lines.append("- 无")
        lines.append("")
        return "\n".join(lines)

    def complete_flow(self, agent: str, task_id: str, result=None, notify=None,
                     unblock=None, artifacts=None, handoff: bool = False) -> dict:
        tid = self.norm_tid(task_id)
        board_before = self.read_board()
        task_before = self.find_task(board_before, tid)
        snapshot, snap_path = self._latest_start_snapshot(tid)

        task = self.task_complete(agent, tid, result=result, notify=notify, unblock=unblock)

        warnings, partial = [], []
        try:
            drift = self.compute_drift(task, snapshot, artifacts=artifacts)
        except Exception as exc:  # noqa: BLE001
            drift = None
            partial.append({"type": "drift", "error": str(exc)})

        if drift is not None:
            if drift["missing_artifacts"]:
                warnings.append("登记产物不存在: " + ", ".join(drift["missing_artifacts"]))
            if drift["declared_read_changed_during_run"]:
                warnings.append(
                    "读依赖在执行期间发生变化: " + ", ".join(drift["declared_read_changed_during_run"])
                )
            if not drift["declared_write_changed"] and (task.get("locked_files") or []):
                warnings.append("声明写入文件相对开始快照均未变化，请确认是否漏写或漏声明")

        handoff_rel = None
        if handoff:
            try:
                board_after = self.read_board()
                downstream = [
                    {"task_id": d.get("task_id"), "status": d.get("status"),
                     "title": d.get("title"), "owner": d.get("owner")}
                    for d in board_after["tasks"]
                    if tid in (d.get("depends_on") or []) and d.get("status") not in DONE_TASK_STATUSES
                ]
                content = self._render_handoff(task, drift or {}, downstream, warnings)
                hdir = self.handoffs_dir()
                hdir.mkdir(parents=True, exist_ok=True)
                target = hdir / f"{tid}.md"
                if target.exists():
                    stamp = now().strftime("%Y%m%d-%H%M%S")
                    target = hdir / f"{tid}-{stamp}.md"
                atomic_write_text(target, content)
                handoff_rel = str(target.relative_to(self.root)).replace("\\", "/")
            except Exception as exc:  # noqa: BLE001
                partial.append({"type": "handoff_write", "error": str(exc)})

        artifact_meta = None
        if drift is not None:
            artifact_meta = [
                {
                    "path": a["path"], "size": a["size"], "sha256": a["sha256"],
                    "exists": a["exists"], "registered_at": now_iso(),
                }
                for a in drift.get("artifacts") or []
            ]
        try:
            self.attach_task_meta(
                tid,
                artifacts=artifact_meta if artifact_meta is not None else (artifacts or []),
                drift_summary={
                    k: (drift or {}).get(k)
                    for k in (
                        "declared_write_changed", "declared_write_unchanged",
                        "declared_read_changed_during_run", "missing_artifacts",
                        "workspace_scan", "snapshot_created_at",
                    )
                } if drift is not None else None,
                completion_warnings=warnings,
                handoff_file=handoff_rel,
            )
        except Exception as exc:  # noqa: BLE001
            partial.append({"type": "meta_write", "error": str(exc)})

        self.record_event("task_completed", agent=agent, task_id=tid, details={
            "artifacts": artifacts or [], "handoff": handoff_rel, "warnings": warnings,
        })

        task["declaration_drift"] = drift
        task["completion_warnings"] = warnings
        task["artifacts"] = artifact_meta
        task["handoff_file"] = handoff_rel
        if partial:
            task["partial_failures"] = partial
        return task

    # ------------------------------------------------------------------
    # P1: 创建下游任务时继承依赖与产物
    # ------------------------------------------------------------------
    def create_flow(self, agent: str, title: str, after=None,
                    consume_artifacts: bool = False, inherit_reads: bool = False,
                    **kwargs) -> dict:
        depends = list(kwargs.pop("depends_on", None) or [])
        for tid in after or []:
            tid = self.norm_tid(tid)
            if tid and tid not in depends:
                depends.append(tid)

        extra_reads = []
        inherited_from = []
        missing_artifacts = []
        if consume_artifacts or inherit_reads:
            board = self.read_board()
            for tid in depends:
                upstream = self.find_task(board, tid, required=False)
                if upstream is None:
                    continue
                inherited_from.append(tid)
                if consume_artifacts:
                    arts = [a.get("path") for a in (upstream.get("artifacts") or []) if isinstance(a, dict)]
                    for p in arts:
                        if p and p not in extra_reads:
                            extra_reads.append(p)
                            if not self._fs_path(p).exists():
                                missing_artifacts.append(p)
                if inherit_reads:
                    for p in upstream.get("read_files") or []:
                        if p not in extra_reads:
                            extra_reads.append(p)

        if extra_reads:
            merged = self.canon_files(list(kwargs.get("read_files") or []) + extra_reads)
            kwargs["read_files"] = merged

        task = self.task_create(agent, title=title, depends_on=depends or None, **kwargs)
        task["inherited"] = {
            "from": inherited_from,
            "consume_artifacts": consume_artifacts,
            "inherit_reads": inherit_reads,
            "added_read_files": self.canon_files(extra_reads),
            "missing_artifacts": sorted(set(missing_artifacts)),
        }
        self.record_event("task_created", agent=agent, task_id=task.get("task_id"), details={
            "after": after or [], "inherited": task["inherited"],
        })
        return task

    # ------------------------------------------------------------------
    # P1: wait-next（等待下一个可行动事件）
    # ------------------------------------------------------------------
    _WAKE_ACTIONS = {"resume", "start", "claim_or_start", "read_inbox"}

    def wait_next(self, agent: str, timeout: float = 300.0, interval: float = 1.0,
                  include_messages: bool = True) -> dict:
        self.load_agent(agent)
        deadline = time.monotonic() + max(0.0, float(timeout))
        interval = max(0.05, float(interval))
        last_beat = 0.0
        last_rec = None
        while True:
            if time.monotonic() - last_beat >= WAIT_HEARTBEAT_SECONDS or last_beat == 0.0:
                try:
                    self.update_agent(agent, heartbeat=True)
                except ProtocolError:
                    pass
                last_beat = time.monotonic()

            nxt = self.task_next(agent)
            rec = nxt["recommendation"]
            last_rec = rec
            action = rec.get("action")
            if action == "continue":
                return {
                    "woke_up_reason": "already_running",
                    "task_id": rec.get("task_id"),
                    "action": action,
                    "command": rec.get("command"),
                    "recommendation": rec,
                }
            if action in self._WAKE_ACTIONS:
                reason = {
                    "resume": "blocker_cleared",
                    "start": "dependency_or_conflict_ready",
                    "claim_or_start": "unowned_task_ready",
                    "read_inbox": "message_arrived",
                }.get(action, "actionable")
                return {
                    "woke_up_reason": reason,
                    "task_id": rec.get("task_id"),
                    "action": action,
                    "command": rec.get("command"),
                    "unread_messages": nxt.get("unread_messages"),
                    "recommendation": rec,
                }

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WaitTimeoutError(
                    f"wait-next 超时（{float(timeout):g}s），当前建议: {action} ({rec.get('reason')})"
                )
            time.sleep(min(interval, remaining))

    # ------------------------------------------------------------------
    # P1: board render（BOARD.md）
    # ------------------------------------------------------------------
    def board_render(self, output: str = None) -> dict:
        data = self.status_data()
        board = data["board"]
        agents = data["agents"]
        unread = data.get("unread_messages") or {}
        active = [t for t in board["tasks"] if t.get("status") not in DONE_TASK_STATUSES]
        order = {"in_progress": 0, "blocked": 1, "waiting": 2, "pending": 3}
        active.sort(key=lambda t: (order.get(t.get("status"), 9), t.get("task_id") or ""))
        done = [t for t in board["tasks"] if t.get("status") in DONE_TASK_STATUSES]
        done.sort(key=lambda t: t.get("finished_at") or t.get("updated_at") or "", reverse=True)

        lines = [
            "# 协作看板（BOARD）",
            "",
            f"> 生成时间：{data['collected_at']}；由 `collab.py board render` 自动生成，请勿手工编辑。",
            "",
            "## Agent",
            "",
        ]
        if agents:
            lines.append(_md_table(
                ["Agent", "名称", "状态", "alive", "当前任务", "心跳年龄(s)", "未读"],
                [[a.get("agent_id"), a.get("display_name"), a.get("status"), a.get("alive"),
                  a.get("current_task_id") or "-", a.get("heartbeat_age_seconds"),
                  unread.get(a.get("agent_id"), 0)] for a in agents],
            ))
        else:
            lines.append("（无）")

        lines += ["", "## 未结束任务", ""]
        if active:
            lines.append(_md_table(
                ["任务", "标题", "owner", "状态", "等待类型", "进度", "阻塞原因"],
                [[t.get("task_id"), t.get("title"), t.get("owner"), t.get("status"),
                  t.get("wait_kind") or "-", f"{t.get('progress', 0)}%",
                  t.get("blocked_reason") or "-"] for t in active],
            ))
        else:
            lines.append("（无）")

        blocked = [t for t in active if t.get("status") in ("waiting", "blocked")]
        lines += ["", "## 阻塞与异常", ""]
        warnings = []
        for t in blocked:
            warnings.append(f"- {t['task_id']} [{t.get('wait_kind')}] {t.get('blocked_reason') or ''}")
        stale_locks = [l for l in data.get("locks") or [] if l.get("expired")]
        for l in stale_locks:
            warnings.append(f"- 过期锁: {l.get('name')}.lock（可 lock clean）")
        lines += warnings or ["- 无"]

        lines += ["", "## 最近完成", ""]
        if done[:10]:
            lines.append(_md_table(
                ["任务", "标题", "owner", "状态", "完成时间"],
                [[t.get("task_id"), t.get("title"), t.get("owner"), t.get("status"),
                  t.get("finished_at")] for t in done[:10]],
            ))
        else:
            lines.append("（无）")
        lines.append("")

        target = Path(output) if output else (self.workspace / "BOARD.md")
        if not target.is_absolute():
            target = self.workspace / target
        atomic_write_text(target, "\n".join(lines))
        rel = str(target)
        try:
            rel = str(target.relative_to(self.workspace)).replace("\\", "/")
        except ValueError:
            pass
        return {"board_file": rel, "active_tasks": len(active), "agents": len(agents),
                "blocked": len(blocked), "expired_locks": len(stale_locks)}

    # ------------------------------------------------------------------
    # P2: session close
    # ------------------------------------------------------------------
    def session_close(self, agent: str, force: bool = False, handoff: bool = False,
                      reason: str = None) -> dict:
        self.load_agent(agent)
        board = self.read_board()
        running = [
            {"task_id": t.get("task_id"), "title": t.get("title"), "status": t.get("status")}
            for t in board["tasks"]
            if t.get("owner") == agent and t.get("status") == "in_progress"
        ]
        unread = self._unread_count(agent)

        handoff_rel = None
        if running and not force:
            raise ProtocolError(
                f"仍有 {len(running)} 个 in_progress 任务: "
                + ", ".join(t["task_id"] for t in running)
                + "；请先 complete/fail/cancel/wait，或显式 --force 转 waiting(owner_offline)"
            )

        if handoff:
            try:
                hdir = self.handoffs_dir()
                hdir.mkdir(parents=True, exist_ok=True)
                stamp = now().strftime("%Y%m%d-%H%M%S")
                target = hdir / f"session-{agent}-{stamp}.md"
                open_tasks = [
                    t for t in board["tasks"]
                    if t.get("owner") == agent and t.get("status") not in DONE_TASK_STATUSES
                ]
                lines = [
                    f"# 会话收尾：{agent}", "",
                    f"- 时间：{now_iso()}",
                    f"- 原因：{reason or '未填写'}",
                    f"- 未读消息：{unread}",
                    "", "## 未结束任务", "",
                ]
                if open_tasks:
                    for t in open_tasks:
                        lines.append(
                            f"- {t.get('task_id')} [{t.get('status')}/{t.get('wait_kind') or '-'}] "
                            f"{t.get('title')}：{t.get('blocked_reason') or t.get('next_action') or ''}"
                        )
                else:
                    lines.append("- 无")
                atomic_write_text(target, "\n".join(lines) + "\n")
                handoff_rel = str(target.relative_to(self.root)).replace("\\", "/")
            except Exception as exc:  # noqa: BLE001
                handoff_rel = None
                self.log(agent, "WARN", f"会话交接文件写入失败: {exc}")

        hb = self.agent_heartbeat(agent, status="offline")
        self.record_event("session_closed", agent=agent, details={
            "force": force, "running": [t["task_id"] for t in running],
            "handoff": handoff_rel, "unread": unread, "reason": reason,
        })
        return {
            "agent_id": agent,
            "closed": True,
            "offline": True,
            "forced": force and bool(running),
            "released_tasks": hb.get("offlined_tasks") or [t["task_id"] for t in running],
            "unread_messages": unread,
            "handoff_file": handoff_rel,
            "warnings": [f"仍有 {unread} 条未读消息"] if unread else [],
        }

    # ------------------------------------------------------------------
    # P2: maintenance auto（默认 dry-run）
    # ------------------------------------------------------------------
    def maintenance_auto(self, agent: str = None, dry_run: bool = True,
                         archive_before: str = None, logs_days: int = 30,
                         inbox_days: int = 30, errors_max: int = 50,
                         snapshot_days: int = 90) -> dict:
        plan = {"dry_run": dry_run, "actions": [], "counts": {}}

        expired_locks = [l["name"] for l in self.scan_locks() if l.get("expired")]
        plan["counts"]["expired_locks"] = len(expired_locks)
        if expired_locks:
            plan["actions"].append({"op": "lock_clean", "locks": expired_locks})

        board = self.read_board()
        cutoff = parse_date_cutoff(archive_before) if archive_before else None
        archive_candidates = []
        if cutoff:
            for t in board["tasks"]:
                if t.get("status") not in DONE_TASK_STATUSES:
                    continue
                finished = parse_iso(t.get("finished_at") or t.get("updated_at"))
                if finished and finished < cutoff:
                    archive_candidates.append(t.get("task_id"))
        plan["counts"]["archive_candidates"] = len(archive_candidates)
        if archive_candidates:
            plan["actions"].append({"op": "archive", "before": archive_before, "tasks": archive_candidates})

        old_logs = self._count_old_files(self.logs_dir, ".log", logs_days)
        old_inbox = self._count_old_inbox(inbox_days)
        plan["counts"]["old_log_files"] = old_logs
        plan["counts"]["old_read_messages"] = old_inbox
        if old_logs or old_inbox:
            plan["actions"].append({
                "op": "prune", "logs_days": logs_days, "inbox_days": inbox_days,
                "errors_max": errors_max,
            })

        old_snapshots = self._count_old_dirs(self.root / "snapshots", snapshot_days)
        plan["counts"]["old_snapshot_dirs_report_only"] = old_snapshots

        if dry_run:
            plan["executed"] = False
            plan["note"] = "预览模式未做任何修改；确认后加 --execute 执行 lock clean/archive/prune"
            return plan

        if not agent:
            raise ProtocolError("实际执行维护必须提供 --agent <已注册 agent>")
        self.load_agent(agent)
        results = {}
        if expired_locks:
            results["lock_clean"] = self.lock_clean()
        if archive_before and archive_candidates:
            results["archive"] = self.archive(archive_before, agent=agent)
        if old_logs or old_inbox:
            results["prune"] = self.prune(
                logs_days=logs_days, inbox_days=inbox_days,
                errors_max=errors_max, agent=agent,
            )
        self.record_event("maintenance_executed", agent=agent, details={
            "archive_before": archive_before, "results_keys": list(results.keys()),
        })
        plan["executed"] = True
        plan["results"] = results
        return plan

    def _count_old_files(self, directory: Path, suffix: str, days: int) -> int:
        if not directory.exists():
            return 0
        cutoff = time.time() - float(days) * 86400
        n = 0
        for p in directory.glob(f"*{suffix}"):
            try:
                if p.is_file() and p.stat().st_mtime < cutoff:
                    n += 1
            except OSError:
                continue
        return n

    def _count_old_inbox(self, days: int) -> int:
        if not self.inbox_dir.exists():
            return 0
        cutoff = time.time() - float(days) * 86400
        n = 0
        for p in self.inbox_dir.rglob("*.json"):
            try:
                if p.parent.name == "processed" and p.stat().st_mtime < cutoff:
                    n += 1
            except OSError:
                continue
        return n

    def _count_old_dirs(self, directory: Path, days: int) -> int:
        if not directory.exists():
            return 0
        cutoff = time.time() - float(days) * 86400
        n = 0
        for p in directory.iterdir():
            try:
                if p.is_dir() and p.stat().st_mtime < cutoff:
                    n += 1
            except OSError:
                continue
        return n
