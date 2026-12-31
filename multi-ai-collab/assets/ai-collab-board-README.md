# 多 AI 协作目录（脚本控制版 v3）

本目录由工作目录根部的 `collab.py` 维护。所有 AI 会话禁止手工编辑本目录下的共享文件，一律通过 `python collab.py ...` 操作。

## 目录

- `task-board.json`：结构化任务板（含 `meta.next_task_seq/request_index/archived_tasks`）
- `task-board.md`：自动生成的人类可读总览（已结束最多显示最近 20 条）
- `agents/<agent_id>.json`：各 AI 状态与心跳（`agent-<id>.lock` 保护并发写）
- `logs/<agent_id>.log`、`logs/system.log`：只追加日志
- `inbox/<agent_id>/`：消息收件箱 + `.seq`，已读归档到 `processed/`
- `lock/`：mkdir 原子锁目录（不要手工删除）
- `.credentials/<agent_id>.key`：身份凭证（token 模式）
- `archive/`：`archive` / `prune` 归档输出（可 `archive --list/--task` 读取）
- `config.json`：锁、心跳、读写冲突与鉴权参数

## 规则摘要（完整唯一规则文本见技能 `references/protocol.md` §15）

1. 每个会话使用唯一 `agent_id`，首次 `python collab.py init --agent <id> --name <名称>`（首次打印一次 token；已注册后 init/--reset-token 需按 `auth_mode` 提供当前 token；offline 者 init 不会复活）。
2. 只能修改 owner 为自己的任务；无主任务先 `task claim`；只写自己的状态与日志（steal 清视图、agent remove、prune 为受控维护例外）。
3. 创建任务用 `--write-files` 声明写入文件，用 `--read-files` 声明读依赖（`--locked-files`/`--related-files` 为兼容别名）。
4. 同一 agent 默认只能一个 `in_progress` 任务（`--allow-multi` 放开）。
5. 每完成可观察步骤刷新心跳/进度；`message wait`/`task await` 自动保活；结束会话 `agent heartbeat --status offline`。
6. 退出码：`3` 文件冲突（`waiting/file_conflict`，可协商/`task await`/`task steal --force`）；`5` 依赖未满足或等待超时；`4` 等锁超时/锁清理失败；`1` 仅 doctor/selftest 检查失败；`2` 参数/权限/身份/IO。
7. 依赖用 `--depends-on`，上游完成自动解锁，失败/取消发 `dependency_failed`；冲突解除会发 `file_conflict_released`。
8. 消息收件人必须已注册（特殊用 `--allow-unregistered`）；`message status` 查已读状态，`broadcast` 群发。
9. 重试 `task create`/`message send` 带 `--request-id`（跨归档仍幂等）；编号归档后不复用。
10. `archive --before`、`prune` 需显式 `--agent` 并通过鉴权；`archive --list/--task`、`task show --include-archive` 读归档；不要手工删目录。
11. 新会话可跑 `onboard --agent <id>` 获取状态摘要；`doctor`/`selftest` 检查环境；时间固定 `+08:00`。

## 常用命令

```powershell
python collab.py doctor
python collab.py selftest
python collab.py init --agent agent-A --name "任务A"
python collab.py onboard --agent agent-A
python collab.py status
python collab.py task create --agent agent-A --title "处理A文件" --write-files input/a.xlsx --read-files config.json --start
python collab.py task progress --agent agent-A --task TASK-001 --progress 50 --step "处理中" --next-action "写结果"
python collab.py task await --agent agent-B --task TASK-002 --timeout 300
python collab.py task complete --agent agent-A --task TASK-001 --result "结果已生成" --notify agent-B
python collab.py task fail --agent agent-A --task TASK-001 --reason "输入格式错误" --error "缺少 amount"
python collab.py task reopen --agent agent-A --task TASK-001 --reason "返工"
python collab.py message send --from agent-A --to agent-B --subject "文件冲突" --content "请不要同时修改 input/a.xlsx"
python collab.py message list --agent agent-B
python collab.py message read --agent agent-B --message MSG-001
python collab.py message wait --agent agent-B --timeout 300
python collab.py message status --agent agent-B --message MSG-001
python collab.py agent heartbeat --agent agent-A --status working --task TASK-001 --step "处理中"
python collab.py task wait --agent agent-A --task TASK-001 --reason "等待用户确认" --kind external_input
python collab.py task block --agent agent-A --task TASK-001 --reason "缺少输入数据"
python collab.py task resume --agent agent-A --task TASK-001
python collab.py task create --agent agent-A --title "下游" --depends-on TASK-001 --write-files out/result.xlsx
python collab.py task assign --agent agent-A --task TASK-001 --to agent-B --reason "分工调整"
python collab.py task steal --agent agent-B --task TASK-001 --reason "确认 agent-A 会话已关闭"
python collab.py archive --before 2026-10-01 --agent agent-A
python collab.py archive --list
python collab.py archive --task TASK-001
python collab.py prune --agent agent-A --logs-days 30 --inbox-days 30 --errors-max 50
python collab.py broadcast --agent agent-A --subject "通知" --content "..."
python collab.py agent remove --agent agent-A --id agent-B
```

完整命令与协议细节见技能内的 `references/commands.md` 与 `references/protocol.md`。
