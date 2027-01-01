# 多 Agent 文件通信协作协议（脚本控制版 v3）设计细节

## 1. 目标

- 多个 AI 会话共享同一本地工作目录时，互相知道：谁在做什么、做到哪一步、占用哪些文件、是否停止、谁在等待谁。
- 共享数据结构始终合法；单 AI 崩溃不会永久锁死他人；所有操作可追溯；归档后可查、编号不回退、依赖不悬空。

## 2. 基本原则

1. 每个 AI 唯一 `agent_id`，只写自己的 `agents/<id>.json` 与 `logs/<id>.log`（`steal` 清视图、`agent remove`、`prune` 为受控维护例外）。
2. 共享任务板只经脚本修改：`task-board.lock` → 读最新 → 内存修改 → 原子替换 → 释放锁。
3. 锁只保护共享数据修改瞬间；任务执行期用 `current_task_id/current_files` + 心跳表达状态。
4. 心跳超时不再作为释放文件占用的依据，只用于状态展示与 `task steal` 是否需 `--force`。
5. 写意图 `locked_files` 与读意图 `read_files` 独立声明；只有 `in_progress` 任务占用。
6. 日志只追加；时间固定 `+08:00`；`agents/<id>.json` 的读-改-写在 `agent-<id>.lock` 内完成。

## 3. 锁算法

锁目录 `lock/<name>.lock/`（`task-board`、`inbox-<agent>`、`agent-<agent>`），`os.mkdir` 原子创建。

```
循环直到 deadline = now + lock_wait_seconds:
  os.mkdir 成功 → 写 owner.json（lock_id/agent_id/acquired_at/expires_at/purpose/pid）
  FileExistsError：
    过期判定（expires_at；非法则 mtime 超 ttl；owner.json 缺失有 5 秒宽限）
    过期：
      _takeover_lock() 用 os.rename 原子移动到 .stale-*；成功 → 记日志、删陈旧目录、立即 continue
      失败 → 记 WARN 返回 False；连续 5 次失败直接抛 LockTimeoutError
    未过期/接管失败：到达 deadline 抛 LockTimeoutError（退出码 4），否则 sleep(min(poll, 剩余))
```

- 释放：校验 `lock_id`；不存在/不匹配/rename 失败只记 system.log WARN 并返回 False；`hold_lock` 的 finally 兜底，**不改变主操作结果**。
- `lock clean` 返回 `{cleaned, failed}`，只有接管成功计入 cleaned；有 failed 退出码 4。
- `hold_lock(..., touch_agent=False)` 用于 `agent-*.lock` / `inbox-*` 等，避免递归更新 `lock_held`。
- `_set_agent_lock` 与所有 `update_agent/modify_agent/init/prune` 都获取 `agent-<id>.lock`，防止并发读改写互相覆盖心跳/字段。

## 4. 读写路径与原子性

- 写：同目录临时文件 → `fsync` → `os.replace`；Windows PermissionError 重试 10 次。
- 读：`read_json` 对 `PermissionError/OSError/JSONDecodeError` 重试 3 次（50ms）。
- 路径：相对共享工作目录做 `os.path.realpath` 再相对化；目录外保留绝对路径；Windows 转小写；重叠判定含目录前缀（`outdir` 与 `outdir/file.csv` 重叠）。

## 5. 冲突矩阵

| 已有占用 \ 新请求 | 写 | 读 |
| --- | --- | --- |
| 写 | 阻塞 `write-write` | 默认阻塞 `read-write`；`read_write_conflict=warn` 警告放行 |
| 读 | 默认阻塞 `write-read`；`warn` 警告放行 | 放行 |

触发点：`task start`、`task resume`、`task progress --write-files/--read-files/--related-files`。冲突时任务转 `waiting(file_conflict)`、写 `blocked_reason`（含对方 owner、文件、冲突类型、心跳状态），退出码 3，并通知冲突方。心跳超时/离线**仍阻塞**，只在文案提示 `task steal`。启动/恢复因依赖或冲突失败时，只更新 `last_completed_action`，不清空 agent 既有任务视图。

## 6. 心跳、离线、单任务与 task steal

- 写操作刷新 `last_heartbeat_at`；`message_wait`、`task_await` 等待期间每 60 秒自动保活。
- `status=offline` 立即判定离线；否则 `now - last_heartbeat_at <= heartbeat_timeout_seconds`（默认 900s）为在线。
- `agent heartbeat --status offline`：先把该 agent 名下 `in_progress` 任务转 `waiting(owner_offline)` 并通知冲突等待方，再更新状态；`init` 不刷新 offline 者心跳、不复活 offline。
- **单 agent 默认单 `in_progress`**（`--allow-multi` 显式放开），防止状态指针覆盖与超范围并发。
- `task steal --agent B --task <A任务> --reason ...`：目标 `in_progress` 且非 B；A 在线默认拒绝（需 `--force`）；置为 `waiting(stolen)`、`blocked_reason=stolen_by:B: ...`；记 system/B 日志；清空 A 状态中指向该任务的视图；通知 A 与解除冲突等待方。

## 7. 依赖传播与归档语义

- `depends_on` 创建/更新时校验存在、非自身、无环；已归档任务若在 `meta.archived_tasks` 或 archive 文件中存在，允许作为依赖。
- `task start`/`resume` 未满足依赖 → `waiting(dependency)` 退出码 5；`--force` 跳过。
- 终态传播（`task complete`/`fail`/`cancel` 共用 `_refresh_dependency_waiters`）：
  - 上游 `completed` 且依赖它的下游前置全部满足且 `waiting(dependency)` → 转 `pending`，发 `dependency_ready`；
  - 上游 `failed`/`cancelled` → 刷新下游 `waiting(dependency)` 的 `blocked_reason`，向 owner 发 `dependency_failed`；下游不会自动失败。
- 冲突释放通知 `_collect_file_conflict_released`：任务结束/失败/取消/steal/offline/remove/progress 减少占用后，扫描 `waiting(file_conflict)` 任务，若按当前占用已无阻塞冲突，向 owner 发 `file_conflict_released`。
- **归档与编号**：
  - 任务板 `meta.next_task_seq` 只增不减；`--task-id` 必须匹配 `TASK-\d+` 且不得与现有/归档任务冲突；归档后新任务编号不回退、不复用。
  - `meta.request_index` 保存 request-id → task_id；`task create --request-id` 命中归档任务返回原归档任务（`_archived`），不重复创建。
  - `meta.archived_tasks` 保存归档任务摘要（status/title/owner/finished/archived_at/by/file，上限 2000）；`_unmet_dependencies` 将已归档 `completed` 视为满足，`failed/cancelled` 仍视为未满足。
  - 消息收件箱 `inbox/<agent>/.seq` 持久化下一序号；`prune` 不重置；同名归档目标自动加时间戳后缀不覆盖历史；`message send --request-id` 去重范围含 `archive/inbox/<to>/`。
  - `archive --before YYYY-MM-DD` 归严格早于该日 00:00（不含当日）的已结束任务；归档文件追加 `archived_at/archived_by`。
  - `archive --list [--quarter]`、`archive --task <id>`、`task show --include-archive` 提供归档读取入口。

## 8. 等待类型与状态机

```
pending ──start──▶ in_progress ──complete──▶ completed ──reopen──▶ pending
  │                  │  ├──fail────────────▶ failed ────reopen──▶ pending
  │                  │  ├──cancel──────────▶ cancelled ─reopen──▶ pending
  │                  │  ├──wait/block──▶ waiting/blocked ──resume──▶ in_progress
  │                  └──(waiting/blocked 也可 complete/fail/cancel)
  ├──start(依赖未满足)──▶ waiting(dependency)
  └──start(冲突)────────▶ waiting(file_conflict)
```

- `wait_kind`：`file_conflict`、`dependency`、`owner_offline`、`stolen`、`manual`、`blocked`、`external_input`。
- `task wait` 默认 `manual`，`task block` 默认 `blocked`；`waiting(manual/blocked/external_input)` 与 `blocked` 均需 `task resume` 或 `task start --force` 才能开始；`--force` 同时跳过依赖检查。
- `task progress` 允许 `in_progress`/`waiting`/`blocked`；`complete/fail/cancel` 允许 `in_progress`/`waiting`/`blocked`；`task reopen` 把任务板内终态任务重置为 `pending`（清空 result/时间戳、进度 0、`reopen_count+1`），归档任务不支持 reopen。

## 9. 派发、认领、权限

- `task create --owner B`（B 必须已注册，发 `task_assigned` 消息，不刷新目标心跳/状态）；`--unassigned` 创建无主任务。
- `task claim` 认领无主任务；`task start` 仍支持无主自动认领。
- `task assign --agent actor --to B [--force]`：owner 或 `--force`；无主任务需要 `--force`；记录 `assign_history` 并通知 B。
- 无主任务不能被任意 agent `progress/wait/block/resume/complete/fail/cancel`（`_require_owner` 要求 owner 存在且等于调用者；`task_start` 允许无主自动认领例外）。
- `task steal`/`agent remove` 为受控维护例外，写入日志与通知。

## 10. 消息与身份凭证

- 收件人默认必须已注册（`--allow-unregistered` 显式例外）；发送者必须已注册。
- `message wait` 阻塞等待未读消息（`--from` 过滤），有消息即返回，超时 5，不自动归档，等待期间保活心跳。
- `message status --agent <收件人> --message MSG-x` 查询 `inbox`/`processed`/`archive` 位置与 `read_at`。
- `broadcast` 逐个发送给除自己外已注册 agent，返回 sent/failed。
- 身份：`init` 首次注册生成 `.credentials/<id>.key` 并打印一次 token；`auth_mode=strict` fail-closed（无/错 token 含凭证缺失均拒绝，已注册 init 也要 token），`warn`（新板默认）记录警告后放行，`off` 仅拒绝显式错误 token；`--reset-token` 任何模式都必须提供当前有效 token。token 只防 CLI 误用，不是同用户文件系统强安全边界。

## 11. 维护命令与鉴权

- `archive --before` 与 `prune` 必须显式 `--agent <已注册agent>` 并通过鉴权；`archive --list/--task` 只读免鉴权；`sync` 在 `task-board.lock` 内重渲染。
- 当前没有管理员角色：任何已注册且通过鉴权的 agent 都可以执行 `archive --before`、`prune` 与 `agent remove`。确需限制时，请在部署侧约束哪些 agent 能拿到凭证，或在外层流程审核这些命令。
- `prune --errors-max` 在 `agent-<id>.lock` 内裁剪；日志/消息归档重名自动时间戳化；日志移动记录 `logs/system.log`。
- `agent remove --agent actor --id target [--force]`：有 in_progress 且非 force 拒绝；force 先把目标 in_progress 任务转 waiting(owner_offline)；删除目标状态文件与凭证（吊销 token），保留日志/收件箱；写日志并通知等待冲突方。
- `doctor` 无副作用（未初始化不创建目录），无鉴权；`ok=false` 退出 1。`selftest` 31 项含 4 项鉴权用例、P0 聚合查询、P1/P2 流程、Web 控制台 API（含 strict 下无/错 token 拒绝）、“复制部署到干净项目根”与“复制部署后从子目录运行”回归，失败退出 1。
- P0 聚合命令（`agent list`、`task next`、`inbox`、`task recover`）为只读推导：不修改任务状态、不自动 start/resume/steal/read；`onboard --auto-register` 仅在 agent 不存在时执行一次首次 `init`。恢复建议基于心跳与声明文件 mtime 的启发式判断，不能证明进程已退出，接管仍须显式 `task steal`。
- `onboard --agent` 只读汇总：agent 状态/alive、未结束任务、全部 in_progress 占用、未读消息、警告。

## 11.1 P1/P2 自动化边界

- 开始快照在 `task start`/成功 `resume` 后由 CLI 最佳努力写入 `snapshots/<task>/start-NNN.json`，只覆盖任务声明的 `locked_files`+`read_files`（size/mtime/sha256，超过哈希上限只存元数据）；快照 IO 失败不影响启动结果。
- `task complete --artifacts --handoff` 复用既有完成状态机，再做产物校验、声明范围漂移对比、交接 Markdown 与任务元数据写回；附加步骤失败只产生 `partial_failures`/警告，不回滚已完成状态。漂移**不是**操作系统级拦截，也不扫描未声明文件，不能证明“没有改别的文件”。
- `task create --after T... [--consume-artifacts] [--inherit-reads]` 只在创建前聚合上游已登记产物/读文件到 `read_files`，依赖仍走原有 `depends_on` 校验与传播；上游产物缺失只在返回值与警告中提示。
- `task wait-next` 是 `task next` 的阻塞轮询封装：仅在 `start/resume/claim_or_start/read_inbox`（或已有 `in_progress`）时唤醒，等待期间保活心跳；它不自动执行被建议的写操作，超时沿用退出码 5。
- `board render` 只读任务板并在工作区根生成可重建的 `BOARD.md`；`events list` 只读 `events/*.jsonl`。事件写入为最佳努力，不作为状态来源。
- `session close` 不引入新状态：有 `in_progress` 默认拒绝，`--force` 复用离线心跳的 `waiting(owner_offline)` 释放语义并置 `offline`；`--handoff` 只额外落一份会话摘要。
- `maintenance auto` 默认 dry-run；`--execute` 也只编排既有 `lock clean`/`archive`/`prune`，快照与交接文件只统计、不自动删除。

## 11.2 Web 控制台边界

- `web` 启动标准库实现的本地 HTTP 服务，默认绑定 `127.0.0.1:8765`；只读 GET 不鉴权（与 CLI 只读命令一致），所有 `POST /api/action` 都必须带 `agent/token` 并调用 `verify_identity`，业务校验、owner 校验、锁与状态机全部复用 Collab 方法。
- 服务端只允许显式动作白名单，不把请求字段映射为任意方法调用；不开放 archive/prune 执行、`agent remove`、token 重置、`--force-new` 等高风险操作。
- 不提供公网鉴权体系、多用户权限或 HTTPS；`--host 0.0.0.0` 等于把无加密控制台暴露到所在网络，仅应在可信网络并启用 `auth_mode=strict` 时使用。token 保存在浏览器 localStorage，仅发往该源。
- 页面是轮询刷新（非实时推送），不暴露 `task await`/`wait-next` 等长阻塞接口；Web 操作与 CLI 操作等价，都会写日志与事件。

## 12. 默认目录、防分叉与退出码

- `default_root`：`AI_COLLAB_DIR` → `cwd/ai-collab-board`（已初始化）→ 脚本同目录 `ai-collab-board`（已初始化）→ `cwd/ai-collab-board`；解析到非当前目录 board 时 stderr 打印 `[信息] 使用协作目录`。
- **部署隔离**：技能安装/源码目录是只读母版；日常运行前把 `collab.py` 与 `collab_lib/` 复制到目标项目根，在项目内执行，`ai-collab-board/` 也落在该项目根。未显式指定 `--dir`/`AI_COLLAB_DIR` 却解析到技能母版目录内的 board 时，CLI 在 stderr 打印部署警告（不阻断，兼容一次性运维）。升级只覆盖代码副本，不删运行数据。
- `init` 新建任务板前向上最多 3 层查找已有 `ai-collab-board/task-board.json`，发现拒绝（2）并提示 `--dir`/`--force-new`；`doctor` 报告多份任务板。
- 退出码：`0` 成功；`1` 仅 doctor/selftest 检查失败；`2` 参数/校验/权限/身份/IO（含未捕获 `OSError` 统一捕获，以及 `session close` 存在未结束 `in_progress` 且未 `--force`）；`3` 文件冲突；`4` 等锁超时或 lock clean 有失败；`5` 依赖未满足/message wait/task await/task wait-next 超时；`130` 中断。
- `--json` 可在子命令前或后；所有叶子命令支持。

## 13. 崩溃恢复

| 场景 | 现象 | 处理 |
| --- | --- | --- |
| 持锁瞬间崩溃 | 锁目录残留 | 超 TTL 自动原子接管；`lock clean`；接管连续失败 5 次退出 4 |
| 崩溃无锁 | 任务停留 `in_progress`、心跳停止 | 仍阻塞他人防双写；确认结束后 `task steal`（在线需 --force）或对方 offline |
| 任务板写中断 | 不应有半截 JSON | 临时文件+replace；读取重试；损坏报错不重置 |
| 归档后编号/幂等/依赖 | 曾复用/失效 | `meta.next_task_seq/request_index/archived_tasks` + 收件箱 `.seq` 持久化 |
| 上游失败/取消 | 下游曾永久等待过期原因 | 刷新 `blocked_reason` + `dependency_failed` 通知 |
| 冲突解除 | 曾只能轮询 | `file_conflict_released` 通知 + `task await` 阻塞等待 |
| 并发 agent 文件写 | 曾覆盖心跳 | `agent-<id>.lock` 保护读改写 |
| 释放锁异常 | 曾误报失败 | 降级日志，不改变退出码；`--request-id` 幂等 |
| 子目录误初始化 | 曾静默分叉 | 向上 3 层拦截 + `doctor` + 默认目录提示 |

## 14. 已知限制（未做成强保证的部分）

- 只校验声明不检测实际文件写入；读依赖不校验内容哈希；路径不支持通配符（按规范化路径与目录前缀匹配）。
- 单机本地文件系统语义有效；跨机器/网络盘/同步盘不保证原子 rename/replace。
- 同一 `agent_id` 不应多会话并发；token 在同用户文件系统只防误用。
- 归档任务暂不支持 `task reopen`；`meta.archived_tasks` 超出 2000 条后最旧摘要会淘汰（对应已归档依赖会被视为 missing，需 `--force`）。
- 时间固定 `+08:00`（北京时间）。

## 15. 唯一完整规则文本（供各会话 onboarding 复制）

```
你正在参与一个多 AI 协作任务，共享协作目录为 ai-collab-board/，操作脚本为 collab.py。

必须遵守：
0. 在目标项目根运行项目本地副本 `collab.py`；若根目录没有，先从技能 `scripts/` 复制 `collab.py` 与 `collab_lib/` 到项目根，不要直接执行技能安装目录里的脚本，也不要在技能目录初始化任务板。
1. 每个 AI 使用唯一 agent_id；首次注册执行 python collab.py init --agent <id> --name <名称>（首次会生成凭证并打印一次 token；已注册后 init / --reset-token 需按 auth_mode 提供当前 token）。
2. 禁止手工编辑 ai-collab-board/ 下任何文件（含 agents/、logs/、inbox/、lock/、.credentials/、archive/、task-board.*），一律通过 python collab.py 命令操作。
3. 写文件用 --write-files（别名 --locked-files）声明，读文件用 --read-files（别名 --related-files）声明；只声明真实用到的路径。
4. 同一 agent 默认只能有一个 in_progress 任务；确需并发显式 --allow-multi。
5. 修改共享任务板必须通过脚本；不要手工删除 lock/。
6. 退出码 3=文件冲突（任务转 waiting/file_conflict）：等待、message send 协商，或 task await 阻塞等待；确认对方会话已关闭可 task steal（对方在线需 --force）；解除后 task resume。
7. 退出码 5=依赖未满足（waiting/dependency）或 message wait/task await 超时；依赖用 --depends-on 声明，上游 complete 自动解锁并通知；上游 fail/cancel 会收到 dependency_failed。
8. 退出码 4=等锁超时/清理失败，可 lock list / lock clean；不要手删锁目录。
9. 每完成一个可观察步骤或长操作前后刷新心跳/进度；阻塞等待命令自带心跳保活；结束会话执行 agent heartbeat --status offline，恢复在线需显式 heartbeat。
10. 任务结束必须调用 task complete --result / task fail --reason / task cancel --reason；返工用 task reopen（归档任务不支持）。
11. 通知用 message send / broadcast（收件人须已注册）；查收用 message list 或 message wait，处理后立即 message read 归档；message status 可查投递/已读/归档状态。
12. 重试 task create / message send 时带同一 --request-id；归档后编号与幂等映射保留。
13. 维护操作 archive --before 与 prune 需显式 --agent 并通过鉴权；归档读取用 archive --list / archive --task / task show --include-archive。
14. 只能操作自己名下的任务；无主任务先 claim；其他 agent 状态/任务/消息只读（steal 清视图、agent remove、prune 为受控维护例外）。
15. 所有时间戳由脚本生成，固定 +08:00（北京时间）；协议边界见 references/protocol.md §14。
```
