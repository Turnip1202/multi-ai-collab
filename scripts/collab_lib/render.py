#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Collab 的人类可读输出。"""

from __future__ import annotations

from .common import *


def print_task(task: dict):
    print(
        f"{task['task_id']} [{task['status']}] {task['title']}\n"
        f"  owner={task.get('owner')} priority={task.get('priority')} "
        f"progress={task.get('progress')}%"
    )
    if task.get("current_step"):
        print(f"  step={task.get('current_step')}")
    if task.get("next_action"):
        print(f"  next={task.get('next_action')}")
    if task.get("wait_kind"):
        print(f"  wait_kind={task.get('wait_kind')}")
    if task.get("blocked_reason"):
        print(f"  blocked={task.get('blocked_reason')}")
    if task.get("result"):
        print(f"  result={task.get('result')}")
    if task.get("locked_files"):
        print(f"  locked_files={','.join(task['locked_files'])}")
    if task.get("read_files"):
        print(f"  read_files={','.join(task['read_files'])}")
    if task.get("depends_on"):
        print(f"  depends_on={','.join(task['depends_on'])}")

def print_status(collab: Collab):
    data = collab.status_data()
    cfg, board = data["config"], data["board"]
    print("=== 协作概览 ===")
    print(f"目录: {data['root']}")
    print(f"时间: {data['collected_at']}")
    print(
        f"参数: lock_ttl={cfg['lock_ttl_seconds']}s lock_wait={cfg['lock_wait_seconds']}s "
        f"heartbeat_timeout={cfg['heartbeat_timeout_seconds']}s "
        f"read_write_conflict={cfg.get('read_write_conflict')} auth_mode={cfg.get('auth_mode')}"
    )
    print(f"\n=== 任务 ({len(board['tasks'])}) ===")
    if not board["tasks"]:
        print("（无）")
    for task in board["tasks"]:
        print_task(task)
        print()
    print("=== AI 状态 ===")
    if not data["agents"]:
        print("（无）")
    for a in data["agents"]:
        age = a.get("heartbeat_age_seconds")
        age_text = f"{age}s 前" if age is not None else "未知"
        health = "离线" if a.get("offline") else ("正常" if a.get("alive") else "疑似离线/超时")
        print(
            f"{a.get('agent_id')}: {a.get('status')} | 心跳 {age_text}({health}) "
            f"| 任务={a.get('current_task_id') or '-'} | 步骤={a.get('current_step') or '-'} "
            f"| 文件={','.join(a.get('current_files') or []) or '-'}"
        )
    print("\n=== 活动文件占用 ===")
    occupied = []
    for task in board["tasks"]:
        if task.get("status") == "in_progress":
            for f in task.get("locked_files") or []:
                occupied.append((f, task.get("owner"), task.get("task_id"), "写"))
            for f in task.get("read_files") or []:
                occupied.append((f, task.get("owner"), task.get("task_id"), "读"))
    if not occupied:
        print("（无）")
    for f, owner, tid, mode in occupied:
        print(f"{f} <- {owner} / {tid}" if mode == "写" else f"[读] {f} <- {owner} / {tid}")
    print("\n=== 锁 ===")
    if not data["locks"]:
        print("（无）")
    for lock in data["locks"]:
        holder = lock.get("holder") or {}
        print(
            f"{lock['name']}.lock: holder={holder.get('agent_id')} lock_id={holder.get('lock_id')} "
            f"purpose={holder.get('purpose')} expired={'yes' if lock['expired'] else 'no'}"
        )
    print("\n=== 未读消息 ===")
    if not data["unread_messages"]:
        print("（无）")
    for agent, count in data["unread_messages"].items():
        if count:
            print(f"{agent}: {count} 条未读")
