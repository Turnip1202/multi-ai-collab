#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""collab 的命令行入口。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .common import *
from .model import Collab
from .render import print_task, print_status
from .selftest import run_selftest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="collab.py", description="多 AI 协作文件协议 —— 脚本控制版")
    parser.add_argument("--dir", default=None, help="协作目录（默认：AI_COLLAB_DIR → 当前目录/脚本同目录已初始化的 ai-collab-board → 当前目录/ai-collab-board）")
    parser.add_argument("--json", dest="json_global", action="store_true", help="输出 JSON（可放在子命令前或后）")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--token", default=None, help="身份凭证（或环境变量 COLLAB_TOKEN）")
    common.add_argument("--json", action="store_true", help="输出 JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", parents=[common], help="初始化协作目录并注册 agent")
    p_init.add_argument("--agent", default=None)
    p_init.add_argument("--name", default=None, help="agent 显示名称")
    p_init.add_argument("--force-new", action="store_true", help="允许在上层已有任务板时新建并行任务板")
    p_init.add_argument("--reset-token", action="store_true", help="重置该 agent 的身份凭证")

    p_agent = sub.add_parser("agent", help="agent 状态与心跳")
    agent_sub = p_agent.add_subparsers(dest="agent_command", required=True)
    p_hb = agent_sub.add_parser("heartbeat", parents=[common], help="更新心跳与自身状态")
    p_hb.add_argument("--agent", required=True)
    p_hb.add_argument("--status", default=None, choices=AGENT_STATUSES)
    p_hb.add_argument("--step", default=None)
    p_hb.add_argument("--task", dest="task_id", default=None)
    p_hb.add_argument("--files", nargs="+", default=None)
    p_hb.add_argument("--next-action", dest="next_action", default=None)
    p_show = agent_sub.add_parser("show", parents=[common], help="查看 agent 状态文件")
    p_show.add_argument("--agent", required=True)
    p_alist = agent_sub.add_parser("list", parents=[common], help="列出所有 agent 的在线状态、当前任务与未读消息")
    p_alist.add_argument("--status", choices=["online", "offline"], default=None, help="按在线状态过滤")
    p_rm = agent_sub.add_parser("remove", parents=[common], help="移除 agent 并吊销其凭证")
    p_rm.add_argument("--agent", required=True, help="执行移除操作的已注册 agent")
    p_rm.add_argument("--id", dest="target", required=True, help="被移除的 agent")
    p_rm.add_argument("--force", action="store_true", help="释放其 in_progress 任务后强制移除")
    p_rm.add_argument("--reason", default=None)

    p_task = sub.add_parser("task", help="任务操作")
    task_sub = p_task.add_subparsers(dest="task_command", required=True)
    p_tc = task_sub.add_parser("create", parents=[common], help="创建任务")
    p_tc.add_argument("--agent", required=True)
    p_tc.add_argument("--title", required=True)
    p_tc.add_argument("--description", default=None)
    p_tc.add_argument("--priority", default="medium", choices=PRIORITIES)
    p_tc.add_argument("--related-files", nargs="+", default=None, help="读依赖（兼容别名，等同 --read-files）")
    p_tc.add_argument("--read-files", nargs="+", default=None, help="读依赖文件")
    p_tc.add_argument("--locked-files", nargs="+", default=None, help="写占用文件（兼容别名，等同 --write-files）")
    p_tc.add_argument("--write-files", nargs="+", default=None, help="写占用文件")
    p_tc.add_argument("--notes", default=None)
    p_tc.add_argument("--next-action", dest="next_action", default=None)
    p_tc.add_argument("--task-id", dest="task_id", default=None)
    p_tc.add_argument("--depends-on", nargs="+", default=None, help="前置任务 ID")
    p_tc.add_argument("--owner", default=None, help="派活给已注册的 agent")
    p_tc.add_argument("--unassigned", action="store_true", help="创建无主任务")
    p_tc.add_argument("--request-id", dest="request_id", default=None, help="幂等键")
    p_tc.add_argument("--start", action="store_true", help="创建后立即尝试 start")
    p_tc.add_argument("--after", nargs="+", default=None, help="前置任务 ID（--depends-on 的语义化别名）")
    p_tc.add_argument("--consume-artifacts", dest="consume_artifacts", action="store_true",
                      help="把 --after 上游任务登记的产物自动并入本任务读依赖")
    p_tc.add_argument("--inherit-reads", dest="inherit_reads", action="store_true",
                      help="继承 --after 上游任务声明的读依赖文件")

    p_ts = task_sub.add_parser("start", parents=[common], help="开始任务（检查依赖与文件冲突）")
    p_ts.add_argument("--agent", required=True)
    p_ts.add_argument("--task", dest="task_id", required=True)
    p_ts.add_argument("--step", default=None)
    p_ts.add_argument("--next-action", dest="next_action", default=None)
    p_ts.add_argument("--force", action="store_true", help="忽略未满足依赖或手动等待/blocked 限制")
    p_ts.add_argument("--allow-multi", action="store_true", help="允许同一 agent 并发多个 in_progress 任务")

    p_tp = task_sub.add_parser("progress", parents=[common], help="更新进度/步骤/占用文件/依赖")
    p_tp.add_argument("--agent", required=True)
    p_tp.add_argument("--task", dest="task_id", required=True)
    p_tp.add_argument("--progress", type=int, default=None)
    p_tp.add_argument("--step", default=None)
    p_tp.add_argument("--next-action", dest="next_action", default=None)
    p_tp.add_argument("--locked-files", nargs="+", default=None)
    p_tp.add_argument("--write-files", nargs="+", default=None)
    p_tp.add_argument("--read-files", nargs="+", default=None)
    p_tp.add_argument("--related-files", nargs="+", default=None, help="读依赖别名，等同 --read-files")
    p_tp.add_argument("--notes", default=None)
    p_tp.add_argument("--depends-on", nargs="+", default=None)

    for name, help_text in (("wait", "任务转为 waiting"), ("block", "任务转为 blocked")):
        p = task_sub.add_parser(name, parents=[common], help=help_text)
        p.add_argument("--agent", required=True)
        p.add_argument("--task", dest="task_id", required=True)
        p.add_argument("--reason", required=True)
        p.add_argument("--kind", default=None, choices=["manual", "external_input"])

    p_tr = task_sub.add_parser("resume", parents=[common], help="waiting/blocked 恢复为 in_progress")
    p_tr.add_argument("--agent", required=True)
    p_tr.add_argument("--task", dest="task_id", required=True)
    p_tr.add_argument("--force", action="store_true", help="忽略未满足依赖")
    p_tr.add_argument("--allow-multi", action="store_true", help="允许同一 agent 并发多个 in_progress 任务")

    p_tdone = task_sub.add_parser("complete", parents=[common], help="完成任务")
    p_tdone.add_argument("--agent", required=True)
    p_tdone.add_argument("--task", dest="task_id", required=True)
    p_tdone.add_argument("--result", default=None)
    p_tdone.add_argument("--notify", nargs="+", default=None, help="完成后通知指定 agent")
    p_tdone.add_argument("--unblock", nargs="+", default=None, help="显式解除依赖本任务的 waiting/blocked 任务")
    p_tdone.add_argument("--artifacts", nargs="+", default=None, help="本次产出文件路径（登记并校验存在性）")
    p_tdone.add_argument("--handoff", action="store_true", help="生成 Markdown 交接文件（产物/漂移/下游/警告）")

    p_tf = task_sub.add_parser("fail", parents=[common], help="标记任务失败")
    p_tf.add_argument("--agent", required=True)
    p_tf.add_argument("--task", dest="task_id", required=True)
    p_tf.add_argument("--reason", required=True)
    p_tf.add_argument("--error", default=None)

    p_tcancel = task_sub.add_parser("cancel", parents=[common], help="取消任务")
    p_tcancel.add_argument("--agent", required=True)
    p_tcancel.add_argument("--task", dest="task_id", required=True)
    p_tcancel.add_argument("--reason", required=True)

    p_tclaim = task_sub.add_parser("claim", parents=[common], help="认领无主任务")
    p_tclaim.add_argument("--agent", required=True)
    p_tclaim.add_argument("--task", dest="task_id", required=True)

    p_tassign = task_sub.add_parser("assign", parents=[common], help="转移任务给另一个 agent")
    p_tassign.add_argument("--agent", required=True)
    p_tassign.add_argument("--task", dest="task_id", required=True)
    p_tassign.add_argument("--to", dest="to_agent", required=True)
    p_tassign.add_argument("--reason", default=None)
    p_tassign.add_argument("--force", action="store_true")

    p_tsteal = task_sub.add_parser("steal", parents=[common], help="接管心跳超时/离线者的 in_progress 任务")
    p_tsteal.add_argument("--agent", required=True)
    p_tsteal.add_argument("--task", dest="task_id", required=True)
    p_tsteal.add_argument("--reason", required=True)
    p_tsteal.add_argument("--force", action="store_true", help="即使 owner 仍在线也强制接管")

    p_tlist = task_sub.add_parser("list", parents=[common], help="列出任务")
    p_tlist.add_argument("--status", default=None)
    p_tlist.add_argument("--owner", default=None)
    p_tshow = task_sub.add_parser("show", parents=[common], help="查看任务详情（始终输出 JSON）")
    p_tshow.add_argument("--task", dest="task_id", required=True)
    p_tshow.add_argument("--include-archive", action="store_true", help="任务板中不存在时查找 archive/")

    p_treopen = task_sub.add_parser("reopen", parents=[common], help="把已结束任务重开为 pending")
    p_treopen.add_argument("--agent", required=True)
    p_treopen.add_argument("--task", dest="task_id", required=True)
    p_treopen.add_argument("--reason", default=None)

    p_tawait = task_sub.add_parser("await", parents=[common], help="阻塞等待任务可启动（依赖满足且无冲突；超时退出码 5）")
    p_tawait.add_argument("--agent", required=True)
    p_tawait.add_argument("--task", dest="task_id", required=True)
    p_tawait.add_argument("--timeout", type=float, default=300.0)
    p_tawait.add_argument("--interval", type=float, default=1.0)

    p_tnext = task_sub.add_parser("next", parents=[common], help="聚合计算当前 agent 最应该执行的下一步（只读建议）")
    p_tnext.add_argument("--agent", required=True)
    p_tnext.add_argument("--limit", type=int, default=10, help="候选任务最多返回条数（默认 10）")
    p_tnext.add_argument("--include-blocked", action="store_true", help="把等待人工/外部输入的任务也作为优先建议")

    p_trec = task_sub.add_parser("recover", parents=[common], help="给出僵尸任务/离线占用的恢复建议（只读，不自动接管）")
    p_trec.add_argument("--agent", required=True, help="查看建议的 agent（接管命令中作为操作者）")
    p_trec.add_argument("--task", dest="task_id", default=None, help="只检查指定任务")
    p_trec.add_argument("--stale-after", dest="stale_after", type=float, default=None, help="无文件活动多少秒视为可确认停滞（默认用心跳超时）")

    p_twn = task_sub.add_parser("wait-next", parents=[common], help="阻塞等待下一个可行动事件（依赖解除/冲突释放/新消息；超时退出码 5）")
    p_twn.add_argument("--agent", required=True)
    p_twn.add_argument("--timeout", type=float, default=300.0)
    p_twn.add_argument("--interval", type=float, default=1.0)

    p_msg = sub.add_parser("message", help="消息信箱")
    msg_sub = p_msg.add_subparsers(dest="message_command", required=True)
    p_ms = msg_sub.add_parser("send", parents=[common], help="发送消息到对方 inbox")
    p_ms.add_argument("--from", dest="sender", required=True)
    p_ms.add_argument("--to", dest="recipient", required=True)
    p_ms.add_argument("--subject", required=True)
    p_ms.add_argument("--content", required=True)
    p_ms.add_argument("--type", dest="mtype", default="notice")
    p_ms.add_argument("--task", dest="task_id", default=None)
    p_ms.add_argument("--request-id", dest="request_id", default=None, help="幂等键")
    p_ms.add_argument("--allow-unregistered", action="store_true", help="允许发给未注册收件人（仅特殊场景）")
    p_ml = msg_sub.add_parser("list", parents=[common], help="列出消息")
    p_ml.add_argument("--agent", required=True)
    p_ml.add_argument("--all", dest="include_read", action="store_true")
    p_mr = msg_sub.add_parser("read", parents=[common], help="读取并归档消息")
    p_mr.add_argument("--agent", required=True)
    p_mr.add_argument("--message", dest="message_id", required=True)
    p_mw = msg_sub.add_parser("wait", parents=[common], help="阻塞等待未读消息（超时退出码 5）")
    p_mw.add_argument("--agent", required=True)
    p_mw.add_argument("--timeout", type=float, default=300.0)
    p_mw.add_argument("--from", dest="sender_filter", default=None)
    p_mw.add_argument("--interval", type=float, default=1.0)
    p_mst = msg_sub.add_parser("status", parents=[common], help="查询某收件箱中消息的投递/已读/归档状态")
    p_mst.add_argument("--agent", required=True, help="收件人 agent")
    p_mst.add_argument("--message", dest="message_id", required=True)

    sub.add_parser("status", parents=[common], help="查看协作总览")

    p_inbox = sub.add_parser("inbox", parents=[common], help="聚合未读消息、关联任务与建议动作（不自动标记已读）")
    p_inbox.add_argument("--agent", required=True)
    p_inbox.add_argument("--all", dest="include_read", action="store_true", help="包含已读消息")
    p_inbox.add_argument("--task", dest="task_id", default=None, help="只看关联指定任务的消息")
    p_inbox.add_argument("--limit", type=int, default=20)

    p_lock = sub.add_parser("lock", help="锁查看/清理")
    lock_sub = p_lock.add_subparsers(dest="lock_command", required=True)
    lock_sub.add_parser("list", parents=[common], help="列出锁")
    lock_sub.add_parser("clean", parents=[common], help="清理过期锁")

    sub.add_parser("sync", parents=[common], help="根据 task-board.json 重新生成 task-board.md")

    p_arch = sub.add_parser("archive", parents=[common], help="归档已结束任务；--list/--task 读取归档")
    arch_group = p_arch.add_mutually_exclusive_group(required=True)
    arch_group.add_argument("--before", default=None, help="截止日期 YYYY-MM-DD（严格早于该日 00:00，不含当日）")
    arch_group.add_argument("--list", dest="list_archive", action="store_true", help="列出归档任务")
    arch_group.add_argument("--task", dest="archive_task_id", default=None, help="按任务 ID 查询归档")
    p_arch.add_argument("--quarter", default=None, help="配合 --list 过滤，如 2026-Q4")
    p_arch.add_argument("--agent", default=None, help="执行归档的已注册 agent（--before 时必填）")

    p_prune = sub.add_parser("prune", parents=[common], help="清理旧日志/归档旧消息/裁剪 errors")
    p_prune.add_argument("--agent", required=True, help="执行维护的已注册 agent")
    p_prune.add_argument("--logs-days", type=int, default=None)
    p_prune.add_argument("--inbox-days", type=int, default=None)
    p_prune.add_argument("--errors-max", type=int, default=None)

    p_board = sub.add_parser("board", help="自动生成可读看板文件")
    board_sub = p_board.add_subparsers(dest="board_command", required=True)
    p_br = board_sub.add_parser("render", parents=[common], help="汇总 agent/任务/阻塞/锁/最近完成，写入 BOARD.md")
    p_br.add_argument("--output", default=None, help="输出路径（默认协作目录上级工作区 BOARD.md）")

    p_sess = sub.add_parser("session", help="会话收尾")
    sess_sub = p_sess.add_subparsers(dest="session_command", required=True)
    p_sc = sess_sub.add_parser("close", parents=[common], help="结束当前会话：有 in_progress 时默认拒绝，--force 转 offline 释放")
    p_sc.add_argument("--agent", required=True)
    p_sc.add_argument("--force", action="store_true", help="允许存在 in_progress 任务并转 waiting(owner_offline)")
    p_sc.add_argument("--handoff", action="store_true", help="生成会话交接 Markdown")
    p_sc.add_argument("--reason", default=None)

    p_maint = sub.add_parser("maintenance", help="维护自动化（默认预览，不改动）")
    maint_sub = p_maint.add_subparsers(dest="maintenance_command", required=True)
    p_ma = maint_sub.add_parser("auto", parents=[common], help="汇总过期锁/可归档任务/旧日志旧消息；默认 dry-run")
    p_ma.add_argument("--agent", default=None, help="实际执行（--execute）时必填")
    p_ma.add_argument("--execute", action="store_true", help="真正执行 lock clean/archive/prune（默认仅预览）")
    p_ma.add_argument("--archive-before", dest="archive_before", default=None, help="归档严格早于该日期的已结束任务 YYYY-MM-DD")
    p_ma.add_argument("--logs-days", dest="logs_days", type=int, default=30)
    p_ma.add_argument("--inbox-days", dest="inbox_days", type=int, default=30)
    p_ma.add_argument("--errors-max", dest="errors_max", type=int, default=50)
    p_ma.add_argument("--snapshot-days", dest="snapshot_days", type=int, default=90, help="仅统计报告，不自动删除快照")

    p_ev = sub.add_parser("events", help="查看结构化事件时间线（只读）")
    ev_sub = p_ev.add_subparsers(dest="events_command", required=True)
    p_el = ev_sub.add_parser("list", parents=[common], help="列出最近事件")
    p_el.add_argument("--limit", type=int, default=100)
    p_el.add_argument("--type", dest="event_type", default=None)

    p_bc = sub.add_parser("broadcast", parents=[common], help="向所有其他已注册 agent 广播消息")
    p_bc.add_argument("--agent", required=True)
    p_bc.add_argument("--subject", required=True)
    p_bc.add_argument("--content", required=True)
    p_bc.add_argument("--type", dest="mtype", default="notice")
    p_bc.add_argument("--task", dest="task_id", default=None)

    p_ob = sub.add_parser("onboard", parents=[common], help="输出某个 agent 的接入摘要（任务/占用/未读消息）")
    p_ob.add_argument("--agent", required=True)
    p_ob.add_argument("--name", default=None, help="配合 --auto-register：首次注册时的显示名")
    p_ob.add_argument("--auto-register", action="store_true", help="agent 不存在时自动完成首次注册（仅本地单人场景）")

    p_web = sub.add_parser("web", parents=[common], help="启动本地只读+操作 Web 控制台（默认仅绑定 127.0.0.1）")
    p_web.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1；0.0.0.0 会暴露到局域网）")
    p_web.add_argument("--port", type=int, default=8765, help="端口（默认 8765；0 表示随机端口）")
    p_web.add_argument("--no-open", action="store_true", help="不自动打开浏览器")

    sub.add_parser("doctor", parents=[common], help="检查环境与协作目录健康状态")
    sub.add_parser("selftest", parents=[common], help="在临时目录运行内置自检")
    return parser

def default_root() -> Path:
    env = os.environ.get("AI_COLLAB_DIR")
    if env:
        return Path(env)
    cwd_candidate = Path.cwd() / BOARD_DIR_NAME
    if (cwd_candidate / "task-board.json").exists():
        return cwd_candidate
    script_candidate = package_parent_dir() / BOARD_DIR_NAME
    if (script_candidate / "task-board.json").exists():
        return script_candidate
    return cwd_candidate


def _is_within(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def warn_if_skill_source_board(root: Path):
    """未显式指定数据目录、却要在技能母版目录内落 board 时提示部署到项目根。"""
    if os.environ.get("AI_COLLAB_DIR"):
        return
    try:
        pkg = package_parent_dir().resolve()
        skill_root = pkg.parent.resolve()
        is_skill_layout = (
            pkg.name.lower() == "scripts"
            and (skill_root / "SKILL.md").exists()
            and (skill_root / "references").is_dir()
        )
        if is_skill_layout and _is_within(root.resolve(), skill_root):
            print(
                "[警告] 协作目录位于技能安装/源码目录内，任务板、日志与凭证会污染技能母版。\n"
                "       建议把 collab.py 与 collab_lib/ 复制到目标项目根，改运行项目内副本；\n"
                "       或用 --dir <独立数据目录> / AI_COLLAB_DIR 指定位置。详见 SKILL.md「部署到项目根」。",
                file=sys.stderr,
            )
    except OSError:
        pass

def _setup_stdio():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass

def _emit_json(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))

def _actor_of(args):
    return getattr(args, "agent", None) or getattr(args, "sender", None)

def _needs_auth(args) -> bool:
    cmd = args.command
    if cmd in ("status", "sync", "lock", "doctor", "selftest", "onboard", "init", "inbox", "board", "events", "web"):
        return False
    if cmd == "task" and args.task_command in ("list", "show", "next", "recover"):
        return False
    if cmd == "message" and args.message_command in ("list", "status"):
        return False
    if cmd == "agent" and args.agent_command in ("show", "list"):
        return False
    if cmd == "archive":
        return getattr(args, "before", None) is not None
    return True

def cmd_dispatch(args, collab: Collab) -> int:
    cmd = args.command
    as_json = bool(getattr(args, "json", False) or getattr(args, "json_global", False))
    args.json = as_json
    if cmd == "init":
        result = collab.init(
            agent=args.agent, display_name=args.name, force_new=args.force_new,
            reset_token=args.reset_token, token=getattr(args, "token", None),
        )
        if as_json:
            _emit_json(result)
            return 0
        print(f"协作目录已初始化: {result['root']}")
        if "agent" in result:
            a = result["agent"]
            print(f"agent 已就绪: {a['agent_id']} (session_id={a['session_id']})")
            if result.get("offline"):
                print("该 agent 处于 offline：init 不刷新心跳、不恢复在线；恢复请执行 agent heartbeat")
            if result.get("token"):
                print(f"身份凭证已生成（仅本次显示）: token={result['token']}")
                print(f"凭证文件: {collab.credential_path(a['agent_id'])}")
        elif not args.agent:
            print("未注册 agent；可运行: python collab.py init --agent agent-A --name 任务A")
        return 0

    if cmd == "agent":
        if args.agent_command == "list":
            res = collab.agent_list(status_filter=args.status)
            if as_json:
                _emit_json(res)
            else:
                s = res["summary"]
                print(f"agents: 共 {s['total']} | 在线 {s['online']} | 离线 {s['offline']} | 忙碌 {s['busy']}")
                for a in res["agents"]:
                    flag = "在线" if a["alive"] else "离线/超时"
                    task = a["current_task_id"] or (a["in_progress_tasks"][0] if a["in_progress_tasks"] else "-")
                    print(
                        f"  {a['agent_id']} [{a['status']}/{flag}] task={task} "
                        f"unread={a['unread_messages']} hb_age={a['heartbeat_age_seconds']}s"
                    )
            return 0
        if args.agent_command == "remove":
            res = collab.agent_remove(args.agent, args.target, force=args.force, reason=args.reason)
            if as_json:
                _emit_json(res)
            else:
                print(f"已移除 agent {res['removed']}（凭证删除={res['credential_removed']}，释放任务={res['released_tasks'] or '无'}）")
            return 0
        if args.agent_command == "heartbeat":
            data = collab.agent_heartbeat(args.agent, status=args.status, step=args.step, task_id=args.task_id, files=args.files, next_action=args.next_action)
            if as_json:
                _emit_json(data)
            else:
                print(f"心跳已更新: {data['agent_id']} @ {data['last_heartbeat_at']}")
                if data.get("offlined_tasks"):
                    print(f"已释放 in_progress 任务（转 waiting/owner_offline）: {', '.join(data['offlined_tasks'])}")
            return 0
        _emit_json(collab.load_agent(args.agent))
        return 0

    if cmd == "task":
        tc = args.task_command
        if tc == "create":
            task = collab.create_flow(
                args.agent, title=args.title, description=args.description, priority=args.priority,
                related_files=args.related_files, locked_files=args.locked_files,
                write_files=args.write_files, read_files=args.read_files, notes=args.notes,
                next_action=args.next_action, task_id=args.task_id, depends_on=args.depends_on,
                owner=args.owner, unassigned=args.unassigned, request_id=args.request_id,
                after=getattr(args, "after", None),
                consume_artifacts=getattr(args, "consume_artifacts", False),
                inherit_reads=getattr(args, "inherit_reads", False),
            )
            inherited = task.pop("inherited", None)
            idem = bool(task.get("_idempotent", False))
            archived = bool(task.get("_archived", False))
            if args.start and task.get("status") in ("pending", "waiting"):
                # 创建后立即尝试 start；若失败由启动检查持久化 waiting 并返回 3/5
                task = collab.task_start(args.agent, task["task_id"])
                if task.get("status") == "in_progress":
                    try:
                        collab.create_start_snapshot(task, trigger="start")
                    except Exception:
                        pass
            if not as_json:
                task.pop("_idempotent", None)
                task.pop("_archived", None)
            if as_json:
                if inherited is not None:
                    task["inherited"] = inherited
                _emit_json(task)
            else:
                suffix = "（已归档幂等命中）" if archived else ""
                print(f"{'已存在（幂等命中）' if idem else '已创建'}任务 {task['task_id']}: {task['title']}{suffix}")
                if inherited and (inherited.get("added_read_files") or inherited.get("missing_artifacts")):
                    if inherited["added_read_files"]:
                        print(f"  继承读依赖: {', '.join(inherited['added_read_files'])}")
                    for p in inherited.get("missing_artifacts") or []:
                        print(f"  [警告] 上游登记产物当前不存在: {p}")
                if args.start and task.get("status") == "in_progress":
                    print(f"任务 {task['task_id']} 已开始（in_progress）")
            return 0
        if tc == "claim":
            task = collab.task_claim(args.agent, args.task_id)
            if as_json:
                _emit_json(task)
            else:
                print(f"任务 {task['task_id']} 已由 {args.agent} 认领")
            return 0
        if tc == "assign":
            task = collab.task_assign(args.agent, args.task_id, args.to_agent, reason=args.reason, force=args.force)
            if as_json:
                _emit_json(task)
            else:
                print(f"任务 {task['task_id']} 已转移给 {args.to_agent}")
            return 0
        if tc == "steal":
            task = collab.task_steal(args.agent, args.task_id, args.reason, force=args.force)
            if as_json:
                _emit_json(task)
            else:
                print(f"任务 {task['task_id']} 已接管并置为 waiting(stolen)")
            return 0
        if tc == "start":
            task = collab.task_start(
                args.agent, args.task_id, step=args.step, next_action=args.next_action,
                force=args.force, allow_multi=getattr(args, "allow_multi", False),
            )
            if task.get("status") == "in_progress":
                try:
                    collab.create_start_snapshot(task, trigger="start")
                except Exception:
                    pass
            if as_json:
                _emit_json(task)
            else:
                print(f"任务 {task['task_id']} 已开始（in_progress）")
            return 0
        if tc == "progress":
            task = collab.task_progress(
                args.agent, args.task_id, progress=args.progress, step=args.step,
                next_action=args.next_action, locked_files=args.locked_files,
                write_files=args.write_files, read_files=args.read_files,
                related_files=args.related_files,
                notes=args.notes, depends_on=args.depends_on,
            )
            if as_json:
                _emit_json(task)
            else:
                print(f"任务 {task['task_id']} 已更新: progress={task.get('progress')}% step={task.get('current_step')}")
            return 0
        if tc in ("wait", "block"):
            task = collab._task_set_wait_or_block(args.agent, args.task_id, "waiting" if tc == "wait" else "blocked", args.reason, kind=args.kind)
            if as_json:
                _emit_json(task)
            else:
                print(f"任务 {task['task_id']} 已转为 {task['status']}（wait_kind={task.get('wait_kind')}）")
            return 0
        if tc == "resume":
            task = collab.task_resume(
                args.agent, args.task_id, force=args.force,
                allow_multi=getattr(args, "allow_multi", False),
            )
            if task.get("status") == "in_progress":
                try:
                    collab.create_start_snapshot(task, trigger="resume")
                except Exception:
                    pass
            if as_json:
                _emit_json(task)
            else:
                print(f"任务 {task['task_id']} 已恢复为 in_progress")
            return 0
        if tc == "complete":
            task = collab.complete_flow(
                args.agent, args.task_id, result=args.result, notify=args.notify,
                unblock=args.unblock, artifacts=getattr(args, "artifacts", None),
                handoff=bool(getattr(args, "handoff", False)),
            )
            released = task.pop("_released", [])
            if as_json:
                _emit_json(task)
            else:
                warnings = task.pop("completion_warnings", []) or []
                drift = task.pop("declaration_drift", None)
                handoff_file = task.pop("handoff_file", None)
                print(f"任务 {task['task_id']} 已完成（completed）")
                if released:
                    print(f"已解除依赖等待并置为 pending: {', '.join(released)}")
                if drift and drift.get("missing_artifacts"):
                    print(f"[警告] 登记产物不存在: {', '.join(drift['missing_artifacts'])}")
                for w in warnings:
                    print(f"[警告] {w}")
                if handoff_file:
                    print(f"交接文件: {handoff_file}")
            return 0
        if tc == "fail":
            task = collab.task_fail(args.agent, args.task_id, args.reason, error=args.error)
            if as_json:
                _emit_json(task)
            else:
                print(f"任务 {task['task_id']} 已标记失败（failed）")
            return 0
        if tc == "cancel":
            task = collab.task_cancel(args.agent, args.task_id, args.reason)
            if as_json:
                _emit_json(task)
            else:
                print(f"任务 {task['task_id']} 已取消（cancelled）")
            return 0
        if tc == "list":
            tasks = collab.task_list(status=args.status, owner=args.owner)
            if as_json:
                _emit_json(tasks)
            elif not tasks:
                print("（无任务）")
            else:
                for task in tasks:
                    print_task(task)
                    print()
            return 0
        if tc == "reopen":
            task = collab.task_reopen(args.agent, args.task_id, reason=args.reason)
            if as_json:
                _emit_json(task)
            else:
                print(f"任务 {task['task_id']} 已重开为 pending")
            return 0
        if tc == "await":
            task = collab.task_await(
                args.agent, args.task_id, timeout=args.timeout, interval=args.interval,
            )
            if as_json:
                _emit_json(task)
            else:
                print(f"任务 {task['task_id']} 已可启动（依赖满足且无阻塞冲突）；请执行 task start/resume")
            return 0
        if tc == "next":
            res = collab.task_next(args.agent, limit=args.limit, include_blocked=args.include_blocked)
            if as_json:
                _emit_json(res)
            else:
                r = res["recommendation"]
                print(f"建议动作: {r['action']}" + (f" ({r['task_id']})" if r.get("task_id") else "") + f" - {r['reason']}")
                if r.get("command"):
                    print(f"  执行: {r['command']}")
                for w in res["warnings"]:
                    print(f"[警告] {w}")
                if res["candidates"]:
                    print("候选任务:")
                    for t in res["candidates"]:
                        print(f"  {t['task_id']} [{t['status']}/{t.get('wait_kind') or '-'}] {t['action']}: {t['title']}")
            return 0
        if tc == "recover":
            res = collab.recover_suggestions(agent=args.agent, task_id=args.task_id, stale_after=args.stale_after)
            if as_json:
                _emit_json(res)
            else:
                if not res["recoveries"]:
                    print("没有处于 in_progress 的待恢复任务")
                for item in res["recoveries"]:
                    print(
                        f"{item['task_id']} owner={item['owner']} -> {item['recommendation']} ({item['reason']})"
                    )
                    print(f"  风险: {item['risk']}")
                    if item.get("required_command"):
                        print(f"  确认后执行: {item['required_command']}")
                for lock in res["expired_locks"]:
                    print(f"[过期锁] {lock['name']}.lock holder={lock.get('holder')}（可执行 lock clean）")
            return 0
        if tc == "wait-next":
            res = collab.wait_next(args.agent, timeout=args.timeout, interval=args.interval)
            if as_json:
                _emit_json(res)
            else:
                print(f"唤醒原因: {res['woke_up_reason']} action={res.get('action')} task={res.get('task_id') or '-'}")
                if res.get("command"):
                    print(f"  执行: {res['command']}")
            return 0
        if tc == "show":
            board = collab.read_board()
            task = collab.find_task(board, args.task_id, required=False)
            if task is None and args.include_archive:
                task = collab.find_archived_task(args.task_id)
                if task is not None:
                    task["_archived"] = True
            if task is None:
                raise ProtocolError(f"任务不存在: {args.task_id}" + ("（archive 中也未找到）" if args.include_archive else "；可加 --include-archive 查找归档"))
            _emit_json(task)
            return 0

    if cmd == "message":
        mc = args.message_command
        if mc == "send":
            msg = collab.message_send(
                args.sender, args.recipient, subject=args.subject, content=args.content,
                mtype=args.mtype, related_task_id=args.task_id, request_id=args.request_id,
                allow_unregistered=args.allow_unregistered,
            )
            idem = bool(msg.get("_idempotent", False))
            archived = bool(msg.get("_archived", False))
            if not as_json:
                msg.pop("_idempotent", None)
                msg.pop("_archived", None)
            if as_json:
                _emit_json(msg)
            else:
                suffix = "（已归档幂等命中）" if archived else ""
                print(f"{'已存在（幂等命中）' if idem else '已发送'}消息 {msg['message_id']} -> {msg['to']}{suffix}")
            return 0
        if mc == "status":
            st = collab.message_status(args.agent, args.message_id)
            if as_json:
                _emit_json(st)
            else:
                print(
                    f"{st['message_id']} location={st['location']} status={st['status']} "
                    f"from={st.get('from')} to={st.get('to')} read_at={st.get('read_at') or '-'}"
                )
            return 0
        if mc == "list":
            messages = collab.message_list(args.agent, include_read=args.include_read)
            if as_json:
                _emit_json(messages)
            elif not messages:
                print("（无消息）")
            else:
                for m in messages:
                    print(
                        f"{m.get('message_id')} [{m.get('status')}] {m.get('created_at')} "
                        f"from={m.get('from')} type={m.get('type')} task={m.get('related_task_id') or '-'}\n"
                        f"  主题: {m.get('subject')}\n  内容: {m.get('content')}"
                    )
            return 0
        if mc == "read":
            msg = collab.message_read(args.agent, args.message_id)
            if as_json:
                _emit_json(msg)
            else:
                print(
                    f"{msg['message_id']} [{msg['status']}] from={msg['from']} "
                    f"type={msg['type']} task={msg.get('related_task_id') or '-'}\n"
                    f"主题: {msg['subject']}\n内容: {msg['content']}"
                )
            return 0
        if mc == "wait":
            messages = collab.message_wait(args.agent, timeout=args.timeout, sender_filter=args.sender_filter, interval=args.interval)
            if as_json:
                _emit_json(messages)
            else:
                for m in messages:
                    print(f"{m.get('message_id')} [{m.get('status')}] from={m.get('from')} type={m.get('type')} subject={m.get('subject')}")
            return 0

    if cmd == "inbox":
        res = collab.inbox_summary(
            args.agent, include_read=args.include_read,
            task_id=args.task_id, limit=args.limit,
        )
        if as_json:
            _emit_json(res)
        else:
            print(f"inbox: 未读 {res['unread_count']}，返回 {len(res['messages'])} 条")
            for m in res["messages"]:
                task = f" task={m['task_id']}" if m.get("task_id") else ""
                print(f"  {m['message_id']} from={m['from']} type={m['type']}{task} -> {m['suggested_action']}")
                print(f"    {m['subject']}")
                print(f"    读: {m['commands'][0]}")
            if not res["messages"]:
                print("（无消息）")
        return 0

    if cmd == "status":
        if as_json:
            _emit_json(collab.status_data())
        else:
            print_status(collab)
        return 0

    if cmd == "lock":
        if args.lock_command == "list":
            locks = collab.scan_locks()
            if as_json:
                _emit_json(locks)
            elif not locks:
                print("（无锁）")
            else:
                for lock in locks:
                    holder = lock.get("holder") or {}
                    print(
                        f"{lock['name']}.lock holder={holder.get('agent_id')} lock_id={holder.get('lock_id')} "
                        f"expires_at={holder.get('expires_at')} expired={'yes' if lock['expired'] else 'no'} purpose={holder.get('purpose')}"
                    )
            return 0
        res = collab.lock_clean()
        if as_json:
            _emit_json(res)
        else:
            if not res["cleaned"] and not res["failed"]:
                print("没有过期锁需要清理")
            for item in res["cleaned"]:
                print(f"已清理过期锁 {item['name']}.lock (原持有者={item['old_owner']} lock_id={item['old_lock_id']})")
            for item in res["failed"]:
                print(f"清理失败 {item['name']}.lock (原持有者={item['old_owner']} lock_id={item['old_lock_id']})，锁仍存在", file=sys.stderr)
        return 4 if res["failed"] else 0

    if cmd == "sync":
        collab.sync()
        if as_json:
            _emit_json({"synced": True})
        else:
            print("已重新生成 task-board.md")
        return 0

    if cmd == "archive":
        if args.list_archive:
            res = collab.archive_list(quarter=args.quarter)
            if as_json:
                _emit_json(res)
            else:
                if not res["tasks"]:
                    print("（归档中无任务）")
                for t in res["tasks"]:
                    print(f"{t['task_id']} [{t['status']}] {t['title']} owner={t['owner']} finished={t['finished_at']} file={t['archive_file']}")
            return 0
        if args.archive_task_id:
            task = collab.find_archived_task(args.archive_task_id)
            if task is None:
                raise ProtocolError(f"归档中未找到任务: {args.archive_task_id}")
            task["_archived"] = True
            _emit_json(task)
            return 0
        if not args.agent:
            raise ProtocolError("archive --before 需要 --agent <已注册 agent>")
        res = collab.archive(args.before, agent=args.agent)
        if as_json:
            _emit_json(res)
        else:
            print(f"已归档 {res['archived']} 条任务（before={res['before']}）")
            for f in res["files"]:
                print(f"  -> {f}")
        return 0

    if cmd == "prune":
        res = collab.prune(
            logs_days=args.logs_days, inbox_days=args.inbox_days,
            errors_max=args.errors_max, agent=args.agent,
        )
        if as_json:
            _emit_json(res)
        else:
            print(f"prune 完成: 归档日志 {len(res['logs_moved'])} 个, 归档消息 {len(res['inbox_moved'])} 条, 裁剪 errors: {res['errors_trimmed'] or '无'}")
        return 0

    if cmd == "broadcast":
        res = collab.broadcast(
            args.agent, args.subject, args.content, mtype=args.mtype, task_id=args.task_id,
        )
        if as_json:
            _emit_json(res)
        else:
            print(f"广播给 {len(res['sent'])} 个 agent: " + ", ".join(f"{x['to']}={x['message_id']}" for x in res["sent"]))
            for f in res["failed"]:
                print(f"[警告] 发送给 {f['to']} 失败: {f['error']}", file=sys.stderr)
        return 0

    if cmd == "onboard":
        if getattr(args, "auto_register", False):
            res = collab.onboard_auto(args.agent, name=getattr(args, "name", None))
        else:
            res = collab.onboard(args.agent)
        if as_json:
            _emit_json(res)
        else:
            if res.get("created"):
                print(f"已自动注册新 agent: {args.agent}")
                if res.get("token"):
                    print(f"身份凭证已生成（仅本次显示）: token={res['token']}")
            a = res["agent"]
            print(f"=== onboard: {a['agent_id']} ({a['display_name']}) ===")
            print(f"状态: {a['status']} | alive={a['alive']} | 当前任务={a['current_task_id'] or '-'} | 心跳={a['last_heartbeat_at']}")
            print(f"我的未结束任务 ({len(res['open_tasks'])}):")
            for t in res["open_tasks"]:
                print(f"  {t['task_id']} [{t['status']}/{t.get('wait_kind') or '-'}] {t['title']} progress={t.get('progress')}% step={t.get('current_step') or '-'}")
            print(f"进行中占用 ({len(res['in_progress_tasks'])}):")
            for t in res["in_progress_tasks"]:
                print(f"  {t['task_id']} owner={t['owner']} 写={','.join(t['locked_files']) or '-'} 读={','.join(t['read_files']) or '-'}")
            print(f"未读消息 ({len(res['unread_messages'])}):")
            for m in res["unread_messages"]:
                print(f"  {m['message_id']} from={m['from']} type={m['type']} subject={m['subject']}")
            for w in res["warnings"]:
                print(f"[警告] {w}")
        return 0

    if cmd == "board":
        if args.board_command == "render":
            res = collab.board_render(output=getattr(args, "output", None))
            if as_json:
                _emit_json(res)
            else:
                print(
                    f"看板已生成: {res['board_file']}（agents={res['agents']} "
                    f"active={res['active_tasks']} blocked={res['blocked']} expired_locks={res['expired_locks']}）"
                )
        return 0

    if cmd == "session":
        if args.session_command == "close":
            res = collab.session_close(
                args.agent, force=args.force, handoff=args.handoff, reason=args.reason,
            )
            if as_json:
                _emit_json(res)
            else:
                print(f"会话已收尾: {res['agent_id']} offline={res['offline']} forced={res['forced']}")
                if res.get("released_tasks"):
                    print(f"转 waiting(owner_offline): {', '.join(res['released_tasks'])}")
                if res.get("handoff_file"):
                    print(f"交接文件: {res['handoff_file']}")
                for w in res.get("warnings") or []:
                    print(f"[提示] {w}")
        return 0

    if cmd == "maintenance":
        if args.maintenance_command == "auto":
            res = collab.maintenance_auto(
                agent=getattr(args, "agent", None), dry_run=not args.execute,
                archive_before=getattr(args, "archive_before", None),
                logs_days=args.logs_days, inbox_days=args.inbox_days,
                errors_max=args.errors_max, snapshot_days=args.snapshot_days,
            )
            if as_json:
                _emit_json(res)
            else:
                mode = "预览（未改动）" if res["dry_run"] else "已执行"
                print(f"maintenance auto [{mode}]")
                c = res.get("counts", {})
                print(
                    f"  过期锁={c.get('expired_locks', 0)} 可归档={c.get('archive_candidates', 0)} "
                    f"旧日志={c.get('old_log_files', 0)} 旧已读消息={c.get('old_read_messages', 0)} "
                    f"旧快照(仅报告)={c.get('old_snapshot_dirs_report_only', 0)}"
                )
                if res["dry_run"]:
                    print("  确认执行: maintenance auto --execute --agent <id> [--archive-before YYYY-MM-DD]")
                else:
                    for op, detail in (res.get("results") or {}).items():
                        print(f"  已执行 {op}: {json.dumps(detail, ensure_ascii=False)[:300]}")
        return 0

    if cmd == "events":
        if args.events_command == "list":
            res = collab.events_list(limit=args.limit, event_type=getattr(args, "event_type", None))
            if as_json:
                _emit_json(res)
            else:
                if not res["events"]:
                    print("（暂无事件）")
                for ev in res["events"]:
                    print(
                        f"{ev['timestamp']} {ev['event_type']} "
                        f"agent={ev.get('agent_id') or '-'} task={ev.get('task_id') or '-'}"
                    )
        return 0

    if cmd == "web":
        from .webapp import serve
        serve(collab, host=args.host, port=args.port, open_browser=not args.no_open)
        return 0

    if cmd == "doctor":
        res = collab.doctor()
        if as_json:
            _emit_json(res)
        else:
            print(f"doctor: {'OK' if res['ok'] else 'FAILED'}")
            print(f"目录: {res['details'].get('root')} | Python {res['details'].get('python')}")
            for x in res["issues"]:
                print(f"[错误] {x}")
            for x in res["warnings"]:
                print(f"[警告] {x}")
            if res["ok"] and not res["warnings"]:
                print("未发现问题")
        return 0 if res["ok"] else 1

    if cmd == "selftest":
        res = run_selftest()
        if as_json:
            _emit_json(res)
        else:
            for r in res["results"]:
                print(f"[{'PASS' if r['passed'] else 'FAIL'}] {r['name']}" + (f" - {r['detail']}" if r["detail"] else ""))
            print(f"selftest: {res['passed']}/{res['total']} passed")
        return 0 if res["ok"] else 1

    raise ProtocolError(f"未知命令: {cmd}")

def main(argv=None) -> int:
    _setup_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    explicit_dir = args.dir
    root = Path(args.dir) if args.dir else default_root()
    collab = Collab(root)
    try:
        if not explicit_dir:
            cwd_board = (Path.cwd() / BOARD_DIR_NAME).resolve()
            if collab.root != cwd_board:
                print(f"[信息] 使用协作目录: {collab.root}（当前目录: {Path.cwd()}）", file=sys.stderr)
            warn_if_skill_source_board(collab.root)
        if _needs_auth(args):
            actor = _actor_of(args)
            if actor:
                collab.verify_identity(actor, getattr(args, "token", None))
        return cmd_dispatch(args, collab)
    except ProtocolError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return exc.exit_code
    except OSError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130
