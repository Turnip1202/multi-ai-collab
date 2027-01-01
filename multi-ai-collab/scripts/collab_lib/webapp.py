#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""multi-ai-collab 本地 Web 控制台（零第三方依赖）。

安全边界：
- 默认只绑定 127.0.0.1；显式 --host 0.0.0.0 属于用户主动暴露。
- 只读 GET 与 CLI 只读命令一致，不要求 token；所有 POST 写操作都走
  Collab.verify_identity，auth_mode=strict 时必须提供有效 token。
- 写操作只能调用 ACTION_HANDLERS 白名单中的方法，不做 getattr 反射。
- 不开放 archive/prune 实际执行、agent remove、token 重置等高风险动作；
  维护页只提供 dry-run 预览。
- 前端为纯静态单页，不使用外部 CDN，避免把任务数据发往第三方。
"""

from __future__ import annotations

import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

from pathlib import Path

from .common import ProtocolError, WaitTimeoutError, now_iso

_STATIC_DIR = Path(__file__).resolve().parent / "static"

# HTTP 状态映射：沿用 CLI 退出码语义
_EXIT_HTTP = {
    2: 400,   # 参数/校验/鉴权
    3: 409,   # 文件冲突
    4: 423,   # 锁超时
    5: 409,   # 依赖/等待超时
    130: 499,
}


def _as_list(value):
    if value is None or value == "":
        return None
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    if isinstance(value, str):
        # 允许逗号/换行/空白分隔的路径列表
        parts = value.replace("\n", ",").replace(";", ",").split(",")
        out = []
        for part in parts:
            out.extend(part.split())
        return [x.strip() for x in out if x.strip()] or None
    return [str(value)]


def _as_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).lower() in ("1", "true", "yes", "on")


def _require(p: dict, key: str):
    value = p.get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ProtocolError(f"缺少参数: {key}")
    return value


# 每个 handler: (collab, agent, payload) -> JSON 可序列化结果
def _h_task_create(c, a, p):
    return c.create_flow(
        a,
        title=_require(p, "title"),
        description=p.get("description"),
        priority=p.get("priority") or "medium",
        write_files=_as_list(p.get("writeFiles")),
        read_files=_as_list(p.get("readFiles")),
        depends_on=_as_list(p.get("dependsOn")),
        after=_as_list(p.get("after")),
        consume_artifacts=_as_bool(p.get("consumeArtifacts")),
        inherit_reads=_as_bool(p.get("inheritReads")),
        owner=p.get("owner") or None,
        unassigned=_as_bool(p.get("unassigned")),
        request_id=p.get("requestId") or None,
    )


def _h_task_start(c, a, p):
    task = c.task_start(
        a, _require(p, "taskId"),
        step=p.get("step"), next_action=p.get("nextAction"),
        force=_as_bool(p.get("force")), allow_multi=_as_bool(p.get("allowMulti")),
    )
    if task.get("status") == "in_progress":
        try:
            c.create_start_snapshot(task, trigger="start")
        except Exception:
            pass
    return task


def _h_task_resume(c, a, p):
    task = c.task_resume(
        a, _require(p, "taskId"),
        force=_as_bool(p.get("force")), allow_multi=_as_bool(p.get("allowMulti")),
    )
    if task.get("status") == "in_progress":
        try:
            c.create_start_snapshot(task, trigger="resume")
        except Exception:
            pass
    return task


def _h_task_claim(c, a, p):
    return c.task_claim(a, _require(p, "taskId"))


def _h_task_steal(c, a, p):
    return c.task_steal(
        a, _require(p, "taskId"),
        reason=_require(p, "reason"), force=_as_bool(p.get("force")),
    )


def _h_task_assign(c, a, p):
    return c.task_assign(
        a, _require(p, "taskId"), _require(p, "to"),
        reason=p.get("reason"), force=_as_bool(p.get("force")),
    )


def _h_task_complete(c, a, p):
    return c.complete_flow(
        a, _require(p, "taskId"),
        result=p.get("result"),
        notify=_as_list(p.get("notify")),
        unblock=_as_list(p.get("unblock")),
        artifacts=_as_list(p.get("artifacts")),
        handoff=_as_bool(p.get("handoff"), True),
    )


def _h_task_fail(c, a, p):
    return c.task_fail(
        a, _require(p, "taskId"),
        reason=_require(p, "reason"), error=p.get("error"),
    )


def _h_task_cancel(c, a, p):
    return c.task_cancel(a, _require(p, "taskId"), _require(p, "reason"))


def _h_task_wait(c, a, p):
    kind = p.get("kind") or "manual"
    status = "blocked" if p.get("blocked") else "waiting"
    return c._task_set_wait_or_block(
        a, _require(p, "taskId"), status, _require(p, "reason"), kind=kind,
    )


def _h_task_progress(c, a, p):
    progress = p.get("progress")
    if progress is not None and str(progress).strip() != "":
        try:
            progress = int(progress)
        except (TypeError, ValueError):
            raise ProtocolError("progress 必须是 0-100 的整数")
    else:
        progress = None
    return c.task_progress(
        a, _require(p, "taskId"),
        progress=progress,
        step=p.get("step") or None,
        next_action=p.get("nextAction") or None,
        notes=p.get("notes") or None,
        write_files=_as_list(p.get("writeFiles")),
        read_files=_as_list(p.get("readFiles")),
    )


def _h_task_reopen(c, a, p):
    return c.task_reopen(a, _require(p, "taskId"), reason=p.get("reason"))


def _h_agent_heartbeat(c, a, p):
    return c.agent_heartbeat(
        a,
        status=p.get("status") or None,
        step=p.get("step") or None,
        task_id=p.get("taskId") or None,
        files=_as_list(p.get("files")),
        next_action=p.get("nextAction") or None,
    )


def _h_message_send(c, a, p):
    return c.message_send(
        a, _require(p, "to"),
        subject=_require(p, "subject"), content=_require(p, "content"),
        mtype=p.get("type") or "notice",
        related_task_id=p.get("taskId") or None,
    )


def _h_message_read(c, a, p):
    return c.message_read(a, _require(p, "messageId"))


def _h_session_close(c, a, p):
    return c.session_close(
        a, force=_as_bool(p.get("force")),
        handoff=_as_bool(p.get("handoff"), True), reason=p.get("reason"),
    )


def _h_board_render(c, a, p):
    return c.board_render(output=p.get("output") or None)


ACTION_HANDLERS = {
    "task_create": _h_task_create,
    "task_start": _h_task_start,
    "task_resume": _h_task_resume,
    "task_claim": _h_task_claim,
    "task_steal": _h_task_steal,
    "task_assign": _h_task_assign,
    "task_complete": _h_task_complete,
    "task_fail": _h_task_fail,
    "task_cancel": _h_task_cancel,
    "task_wait": _h_task_wait,
    "task_progress": _h_task_progress,
    "task_reopen": _h_task_reopen,
    "agent_heartbeat": _h_agent_heartbeat,
    "message_send": _h_message_send,
    "message_read": _h_message_read,
    "session_close": _h_session_close,
    "board_render": _h_board_render,
}

# 这些动作即使任务不属于当前 agent 也可能有意义，但仍需 token；
# 真正的 owner/状态校验全部在 Collab 方法内部完成。


def build_handler(collab):
    class WebHandler(BaseHTTPRequestHandler):
        server_version = "CollabWeb/1.0"

        def log_message(self, fmt, *args):  # 静默默认访问日志，避免污染 CLI 输出
            return

        # ---------- 工具 ----------
        def _send_json(self, obj, status=200):
            body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, path: Path):
            try:
                body = path.read_bytes()
            except OSError:
                self._send_json({"ok": False, "error": "前端页面文件缺失"}, 500)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            if length > 2 * 1024 * 1024:
                raise ProtocolError("请求体过大（上限 2MB）")
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ProtocolError("请求体必须是合法 JSON")
            if not isinstance(data, dict):
                raise ProtocolError("请求体必须是 JSON 对象")
            return data

        # ---------- GET ----------
        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            try:
                if path in ("/", "/index.html"):
                    self._send_html(_STATIC_DIR / "index.html")
                    return
                if path == "/api/overview":
                    data = collab.status_data()
                    data["server_time"] = now_iso()
                    self._send_json({"ok": True, "data": data})
                    return
                if path == "/api/inbox":
                    agent = (query.get("agent") or [""])[0]
                    if not agent:
                        raise ProtocolError("缺少 agent")
                    data = collab.inbox_summary(
                        agent,
                        include_read=_as_bool((query.get("all") or ["false"])[0]),
                        limit=int((query.get("limit") or ["50"])[0]),
                    )
                    self._send_json({"ok": True, "data": data})
                    return
                if path == "/api/events":
                    limit = int((query.get("limit") or ["100"])[0])
                    etype = (query.get("type") or [None])[0]
                    data = collab.events_list(limit=limit, event_type=etype)
                    self._send_json({"ok": True, "data": data})
                    return
                if path == "/api/maintenance-plan":
                    data = collab.maintenance_auto(dry_run=True)
                    self._send_json({"ok": True, "data": data})
                    return
                self._send_json({"ok": False, "error": "not found"}, 404)
            except ProtocolError as exc:
                self._send_json({"ok": False, "error": str(exc), "exit_code": exc.exit_code},
                                _EXIT_HTTP.get(exc.exit_code, 400))
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)

        # ---------- POST ----------
        def do_POST(self):
            parsed = urlparse(self.path)
            if parsed.path != "/api/action":
                self._send_json({"ok": False, "error": "not found"}, 404)
                return
            try:
                ctype = self.headers.get("Content-Type", "")
                if "application/json" not in ctype.lower():
                    raise ProtocolError("Content-Type 必须是 application/json")
                body = self._read_json_body()
                agent = (body.get("agent") or "").strip()
                token = body.get("token")
                action = (body.get("action") or "").strip()
                payload = body.get("payload") or {}
                if not agent:
                    raise ProtocolError("缺少 agent")
                if not isinstance(payload, dict):
                    raise ProtocolError("payload 必须是对象")
                handler = ACTION_HANDLERS.get(action)
                if handler is None:
                    raise ProtocolError(f"不支持的操作: {action}")

                # 与 CLI 完全一致的鉴权（strict 必须 token；warn/off 按策略）
                collab.verify_identity(agent, token)
                result = handler(collab, agent, payload)

                # 清理仅用于进程内传递的瞬态字段
                if isinstance(result, dict):
                    result.pop("_released", None)
                self._send_json({"ok": True, "data": result})
            except WaitTimeoutError as exc:
                self._send_json({"ok": False, "error": str(exc), "exit_code": 5}, 409)
            except ProtocolError as exc:
                self._send_json(
                    {"ok": False, "error": str(exc), "exit_code": exc.exit_code},
                    _EXIT_HTTP.get(exc.exit_code, 400),
                )
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)

    return WebHandler


def serve(collab, host: str = "127.0.0.1", port: int = 8765,
          open_browser: bool = True) -> dict:
    """启动阻塞式 Web 服务；返回 server 信息（测试可用 port=0 后取实际端口）。"""
    httpd = ThreadingHTTPServer((host, int(port)), build_handler(collab))
    actual_host, actual_port = httpd.server_address[:2]
    url = f"http://{actual_host}:{actual_port}/"
    info = {"host": actual_host, "port": actual_port, "url": url}

    if str(host) not in ("127.0.0.1", "localhost", "::1"):
        print("[安全警告] Web 服务绑定在非回环地址，同网段设备可能访问；"
              "请确认已启用 auth_mode=strict 并妥善保管 token。")
    print(f"multi-ai-collab Web 控制台已启动: {url}")
    print("按 Ctrl+C 停止；写操作需要页面中填写已注册 agent 与 token（strict 模式）。")

    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止 Web 服务...")
    finally:
        httpd.shutdown()
        httpd.server_close()
    return info
