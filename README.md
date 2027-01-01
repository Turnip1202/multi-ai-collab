<div align="center">

# 🤝 Multi AI Collab

### 让多个 AI 在同一个工作目录里，像一支真正的团队协作

任务有归属，文件有边界，进度看得见，交接有记录。

[![Python 3.8+](https://img.shields.io/badge/Python-3.8%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Stars](https://img.shields.io/github/stars/Turnip1202/multi-ai-collab?style=flat)](https://github.com/Turnip1202/multi-ai-collab/stargazers)
[![Forks](https://img.shields.io/github/forks/Turnip1202/multi-ai-collab?style=flat)](https://github.com/Turnip1202/multi-ai-collab/network/members)
[![Issues](https://img.shields.io/github/issues/Turnip1202/multi-ai-collab?style=flat)](https://github.com/Turnip1202/multi-ai-collab/issues)

[快速开始](#-快速开始) · [工作流](#-协作工作流) · [命令速查](#-命令速查) · [文档](#-文档)

</div>

> **Multi AI Collab** 是一个面向共享本地工作目录的轻量协作协议与 CLI。多个 AI 会话可以共享任务板、声明文件读写意图、管理依赖，并通过心跳和消息完成协调与交接。

```text
       agent-A                         agent-B
          │                               │
          ├── claim: 分析输入数据         ├── wait: 等待上游结果
          ├── read:  input/data.csv       │
          ├── write: output/summary.json │
          └────────── complete ──────────┘
                           │
                 依赖满足 · 通知送达
```

## ✨ 为什么用它？

| 能力 | 解决的问题 |
| --- | --- |
| 📋 **共享任务板** | 谁负责什么、当前进度和下一步行动一目了然 |
| 🧭 **依赖管理** | 上游完成后自动解锁下游，避免过早开工 |
| 🔒 **文件冲突检查** | 通过声明读写路径，提前发现并发读写冲突 |
| 💬 **消息与交接** | 发送通知、等待消息、广播进展，让协作上下文可追踪 |
| 💓 **心跳与恢复** | 查看会话状态；在确认对方退出后安全接管停滞任务 |
| 🧰 **归档与自检** | 保留历史记录，并用 `doctor` / `selftest` 检查运行状况 |
| 🪶 **零第三方依赖** | Python 标准库实现，复制脚本即可部署 |

## 🚀 快速开始

### 环境要求

- Python **3.8+**
- 所有参与者都能读写的**同一台机器上的本地文件系统**

先克隆仓库并检查运行环境（这是**技能源码/开发目录**，用于自检与升级，不建议直接在这里跑日常协作任务板）：

```bash
git clone https://github.com/Turnip1202/multi-ai-collab.git
cd multi-ai-collab

python scripts/collab.py doctor
python scripts/collab.py selftest
```

### 部署到目标项目根（日常使用）

把入口脚本与整个 `collab_lib` 包（含 `static/` Web 资源）复制到 AI 们共同使用的**目标项目根目录**，之后只运行该副本；`ai-collab-board/`、`BOARD.md`、`handoffs/` 等运行数据都落在这个项目里，不污染技能安装目录：

```text
your-project-root/
├── collab.py
├── collab_lib/
│   ├── __init__.py
│   ├── static/
│   └── ...
└── ai-collab-board/   # init 后生成，建议加入 .gitignore
```

例如从技能源码目录复制（Windows PowerShell 用 `Copy-Item -Recurse -Force`）：

```bash
cp scripts/collab.py /path/to/your-project-root/collab.py
cp -R scripts/collab_lib /path/to/your-project-root/collab_lib
find /path/to/your-project-root/collab_lib -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
cd /path/to/your-project-root
python collab.py doctor
```

升级技能时重跑复制覆盖 `collab.py` 与 `collab_lib/` 即可，不要删除项目里的 `ai-collab-board/` 等数据；建议把这两个代码条目提交到项目 Git 固定版本。仅一次性运维（如对临时目录自检）可直接用源码脚本并显式 `--dir <目录>`。

### 注册会话并创建第一个任务

每个会话使用唯一的 agent ID。首次注册会生成一个一次性 token，请妥善保存。

```bash
python collab.py init --agent agent-A --name "数据分析"
python collab.py onboard --agent agent-A

python collab.py task create \
  --agent agent-A \
  --title "分析输入数据并生成摘要" \
  --read-files input/data.csv \
  --write-files output/summary.json \
  --start
```

在任务完成过程中更新进度，结束后释放文件占用：

```bash
python collab.py task progress \
  --agent agent-A --task TASK-001 \
  --progress 50 --step "正在分析数据" --next-action "写入摘要"

python collab.py task complete \
  --agent agent-A --task TASK-001 \
  --result "摘要已写入 output/summary.json"
```

默认鉴权模式为 `warn`。若协作目录配置为 `auth_mode=strict`，后续命令需使用 `--token` 或设置 `COLLAB_TOKEN` 环境变量。

## 🔄 协作工作流

```mermaid
flowchart LR
    A[注册 agent] --> B[创建 / 认领任务]
    B --> C{依赖已满足？}
    C -- 否 --> D[等待上游任务]
    D --> C
    C -- 是 --> E[声明读写文件并开始]
    E --> F{发生文件冲突？}
    F -- 是 --> G[协商 / 等待 / 安全接管]
    G --> E
    F -- 否 --> H[更新进度并发送消息]
    H --> I[完成 / 失败 / 取消]
    I --> J[释放占用并通知下游]
```

**常见的双 agent 分工：**

```bash
# agent-A：准备数据，声明写入中间结果
python collab.py task create --agent agent-A \
  --title "整理输入数据" --read-files input/raw.csv \
  --write-files work/clean.csv --start

# agent-B：创建依赖任务；上游完成前不会与它并发执行
python collab.py task create --agent agent-B \
  --title "生成统计报告" --depends-on TASK-001 \
  --read-files work/clean.csv --write-files output/report.md

# agent-B 查看任务板；上游完成后启动下游
python collab.py status
python collab.py task start --agent agent-B --task TASK-002
```

## 🧭 命令速查

| 你想做什么 | 命令 |
| --- | --- |
| 查看协作全貌 | `python collab.py status` 或 `python collab.py board render`（生成 BOARD.md） |
| 查看自己的接入摘要 | `python collab.py onboard --agent agent-A [--auto-register]` |
| 列出 agent / 下一步 / 未读 | `python collab.py agent list` / `task next --agent agent-A` / `inbox --agent agent-A` |
| 列出任务 | `python collab.py task list` |
| 认领无主任务 | `python collab.py task claim --agent agent-A --task TASK-001` |
| 发送交接消息 | `python collab.py message send --from agent-A --to agent-B --subject "交接" --content "..."` |
| 等待冲突、依赖或新消息 | `python collab.py task await ...` 或 `python collab.py task wait-next --agent agent-A --timeout 300` |
| 完成并登记产物/交接 | `python collab.py task complete ... --artifacts out.xlsx --handoff` |
| 会话收尾 / 维护预览 | `python collab.py session close --agent agent-A [--force]` / `maintenance auto` |
| 浏览器控制台 | `python collab.py web`（默认 http://127.0.0.1:8765 ，可看可操作） |
| 检查环境 / 运行自检 | `python collab.py doctor` / `python collab.py selftest`（31 项） |
| 查看完整帮助 | `python collab.py --help` |

任务结束请明确调用 `task complete`、`task fail` 或 `task cancel`。会话退出前收尾：

```bash
python collab.py session close --agent agent-A          # 仍有 in_progress 时会拒绝
python collab.py session close --agent agent-A --force  # 确认下线，任务转 waiting(owner_offline)
```

## 🛡️ 协作约定与边界

- 所有会话必须访问同一个本地工作目录；**不支持把它当作跨机器分布式锁服务**。
- 协作板目录由脚本维护；**不要手工编辑共享数据或删除锁目录**。
- 使用 `--write-files` 声明写入，用 `--read-files` 声明读取；它们用于协商与冲突检查，**不会监控或拦截实际文件访问**。
- 心跳超时只表示会话可能离线，不会自动释放文件占用。确认会话已结束后，才按协议使用 `task steal`。
- Token 用于 CLI 层身份校验，不是同一操作系统用户之间的安全隔离机制。
- 网络盘、同步盘和其他不保证原子 `rename/replace` 的文件系统不在支持范围内。

## 📚 文档

| 文档 | 内容 |
| --- | --- |
| [技能说明与标准工作流](SKILL.md) | 适用场景、规则摘要和完整工作流程 |
| [命令参考](references/commands.md) | CLI 参数、退出码、配置和数据结构 |
| [协议设计](references/protocol.md) | 锁、冲突矩阵、状态机、归档与恢复语义 |
| [协作板 README 模板](assets/ai-collab-board-README.md) | 初始化协作目录时使用的说明模板 |

## 🧪 测试

内置自检在临时目录运行，不会修改当前协作板。在技能源码/克隆目录执行：

```bash
python scripts/collab.py selftest   # 31 项
```

## 🤝 参与贡献

欢迎提交 Issue 或 Pull Request。报告问题时，请尽量附上 Python 版本、复现步骤和相关命令输出；**不要附上 token、凭证文件或敏感项目数据**。

<div align="center">

如果这个项目对你有帮助，欢迎点亮 ⭐️ Star！

</div>
