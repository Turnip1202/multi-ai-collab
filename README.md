<div align="center">

# 🤝 Multi AI Collab

### 让多个 AI 会话在同一个本地项目里分工、等待、交接，而不是互相覆盖文件

共享任务板 · 文件读写声明 · 依赖解锁 · 消息通知 · 心跳恢复 · Web 控制台

[![Python 3.8+](https://img.shields.io/badge/Python-3.8%2B-3776AB?logo=python&logoColor=white&style=for-the-badge)](https://www.python.org/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-zero-22c55e?style=for-the-badge)](https://docs.python.org/3/library/)
[![Self Test](https://img.shields.io/badge/selftest-31%2F31-22c55e?style=for-the-badge)](./multi-ai-collab/scripts/collab_lib/selftest.py)
[![Stars](https://img.shields.io/github/stars/Turnip1202/t-skills?style=for-the-badge&logo=github)](https://github.com/Turnip1202/t-skills/stargazers)
[![Forks](https://img.shields.io/github/forks/Turnip1202/t-skills?style=for-the-badge&logo=github)](https://github.com/Turnip1202/t-skills/network/members)
[![Issues](https://img.shields.io/github/issues/Turnip1202/t-skills?style=for-the-badge&logo=github)](https://github.com/Turnip1202/t-skills/issues)

[快速开始](#-快速开始) · [Web 控制台](#-web-控制台) · [协作流程](#-协作流程) · [命令速查](#-命令速查) · [协议文档](#-文档)

</div>

---

## 👀 一眼看懂

`Multi AI Collab` 是一个面向**单机共享工作目录**的轻量多 Agent 协作协议与 CLI。

它不试图接管你的编辑器，也不要求常驻云端服务；它只把多个 AI 会话之间最容易失控的信息落到本地 JSON 任务板：

- 谁在做哪个任务；
- 哪些文件正在被写入或读取；
- 上游任务是否完成、下游是否可以启动；
- 任务为什么等待、阻塞或失败；
- 会话下线后任务是否需要显式接管；
- 产物、交接文档和消息记录在哪里。

> 适合多个 AI 会话共同操作同一个本地代码/数据目录；不适合跨机器分布式锁、不受信任多租户隔离，也不替代真实文件系统权限。

<div align="center">
  <img src="./docs/images/web-tasks.png" alt="Multi AI Collab Web 任务看板" width="100%">
</div>

## ✨ 核心能力

| 模块 | 解决的问题 |
| --- | --- |
| 📋 **共享任务板** | 任务 owner、状态、进度、下一步、依赖和产物集中记录，不再靠对话上下文互相猜。 |
| 🔒 **文件意图声明** | 通过 `--write-files` / `--read-files` 提前发现写-写、读-写冲突，减少并行覆盖。 |
| 🧭 **依赖与等待** | 上游完成后自动解锁下游；支持 `task await`、`wait-next`，避免人工反复轮询。 |
| 💬 **消息与交接** | 支持点对点消息、广播、已读归档、任务关联消息和 Markdown 交接文件。 |
| 💓 **心跳与恢复** | 等待命令自动续心跳；超时只提示疑似离线，确认原会话结束后再显式接管。 |
| 🧾 **产物与漂移提醒** | 完成时登记产物、校验文件存在性，并对比开始快照提示文件漂移。 |
| 🧰 **维护与自检** | 提供 `doctor`、`selftest`、`maintenance`、`archive`、`prune` 和结构化事件流。 |
| 🖥️ **本地 Web 控制台** | 零前端构建、零 CDN，浏览器中查看任务、Agent、消息、事件和维护预览。 |
| 🪶 **纯 Python 标准库** | 复制 `collab.py` 与 `collab_lib/` 到项目根即可运行，不依赖 pip 包。 |

## 🧠 它如何工作

```mermaid
sequenceDiagram
    participant A as Agent A
    participant B as Agent B
    participant Board as 本地协作板

    A->>Board: claim / start + 声明读写文件
    B->>Board: 创建依赖任务并等待上游
    A->>Board: progress 更新步骤、进度和文件
    A->>Board: 发送冲突协商或交接消息
    A->>Board: complete + artifacts + handoff
    Board-->>B: 依赖满足、文件释放并发送通知
    B->>Board: resume / start 下游任务
```

所有共享状态由 `collab.py` 加锁写入。AI 不直接编辑 `task-board.json`、`agents/`、`inbox/` 或 `lock/`，从而避免多个会话同时写坏任务板。

## 🚀 快速开始

### 1. 克隆并自检

```bash
git clone https://github.com/Turnip1202/t-skills.git
cd t-skills/multi-ai-collab

python scripts/collab.py doctor
python scripts/collab.py selftest
```

当前内置自检为 **31 项**，覆盖任务状态机、冲突矩阵、依赖传播、鉴权、消息等待、归档、项目本地部署和 Web API。

### 2. 部署到真实协作项目根目录

技能源码目录是“母版”，日常协作时应把运行时复制到 AI 共同操作的目标项目根：

```text
your-project-root/
├── collab.py
├── collab_lib/
│   ├── static/
│   └── ...
├── input/
├── output/
└── ai-collab-board/       # init 后生成，建议加入 .gitignore
```

**macOS / Linux：**

```bash
# 在 t-skills 仓库根目录执行
SRC=multi-ai-collab/scripts
DST=/path/to/your-project-root

cp "$SRC/collab.py" "$DST/collab.py"
mkdir -p "$DST/collab_lib"
cp -R "$SRC/collab_lib/." "$DST/collab_lib/"
find "$DST/collab_lib" -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true

cd "$DST"
python collab.py doctor
```

**Windows PowerShell：**

```powershell
$src = "D:\ACode\gitCode\t-skills\multi-ai-collab\scripts"
$dst = "D:\path\to\your-project-root"

Copy-Item "$src\collab.py" "$dst\collab.py" -Force
New-Item -ItemType Directory -Force "$dst\collab_lib" | Out-Null
Copy-Item "$src\collab_lib\*" "$dst\collab_lib" -Recurse -Force

Get-ChildItem "$dst\collab_lib" -Recurse -Directory -Filter "__pycache__" |
    Remove-Item -Recurse -Force

Set-Location $dst
python .\collab.py doctor
```

升级时重新覆盖 `collab.py` 和 `collab_lib/` 即可；**不要删除目标项目中的 `ai-collab-board/`、`BOARD.md`、`handoffs/`、`snapshots/` 等运行数据。**

### 3. 注册 Agent 并创建第一个任务

```bash
# 首次接入：自动注册并输出下一步建议
python collab.py onboard --agent agent-A --name "数据处理 Agent" --auto-register

# 创建并立即开始任务，同时声明输入/输出文件
python collab.py task create \
  --agent agent-A \
  --title "清洗订单数据并生成汇总表" \
  --description "合并重复订单、校验金额并输出 Excel。" \
  --read-files input/orders.csv \
  --write-files output/summary.xlsx \
  --next-action "读取 CSV 并按城市聚合" \
  --start

# 执行过程中更新进度
python collab.py task progress \
  --agent agent-A \
  --task TASK-001 \
  --progress 68 \
  --step "正在聚合华南区订单" \
  --next-action "生成 Excel 并登记产物"

# 完成并登记产物、生成交接文件
python collab.py task complete \
  --agent agent-A \
  --task TASK-001 \
  --result "汇总表已生成" \
  --artifacts output/summary.xlsx \
  --handoff
```

如果协作目录配置为 `auth_mode=strict`，写命令需要携带 `--token`，或设置 `COLLAB_TOKEN` 环境变量。默认 `warn` 模式会记录异常身份使用，但不会作为强安全边界。

## 🖥️ Web 控制台

不想一直翻 CLI 输出时，可以在目标项目根启动本地控制台：

```bash
python collab.py web --port 8765
```

浏览器打开：

```text
http://127.0.0.1:8765
```

默认只绑定回环地址 `127.0.0.1`。显式指定 `--host 0.0.0.0` 前，请确认你了解局域网暴露风险。

<div align="center">
  <img src="./docs/images/web-drawer.png" alt="任务详情、进度更新与分派" width="49%">
  <img src="./docs/images/web-messages.png" alt="Agent 消息中心" width="49%">
</div>

Web 端支持：

- KPI、关键词、owner、状态和“只看我的”筛选；
- 任务详情抽屉、进度保存、分派、等待、阻塞、完成、失败、取消、接管和重开；
- Agent 在线状态、心跳年龄、当前任务和文件占用；
- 消息收件箱、发送消息和标记已读；
- 事件流过滤与 JSON 详情；
- 维护 dry-run 预览和终端命令复制。

归档、清理、删除 Agent、重置 token 等高风险操作不会直接暴露成 Web 按钮，仍需在终端显式执行。

## 🔄 协作流程

```mermaid
flowchart LR
    A[注册 Agent] --> B[创建 / 认领 / 分派任务]
    B --> C{依赖满足？}
    C -- 否 --> W[等待上游或外部输入]
    W --> C
    C -- 是 --> D[声明文件并开始]
    D --> E{发生文件冲突？}
    E -- 是 --> F[发消息协商 / 等待释放 / 确认后接管]
    F --> D
    E -- 否 --> G[更新进度与心跳]
    G --> H[完成 / 失败 / 取消]
    H --> I[登记产物、生成交接、通知下游]
```

### 双 Agent 示例

```bash
# Agent A：准备清洗后的数据
python collab.py task create --agent agent-A \
  --title "整理输入数据" \
  --read-files input/raw.csv \
  --write-files work/clean.csv \
  --start

# Agent B：创建依赖 TASK-001 的下游任务
python collab.py task create --agent agent-B \
  --title "生成统计报告" \
  --after TASK-001 \
  --consume-artifacts \
  --read-files work/clean.csv \
  --write-files output/report.md

# Agent B 阻塞等待可启动事件；唤醒后仍显式执行 start
python collab.py task wait-next --agent agent-B --timeout 600
python collab.py task start --agent agent-B --task TASK-002
```

`--after` 是 `--depends-on` 的语义化别名；`--consume-artifacts` 可把上游登记的产物自动加入下游读取依赖。

## 🧭 命令速查

| 场景 | 命令 |
| --- | --- |
| 查看全局状态 | `python collab.py status` |
| 生成人读看板 | `python collab.py board render` |
| 查看接入摘要 | `python collab.py onboard --agent agent-A` |
| 查看 Agent 列表 | `python collab.py agent list` |
| 查看下一步建议 | `python collab.py task next --agent agent-A` |
| 查看聚合收件箱 | `python collab.py inbox --agent agent-A` |
| 认领无主任务 | `python collab.py task claim --agent agent-A --task TASK-001` |
| 等待依赖/冲突/消息 | `python collab.py task wait-next --agent agent-A --timeout 300` |
| 发送交接消息 | `python collab.py message send --from agent-A --to agent-B --subject "交接" --content "..."` |
| 查看僵尸任务恢复建议 | `python collab.py task recover --agent agent-A` |
| 会话收尾 | `python collab.py session close --agent agent-A --handoff` |
| 强制下线并释放任务 | `python collab.py session close --agent agent-A --force` |
| 维护预览 | `python collab.py maintenance auto` |
| 启动 Web 控制台 | `python collab.py web --port 8765` |
| 环境检查与自检 | `python collab.py doctor` / `python collab.py selftest` |

完整参数、退出码、配置项和数据结构见 [命令参考](./multi-ai-collab/references/commands.md)。

## 🛡️ 边界与注意事项

- 只支持所有 Agent 可访问的**同一台机器本地文件系统**；网络盘和同步盘若不保证原子替换，不适合作为强一致锁介质。
- 文件声明是协作协商机制，**不会监控或拦截脚本之外的真实文件写入**。
- 心跳超时不等于进程已死亡，不会自动释放任务；接管前应确认原会话已结束，并保留消息或 `--reason` 记录。
- Token 用于防止同一系统上的 Agent 误操作，不是同用户恶意进程的强安全隔离。
- 不要手工编辑 `ai-collab-board/` 内的共享 JSON、锁、凭证和消息文件；所有状态变更通过 CLI/Web 白名单完成。

## 📁 仓库结构

```text
t-skills/
├── README.md
├── docs/
│   └── images/                  # README 中的 Web 控制台截图
└── multi-ai-collab/
    ├── SKILL.md                 # AI 加载技能时读取的使用说明
    ├── assets/                  # 协作板初始化模板
    ├── references/
    │   ├── commands.md          # CLI 参数与退出码
    │   └── protocol.md          # 状态机、锁、冲突和恢复协议
    └── scripts/
        ├── collab.py           # CLI 入口
        └── collab_lib/         # 核心库、Web 服务与静态前端
```

## 📚 文档

| 文档 | 内容 |
| --- | --- |
| [技能说明与标准工作流](./multi-ai-collab/SKILL.md) | 适用场景、核心约束、完整命令流程 |
| [命令参考](./multi-ai-collab/references/commands.md) | 参数、退出码、配置和目录结构 |
| [协议设计](./multi-ai-collab/references/protocol.md) | 锁、冲突矩阵、状态机、归档与恢复语义 |
| [协作板 README 模板](./multi-ai-collab/assets/ai-collab-board-README.md) | 初始化协作目录时复制给使用者的说明 |

## 📈 Star 趋势

如果这个项目对你的本地多 Agent 协作有帮助，欢迎点一个 ⭐️。

<a href="https://star-history.com/#Turnip1202/t-skills&Date">
  <img
    src="https://api.star-history.com/svg?repos=Turnip1202/t-skills&type=Date"
    alt="Turnip1202/t-skills Star History"
    width="100%"
  >
</a>

> 图表由 [Star History](https://star-history.com/#Turnip1202/t-skills&Date) 自动生成。仓库刚公开且 Star 较少时，曲线可能贴近 0；第一个 Star 后会开始形成增长记录。

## 🤝 参与贡献

欢迎提交 Issue 或 Pull Request。报告问题时建议附上：

- Python 版本与操作系统；
- 执行的完整命令和退出码；
- 脱敏后的任务状态或 `doctor` 输出；
- 复现步骤。

请不要提交 token、`.credentials/`、真实业务数据、客户文件或未脱敏日志。

<div align="center">

**本地协作，也可以有板有眼。**

</div>
