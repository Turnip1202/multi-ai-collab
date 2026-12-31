#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Collab 的任务生命周期与会话初始化。"""

from __future__ import annotations

from .common import *

class TasksMixin:
        def _find_ancestor_boards(self, levels: int = 3):
            found = []
            cur = self.root.parent
            for _ in range(levels):
                parent = cur.parent
                if parent == cur:
                    break
                cur = parent
                cand = cur / BOARD_DIR_NAME
                try:
                    if cand.resolve() != self.root and (cand / "task-board.json").exists():
                        found.append(str(cand))
                except OSError:
                    continue
            return found

        def init(self, agent=None, display_name=None, force_new=False, reset_token=False, token=None) -> dict:
            if not self.board_json.exists() and not force_new:
                ancestors = self._find_ancestor_boards()
                if ancestors:
                    raise ProtocolError(
                        f"检测到上层目录已存在协作任务板: {ancestors[0]}；请在共享工作目录根执行，"
                        f"或用 --dir 指定明确路径；若确需新建并行任务板请加 --force-new"
                    )
            self.ensure_dirs()
            result = {"root": str(self.root)}
            if not self.config_path.exists():
                try:
                    with open(self.config_path, "x", encoding="utf-8", newline="\n") as f:
                        f.write(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2) + "\n")
                except FileExistsError:
                    pass
            if not self.board_json.exists():
                board = {"version": 1, "updated_at": now_iso(), "tasks": []}
                try:
                    with open(self.board_json, "x", encoding="utf-8", newline="\n") as f:
                        f.write(json.dumps(board, ensure_ascii=False, indent=2) + "\n")
                except FileExistsError:
                    pass
            if not self.board_md.exists():
                self.write_board_md(self.read_board())
            if agent:
                self.require_agent_id(agent)
                path = self.agent_path(agent)
                if path.exists():
                    # 已注册 agent：按 auth_mode 校验身份；--reset-token 任何模式都必须持当前 token
                    self.verify_identity(agent, token)
                    if reset_token:
                        self.require_reset_token(agent, token)
                    with self.agent_file_lock(agent, "init 刷新会话"):
                        data = read_json(path)
                        was_offline = data.get("status") == "offline"
                        if was_offline:
                            if display_name:
                                data["display_name"] = display_name
                            action = "保持 offline（不刷新心跳、不恢复在线）"
                        else:
                            data["last_heartbeat_at"] = now_iso()
                            data["pid"] = os.getpid()
                            if display_name:
                                data["display_name"] = display_name
                            action = "刷新会话"
                        self.write_agent(agent, data)
                    if was_offline:
                        result["offline"] = True
                else:
                    data = self._new_agent(agent, display_name)
                    self.write_agent(agent, data)
                    action = "注册"
                (self.inbox_dir / agent / "processed").mkdir(parents=True, exist_ok=True)
                new_token = self.issue_token(agent, reset=reset_token)
                if new_token:
                    result["token"] = new_token
                self.log(agent, "INFO", f"{action} agent，session_id={data['session_id']}")
                result["agent"] = data
            else:
                self.write_board_md(self.read_board())
            return result

        def agent_heartbeat(self, agent: str, status=None, step=None, task_id=None, files=None, next_action=None):
            data = self.load_agent(agent)
            if status is not None and status not in AGENT_STATUSES:
                raise ProtocolError(f"非法 agent 状态: {status}（可选: {', '.join(AGENT_STATUSES)}）")
            if status is None and data.get("status") == "offline":
                status = "idle"
            fields = {}
            if status is not None:
                fields["status"] = status
            if step is not None:
                fields["current_step"] = step
            if task_id is not None:
                fields["current_task_id"] = self.norm_tid(task_id) or None
            if files is not None:
                fields["current_files"] = self.canon_files(files)
            if next_action is not None:
                fields["next_action"] = next_action

            offlined = []
            waiters = []
            if status == "offline":
                def mutate(board):
                    for task in board["tasks"]:
                        if task.get("owner") == agent and task.get("status") == "in_progress":
                            task["status"] = "waiting"
                            task["wait_kind"] = "owner_offline"
                            task["blocked_reason"] = "owner_offline: owner 主动下线"
                            task["updated_at"] = now_iso()
                            offlined.append(task["task_id"])
                    waiters.extend(self._collect_file_conflict_released(board))
                self._board_apply(agent, "agent 下线：释放任务占用", mutate)
                self._notify_file_conflict_released(agent, waiters)

            updated = self.update_agent(agent, **fields)
            self.log(
                agent, "INFO",
                f"心跳 status={updated.get('status')} task={updated.get('current_task_id')} "
                f"step={updated.get('current_step')!r}" + (f" 下线释放任务={offlined}" if offlined else ""),
            )
            out = dict(updated)
            if offlined:
                out["offlined_tasks"] = offlined
            return out

        def task_create(
            self, agent, title, description=None, priority="medium", related_files=None,
            locked_files=None, write_files=None, read_files=None, notes=None, next_action=None,
            task_id=None, depends_on=None, owner=None, unassigned=False, request_id=None,
        ):
            self.load_agent(agent)
            if not (title or "").strip():
                raise ProtocolError("--title 不能为空")
            priority = (priority or "medium").lower()
            if priority not in PRIORITIES:
                raise ProtocolError(f"非法 priority: {priority}（可选: {', '.join(PRIORITIES)}）")
            if owner and unassigned:
                raise ProtocolError("--owner 与 --unassigned 不能同时使用")
            if unassigned:
                owner_val = None
            elif owner:
                self.load_agent(owner)
                owner_val = owner
            else:
                owner_val = agent
            locked = self.canon_files(list(locked_files or []) + list(write_files or []))
            reads = self.canon_files(list(read_files or []) + list(related_files or []))
            manual_id = self.norm_tid(task_id) if task_id else None
            if manual_id and not TASK_RE.match(manual_id):
                raise ProtocolError(f"非法 --task-id: {task_id}（必须形如 TASK-001）")
            rid = str(request_id).strip() if request_id is not None else None
            if rid == "":
                raise ProtocolError("--request-id 不能为空")
            state = {"idempotent": False, "archived": None}

            def mutate(board):
                self._hydrate_board_meta(board)
                meta = board["meta"]
                if rid:
                    for existing in board["tasks"]:
                        if existing.get("request_id") == rid:
                            state["idempotent"] = True
                            return dict(existing)
                    mapped = meta.get("request_index", {}).get(rid)
                    if mapped:
                        archived_task = self.find_archived_task(mapped)
                        if archived_task is not None:
                            state["idempotent"] = True
                            state["archived"] = True
                            return archived_task
                        raise ProtocolError(f"request-id {rid} 已用于任务 {mapped}（当前不存在，可能已归档/删除）")
                deps = self._validate_depends(board, manual_id, depends_on)
                if manual_id:
                    if self.find_task(board, manual_id, required=False):
                        raise ProtocolError(f"任务已存在: {manual_id}")
                    if self._archived_task_status(board, manual_id) is not None:
                        raise ProtocolError(f"任务编号已被归档任务使用: {manual_id}")
                    new_id = manual_id
                    m = TASK_RE.match(new_id)
                    if m:
                        meta["next_task_seq"] = max(int(meta.get("next_task_seq", 1)), int(m.group(1)) + 1)
                else:
                    new_id = self._next_task_id(board)
                stamp = now_iso()
                task = {
                    "task_id": new_id, "title": title.strip(), "description": description,
                    "owner": owner_val, "status": "pending", "priority": priority,
                    "created_at": stamp, "updated_at": stamp, "started_at": None, "finished_at": None,
                    "progress": 0, "current_step": None, "blocked_reason": None, "wait_kind": None,
                    "result": None, "next_action": next_action, "related_files": reads,
                    "read_files": reads, "locked_files": locked, "depends_on": deps, "notes": notes,
                    "errors": [], "assign_history": [], "request_id": rid,
                }
                board["tasks"].append(task)
                if rid:
                    meta.setdefault("request_index", {})[rid] = new_id
                return dict(task)

            task = self._board_apply(agent, "创建任务", mutate)
            if state["idempotent"]:
                task["_idempotent"] = True
                if state["archived"]:
                    task["_archived"] = True
                return task
            self.update_agent(agent, last_completed_action=f"创建任务 {task['task_id']}")
            self.log(
                agent, "INFO",
                f"创建任务 {task['task_id']}: {task['title']} priority={priority} owner={owner_val} "
                f"locked_files={locked} read_files={reads} depends_on={task.get('depends_on')}",
            )
            if owner_val and owner_val != agent:
                self.message_send(
                    agent, owner_val,
                    subject=f"新任务分配：{task['task_id']}",
                    content=f"{agent} 向你分配了任务 {task['task_id']}：{task['title']}。写占用={locked}；读依赖={reads}；前置={task.get('depends_on')}；下一步={next_action or '请查看任务详情后开始'}。",
                    mtype="task_assigned", related_task_id=task["task_id"],
                )
            return task

        def task_claim(self, agent: str, task_id: str):
            self.load_agent(agent)

            def mutate(board):
                task = self.find_task(board, task_id)
                if task.get("status") in DONE_TASK_STATUSES:
                    raise ProtocolError(f"任务 {task['task_id']} 已结束，无法认领")
                if task.get("owner"):
                    raise ProtocolError(f"任务 {task['task_id']} 已被 {task.get('owner')} 认领")
                task["owner"] = agent
                task["updated_at"] = now_iso()
                task.setdefault("assign_history", []).append(
                    {"time": now_iso(), "from": None, "to": agent, "by": agent, "reason": "claim"}
                )
                return dict(task)

            task = self._board_apply(agent, f"认领任务 {task_id}", mutate)
            self.update_agent(agent, last_completed_action=f"认领任务 {task['task_id']}")
            self.log(agent, "INFO", f"认领任务 {task['task_id']}")
            return task

        def task_assign(self, agent: str, task_id: str, to_agent: str, reason=None, force=False):
            self.load_agent(agent)
            self.load_agent(to_agent)

            def mutate(board):
                task = self.find_task(board, task_id)
                if task.get("status") in DONE_TASK_STATUSES:
                    raise ProtocolError(f"任务 {task['task_id']} 已结束，无法转移")
                old_owner = task.get("owner")
                if old_owner is None and not force:
                    raise ProtocolError(f"任务 {task['task_id']} 无 owner，请先 task claim 或加 --force 转移")
                if old_owner and old_owner != agent and not force:
                    raise ProtocolError(f"任务 {task['task_id']} 属于 {old_owner}，只有 owner 或 --force 才能转移")
                if old_owner == to_agent:
                    raise ProtocolError(f"任务 {task['task_id']} 已属于 {to_agent}")
                task["owner"] = to_agent
                task["updated_at"] = now_iso()
                task.setdefault("assign_history", []).append(
                    {"time": now_iso(), "from": old_owner, "to": to_agent, "by": agent, "reason": reason}
                )
                return dict(task)

            task = self._board_apply(agent, f"转移任务 {task_id} 给 {to_agent}", mutate)
            self.update_agent(agent, last_completed_action=f"转移任务 {task['task_id']} 给 {to_agent}")
            self.log(agent, "INFO", f"转移任务 {task['task_id']} 给 {to_agent}：{reason or '无说明'}")
            try:
                self.message_send(
                    agent, to_agent,
                    subject=f"任务转移：{task['task_id']}",
                    content=f"{agent} 将任务 {task['task_id']}（{task.get('title')}）转移给你。原因：{reason or '未说明'}。写占用={task.get('locked_files')}；读依赖={task.get('read_files')}；前置={task.get('depends_on')}。",
                    mtype="task_assigned", related_task_id=task["task_id"],
                )
            except ProtocolError as exc:
                self.log(agent, "WARN", f"通知 {to_agent} 任务转移失败: {exc}")
            return task

        def task_steal(self, agent: str, task_id: str, reason: str, force: bool = False):
            self.load_agent(agent)
            if not (reason or "").strip():
                raise ProtocolError("--reason 不能为空")
            state = {"old_owner": None, "waiters": []}

            def mutate(board):
                task = self.find_task(board, task_id)
                if task.get("status") != "in_progress":
                    raise ProtocolError(f"任务 {task['task_id']} 状态为 {task.get('status')}，只有 in_progress 任务可被接管")
                old_owner = task.get("owner")
                if old_owner == agent:
                    raise ProtocolError(f"不能接管自己的任务 {task['task_id']}")
                if old_owner and self.agent_alive(old_owner) and not force:
                    raise ProtocolError(f"任务 {task['task_id']} 的 owner {old_owner} 仍在线，拒绝接管；确认对方会话已关闭可加 --force")
                task["status"] = "waiting"
                task["wait_kind"] = "stolen"
                task["blocked_reason"] = f"stolen_by:{agent}: {reason.strip()}"
                task["updated_at"] = now_iso()
                state["old_owner"] = old_owner
                state["waiters"] = self._collect_file_conflict_released(board)
                return dict(task)

            task = self._board_apply(agent, f"接管任务 {task_id}", mutate)
            old_owner = state["old_owner"]
            self.log("system", "WARN", f"{agent} 接管任务 {task['task_id']}（原 owner={old_owner}）：{reason.strip()}")
            self.log(agent, "WARN", f"接管任务 {task['task_id']}（原 owner={old_owner}）：{reason.strip()}")
            self.update_agent(agent, last_completed_action=f"接管任务 {task['task_id']}（原 owner={old_owner}）")
            if old_owner and old_owner != agent and self.load_agent(old_owner, required=False):
                # 清理被夺方的当前任务视图，避免其继续按旧视图写文件（受控维护例外）
                try:
                    def clear_view(data):
                        if data.get("current_task_id") == task["task_id"]:
                            data["status"] = "idle"
                            data["current_task_id"] = None
                            data["current_step"] = None
                            data["current_files"] = []
                            data["next_action"] = None
                            data["last_completed_action"] = f"任务 {task['task_id']} 被 {agent} 接管，已清空当前任务视图"
                        return True
                    self.modify_agent(old_owner, f"清理被接管任务视图 {task['task_id']}", clear_view, heartbeat=False)
                except (ProtocolError, OSError) as exc:
                    self.log(agent, "WARN", f"清理 {old_owner} 任务视图失败: {exc}")
                try:
                    self.message_send(
                        agent, old_owner,
                        subject=f"任务接管通知：{task['task_id']} 已被 {agent} 接管",
                        content=f"你的任务 {task['task_id']} 已被 {agent} 从 in_progress 置为 waiting，原因：{reason.strip()}。你的当前任务视图已清空；如你已恢复工作，请重新核对任务板后再决定是否 resume。",
                        mtype="task_stolen", related_task_id=task["task_id"],
                    )
                except ProtocolError as exc:
                    self.log(agent, "WARN", f"通知 {old_owner} 任务接管失败: {exc}")
            self._notify_file_conflict_released(agent, state["waiters"])
            return task

        def task_start(self, agent: str, task_id: str, step=None, next_action=None, force=False, allow_multi=False):
            self.load_agent(agent)
            state = {"conflicts": [], "warnings": [], "deps": [], "started": False}

            def mutate(board):
                task = self.find_task(board, task_id)
                self._require_owner(task, agent, allow_unowned=True)
                status = task.get("status")
                if status not in ("pending", "waiting", "blocked"):
                    raise ProtocolError(f"任务 {task_id} 当前状态 {status}，只有 pending/waiting（blocked 需 --force）可以开始")
                wait_kind = task.get("wait_kind")
                if status == "blocked":
                    if not force:
                        raise ProtocolError(
                            f"任务 {task['task_id']} 状态为 blocked（wait_kind={wait_kind}），请先 task resume 或加 --force 确认强制开始"
                        )
                elif status == "waiting" and wait_kind not in (None, "file_conflict", "dependency", "owner_offline", "stolen"):
                    if not force:
                        raise ProtocolError(
                            f"任务 {task['task_id']} 处于手动等待（wait_kind={wait_kind}），请先 task resume 或加 --force 确认强制开始"
                        )
                if not allow_multi:
                    for other in board["tasks"]:
                        if other.get("task_id") == task.get("task_id"):
                            continue
                        if other.get("owner") == agent and other.get("status") == "in_progress":
                            raise ProtocolError(
                                f"agent {agent} 已有 in_progress 任务 {other.get('task_id')}；同一 agent 默认不可并发多个 in_progress 任务，"
                                f"请先完成/暂停它，或显式加 --allow-multi"
                            )
                task["owner"] = task.get("owner") or agent
                task["updated_at"] = now_iso()
                if not force:
                    unmet = self._unmet_dependencies(board, task)
                    if unmet:
                        state["deps"] = unmet
                        task["status"] = "waiting"
                        task["wait_kind"] = "dependency"
                        task["blocked_reason"] = "前置任务未完成: " + ", ".join(unmet)
                        return dict(task)
                conflicts = self.find_file_conflicts(
                    board, agent, task.get("locked_files"), task.get("read_files"), exclude_task_id=task["task_id"]
                )
                blocking, warnings = self.split_conflicts(conflicts)
                state["warnings"] = warnings
                if blocking:
                    state["conflicts"] = blocking
                    task["status"] = "waiting"
                    task["wait_kind"] = "file_conflict"
                    task["blocked_reason"] = "文件冲突: " + self._conflict_text(blocking)
                    return dict(task)
                task["status"] = "in_progress"
                task["started_at"] = task.get("started_at") or now_iso()
                task["finished_at"] = None
                task["blocked_reason"] = None
                task["wait_kind"] = None
                task["progress"] = task.get("progress") or 0
                if step is not None:
                    task["current_step"] = step
                task["current_step"] = task.get("current_step") or "开始执行"
                if next_action is not None:
                    task["next_action"] = next_action
                state["started"] = True
                return dict(task)

            task = self._board_apply(agent, f"开始任务 {task_id}", mutate)
            if state["warnings"]:
                self._emit_conflict_warnings(agent, task["task_id"], state["warnings"])
            if state["deps"]:
                reason = ", ".join(state["deps"])
                self.update_agent(agent, last_completed_action=f"启动任务 {task['task_id']} 被依赖阻塞：{reason}")
                self.log(agent, "WARN", f"启动任务 {task['task_id']} 被前置任务阻塞：{reason}")
                raise DependencyError(f"前置任务未完成，任务 {task['task_id']} 已转为 waiting(dependency)：{reason}")
            if state["conflicts"]:
                reason = task.get("blocked_reason")
                self.update_agent(agent, last_completed_action=f"启动任务 {task['task_id']} 遇到文件冲突，转 waiting")
                self.log(agent, "WARN", f"启动任务 {task['task_id']} 失败，转为 waiting：{reason}")
                for c in state["conflicts"]:
                    owner = c.get("owner")
                    if owner and owner != agent and self.load_agent(owner, required=False):
                        try:
                            self.message_send(
                                agent, owner,
                                subject=f"文件冲突提醒：{task['task_id']}",
                                content=(
                                    f"{agent} 的任务 {task['task_id']} 需要访问文件 {', '.join(c['files'])}"
                                    f"（{','.join(c['kinds'])}），与你的任务 {c['task_id']} 占用冲突，请知悉并协调。"
                                ),
                                mtype="file_conflict", related_task_id=task["task_id"],
                            )
                        except ProtocolError as exc:
                            self.log(agent, "WARN", f"发送冲突通知给 {owner} 失败: {exc}")
                raise ConflictError(f"文件冲突，任务 {task['task_id']} 已转为 waiting：{reason}")

            self.update_agent(
                agent, status="working", current_task_id=task["task_id"],
                current_step=task.get("current_step"), current_files=task.get("locked_files") or [],
                next_action=task.get("next_action"), last_completed_action=f"开始任务 {task['task_id']}",
            )
            self.log(agent, "INFO", f"开始任务 {task['task_id']}")
            return task

        def _emit_conflict_warnings(self, agent: str, task_id: str, warnings):
            if not warnings:
                return
            text = self._conflict_text(warnings)
            print(f"[警告] 读-写冲突按 read_write_conflict=warn 放行: {text}", file=sys.stderr)
            self.log(agent, "WARN", f"任务 {task_id} 读写冲突按 warn 放行: {text}")

        def task_progress(
            self, agent, task_id, progress=None, step=None, next_action=None,
            locked_files=None, write_files=None, read_files=None, related_files=None,
            notes=None, depends_on=None,
        ):
            self.load_agent(agent)
            if progress is not None and not (0 <= progress <= 100):
                raise ProtocolError("--progress 必须在 0 到 100 之间")
            state = {"warnings": [], "waiters": []}

            def mutate(board):
                task = self.find_task(board, task_id)
                self._require_owner(task, agent)
                status = task.get("status")
                if status not in ("in_progress", "waiting", "blocked"):
                    raise ProtocolError(f"任务 {task['task_id']} 状态为 {status}，无法更新进度")
                new_write = None
                new_read = None
                if locked_files is not None or write_files is not None:
                    new_write = self.canon_files(list(locked_files or []) + list(write_files or []))
                if read_files is not None or related_files is not None:
                    new_read = self.canon_files(list(read_files or []) + list(related_files or []))
                if new_write is not None or new_read is not None:
                    eff_w = new_write if new_write is not None else self.canon_files(task.get("locked_files"))
                    eff_r = new_read if new_read is not None else self.canon_files(task.get("read_files"))
                    conflicts = self.find_file_conflicts(board, agent, eff_w, eff_r, exclude_task_id=task["task_id"])
                    blocking, warnings = self.split_conflicts(conflicts)
                    state["warnings"].extend(warnings)
                    if blocking:
                        raise ConflictError("占用文件与其他任务冲突：" + self._conflict_text(blocking))
                    if new_write is not None:
                        task["locked_files"] = new_write
                    if new_read is not None:
                        task["read_files"] = new_read
                        task["related_files"] = new_read
                    state["waiters"].extend(self._collect_file_conflict_released(board))
                if depends_on is not None:
                    task["depends_on"] = self._validate_depends(board, task["task_id"], depends_on)
                if progress is not None:
                    task["progress"] = progress
                if step is not None:
                    task["current_step"] = step
                if next_action is not None:
                    task["next_action"] = next_action
                if notes is not None:
                    task["notes"] = notes
                task["updated_at"] = now_iso()
                return dict(task)

            task = self._board_apply(agent, f"更新任务 {task_id} 进度", mutate)
            if state["warnings"]:
                self._emit_conflict_warnings(agent, task["task_id"], state["warnings"])
            if state["waiters"]:
                self._notify_file_conflict_released(agent, state["waiters"])

            def apply_progress_view(data):
                data["last_completed_action"] = f"更新任务 {task['task_id']} 进度至 {task.get('progress')}%"
                if task["status"] == "in_progress" or data.get("current_task_id") in (None, task["task_id"]):
                    agent_status = "working" if task["status"] == "in_progress" else task["status"]
                    if agent_status not in AGENT_STATUSES:
                        agent_status = "working"
                    data["status"] = agent_status
                    data["current_task_id"] = task["task_id"]
                    data["current_step"] = task.get("current_step")
                    data["current_files"] = task.get("locked_files") or []
                    data["next_action"] = task.get("next_action")
            self.modify_agent(agent, f"更新任务 {task['task_id']} 代理视图", apply_progress_view, heartbeat=True)
            self.log(agent, "INFO", f"更新任务 {task['task_id']}: progress={task.get('progress')}% step={task.get('current_step')!r}")
            return task

        def _task_set_wait_or_block(self, agent, task_id, new_status, reason, kind=None):
            if not (reason or "").strip():
                raise ProtocolError("--reason 不能为空")
            wait_kind = kind or ("manual" if new_status == "waiting" else "blocked")
            if wait_kind not in WAIT_KINDS:
                raise ProtocolError(f"非法 wait_kind: {wait_kind}")

            def mutate(board):
                task = self.find_task(board, task_id)
                self._require_owner(task, agent)
                if task.get("status") not in ("in_progress", "waiting", "blocked"):
                    raise ProtocolError(f"任务 {task['task_id']} 状态为 {task.get('status')}，无法设置 {new_status}")
                task["status"] = new_status
                task["wait_kind"] = wait_kind
                task["blocked_reason"] = reason.strip()
                task["updated_at"] = now_iso()
                return dict(task)

            task = self._board_apply(agent, f"任务 {task_id} 转为 {new_status}", mutate)

            def apply_wait_view(data):
                data["last_completed_action"] = f"任务 {task['task_id']} 转为 {new_status}：{reason.strip()}"
                if data.get("current_task_id") in (None, task["task_id"]):
                    data["status"] = "waiting" if new_status == "waiting" else "blocked"
                    data["current_task_id"] = task["task_id"]
                    data["current_step"] = task.get("current_step")
                    data["next_action"] = task.get("next_action")
            self.modify_agent(agent, f"记录任务等待状态 {task['task_id']}", apply_wait_view, heartbeat=True)
            self.log(agent, "WARN", f"任务 {task['task_id']} 转为 {new_status}({wait_kind})：{reason.strip()}")
            return task

        def task_resume(self, agent: str, task_id: str, force: bool = False, allow_multi: bool = False):
            self.load_agent(agent)
            state = {"conflicts": [], "warnings": [], "deps": []}

            def mutate(board):
                task = self.find_task(board, task_id)
                self._require_owner(task, agent)
                if task.get("status") not in ("waiting", "blocked"):
                    raise ProtocolError(f"任务 {task['task_id']} 状态为 {task.get('status')}，无需 resume")
                if not allow_multi:
                    for other in board["tasks"]:
                        if other.get("task_id") == task.get("task_id"):
                            continue
                        if other.get("owner") == agent and other.get("status") == "in_progress":
                            raise ProtocolError(
                                f"agent {agent} 已有 in_progress 任务 {other.get('task_id')}；同一 agent 默认不可并发多个 in_progress 任务，"
                                f"请先完成/暂停它，或显式加 --allow-multi"
                            )
                if not force:
                    unmet = self._unmet_dependencies(board, task)
                    if unmet:
                        state["deps"] = unmet
                        task["status"] = "waiting"
                        task["wait_kind"] = "dependency"
                        task["blocked_reason"] = "前置任务未完成: " + ", ".join(unmet)
                        task["updated_at"] = now_iso()
                        return dict(task)
                conflicts = self.find_file_conflicts(
                    board, agent, task.get("locked_files"), task.get("read_files"), exclude_task_id=task["task_id"]
                )
                blocking, warnings = self.split_conflicts(conflicts)
                state["warnings"] = warnings
                if blocking:
                    state["conflicts"] = blocking
                    task["status"] = "waiting"
                    task["wait_kind"] = "file_conflict"
                    task["blocked_reason"] = "文件冲突: " + self._conflict_text(blocking)
                    task["updated_at"] = now_iso()
                    return dict(task)
                task["status"] = "in_progress"
                task["blocked_reason"] = None
                task["wait_kind"] = None
                task["started_at"] = task.get("started_at") or now_iso()
                task["updated_at"] = now_iso()
                return dict(task)

            task = self._board_apply(agent, f"恢复任务 {task_id}", mutate)
            if state["warnings"]:
                self._emit_conflict_warnings(agent, task["task_id"], state["warnings"])
            if state["deps"]:
                reason = ", ".join(state["deps"])
                self.update_agent(agent, last_completed_action=f"恢复任务 {task['task_id']} 被依赖阻塞：{reason}")
                self.log(agent, "WARN", f"恢复任务 {task['task_id']} 被前置任务阻塞：{reason}")
                raise DependencyError(f"前置任务未完成，任务 {task['task_id']} 仍为 waiting(dependency)：{reason}")
            if state["conflicts"]:
                self.update_agent(agent, last_completed_action=f"恢复任务 {task['task_id']} 遇到文件冲突")
                self.log(agent, "WARN", f"恢复任务 {task['task_id']} 遇到文件冲突：{task.get('blocked_reason')}")
                raise ConflictError(
                    f"文件冲突未解除，任务 {task['task_id']} 仍为 waiting：{self._conflict_text(state['conflicts'])}"
                )
            self.update_agent(
                agent, status="working", current_task_id=task["task_id"],
                current_step=task.get("current_step"), current_files=task.get("locked_files") or [],
                next_action=task.get("next_action"), last_completed_action=f"恢复任务 {task['task_id']}",
            )
            self.log(agent, "INFO", f"恢复任务 {task['task_id']} 为 in_progress")
            return task

        def task_complete(self, agent: str, task_id: str, result=None, notify=None, unblock=None):
            self.load_agent(agent)
            notify_agents = []
            for a in notify or []:
                self.load_agent(a)
                if a not in notify_agents:
                    notify_agents.append(a)
            state = {"released": [], "waiters": [], "notices": []}

            def mutate(board):
                task = self.find_task(board, task_id)
                self._require_owner(task, agent)
                if task.get("status") not in ("in_progress", "waiting", "blocked"):
                    raise ProtocolError(f"任务 {task['task_id']} 状态为 {task.get('status')}，无法完成")
                stamp = now_iso()
                task["status"] = "completed"
                task["progress"] = 100
                task["finished_at"] = stamp
                task["updated_at"] = stamp
                task["result"] = result
                task["next_action"] = None
                task["blocked_reason"] = None
                task["wait_kind"] = None
                task["current_step"] = "已完成"
                completed_tid = self.norm_tid(task["task_id"])
                for uid in unblock or []:
                    ut = self.find_task(board, uid)
                    if completed_tid not in (ut.get("depends_on") or []):
                        raise ProtocolError(f"任务 {ut['task_id']} 未声明依赖 {completed_tid}，不能 --unblock")
                    unmet = self._unmet_dependencies(board, ut)
                    if unmet:
                        raise ProtocolError(f"任务 {ut['task_id']} 仍有未完成前置: {', '.join(unmet)}")
                    if ut.get("status") in ("waiting", "blocked"):
                        ut["status"] = "pending"
                        ut["wait_kind"] = None
                        ut["blocked_reason"] = None
                        ut["updated_at"] = now_iso()
                        state["released"].append(dict(ut))
                auto_released, notices = self._refresh_dependency_waiters(board, completed_tid, "completed")
                for rel in auto_released:
                    if not any(x["task_id"] == rel["task_id"] for x in state["released"]):
                        state["released"].append(rel)
                state["waiters"].extend(self._collect_file_conflict_released(board))
                return dict(task)

            task = self._board_apply(agent, f"完成任务 {task_id}", mutate)

            def apply_complete_view(data):
                data["last_completed_action"] = f"完成任务 {task['task_id']}"
                if data.get("current_task_id") == task["task_id"]:
                    data.update({
                        "status": "idle", "current_task_id": None, "current_step": None,
                        "current_files": [], "next_action": None,
                    })
            self.modify_agent(agent, f"记录任务完成 {task['task_id']}", apply_complete_view, heartbeat=True)
            self.log(agent, "INFO", f"完成任务 {task['task_id']}：{result if result is not None else '无结果说明'}")
            for a in notify_agents:
                try:
                    self.message_send(
                        agent, a, subject=f"任务完成：{task['task_id']}",
                        content=f"任务 {task['task_id']}（{task.get('title')}）已完成。结果：{result or '无'}",
                        mtype="task_completed", related_task_id=task["task_id"],
                    )
                except ProtocolError as exc:
                    self.log(agent, "WARN", f"通知 {a} 任务完成失败: {exc}")
            for rel in state["released"]:
                owner = rel.get("owner")
                if owner and self.load_agent(owner, required=False):
                    try:
                        self.message_send(
                            agent, owner, subject=f"依赖已完成：可开始 {rel['task_id']}",
                            content=f"{task['task_id']} 已完成，依赖它的任务 {rel['task_id']} 已解除依赖等待，当前状态 pending，可执行 task start。",
                            mtype="dependency_ready", related_task_id=rel["task_id"],
                        )
                    except ProtocolError as exc:
                        self.log(agent, "WARN", f"通知 {owner} 依赖解除失败: {exc}")
            if state["released"]:
                task["_released"] = [r["task_id"] for r in state["released"]]
            self._notify_file_conflict_released(agent, state["waiters"])
            return task

        def task_fail(self, agent: str, task_id: str, reason: str, error=None):
            self.load_agent(agent)
            if not (reason or "").strip():
                raise ProtocolError("--reason 不能为空")
            state = {"notices": [], "waiters": []}

            def mutate(board):
                task = self.find_task(board, task_id)
                self._require_owner(task, agent)
                if task.get("status") not in ("in_progress", "waiting", "blocked"):
                    raise ProtocolError(f"任务 {task['task_id']} 状态为 {task.get('status')}，无法标记失败")
                stamp = now_iso()
                task["status"] = "failed"
                task["finished_at"] = stamp
                task["updated_at"] = stamp
                task["blocked_reason"] = reason.strip()
                task["wait_kind"] = None
                task["next_action"] = None
                if error:
                    task.setdefault("errors", []).append({"time": stamp, "message": error})
                _, notices = self._refresh_dependency_waiters(board, task["task_id"], "failed")
                state["notices"].extend(notices)
                state["waiters"].extend(self._collect_file_conflict_released(board))
                return dict(task)

            task = self._board_apply(agent, f"标记任务 {task_id} 失败", mutate)

            def apply_agent_view(data):
                errors = list(data.get("errors") or [])
                if error:
                    errors.append({"time": now_iso(), "message": error})
                data["errors"] = errors
                data["last_completed_action"] = f"任务 {task['task_id']} 失败：{reason.strip()}"
                if data.get("current_task_id") == task["task_id"]:
                    data.update({
                        "status": "idle", "current_task_id": None, "current_step": None,
                        "current_files": [], "next_action": None,
                    })
            self.modify_agent(agent, f"记录任务失败 {task['task_id']}", apply_agent_view, heartbeat=True)
            self.log(agent, "ERROR", f"任务 {task['task_id']} 失败：{reason.strip()}" + (f"；detail={error}" if error else ""))
            self._notify_dependency_failed(agent, state["notices"])
            self._notify_file_conflict_released(agent, state["waiters"])
            return task

        def task_cancel(self, agent: str, task_id: str, reason: str):
            self.load_agent(agent)
            if not (reason or "").strip():
                raise ProtocolError("--reason 不能为空")
            state = {"notices": [], "waiters": []}

            def mutate(board):
                task = self.find_task(board, task_id)
                self._require_owner(task, agent)
                if task.get("status") in DONE_TASK_STATUSES:
                    raise ProtocolError(f"任务 {task['task_id']} 已结束（{task.get('status')}），无法取消")
                stamp = now_iso()
                task["status"] = "cancelled"
                task["finished_at"] = stamp
                task["updated_at"] = stamp
                task["blocked_reason"] = reason.strip()
                task["wait_kind"] = None
                task["next_action"] = None
                _, notices = self._refresh_dependency_waiters(board, task["task_id"], "cancelled")
                state["notices"].extend(notices)
                state["waiters"].extend(self._collect_file_conflict_released(board))
                return dict(task)

            task = self._board_apply(agent, f"取消任务 {task_id}", mutate)

            def apply_agent_view(data):
                data["last_completed_action"] = f"取消任务 {task['task_id']}：{reason.strip()}"
                if data.get("current_task_id") == task["task_id"]:
                    data.update({
                        "status": "idle", "current_task_id": None, "current_step": None,
                        "current_files": [], "next_action": None,
                    })
            self.modify_agent(agent, f"记录任务取消 {task['task_id']}", apply_agent_view, heartbeat=True)
            self.log(agent, "WARN", f"取消任务 {task['task_id']}：{reason.strip()}")
            self._notify_dependency_failed(agent, state["notices"])
            self._notify_file_conflict_released(agent, state["waiters"])
            return task

        def task_reopen(self, agent: str, task_id: str, reason=None):
            self.load_agent(agent)

            def mutate(board):
                task = self.find_task(board, task_id)
                self._require_owner(task, agent)
                if task.get("status") not in DONE_TASK_STATUSES:
                    raise ProtocolError(f"任务 {task['task_id']} 当前状态为 {task.get('status')}，只有已结束任务可 reopen")
                stamp = now_iso()
                task["status"] = "pending"
                task["finished_at"] = None
                task["started_at"] = None
                task["blocked_reason"] = None
                task["wait_kind"] = None
                task["next_action"] = None
                task["result"] = None
                task["progress"] = 0
                task["reopen_count"] = int(task.get("reopen_count", 0)) + 1
                task["reopened_at"] = stamp
                task["updated_at"] = stamp
                # 下游 waiting(dependency) 的原因需要刷新为最新上游状态
                self._refresh_dependency_waiters(board, task["task_id"], "pending")
                return dict(task)

            task = self._board_apply(agent, f"重开任务 {task_id}", mutate)
            self.update_agent(
                agent,
                last_completed_action=f"重开任务 {task['task_id']}：{reason or '无说明'}",
            )
            self.log(agent, "INFO", f"重开任务 {task['task_id']} 为 pending：{reason or '无说明'}")
            return task

        def task_await(self, agent: str, task_id: str, timeout: float = 300.0, interval: float = 1.0):
            """阻塞等待任务变为可启动（依赖满足且无阻塞文件冲突）；超时退出码 5。"""
            self.load_agent(agent)
            deadline = time.monotonic() + max(0.0, float(timeout))
            interval = max(0.05, float(interval))
            last_beat = 0.0
            while True:
                now_mono = time.monotonic()
                if now_mono - last_beat >= WAIT_HEARTBEAT_SECONDS or last_beat == 0.0:
                    try:
                        self.update_agent(agent, heartbeat=True)
                    except ProtocolError:
                        pass
                    last_beat = now_mono
                board = self.read_board()
                task = self.find_task(board, task_id)
                self._require_owner(task, agent, allow_unowned=True)
                if task.get("status") not in ("pending", "waiting", "blocked"):
                    raise ProtocolError(f"任务 {task['task_id']} 状态为 {task.get('status')}，无需等待启动")
                unmet = self._unmet_dependencies(board, task)
                conflicts = []
                if not unmet:
                    conflicts = self.find_file_conflicts(
                        board, agent, task.get("locked_files"), task.get("read_files"), exclude_task_id=task["task_id"]
                    )
                    blocking, warnings = self.split_conflicts(conflicts)
                    conflicts = blocking
                if not unmet and not conflicts:
                    return dict(task)
                reason_parts = []
                if unmet:
                    reason_parts.append("前置任务未完成: " + ", ".join(unmet))
                if conflicts:
                    reason_parts.append("文件冲突: " + self._conflict_text(conflicts))
                if time.monotonic() >= deadline:
                    reason = "; ".join(reason_parts) or "未知阻塞"
                    raise WaitTimeoutError(f"等待任务 {task['task_id']} 可启动超时（{float(timeout):g}s）：{reason}")
                time.sleep(min(interval, max(0.05, deadline - time.monotonic())))

        def task_list(self, status=None, owner=None):
            board = self.read_board()
            tasks = list(board["tasks"])
            if status:
                if status not in TASK_STATUSES:
                    raise ProtocolError(f"非法状态: {status}（可选: {', '.join(TASK_STATUSES)}）")
                tasks = [t for t in tasks if t.get("status") == status]
            if owner:
                tasks = [t for t in tasks if t.get("owner") == owner]
            return tasks

        def sync(self):
            with self.hold_lock("task-board", "system", "sync 重新生成 task-board.md"):
                board = self.read_board()
                self.write_board_md(board)
            self.log("system", "INFO", "重新生成 task-board.md")
            return board
