---
name: multi-ai-collab
description: "多 Agent 文件通信协作协议（脚本控制版）：多个 AI 会话共享同一本地工作目录时，用 collab.py 协调任务板、读写文件占用、任务依赖、心跳、消息和崩溃恢复。仅在多个 AI 会话需要共享工作目录并互相协调时使用；单会话任务、快速小任务或文件系统不共享的跨机器环境不要使用。触发词：多 Agent 协作、多 AI 协作、agent-A/agent-B 分工、共享任务板、文件冲突控制、跨会话消息通知、ai-collab-board、collab.py、多智能体文件协作。This skill should be used when multiple AI sessions collaborate in a shared local working directory; do not use it for single-session or trivial tasks."
---

# 多 Agent 文件通信协作协议（脚本控制版）

## 概述

多个 AI 会话共享同一本地工作目录时，通过共享文件协议协作：每个 AI 有独立状态文件与日志、共享任务板记录任务/依赖/进度、mkdir 原子锁保护共享写入、读写意图声明控制文件冲突、消息信箱用于跨会话通知，并支持崩溃恢复、幂等重试、归档查询、自检与快速接入。所有共享文件一律通过 `scripts/collab.py` 操作，不手工编辑 JSON。

## 不适用场景与成本（先判断是否该用）

- **不要使用**：只有单个 AI 会话；任务数很少或几分钟能做完；多个 AI 不在同一台机器/同一本地文件系统上。
- **成本提示**：每条 `collab.py` 命令就是一次工具调用往返；3 步能完成的小活拆成协议流程是净亏。通常任务数少于 3 或无需并发协调时不要套用。可用 `task create --start`、`onboard` 减少往返。
- **跨机器/网络盘（OneDrive、SMB 等）不保证 rename/replace 原子语义**：协议只在单机本地文件系统有效。`doctor` 报告多份任务板或目录不可共享时，改用单环境主控模式，不要双环境同时写。
- 同一 `agent_id` 只能在一个会话中使用；多会话共用同名 agent 会互相覆盖状态文件。
- **君子协定边界**：协议只校验声明，不检测实际写入、不校验读文件内容哈希、不支持通配符（只按规范化路径与目录前缀匹配）；绕过脚本与漏声明无法被发现。

## 核心约束（不可违反）

1. 禁止手工编辑协作目录内任何共享文件：`task-board.json`、`task-board.md`、`agents/`、`logs/`、`inbox/`、`lock/`、`.credentials/`、`archive/`；所有修改必须执行 `collab.py` 命令。
2. 每个会话使用唯一 `agent_id`；只能修改 owner 为自己的任务（`assign`/`steal` 是受控例外），只能写自己的状态与日志。无主任务必须先 `task claim`（或 `task assign --force`），不能直接取消/修改。
3. **写占用与读依赖都要声明**：`--write-files`（兼容 `--locked-files`）声明将写入的文件，`--read-files`（兼容 `--related-files`，`task progress` 同样支持）声明需要一致读取的文件。冲突矩阵：写-写必阻塞；读-写/写-读默认阻塞（`read_write_conflict=warn` 可降级为警告）；读-读放行；目录路径按前缀覆盖子路径。只声明真正用到的路径。
4. 修改共享任务板必须通过脚本（脚本自动加锁）；不直接写文件、不手工删除 `lock/`。
5. **同一 agent 默认只能有一个 `in_progress` 任务**；确需并发需显式 `task start/resume --allow-multi`。启动失败（依赖/冲突）不会改写你当前正在跑的任务视图。
6. 心跳不再是秒级硬性要求：每完成一个可观察步骤或长操作前后刷新一次；`message wait` / `task await` 阻塞期间脚本会自动保活心跳。心跳超时**不会**自动释放文件占用，只标记疑似离线并提示 `task steal`；真正离线执行 `agent heartbeat --status offline`（会释放名下 `in_progress` 占用）。`init` 不会复活 offline 的 agent，也不会刷新 offline 者心跳；恢复在线必须由本人显式 `agent heartbeat`。
7. 任务结束必须显式调用 `task complete --result ...` / `task fail --reason ...` / `task cancel --reason ...`；上游失败/取消会刷新下游 `blocked_reason` 并发送 `dependency_failed` 通知；上游完成会自动释放 `waiting(dependency)` 下游并通知；文件占用释放会向等待冲突方发送 `file_conflict_released`。
8. 退出码：`0` 成功；`1` 仅 `doctor` 检查失败或 `selftest` 自检失败；`2` 参数/校验/权限/身份/IO 错误（含 `session close` 有未结束任务且未 `--force`）；`3` 文件冲突（`waiting/file_conflict`）；`4` 等锁超时或 `lock clean` 存在失败；`5` 依赖未满足（`waiting/dependency`）或 `message wait`/`task await`/`task wait-next` 超时；`130` 中断。
9. 遇到 `waiting/blocked` 先看 `wait_kind`：`file_conflict`（等冲突解除/协商，可 `task await` 阻塞等待）、`dependency`（等前置完成）、`owner_offline`/`stolen`（owner 下线或被接管）、`manual`/`blocked`/`external_input`（人工等待，需 `task resume` 或 `task start --force`，blocked 也支持 `--force`）。
10. 心跳超时的任务仍占用文件，不自动放行。确认对方会话已关闭后，先 `message send` 留痕，再 `task steal --agent 自己 --task 对方任务 --reason "..."`（对方仍在线必须显式 `--force`）把对方任务转为 `waiting(stolen)`、清空对方当前任务视图并通知对方，然后重试自己的 `start`。
11. 消息：收件人必须已注册（特殊场景才用 `--allow-unregistered`）；通知用 `message send`/`broadcast`，查收用 `message list` 或阻塞 `message wait`，处理后立即 `message read` 归档；用 `message status --agent <收件人> --message MSG-x` 查询投递/已读/归档状态。
12. 任务依赖用 `--depends-on` 声明，上游 `complete` 自动解锁；已归档的 `completed` 上游仍视为满足；调用方不要再依赖手工维护的过期状态快照，以 `task show`/`status` 为准。
13. 幂等：重试时给 `task create` / `message send` 带 `--request-id <唯一键>`，重复调用（即使任务/消息已归档）返回原对象，不重复创建/投递。
14. 维护命令 `archive --before`、`prune` 必须显式 `--agent <已注册 agent>` 并走鉴权；`archive --list/--task` 只读可免；`sync` 加锁；清理用 `archive` / `prune`，不要手工删。
15. 身份：`init` 首次注册免鉴权并生成 `.credentials/<agent_id>.key` 且打印一次 token；已注册 agent 再次 `init` 需按 `auth_mode` 鉴权，`--reset-token` 在任何模式下都必须提供当前有效 token。`auth_mode=strict` 为 fail-closed（缺凭证/缺 token 均拒绝）；`warn`（默认）记录日志后放行；`off` 仅拒绝显式提供的错误 token。token 只防 CLI 层误用，不是同用户本地文件系统的强安全边界。
16. **项目本地运行**：每个协作项目先把 `collab.py` 与 `collab_lib/` 复制到项目根，再执行 `python collab.py ...`；不把技能安装目录当运行目录、不在其中 `init` 任务板。技能升级只覆盖代码副本，不碰项目内 `ai-collab-board/` 数据。

## 部署到项目根并启动（首次必做）

**技能安装目录是只读“母版”，不是运行目录。** 不要直接执行 `<技能目录>/scripts/collab.py` 作为日常入口，也不要在技能目录里 `init` 出 `ai-collab-board/`：否则协作数据、日志、凭证会写进技能目录，技能升级/重装时被覆盖或污染，多个项目还会共用同一块任务板。正确做法是先把运行时**复制到当前协作项目的根目录**，之后只执行项目内的 `collab.py` 副本。

运行时只需两个条目：`collab.py` 与 `collab_lib/`（含 `collab_lib/static/` Web 资源）；`SKILL.md`、`references/`、`assets/` 是说明文档，不必复制。

在**目标项目根目录**执行（把 `<SKILL_DIR>` 换成本 `SKILL.md` 所在目录；AI 可由当前加载的技能文件路径得到它）：

```powershell
# Windows PowerShell
$skillScripts = "<SKILL_DIR>\scripts"
Copy-Item -LiteralPath "$skillScripts\collab.py" -Destination ".\collab.py" -Force
New-Item -ItemType Directory -Force ".\collab_lib" | Out-Null
Copy-Item -LiteralPath "$skillScripts\collab_lib\*" -Destination ".\collab_lib" -Recurse -Force
Get-ChildItem ".\collab_lib" -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force
python .\collab.py doctor
```

```bash
# Linux / macOS / 云主机
skill_scripts="<SKILL_DIR>/scripts"
cp "$skill_scripts/collab.py" ./collab.py
mkdir -p ./collab_lib
cp -R "$skill_scripts/collab_lib/." ./collab_lib/
find ./collab_lib -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
python3 ./collab.py doctor
```

升级技能后，在同一项目根重跑上面的复制命令覆盖代码即可。复制只覆盖 `collab.py` 和 `collab_lib/`，**不要删除或覆盖** `ai-collab-board/`、`BOARD.md`、`handoffs/`、`snapshots/`、`events/` 等运行数据。建议把 `collab.py`、`collab_lib/` 提交到项目 Git 以固定团队版本；仓库 `.gitignore` 默认忽略 `ai-collab-board/` 等运行时数据（本机多 AI 共享文件系统即可协作，无需靠 Git 同步任务板）。

完成部署后，以下命令默认当前目录为共享工作目录且根目录有 `collab.py`（PowerShell 与 bash 均可执行单行命令；PowerShell 续行用反引号 `` ` ``，bash 用 `\`）。

- 默认协作目录：`AI_COLLAB_DIR` → 当前目录已初始化的 `ai-collab-board` → 脚本同目录（即项目根副本旁）已初始化的 `ai-collab-board` → 当前目录 `/ai-collab-board`。解析到非当前目录的 board 时在 stderr 打印提示。指定路径时把 `--dir <路径>` 写在子命令之前。
- 防分叉：`init` 会向上检查最多 3 层父目录，发现已有 `ai-collab-board/task-board.json` 时拒绝在子目录静默新建，需回共享工作目录根执行或用 `--force-new` 明确新建并行任务板。
- 仅一次性运维（如对临时目录跑 `selftest`/`doctor`）可直接用技能源脚本并显式 `--dir <临时目录>`；日常协作、`web` 服务、`init` 一律使用项目根副本，避免在技能母版目录生成数据。

首次接入：

```powershell
# PowerShell 示例（bash 直接执行同一命令即可）
python collab.py doctor
python collab.py selftest
# 方式一：显式注册（首次会打印一次 token）
python collab.py init --agent agent-A --name "任务A"
python collab.py onboard --agent agent-A
# 方式二：本地单人场景可一条命令自动注册并拿到接入摘要（含 next_action）
python collab.py onboard --agent agent-A --name "任务A" --auto-register
python collab.py task next --agent agent-A
python collab.py status
python collab.py task list --json
python collab.py inbox --agent agent-A
```

- `init` 首次输出一次性 token；严格模式（`auth_mode=strict`）下所有需要身份的命令需带 `--token <token>` 或设 `COLLAB_TOKEN` 环境变量。`--reset-token` 必须同时带当前 token。`agent remove --agent <执行者> --id <目标>` 可吊销凭证并移除状态文件（有 in_progress 任务时需 `--force` 释放后再移除）。
- 协作目录缺少 `README.md` 时，复制 `assets/ai-collab-board-README.md` 到 `ai-collab-board/README.md`。
- 所有时间戳由脚本生成，固定东八区 `+08:00`；跨时区成员看到的是北京时间。

## 标准工作流

### 1. 创建 / 认领 / 派发 / 依赖

```powershell
python collab.py task create --agent agent-A --title "处理A文件" --description "..." --priority high --write-files input/a.xlsx --read-files config/categories.json --next-action "读取输入文件"
python collab.py task create --agent agent-A --title "立即开始" --write-files out/x.csv --start
python collab.py task create --agent agent-A --title "下游任务" --depends-on TASK-001 --write-files output/result.xlsx
python collab.py task create --agent agent-A --title "派给B" --owner agent-B --write-files out/b.xlsx
python collab.py task create --agent agent-A --title "无人任务" --unassigned --write-files out/c.xlsx
python collab.py task claim --agent agent-B --task TASK-004
python collab.py task assign --agent agent-A --task TASK-001 --to agent-B --reason "分工调整"
python collab.py task start --agent agent-A --task TASK-001 --step "读取输入文件"
```

- 自动分配递增编号 `TASK-001`（持久化序号，归档后不复用/不回退）；`--task-id` 必须是 `TASK-数字` 且不得重复或与归档冲突。
- 依赖任务不存在、依赖自身或成环会报错；`task progress --depends-on` 可更新（替换语义）。
- `start` 返回 5 = 依赖未满足（`waiting/dependency`）；返回 3 = 文件冲突（`waiting/file_conflict`）并通知冲突方；同 agent 第二个 `in_progress` 返回 2（除非 `--allow-multi`）。
- 重试创建带 `--request-id`；已归档的 request-id 命中会返回已归档原任务（`_archived`）。

### 2. 执行中更新与阻塞等待

```powershell
python collab.py task progress --agent agent-A --task TASK-001 --progress 50 --step "处理第2批数据" --next-action "生成结果"
python collab.py task progress --agent agent-A --task TASK-001 --read-files input/a.xlsx
python collab.py agent heartbeat --agent agent-A --status working --task TASK-001 --step "训练中" --files input/a.xlsx
python collab.py task wait --agent agent-A --task TASK-001 --reason "等待用户确认" --kind external_input
python collab.py task block --agent agent-A --task TASK-001 --reason "缺少输入"
python collab.py task resume --agent agent-A --task TASK-001
python collab.py task await --agent agent-B --task TASK-002 --timeout 600
python collab.py message send --from agent-A --to agent-B --subject "文件冲突" --content "..." --task TASK-001 --type notice --request-id msg-001
python collab.py message list --agent agent-B
python collab.py message wait --agent agent-B --timeout 300 --from agent-A
python collab.py message read --agent agent-B --message MSG-001
python collab.py message status --agent agent-B --message MSG-001
python collab.py broadcast --agent agent-A --subject "通知" --content "..."
```

- `task progress --write-files/--read-files/--related-files` 替换占用/读依赖并重新检查冲突；冲突返回 3 且不修改。释放冲突后会通知等待方。
- 手动 `wait`/`block` 的任务不能直接 `task start`（返回 2），需 `task resume` 或 `task start --force`（blocked 同样支持 `--force`）。
- `task await` 阻塞到任务依赖满足且无阻塞文件冲突时返回 0，超时 5；期间自动刷新心跳。`message wait` 同样自动保活，返回消息但不自动归档。
- 所有命令支持 `--json`（可放在子命令前或后）；`task show` 始终输出 JSON，支持 `--include-archive`。

### 3. 结束、重开与下线

```powershell
python collab.py task complete --agent agent-A --task TASK-001 --result "结果文件已生成" --notify agent-B --unblock TASK-003 --artifacts output/result.xlsx --handoff
python collab.py task fail --agent agent-A --task TASK-001 --reason "输入格式错误" --error "缺少必填字段 amount"
python collab.py task cancel --agent agent-A --task TASK-001 --reason "用户取消"
python collab.py task reopen --agent agent-A --task TASK-001 --reason "返工"
python collab.py agent heartbeat --agent agent-A --status offline
```

- `complete` 置进度 100、释放占用；自动把依赖它且前置满足的 `waiting(dependency)` 任务转 `pending` 并通知 owner；`--notify` 额外通知；`--unblock` 显式解除已声明依赖且前置满足的任务；并通知因它释放文件占用而可继续的等待方（`file_conflict_released`）。
- `--artifacts` 登记产物并校验存在性，`--handoff` 生成交接 Markdown；完成输出与任务 JSON 带 `artifacts/drift_summary/completion_warnings/handoff_file`。漂移只对比本任务声明文件的开始快照，是事后提醒，不是文件拦截。
- `fail`/`cancel` 刷新下游 `blocked_reason` 并发送 `dependency_failed` 通知（下游不会自动失败，可评估 `task reopen` 上游、取消或 `--force`）。
- `task reopen` 把未归档的已结束任务重开为 `pending`（清空 result/时间戳，记录 `reopen_count`）；归档任务暂不支持 reopen。
- `agent heartbeat --status offline` 会把名下 `in_progress` 任务转 `waiting(owner_offline)` 并通知等待冲突方；`init` 不会把 offline 改回在线。
- 会话结束前检查 inbox 是否有未处理交接消息；接入新会话可先跑 `onboard --agent <id>`。

### 4. 下一步建议、收件箱与恢复建议（只读聚合）

不想每次手工翻任务板判断“现在该做什么”时，用聚合命令；它们**只计算和建议，不改变任务状态**：

```powershell
# 我（agent-A）现在最该做什么：返回 action/reason/command 与候选任务
python collab.py task next --agent agent-A --json

# 聚合未读消息、关联任务状态与建议动作（不会自动已读）
python collab.py inbox --agent agent-A

# 查看所有 agent 在线/忙碌/未读情况
python collab.py agent list

# 心跳超时或疑似僵尸任务：给等待/确认接管建议，不会自动 steal
python collab.py task recover --agent agent-A
python collab.py task recover --agent agent-A --task TASK-002
```

- `task next` 的动作包括 `continue/resume/start/claim_or_start/await/wait_conflict/recover/inspect/read_inbox/wait_external/idle`，JSON 中 `command` 是可直接执行的对应命令。
- `task recover` 综合心跳、owner 是否显式离线、声明文件最近修改时间给出 `wait_and_observe` 或 `confirm_and_steal`；**心跳超时不等于进程已死，禁止据此自动接管**，确认原会话结束后再显式 `task steal`。
- `inbox` 只汇总；处理消息仍需 `message read`，回复仍需 `message send`。

### 5. 减少来回轮询：产物继承、wait-next、看板与会话收尾

```powershell
# 下游直接声明“等 TASK-001，并把它的产物当我的读输入”
python collab.py task create --agent agent-B --title "消费结果" --after TASK-001 --consume-artifacts

# 不想反复手动 task next：阻塞到依赖解除/冲突释放/有消息（超时退出 5），唤醒后仍需显式执行返回命令
python collab.py task wait-next --agent agent-A --timeout 600

# 生成人读看板 BOARD.md（工作区根目录，可随时重建）
python collab.py board render

# 或启动本地 Web 控制台（浏览器看任务/消息/事件，并可点按钮流转任务）
python collab.py web --port 8765      # 默认仅 127.0.0.1；strict 模式页面需填 token

# 收工：有未完成 in_progress 时默认拒绝；确认要下线释放才 --force，并可留交接文件
python collab.py session close --agent agent-A --handoff
python collab.py session close --agent agent-A --force --handoff --reason "今天到此"

# 维护先预览，确认后再执行 lock clean/archive/prune
python collab.py maintenance auto
python collab.py maintenance auto --execute --agent agent-A --archive-before 2026-12-01

# 查看结构化事件时间线（只读）
python collab.py events list --limit 50
```

- `task create --after` 是 `--depends-on` 的别名；`--consume-artifacts` 继承上游 `artifacts`，`--inherit-reads` 继承上游读文件；上游产物缺失只警告。
- `task wait-next` 只负责“叫醒”，不会自动 start/resume/read；纯等外部输入的任务不会唤醒，避免空转。
- `session close --force` 复用既有离线语义（任务转 `waiting/owner_offline`），不自动完成任务、不自动读消息。
- `maintenance auto` 默认 dry-run，不删快照/交接文件；`events` 是最佳努力审计流，不是状态来源。

## 冲突与异常处理

### 文件冲突（退出码 3）

1. 运行 `status` 查看占用任务的 owner、`locked_files`、`read_files`、`wait_kind`、`blocked_reason`。
2. 对方在线：等待 `complete/fail/cancel`，或 `message send` 协商顺序；也可 `task await` 阻塞等待并自动收到 `file_conflict_released`。
3. 对方心跳超时/离线：不会自动放行。确认对方会话确实结束后，执行 `python collab.py task steal --agent 自己 --task 对方任务 --reason "确认对方会话已关闭"`；如对方仍在线需显式 `--force`。接管会把对方任务改为 `waiting(stolen)`、清空对方当前任务视图并通知对方，之后自己的 `task start` 可继续。
4. 冲突解除后 `task resume --agent 自己 --task 自己的任务`；仍冲突会再次返回 3。

### 等锁超时（退出码 4）

- 锁只保护毫秒级共享写入。超时时 `lock list` 查看持有者/purpose/expired；过期锁重试命令会自动接管，或 `lock clean`。`lock clean` 如实区分已清理与清理失败（有失败返回 4），失败时锁仍在，不要手工删。
- 过期锁持续无法接管（被占用/无权限）时等待有上限，不会死循环；释放锁失败只记 WARN，不改变已成功命令的退出码。

### 等待与依赖（退出码 5）

- `message wait` / `task await` 超时返回 5；`task start`/`task resume` 依赖未满足返回 5 并转 `waiting(dependency)`。
- 上游 `task complete` 后下游自动转 `pending` 并收到 `dependency_ready`；上游 `fail`/`cancel` 后下游收到 `dependency_failed` 且原因刷新。`task start --force`/`task resume --force` 可跳过依赖检查（慎用）。

### 维护

```powershell
python collab.py doctor
python collab.py selftest
python collab.py archive --before 2026-10-01 --agent agent-A
python collab.py archive --list
python collab.py archive --list --quarter 2026-Q4
python collab.py archive --task TASK-001
python collab.py prune --agent agent-A --logs-days 30 --inbox-days 30 --errors-max 50
python collab.py lock clean
```

- `archive --before YYYY-MM-DD --agent <id>` 只归档严格早于该日期 00:00（不含当日）完成的 `completed/failed/cancelled` 任务，移入 `archive/<年>-Q<季>.json`，记录 `archived_at/archived_by` 与任务板 meta；任务/消息编号只增不减，request-id 幂等映射与归档依赖摘要保留。`--list/--quarter/--task` 可读归档。
- `task-board.md` 已结束段最多渲染最近 20 条。
- `prune` 把旧日志/旧已读消息移入 `archive/`（目标重名自动加时间戳后缀，不覆盖历史），`--errors-max` 在 agent 文件锁内裁剪 `errors`。`archive --before` 与 `prune` 需要已注册 `--agent` 并通过鉴权。
- `doctor` 无副作用（未初始化目录不会创建目录），检查多份任务板/配置/过期锁/离线 agent；`ok=false` 退出码 1。`selftest` 在临时目录运行 30 项自检（含鉴权、P0/P1/P2 流程、Web API 与“复制部署后从子目录运行”回归），通过 0 / 失败 1。

## 会话接入提示词模板（复制给新 AI 会话）

```text
你是 <agent_id>，正在参与共享目录 <工作目录> 的多 AI 协作。
协作脚本为 <工作目录>/collab.py（项目本地副本），协作目录为 ai-collab-board/。
先按顺序执行：
0) 若 <工作目录>/collab.py 不存在，先按技能 SKILL.md「部署到项目根」把 collab.py 与 collab_lib/ 复制到 <工作目录> 根；不要直接执行技能安装目录里的脚本。
1) python collab.py onboard --agent <agent_id> --name "<名称>" --auto-register   （首次会打印一次 token，请保存；已注册则不重复创建）
2) python collab.py task next --agent <agent_id>
3) 有未读消息时：python collab.py inbox --agent <agent_id>，处理后 message read
然后阅读规则：
- 禁止手工编辑 ai-collab-board/ 下任何文件，所有修改用项目根的 python collab.py 命令；
- 写文件用 --write-files，读文件用 --read-files；同 agent 默认只能一个 in_progress 任务；
- 退出码 3=文件冲突（waiting/file_conflict），5=依赖未满足或等待超时；冲突可协商/task steal/ task await；
- 每完成可观察步骤刷新一次心跳/进度；结束用 task complete/fail/cancel；会话结束执行 session close --agent <id>（有未完成任务需 --force，或先处理完）；
- 完整规则见所加载技能的 references/protocol.md。
```

## 常用命令速查

| 目的 | 命令 |
| --- | --- |
| 注册/刷新/移除 | `init --agent A --name 名称 [--force-new] [--reset-token --token 当前token]` / `agent remove --agent A --id B [--force]` |
| 健康检查/自检/接入 | `doctor` / `selftest` / `onboard --agent A [--auto-register]` |
| 下一步/收件箱/恢复 | `task next --agent A` / `inbox --agent A` / `task recover --agent A` / `agent list` |
| 全局总览 | `status` / `status --json` |
| 创建任务 | `task create --agent A --title ... --write-files ... --read-files ... [--after T ... --consume-artifacts] [--owner B] [--unassigned] [--request-id ...] [--start]` |
| 开始/恢复/认领/派发/接管 | `task start [--force] [--allow-multi]` / `task resume` / `task claim` / `task assign` / `task steal` |
| 更新进度/占用/依赖 | `task progress --progress N --step ... --next-action ... [--write-files ...] [--read-files ...] [--depends-on ...]` |
| 阻塞/等待/重开 | `task wait --reason ...` / `task block --reason ...` / `task await --timeout N` / `task wait-next --timeout N` / `task reopen --reason ...` |
| 完成/失败/取消 | `task complete --result ... [--artifacts ...] [--handoff] [--notify ...] [--unblock ...]` / `task fail --reason ...` / `task cancel --reason ...` |
| 消息 | `message send` / `message list` / `message read` / `message wait --timeout N` / `message status` / `broadcast` |
| 心跳/下线/收尾 | `agent heartbeat --agent A --status working\|idle\|waiting\|blocked\|offline ...` / `session close --agent A [--force] [--handoff]` |
| 看板/事件/维护 | `board render` / `events list` / `maintenance auto [--execute --agent A]` |
| Web 控制台 | `web [--host 127.0.0.1] [--port 8765] [--no-open]` |
| 锁与维护 | `lock list` / `lock clean` / `archive --before DATE --agent A` / `archive --list\|--task` / `prune --agent A` / `sync` |

退出码：`0` 成功；`1` doctor/selftest 检查失败；`2` 参数/校验/权限/身份/IO 错误（含 session close 未 `--force`）；`3` 文件冲突；`4` 等锁超时或锁清理失败；`5` 依赖未满足或等待（含 wait-next）超时；`130` 中断。

## 深入阅读

- `references/commands.md`：完整命令参数、数据结构、配置与状态机。
- `references/protocol.md`：协议设计细节与第 15 节唯一完整规则文本。
- `scripts/collab.py`：入口脚本（仅 Python 标准库，Python 3.8+；配套 `scripts/collab_lib/` 包，内置 `selftest` 自检）。
- `assets/ai-collab-board-README.md`：新协作目录 README 模板。
