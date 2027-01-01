# collab.py 命令参考（v3）

脚本位置：技能母版内为 `scripts/collab.py`（薄入口）+ `scripts/collab_lib/`（核心包，含 `static/` Web 资源）。仅依赖 Python 3.8+ 标准库。**日常使用前先把这两个条目复制到目标协作项目根**，之后在该项目内执行 `python collab.py ...`；不要把技能安装目录当运行目录、不要在其中 `init` 任务板。升级时重跑复制覆盖代码即可，`ai-collab-board/` 等运行数据不受影响。

> 兼容性说明：旧单文件版可直接 `from collab import ProtocolError` 这类库级导入已不再保证；`collab.py` 现在只承诺 CLI 行为。若外部脚本需要库 API，请改用 `from collab_lib import ...`。

## 调用方式

```bash
python collab.py [--dir <协作目录>] [--json] <主命令> [子命令] [参数...]
```

- `--dir` 必须写在子命令之前，等价于环境变量 `AI_COLLAB_DIR`；默认协作目录解析：`AI_COLLAB_DIR` → 当前目录已初始化的 `ai-collab-board` → 脚本同目录（项目根副本旁）已初始化的 `ai-collab-board` → 当前目录 `/ai-collab-board`。解析到非当前目录的 board 时 stderr 会提示；未显式指定目录却要在技能母版目录内落 board 时，stderr 会额外打印“复制到项目根”的警告（不阻断，便于一次性运维）。
- 通用参数（所有叶子命令支持，可放子命令前或后）：`--json` 输出 JSON；`--token <token>` 身份凭证（或环境变量 `COLLAB_TOKEN`）。
- 文件列表参数（`--write-files`、`--locked-files`、`--read-files`、`--related-files`、`--files`）空格分隔，路径相对共享工作目录（`ai-collab-board` 的父目录），脚本按真实路径规范化。
- `--request-id` 幂等键用于 `task create`、`message send`。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| `0` | 成功 |
| `1` | `doctor` 检查失败（`ok=false`）或 `selftest` 自检失败 |
| `2` | 参数/校验/权限/身份/IO 错误（agent 未注册、任务不存在、非 owner、状态不允许、token 不匹配、文件系统错误等） |
| `3` | 文件冲突（任务已持久化为 `waiting`，`wait_kind=file_conflict`） |
| `4` | 等待锁超时，或 `lock clean` 存在清理失败的锁 |
| `5` | 前置依赖未满足（`waiting/dependency`），或 `message wait` / `task await` 超时 |
| `130` | 被 Ctrl+C 中断 |

## init 与身份

| 命令 | 说明 |
| --- | --- |
| `init` | 幂等创建协作目录、`config.json`（默认 `auth_mode=warn`）、`task-board.json`、`task-board.md` |
| `init --agent <id> [--name <显示名>]` | 首次注册免鉴权：写 agent 状态、生成 `.credentials/<id>.key` 并打印一次 token。已注册：按当前 `auth_mode` 校验收到的 `--token`/`COLLAB_TOKEN`；`status=offline` 的 agent 只更新显示名，**不刷新心跳、不恢复 idle** |
| `init --force-new` | 允许上层 3 层内已有任务板时仍新建并行任务板 |
| `init --reset-token` | 已注册 agent 必须同时在 `--token` 或 `COLLAB_TOKEN` 中提供**当前有效 token**（任何 `auth_mode` 下都强制）；成功后旧 token 立即失效；未提供/错误时退出 2 且凭证不变 |

身份规则：

- `auth_mode=strict`：fail-closed。无 token / 错 token / 凭证文件被删除且无 token，均退出 2。已注册 agent 执行 `init` 也需 token。
- `auth_mode=warn`（新板默认）：凭证存在但未提供 token 时写 `logs/system.log` 警告后放行；缺少凭证文件同样记警告后放行（兼容旧板/旧 agent）。
- `auth_mode=off`：仅当显式提供错误 token 时拒绝，其余放行。
- 同一操作系统用户共享文件系统时 token 只防 CLI 误用与误传 `--from`，不是强安全边界。
- 凭证丢失恢复：管理员在确认该 agent 不存在活跃会话后，可删除 `agents/<id>.json` 与残留凭证，让其重新首次注册；或直接 `agent remove`。

## agent

| 命令 | 说明 |
| --- | --- |
| `agent heartbeat --agent <id> [--status idle\|working\|waiting\|blocked\|offline] [--step ...] [--task ...] [--files ...] [--next-action ...]` | 更新本人心跳与字段。`--status offline` 把名下 `in_progress` 任务转 `waiting(owner_offline)` 并通知等待冲突方；离线后下次 heartbeat 不带 `--status` 恢复 `idle`。写 agent 状态文件在 `agent-<id>.lock` 锁内完成 |
| `agent show --agent <id>` | 输出 agent 状态 JSON |
| `agent list [--status online\|offline] [--json]` | 列出全部 agent：在线判定、心跳年龄、当前任务、`in_progress` 数量、未读消息数、凭证是否存在；只读，不刷新心跳 |
| `agent remove --agent <actor> --id <target> [--force] [--reason ...] [--json]` | 移除目标 agent：有 `in_progress` 任务且未 `--force` 时拒绝；`--force` 先把任务转 `waiting(owner_offline)` 释放占用；删除其状态文件与 `.credentials/<id>.key`（吊销凭证），保留日志/收件箱；修改他人状态属于受控维护例外 |

## task

| 命令 | 说明 |
| --- | --- |
| `task create --agent <id> --title <标题> [--description ...] [--priority low\|medium\|high\|urgent] [--write-files ...] [--locked-files ...] [--read-files ...] [--related-files ...] [--notes ...] [--next-action ...] [--task-id TASK-NNN] [--depends-on TASK...] [--after TASK...] [--consume-artifacts] [--inherit-reads] [--owner <agent>] [--unassigned] [--request-id <键>] [--start]` | 创建 `pending` 任务。`--after` 是 `--depends-on` 的语义化别名；`--consume-artifacts` 把已完成上游登记的 `artifacts` 自动并入读依赖，`--inherit-reads` 继承上游声明的读文件（当前不存在的产物只告警不阻断）；`owner` 默认调用者；`--owner` 派活（目标必须已注册，发送 `task_assigned` 消息）；`--unassigned` 无主任务；`--task-id` 必须匹配 `^TASK-\d+$` 且不能与现有/归档任务冲突；自动编号使用任务板 `meta.next_task_seq` 只增不减；`--request-id` 命中现有任务返回之，命中已归档任务返回归档原任务（`_archived`）；`--start` 创建后立即尝试 `task start` |
| `task claim --agent <id> --task <id>` | 认领 owner 为空的任务，写入 `assign_history` |
| `task assign --agent <actor> --task <id> --to <新owner> [--reason ...] [--force]` | 转移 owner；仅当前 owner 或 `--force` 可转移；无主任务也需 `--force`（或先 claim）；记录 `assign_history` 并通知新 owner |
| `task steal --agent <id> --task <对方任务> --reason <文本> [--force]` | 接管 `in_progress` 任务：目标转 `waiting(stolen)`，记 system/agent 日志并通知原 owner；同时清空原 owner agent 状态中指向该任务的 `current_task_id/current_step/current_files/next_action`（若指向该任务）；对方仍在线默认拒绝，需 `--force` |
| `task start --agent <id> --task <id> [--step ...] [--next-action ...] [--force] [--allow-multi]` | 允许 `pending`/`waiting`；`blocked` 需要 `--force`；`waiting(manual/blocked/external_input)` 需要 `--force`。默认禁止同一 agent 已有其他 `in_progress` 任务（`--allow-multi` 放开）。检查依赖（→5，`wait_kind=dependency`）与读写冲突（→3，`wait_kind=file_conflict`）。失败时只更新 `last_completed_action`，**不改写** agent 当前任务视图。成功后自动写一份开始快照到 `snapshots/<task>/start-NNN.json`（仅记录声明文件的 size/mtime/sha256，大文件跳过哈希） |
| `task progress --agent <id> --task <id> [--progress 0-100] [--step ...] [--next-action ...] [--write-files ...] [--locked-files ...] [--read-files ...] [--related-files ...] [--notes ...] [--depends-on ...]` | owner 更新 `in_progress/waiting/blocked` 任务；占用/读依赖/依赖为替换语义并重查冲突与环；冲突返回 3 且不修改；占用减少导致冲突解除时通知等待方 |
| `task wait --agent <id> --task <id> --reason <文本> [--kind manual\|external_input]` | 转为 `waiting`，默认 `wait_kind=manual` |
| `task block --agent <id> --task <id> --reason <文本> [--kind manual\|external_input]` | 转为 `blocked`，默认 `wait_kind=blocked` |
| `task resume --agent <id> --task <id> [--force] [--allow-multi]` | `waiting/blocked` → `in_progress`；重查依赖（→5）与文件冲突（→3）；默认同样限制单 agent 多 `in_progress`；失败不改写当前任务视图；成功后追加一份 `trigger=resume` 开始快照 |
| `task complete --agent <id> --task <id> [--result ...] [--notify <agent...>] [--unblock <TASK...>] [--artifacts <路径...>] [--handoff] [--json]` | 结束为 `completed`，释放占用。自动把依赖它且前置全满足的 `waiting(dependency)` 转 `pending` 并通知 owner；`--unblock` 显式解除声明依赖它且前置满足的任务；`--notify` 额外通知；向因释放占用而解除冲突的任务 owner 发送 `file_conflict_released`。`--artifacts` 登记产物（含 size/sha256/是否存在，缺失只产生 `completion_warnings` 不阻断完成）；完成后对照最近开始快照计算**声明范围内**的漂移（写入变化、读依赖被改、缺失产物），写回任务 `artifacts/drift_summary/completion_warnings`；`--handoff` 额外生成 `handoffs/<task>.md`（结果、产物、变化、未结束下游、警告）。漂移是事后审计，不是文件拦截，也不扫描未声明文件 |
| `task fail --agent <id> --task <id> --reason ... [--error ...]` | → `failed`；刷新依赖它的下游 `blocked_reason` 并发送 `dependency_failed`；通知冲突等待方 |
| `task cancel --agent <id> --task <id> --reason ...` | 未结束任务 → `cancelled`；同样刷新下游原因、发送 `dependency_failed` 与冲突解除通知 |
| `task reopen --agent <id> --task <id> [--reason ...]` | 把任务板内已结束任务重开为 `pending`（清空 result/时间戳、进度 0、`reopen_count += 1`）；归档任务暂不支持 |
| `task await --agent <id> --task <id> [--timeout 秒，默认 300] [--interval 秒，默认 1.0] [--json]` | 阻塞等待任务满足依赖且无阻塞文件冲突；就绪返回 0 并输出任务（不自动 start）；超时返回 5；等待期间自动刷新本人心跳 |
| `task wait-next --agent <id> [--timeout 秒，默认 300] [--interval 秒，默认 1.0] [--json]` | 面向“忙等”的聚合等待：轮询 `task next`，在出现可启动/可恢复任务（依赖解除、冲突释放、无主可认领）或未读消息时立即返回 `woke_up_reason/action/command`；已有 `in_progress` 时以 `already_running` 立即返回；纯 `await/等待外部输入` 不唤醒，超时退出 5；等待期间自动刷新心跳。**唤醒不等于自动执行**，仍需 AI 按返回命令显式 start/resume/read |
| `task list [--status ...] [--owner ...] [--json]` | 列出任务板内任务 |
| `task next --agent <id> [--limit N] [--include-blocked] [--json]` | **只读建议**：综合当前任务、依赖、文件冲突、未读消息，返回 `recommendation.action/command` 与候选列表；不会自动 claim/start/resume |
| `task recover --agent <id> [--task <id>] [--stale-after 秒] [--json]` | **只读恢复建议**：检查 `in_progress` 任务的 owner 心跳、显式离线状态与声明文件最近活动时间，给出 `owner_active/wait_and_observe/confirm_and_steal/review_and_steal/self_running` 建议和确认后的 `task steal` 命令；**不自动接管、不释放占用** |
| `task show --task <id> [--include-archive]` | 输出任务 JSON（始终 JSON）；`--include-archive` 在任务板不存在时查 `archive/`，并标记 `_archived` |

### 任务状态机与等待类型

```
pending ──start──▶ in_progress ──complete──▶ completed ──reopen──▶ pending
  │                  │  ├──fail────────────▶ failed ────reopen──▶ pending
  │                  │  ├──cancel──────────▶ cancelled ─reopen──▶ pending
  │                  │  ├──wait/block──▶ waiting/blocked ──resume──▶ in_progress
  │                  └──(waiting/blocked 也可 complete/fail/cancel)
  ├──start(依赖未满足)──▶ waiting(dependency) ──上游 complete 自动转 pending / start --force──▶
  └──start(冲突)────────▶ waiting(file_conflict) ──冲突解除 resume/task await──▶
```

- `wait_kind`：`file_conflict`、`dependency`、`owner_offline`、`stolen`、`manual`、`blocked`、`external_input`。
- 只有 `in_progress` 占用写/读文件；`waiting`、`blocked`、已结束不占用。
- 心跳超时不释放占用；`agent heartbeat --status offline`、`task steal`、`agent remove --force` 才改变占用。
- 归档任务的 `meta.archived_tasks` 摘要用于依赖判定：已归档 `completed` 视为满足；`failed/cancelled` 仍视为未满足；摘要最多保留最近 2000 条。

## message

| 命令 | 说明 |
| --- | --- |
| `message send --from <id> --to <id> --subject ... --content ... [--type ...] [--task ...] [--request-id <键>] [--allow-unregistered]` | 发送者必须已注册；收件人默认必须已注册（`--allow-unregistered` 例外）；编号使用收件箱持久化 `.seq`（只增不减，跨 `prune` 归档不重号）；`request_id` 幂等扫描未读 + `processed/` + `archive/inbox/<to>/`，命中返回原消息（归档命中带 `_archived`） |
| `message list --agent <id> [--all] [--json]` | 列出未读消息；`--all` 含 `processed/` |
| `message read --agent <id> --message <MSG-id>` | 更新状态为 `read`、写 `read_at`，原子移动到 `processed/` |
| `message wait --agent <id> [--timeout 秒] [--from <发送者>] [--interval 秒] [--json]` | 阻塞等待未读消息；有消息返回 0（不自动归档），超时 5；等待期间自动刷新本人心跳（默认每 60 秒） |
| `message status --agent <收件人> --message <MSG-id> [--json]` | 查询消息在收件箱的投递状态：`location`=`inbox`(unread)/`processed`(read)/`archive`，含 `from/to/created_at/read_at/path` |

## inbox 聚合收件箱

| 命令 | 说明 |
| --- | --- |
| `inbox --agent <id> [--all] [--task <TASK-id>] [--limit N] [--json]` | 聚合消息及其关联任务状态，给出 `suggested_action`（`read`/`read_and_reply`/`read_and_decide`）与可复制命令；**不会自动标记已读**，处理后仍需 `message read` |

`task next` 的建议动作取值：`continue`（已有进行中任务）、`resume`（等待已解除）、`start`/`claim_or_start`（可开始）、`await`（等依赖）、`wait_conflict`（等文件冲突）、`recover`（owner 离线）、`inspect`（被接管）、`read_inbox`（有未读消息）、`wait_external`（等人工/外部输入）、`idle`。

## 自动化接入

| 命令 | 说明 |
| --- | --- |
| `onboard --agent <id> [--name <名称>] --auto-register [--json]` | agent 不存在时先完成首次注册（返回一次性 `token`），再输出接入摘要与 `next_action`；已存在则不注册、不复活 offline，`created=false` 且不返回 token。仅适合本地单人单任务板；多人共享仍应显式 `init` 并保管 token |

## Web 控制台

| 命令 | 说明 |
| --- | --- |
| `web [--host 127.0.0.1] [--port 8765] [--no-open]` | 启动零依赖本地 Web 控制台并自动打开浏览器。页面提供只读总览（任务/agent/锁/未读/事件/维护预览）与任务流转操作（创建、开始、恢复、认领、接管、完成并登记产物、失败、取消、等待/阻塞、发消息、标记已读、会话收尾、生成 BOARD.md）。写操作在页面填写 agent 与 token，后端逐请求调用 `verify_identity`；`strict` 模式必须提供有效 token。仅绑定回环地址；`--host 0.0.0.0` 会暴露到局域网并打印警告。不提供 archive/prune 执行、agent 删除、token 重置。 |

HTTP 接口（仅供本页面使用，不保证跨版本稳定）：

- `GET /api/overview`、`/api/inbox?agent=`、`/api/events`、`/api/maintenance-plan`：只读。
- `POST /api/action`：JSON `{agent, token, action, payload}`；`action` 只能取后端白名单（如 `task_create/task_start/task_complete/message_send/session_close/board_render` 等），不做任意方法反射。错误返回 `{ok:false,error,exit_code}`，HTTP 状态沿用退出码语义（参数/鉴权 400、冲突/依赖 409、锁 423）。

## 看板、会话收尾与自动维护

| 命令 | 说明 |
| --- | --- |
| `board render [--output <相对工作区路径>] [--json]` | 只读聚合 `status`，在**工作区根目录**生成 `BOARD.md`（agent 在线状态、未结束任务、阻塞/过期锁、最近完成）；默认路径 `<workspace>/BOARD.md`，可用 `--output` 覆盖；文件可随时重建，勿手工编辑 |
| `session close --agent <id> [--force] [--handoff] [--reason ...] [--json]` | 会话收尾。仍有 `in_progress` 任务时默认拒绝（退出 2）并列出任务；`--force` 才把它们按既有心跳离线语义转 `waiting(owner_offline)` 并置 agent `offline`；`--handoff` 额外生成 `handoffs/session-<agent>-<时间戳>.md`（未结束任务、阻塞原因、未读数）；不自动完成任务、不自动读消息 |
| `maintenance auto [--agent <id>] [--execute] [--archive-before YYYY-MM-DD] [--logs-days 30] [--inbox-days 30] [--errors-max 50] [--snapshot-days 90] [--json]` | 默认 **dry-run 只出计划**：过期锁、满足日期的可归档任务、超期日志/已读消息数量，以及仅报告不删除的旧快照目录数。`--execute` 且提供 `--agent` 后才依次调用既有 `lock clean`/`archive`/`prune`；不做快照/交接文件的自动删除 |
| `events list [--limit N] [--type <event_type>] [--json]` | 只读查看 `events/YYYY-MM-DD.jsonl` 结构化事件（`task_created/task_completed/session_closed/maintenance_executed` 等）；事件写入是最佳努力，失败不影响主流程 |

## 维护与管理命令

| 命令 | 说明 |
| --- | --- |
| `status [--json]` | 任务、AI 状态/心跳判定（`offline` 显示“离线”）、活动写/读占用、锁、未读消息 |
| `onboard --agent <id> [--auto-register] [--name ...] [--json]` | 输出该 agent 的接入摘要：状态/alive、未结束任务、全部 `in_progress` 占用、未读消息、警告（离线/过期锁）；`--auto-register` 见“自动化接入” |
| `lock list [--json]` / `lock clean [--json]` | 列出锁；清理过期锁返回 `{cleaned, failed}`，有失败退出 4 |
| `sync [--json]` | 在 `task-board.lock` 内重新渲染 `task-board.md` |
| `archive --before <YYYY-MM-DD> --agent <已注册agent> [--json]` | 鉴权；归档严格早于该日期 00:00（不含当日）的已结束任务到 `archive/<年>-Q<季>.json`，追加 `archived_at/archived_by`，更新 `meta.archived_tasks`（保留幂等映射与编号只增不减） |
| `archive --list [--quarter YYYY-QN] [--json]` | 只读列出归档任务摘要 |
| `archive --task <TASK-id> [--json]` | 只读查询单个归档任务完整 JSON（`_archived=true`） |
| `prune --agent <已注册agent> [--logs-days N] [--inbox-days N] [--errors-max N] [--json]` | 鉴权；至少一项。旧日志、旧已读消息移动到 `archive/`（同名目标自动追加时间戳不覆盖）；`--errors-max` 在 `agent-<id>.lock` 内裁剪每个 agent 的 `errors` |
| `broadcast --agent <id> --subject ... --content ... [--type ...] [--task ...] [--json]` | 向除自己外所有已注册 agent 逐个 `message send`；返回 `{sent, failed}` |
| `doctor [--json]` | 检查 Python、目录可写性（未初始化时只检查父目录，**不创建目录**）、config 合法性、多份任务板、过期锁、心跳超时 agent；`ok=false` 退出 1 |
| `selftest [--json]` | 临时目录运行 30 项测试：锁/接管上限/释放容错/冲突矩阵 warn/单 agent 多任务守卫/steal 清视图/offline 与 init/依赖完成与失败传播/归档编号与幂等/消息等待心跳与收件人校验与状态/await 冲突解除/鉴权 4 项/路径/doctor 无副作用/向上分叉保护/CLI 冒烟/复制部署后子目录运行/P0 聚合查询/P1/P2 流程（快照、产物漂移、交接、继承、wait-next、board、session、维护、事件）/Web 控制台 API（首页、只读接口、动作白名单、完整任务流转、strict 鉴权）及 CLI 子进程接线 |

`task-board.md`“已结束”段最多渲染最近 20 条。

## 冲突矩阵与路径规则

| 已有占用 \ 新请求 | 写 | 读 |
| --- | --- | --- |
| 写 | 阻塞 `write-write` | 默认阻塞 `read-write`；`warn` 警告放行 |
| 读 | 默认阻塞 `write-read`；`warn` 警告放行 | 放行 |

- 路径按共享工作目录 `realpath` 规范化后相对化（目录外保留绝对路径）；Windows 忽略大小写；`./a/../a.txt` 与绝对路径指向同一文件视为同 key；目录与子路径重叠。
- 字段：`locked_files`（写占用）、`read_files`（读依赖）；`related_files` 是 `read_files` 的兼容别名（旧任务 `related_files` 自动升级）。
- `read_write_conflict=block|warn`；`warn` 只影响跨读写冲突，写-写始终阻塞。

## 配置 `config.json`

```json
{
  "lock_ttl_seconds": 60,
  "lock_wait_seconds": 60,
  "lock_poll_seconds": 1.0,
  "heartbeat_timeout_seconds": 900,
  "read_write_conflict": "block",
  "auth_mode": "warn"
}
```

## 数据结构

```
<工作目录>/
├── collab.py                    # 入口脚本
├── collab_lib/                  # 核心包（必须与 collab.py 一起部署）
└── ai-collab-board/
    ├── config.json / task-board.json / task-board.md / README.md
    ├── lock/<name>.lock/owner.json       # task-board / inbox-<agent> / agent-<agent>
    ├── .credentials/<agent>.key          # init 生成；重置需当前 token
    ├── archive/<年>-Q<季>.json           # archived_by/at + tasks[]
    ├── archive/logs/  archive/inbox/<agent>/
    ├── agents/<agent_id>.json
    ├── logs/<agent_id>.log  logs/system.log
    ├── snapshots/<TASK-id>/start-NNN.json   # 开始快照（声明文件 size/mtime/sha256）
    ├── handoffs/<TASK-id>.md  handoffs/session-<agent>-<时间戳>.md
    ├── events/YYYY-MM-DD.jsonl           # 结构化事件（最佳努力追加）
    └── inbox/<agent_id>/MSG-001.json  processed/MSG-001.json  .seq
```

工作区根目录（`ai-collab-board/` 的父目录）另由 `board render` 生成可重建的 `BOARD.md`。

- `task-board.json` 新增 `meta`：`next_task_seq`（只增不减）、`request_index`（request-id → task_id，跨归档保留）、`archived_tasks`（task_id → {status,title,owner,finished_at,archived_at,archived_by,archive_file}，上限 2000）。
- 任务字段新增：`read_files`、`wait_kind`、`depends_on`、`assign_history`、`request_id`；归档任务附带 `archived_at`、`archived_by`；重开任务有 `reopen_count`、`reopened_at`。
- P1/P2 任务附加字段：`artifacts`（`{path,size,sha256,exists,registered_at}`）、`snapshot_refs`、`drift_summary`、`completion_warnings`、`handoff_file`。均为辅助审计元数据，不参与冲突矩阵与状态机迁移。
- 消息新增 `request_id`；收件箱 `.seq` 持久化下一个消息序号。
- agent 文件在 `agent-<id>.lock` 锁内读-改-写，避免并发覆盖心跳/字段。
