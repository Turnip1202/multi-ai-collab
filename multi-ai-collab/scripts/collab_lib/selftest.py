#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Collab 的内置自检。"""

from __future__ import annotations

from .common import *


def _cli_entry_path() -> Path:
    here = Path(__file__).resolve()
    for parent in (here.parent, *here.parents):
        entry = parent / "collab.py"
        if entry.exists():
            return entry
    return here


def run_selftest() -> dict:
    from .model import Collab

    with tempfile.TemporaryDirectory(prefix="collab-selftest-outer-") as td:
        return Collab(Path(td) / BOARD_DIR_NAME).selftest()


class SelfTestMixin:
    def selftest(self) -> dict:
        from .model import Collab

        results = []

        def check(name, fn):
            try:
                fn()
                results.append({"name": name, "passed": True, "detail": ""})
            except BaseException as exc:  # noqa: BLE001
                results.append({"name": name, "passed": False, "detail": f"{type(exc).__name__}: {exc}"})

        with tempfile.TemporaryDirectory(prefix="collab-selftest-") as td:
            base = Path(td)
            seq = {"n": 0}

            def fresh(tag, agents=("agent-A", "agent-B"), config=None):
                seq["n"] += 1
                c = Collab(base / f"{tag}-{seq['n']}" / BOARD_DIR_NAME)
                tokens = {}
                for a in agents:
                    r = c.init(agent=a)
                    if r.get("token"):
                        tokens[a] = r["token"]
                if config:
                    cfg = json.loads(c.config_path.read_text(encoding="utf-8"))
                    cfg.update(config)
                    c.config_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
                return c, tokens

            def t_init_atomic():
                c, _ = fresh("init")
                assert c.board_json.exists() and c.board_md.exists()
                assert (c.root / ".credentials" / "agent-A.key").exists()
                assert c.read_board()["tasks"] == []
                a = c.load_agent("agent-A")
                b = c.load_agent("agent-B")
                assert a["session_id"] != b["session_id"]

            def t_idempotent():
                c, _ = fresh("idem")
                t1 = c.task_create("agent-A", "幂等任务", write_files=["a.txt"], request_id="req-1")
                t2 = c.task_create("agent-A", "幂等任务", write_files=["a.txt"], request_id="req-1")
                assert t1["task_id"] == t2["task_id"] and t2.get("_idempotent")
                assert len(c.read_board()["tasks"]) == 1

            def t_conflict_matrix():
                c, _ = fresh("conflict")
                c.task_create("agent-A", "A写", write_files=["a.txt"])
                c.task_start("agent-A", "TASK-001")
                t2 = c.task_create("agent-B", "B写", write_files=["a.txt"])
                try:
                    c.task_start("agent-B", t2["task_id"])
                    raise AssertionError("预期写-写冲突")
                except ConflictError as exc:
                    assert exc.exit_code == 3
                t3 = c.task_create("agent-B", "B读", read_files=["a.txt"])
                try:
                    c.task_start("agent-B", t3["task_id"])
                    raise AssertionError("预期读-写冲突")
                except ConflictError:
                    pass
                c2, _ = fresh("conflict-warn", config={"read_write_conflict": "warn"})
                c2.task_create("agent-A", "A写", write_files=["w.txt"])
                c2.task_start("agent-A", "TASK-001")
                t = c2.task_create("agent-B", "B读", read_files=["w.txt"])
                c2.task_start("agent-B", t["task_id"])

            def t_stale_steal_view():
                c, _ = fresh("steal")
                c.task_create("agent-A", "A写", write_files=["s.txt"])
                c.task_start("agent-A", "TASK-001")
                data = c.load_agent("agent-A")
                data["last_heartbeat_at"] = "2020-01-01T00:00:00+08:00"
                data["status"] = "working"
                c.write_agent("agent-A", data)
                t = c.task_create("agent-B", "B写", write_files=["s.txt"])
                try:
                    c.task_start("agent-B", t["task_id"])
                    raise AssertionError("心跳超时应仍然阻塞")
                except ConflictError as exc:
                    assert "task steal" in str(exc)
                c.task_steal("agent-B", "TASK-001", "selftest steal", force=True)
                a = c.load_agent("agent-A")
                assert a["current_task_id"] is None and a["current_files"] == []
                c.task_start("agent-B", t["task_id"])

            def t_offline_init():
                c, _ = fresh("offline")
                c.task_create("agent-A", "A写", write_files=["o.txt"])
                c.task_start("agent-A", "TASK-001")
                c.agent_heartbeat("agent-A", status="offline")
                before = c.load_agent("agent-A")
                assert not c.agent_alive("agent-A")
                assert Collab.find_task(c.read_board(), "TASK-001")["wait_kind"] == "owner_offline"
                c.init(agent="agent-A")
                after = c.load_agent("agent-A")
                assert after["status"] == "offline" and after["last_heartbeat_at"] == before["last_heartbeat_at"]
                tb = c.task_create("agent-B", "B写", write_files=["o.txt"])
                c.task_start("agent-B", tb["task_id"])

            def t_release_soft():
                c, _ = fresh("release")
                with c.hold_lock("task-board", "agent-A", "probe"):
                    shutil.rmtree(c.lock_dir / "task-board.lock")
                assert not (c.lock_dir / "task-board.lock").exists()

            def t_takeover_bounded():
                c, _ = fresh("takeover")
                lock = c.lock_dir / "task-board.lock"
                lock.mkdir(parents=True, exist_ok=True)
                atomic_write_json(lock / "owner.json", {"lock_id": "ghost", "agent_id": "ghost", "expires_at": "2020-01-01T00:00:00+08:00"})
                saved, calls = os.rename, {"n": 0}

                def fake_rename(*a, **k):
                    calls["n"] += 1
                    raise PermissionError("blocked")

                os.rename = fake_rename
                start = time.monotonic()
                try:
                    try:
                        with c.hold_lock("task-board", "agent-A", "probe", wait=0.3):
                            raise AssertionError("不应获得锁")
                    except LockTimeoutError:
                        pass
                finally:
                    os.rename = saved
                    shutil.rmtree(lock, ignore_errors=True)
                assert time.monotonic() - start < 2.0
                assert calls["n"] <= MAX_TAKEOVER_FAILURES

            def t_lock_clean_honest():
                c, _ = fresh("clean")
                lock = c.lock_dir / "task-board.lock"
                lock.mkdir(parents=True, exist_ok=True)
                atomic_write_json(lock / "owner.json", {"lock_id": "ghost-2", "agent_id": "ghost", "expires_at": "2020-01-01T00:00:00+08:00"})
                saved = os.rename
                os.rename = lambda *a, **k: (_ for _ in ()).throw(PermissionError("blocked"))
                try:
                    res = c.lock_clean()
                finally:
                    os.rename = saved
                    shutil.rmtree(lock, ignore_errors=True)
                assert res["cleaned"] == [] and len(res["failed"]) == 1

            def t_multi_in_progress():
                c, _ = fresh("multi")
                c.task_create("agent-A", "t1", write_files=["m1.txt"])
                c.task_create("agent-A", "t2", write_files=["m2.txt"])
                c.task_start("agent-A", "TASK-001")
                try:
                    c.task_start("agent-A", "TASK-002")
                    raise AssertionError("默认应禁止同 agent 多个 in_progress")
                except ProtocolError as exc:
                    assert "--allow-multi" in str(exc)
                c.task_start("agent-A", "TASK-002", allow_multi=True)
                c2, _ = fresh("noclobber")
                c2.task_create("agent-A", "t1", write_files=["f.txt"])
                c2.task_start("agent-A", "TASK-001")
                c2.task_create("agent-B", "t2", write_files=["f.txt"])
                try:
                    c2.task_start("agent-B", "TASK-002")
                except ConflictError:
                    pass
                b = c2.load_agent("agent-B")
                assert b["current_task_id"] is None and b["current_files"] == []

            def t_wait_kind_and_blocked_force():
                c, _ = fresh("waitkind")
                c.task_create("agent-A", "t1")
                c.task_start("agent-A", "TASK-001")
                c._task_set_wait_or_block("agent-A", "TASK-001", "waiting", "等用户")
                try:
                    c.task_start("agent-A", "TASK-001")
                    raise AssertionError("手动等待不应直接 start")
                except ProtocolError as exc:
                    assert "wait_kind" in str(exc)
                c.task_start("agent-A", "TASK-001", force=True)
                c._task_set_wait_or_block("agent-A", "TASK-001", "blocked", "阻塞")
                try:
                    c.task_start("agent-A", "TASK-001")
                    raise AssertionError("blocked 不带 --force 不应 start")
                except ProtocolError:
                    pass
                c.task_start("agent-A", "TASK-001", force=True)

            def t_dependency_and_propagation():
                c, _ = fresh("dep")
                c.task_create("agent-A", "上游", write_files=["up.txt"])
                c.task_create("agent-B", "下游", depends_on=["TASK-001"], write_files=["down.txt"])
                c.task_start("agent-A", "TASK-001")
                try:
                    c.task_start("agent-B", "TASK-002")
                    raise AssertionError("预期依赖未满足")
                except DependencyError as exc:
                    assert exc.exit_code == 5
                c.task_complete("agent-A", "TASK-001", result="done")
                t2 = Collab.find_task(c.read_board(), "TASK-002")
                assert t2["status"] == "pending" and t2["wait_kind"] is None
                assert any(m.get("type") == "dependency_ready" for m in c.message_list("agent-B"))

                c2, _ = fresh("dep-fail")
                c2.task_create("agent-A", "上游", write_files=["a.txt"])
                c2.task_create("agent-B", "下游", depends_on=["TASK-001"], write_files=["b.txt"])
                c2.task_start("agent-A", "TASK-001")
                try:
                    c2.task_start("agent-B", "TASK-002")
                except DependencyError:
                    pass
                c2.task_fail("agent-A", "TASK-001", "boom")
                t2 = Collab.find_task(c2.read_board(), "TASK-002")
                assert "failed" in (t2.get("blocked_reason") or "")
                assert any(m.get("type") == "dependency_failed" for m in c2.message_list("agent-B"))

            def t_archive_numbering_and_read():
                c, _ = fresh("archive")
                t1 = c.task_create("agent-A", "待归档", request_id="R1")
                c.task_start("agent-A", t1["task_id"])
                c.task_complete("agent-A", t1["task_id"], result="ok")
                res = c.archive("2099-01-01", agent="agent-A")
                assert res["archived"] == 1
                board = c.read_board()
                assert board["tasks"] == []
                t2 = c.task_create("agent-A", "归档后新任务")
                assert t2["task_id"] == "TASK-002", t2["task_id"]
                t3 = c.task_create("agent-A", "幂等重试", request_id="R1")
                assert t3["task_id"] == "TASK-001" and t3.get("_idempotent") and t3.get("_archived")
                assert len(c.read_board()["tasks"]) == 1
                # 归档的 completed 上游可被下游依赖
                t4 = c.task_create("agent-B", "依赖已归档任务", depends_on=["TASK-001"], write_files=["z.txt"])
                c.task_start("agent-B", t4["task_id"])
                listing = c.archive_list()
                assert listing["count"] == 1 and listing["tasks"][0]["task_id"] == "TASK-001"
                archived = c.find_archived_task("TASK-001")
                assert archived and archived.get("status") == "completed"

            def t_message_wait_and_recipient():
                c, _ = fresh("msg")
                old = c.load_agent("agent-B")
                old["last_heartbeat_at"] = "2020-01-01T00:00:00+08:00"
                c.write_agent("agent-B", old)
                try:
                    c.message_wait("agent-B", timeout=0.15, interval=0.05)
                    raise AssertionError("预期等待超时")
                except WaitTimeoutError:
                    pass
                new = c.load_agent("agent-B")
                assert new["last_heartbeat_at"] != "2020-01-01T00:00:00+08:00"
                try:
                    c.message_send("agent-A", "ghost-agent", "s", "c")
                    raise AssertionError("未注册收件人应被拒")
                except ProtocolError:
                    pass
                m1 = c.message_send("agent-A", "agent-B", "s1", "c1", request_id="msg-1")
                m2 = c.message_send("agent-A", "agent-B", "s1", "c1", request_id="msg-1")
                assert m1["message_id"] == m2["message_id"] and m2.get("_idempotent")
                st = c.message_status("agent-B", m1["message_id"])
                assert st["location"] == "inbox" and st["status"] == "unread"
                got = c.message_wait("agent-B", timeout=0.5, interval=0.05)
                assert got and got[0]["message_id"] == m1["message_id"]
                c.message_read("agent-B", m1["message_id"])
                st = c.message_status("agent-B", m1["message_id"])
                assert st["location"] == "processed" and st["status"] == "read"

            def t_prune_archive_collision():
                c, _ = fresh("prune")
                archive_dir = c.archive_dir / "inbox" / "agent-B"
                archive_dir.mkdir(parents=True, exist_ok=True)
                sentinel = archive_dir / "MSG-001.json"
                sentinel.write_text(json.dumps({"message_id": "MSG-001", "sentinel": True}), encoding="utf-8")
                proc = c.inbox_dir / "agent-B" / "processed"
                proc.mkdir(parents=True, exist_ok=True)
                (proc / "MSG-001.json").write_text(json.dumps({
                    "message_id": "MSG-001", "status": "read",
                    "created_at": "2020-01-01T00:00:00+08:00", "read_at": "2020-01-01T00:00:00+08:00",
                }), encoding="utf-8")
                res = c.prune(inbox_days=1, agent="agent-A")
                assert len(res["inbox_moved"]) == 1
                assert sentinel.exists() and json.loads(sentinel.read_text(encoding="utf-8")).get("sentinel") is True
                assert Path(res["inbox_moved"][0]).exists() and Path(res["inbox_moved"][0]) != sentinel

            def _strict(c):
                cfg = json.loads(c.config_path.read_text(encoding="utf-8"))
                cfg["auth_mode"] = "strict"
                c.config_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

            def t_auth_missing_token():
                c, tokens = fresh("auth-missing")
                _strict(c)
                try:
                    c.verify_identity("agent-A")
                    raise AssertionError("strict 无 token 应失败")
                except ProtocolError:
                    pass
                assert c.verify_identity("agent-A", tokens["agent-A"])

            def t_auth_wrong_and_deleted_key():
                c, tokens = fresh("auth-deleted")
                tok = tokens["agent-A"]
                _strict(c)
                try:
                    c.verify_identity("agent-A", "wrong")
                    raise AssertionError("strict 错误 token 应失败")
                except ProtocolError:
                    pass
                cred = c.credential_path("agent-A")
                cred.unlink()
                try:
                    c.verify_identity("agent-A")
                    raise AssertionError("strict 删除凭证后无 token 必须 fail-closed")
                except ProtocolError:
                    pass
                try:
                    c.verify_identity("agent-A", tok)
                    raise AssertionError("strict 删除凭证后任何 token 应失败")
                except ProtocolError:
                    pass

            def t_auth_init_and_reset_token():
                c, tokens = fresh("auth-reset")
                tok = tokens["agent-A"]
                _strict(c)
                cred = c.credential_path("agent-A")
                try:
                    c.init(agent="agent-A")
                    raise AssertionError("strict 下已注册 agent init 无 token 应失败")
                except ProtocolError:
                    pass
                try:
                    c.init(agent="agent-A", reset_token=True)
                    raise AssertionError("reset-token 无当前 token 应失败")
                except ProtocolError:
                    pass
                assert cred.read_text(encoding="utf-8").strip() == tok
                r = c.init(agent="agent-A", reset_token=True, token=tok)
                new_tok = r.get("token")
                assert new_tok and new_tok != tok
                assert cred.read_text(encoding="utf-8").strip() == new_tok
                try:
                    c.init(agent="agent-A", reset_token=True, token=tok)
                    raise AssertionError("旧 token 已失效，reset 应失败")
                except ProtocolError:
                    pass
                assert cred.read_text(encoding="utf-8").strip() == new_tok

            def t_auth_init_keeps_offline():
                c, tokens = fresh("auth-offline")
                tok = tokens["agent-A"]
                _strict(c)
                c.task_create("agent-A", "t1", write_files=["o.txt"])
                c.task_start("agent-A", "TASK-001")
                c.agent_heartbeat("agent-A", status="offline")
                before = c.load_agent("agent-A")
                c.init(agent="agent-A", token=tok)
                after = c.load_agent("agent-A")
                assert after["status"] == "offline" and after["last_heartbeat_at"] == before["last_heartbeat_at"]

            def t_await_and_conflict_release():
                c, _ = fresh("await")
                c.task_create("agent-A", "A写", write_files=["x.txt"])
                c.task_start("agent-A", "TASK-001")
                c.task_create("agent-B", "B写", write_files=["x.txt"])
                try:
                    c.task_start("agent-B", "TASK-002")
                except ConflictError:
                    pass
                try:
                    c.task_await("agent-B", "TASK-002", timeout=0.15, interval=0.05)
                    raise AssertionError("仍冲突时 await 应超时")
                except WaitTimeoutError:
                    pass
                c.task_complete("agent-A", "TASK-001", result="done")
                released_msgs = [m for m in c.message_list("agent-B") if m.get("type") == "file_conflict_released"]
                assert released_msgs, "冲突解除应通知等待方"
                t = c.task_await("agent-B", "TASK-002", timeout=0.5, interval=0.05)
                assert t["task_id"] == "TASK-002"
                c.task_resume("agent-B", "TASK-002")

            def t_assign_claim_unowned():
                c, _ = fresh("assign")
                t = c.task_create("agent-A", "无人任务", unassigned=True, write_files=["u.txt"])
                try:
                    c.task_cancel("agent-B", t["task_id"], "should fail")
                    raise AssertionError("无主任务不应被任意 agent 取消")
                except ProtocolError:
                    pass
                try:
                    c.task_assign("agent-A", t["task_id"], "agent-B")
                    raise AssertionError("无主任务转移需 --force 或先 claim")
                except ProtocolError:
                    pass
                c.task_claim("agent-B", t["task_id"])
                c.task_start("agent-B", t["task_id"])
                c.task_complete("agent-B", t["task_id"], result="ok")
                c.task_reopen("agent-B", t["task_id"], "返工")
                assert Collab.find_task(c.read_board(), t["task_id"])["status"] == "pending"
                try:
                    c.task_create("agent-A", "坏编号", task_id="DUMMY")
                    raise AssertionError("非法 task-id 应被拒")
                except ProtocolError:
                    pass

            def t_paths_realpath():
                ws = base / "paths"
                (ws / "sub").mkdir(parents=True, exist_ok=True)
                p = ws / "sub" / "x.txt"
                p.write_text("x", encoding="utf-8")
                a = canonical_path("./sub/../sub/x.txt", ws)
                b = canonical_path(str(p), ws)
                cc = canonical_path("sub/X.TXT", ws) if os.name == "nt" else b
                assert a == b == cc
                assert paths_overlap("a/b", "a/b/c.txt")

            def t_doctor_no_side_effect():
                c = Collab(base / "docempty" / BOARD_DIR_NAME)
                res = c.doctor()
                assert res["ok"] is False
                assert not c.root.exists(), "doctor 不应创建协作目录"

            def t_upward_guard():
                parent_ws = base / "parentws"
                Collab(parent_ws / BOARD_DIR_NAME).init(agent="agent-P", force_new=True)
                nested = Collab(parent_ws / "sub" / BOARD_DIR_NAME)
                try:
                    nested.init(agent="agent-Q")
                    raise AssertionError("应阻止在子目录静默新建任务板")
                except ProtocolError:
                    pass
                nested.init(agent="agent-Q", force_new=True)

            def t_cli_smoke():
                c, _ = fresh("cli")
                import subprocess
                script = str(_cli_entry_path())
                p = subprocess.run(
                    [sys.executable, script, "--dir", str(c.root), "--json", "status"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
                )
                assert p.returncode == 0, p.stderr
                assert json.loads(p.stdout).get("root") == str(c.root)
                p2 = subprocess.run(
                    [sys.executable, script, "--dir", str(c.root), "onboard", "--agent", "agent-A", "--json"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
                )
                assert p2.returncode == 0 and json.loads(p2.stdout)["agent"]["agent_id"] == "agent-A"

            def t_deployed_entry_from_subdir():
                import subprocess
                entry = _cli_entry_path()
                pkg_src = Path(__file__).resolve().parent
                ws = base / "deployed"
                ws.mkdir(parents=True, exist_ok=True)
                shutil.copy(entry, ws / "collab.py")
                shutil.copytree(
                    pkg_src,
                    ws / "collab_lib",
                    ignore=shutil.ignore_patterns("__pycache__"),
                )
                c = Collab(ws / BOARD_DIR_NAME)
                c.init(agent="agent-A")
                sub = ws / "sub"
                sub.mkdir(exist_ok=True)
                p = subprocess.run(
                    [sys.executable, str(ws / "collab.py"), "--json", "status"],
                    capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=20, cwd=str(sub),
                )
                assert p.returncode == 0, p.stderr
                assert json.loads(p.stdout).get("root") == str(c.root)

            def t_deploy_to_project_root():
                import subprocess
                import shutil
                import os

                scripts_src = Path(__file__).resolve().parent.parent
                with tempfile.TemporaryDirectory(prefix="collab-deploy-") as td:
                    proj = Path(td) / "project"
                    proj.mkdir()
                    shutil.copy2(scripts_src / "collab.py", proj / "collab.py")
                    shutil.copytree(
                        scripts_src / "collab_lib", proj / "collab_lib",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                    )
                    # Web 静态资源等包内数据必须随 collab_lib 一起复制
                    assert (proj / "collab_lib" / "static" / "index.html").exists()

                    env = {k: v for k, v in os.environ.items() if k != "AI_COLLAB_DIR"}

                    def run(*args, cwd=None, script="collab.py"):
                        return subprocess.run(
                            [sys.executable, script, *args],
                            cwd=str(cwd or proj),
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=30, env=env,
                        )

                    p = run("init", "--agent", "ai-1")
                    assert p.returncode == 0, p.stderr
                    board = proj / BOARD_DIR_NAME
                    assert (board / "task-board.json").exists(), "board 应落在项目根"

                    p2 = run("--json", "status")
                    assert p2.returncode == 0, p2.stderr
                    assert Path(json.loads(p2.stdout)["root"]).resolve() == board.resolve()

                    sub = proj / "src"
                    sub.mkdir()
                    p3 = run("--json", "status", cwd=sub, script=str(proj / "collab.py"))
                    assert p3.returncode == 0, p3.stderr
                    assert Path(json.loads(p3.stdout)["root"]).resolve() == board.resolve()

            def t_automation_p0():
                c, _ = fresh("auto")
                lst = c.agent_list()
                assert {a["agent_id"] for a in lst["agents"]} == {"agent-A", "agent-B"}
                assert lst["summary"]["total"] == 2

                assert c.task_next("agent-A")["recommendation"]["action"] == "idle"

                t1 = c.task_create("agent-A", "A写", write_files=["a.txt"])
                c.task_start("agent-A", t1["task_id"])
                t2 = c.task_create("agent-B", "B写", write_files=["a.txt"])
                nxt_b = c.task_next("agent-B")
                assert nxt_b["recommendation"]["task_id"] == t2["task_id"]
                assert nxt_b["recommendation"]["action"] in ("wait_conflict", "await")

                c.message_send(
                    "agent-A", "agent-B", subject="协商顺序", content="等我完成",
                    related_task_id=t2["task_id"],
                )
                ib = c.inbox_summary("agent-B")
                assert ib["unread_count"] == 1
                assert ib["messages"][0]["task_id"] == t2["task_id"]
                assert len(c.message_list("agent-B")) == 1, "inbox 汇总不能自动标记已读"

                data = c.load_agent("agent-A")
                data["last_heartbeat_at"] = "2020-01-01T00:00:00+08:00"
                data["status"] = "working"
                c.write_agent("agent-A", data)
                f = c.workspace / "a.txt"
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text("x", encoding="utf-8")
                old_ts = time.time() - 100000
                os.utime(f, (old_ts, old_ts))
                rec = c.recover_suggestions(agent="agent-B")
                item = [r for r in rec["recoveries"] if r["task_id"] == t1["task_id"]][0]
                assert item["recommendation"] == "confirm_and_steal", item
                assert "task steal" in item["required_command"]

                c.task_complete("agent-A", t1["task_id"], result="done")
                nxt_ready = c.task_next("agent-B")
                assert nxt_ready["recommendation"]["action"] == "start", nxt_ready["recommendation"]

                t3 = c.task_create("agent-B", "下游任务", depends_on=[t2["task_id"]])
                nxt_dep = c.task_next("agent-B")
                assert nxt_dep["recommendation"]["task_id"] == t2["task_id"]
                c.task_start("agent-B", t2["task_id"])
                nxt_run = c.task_next("agent-B")
                assert nxt_run["recommendation"]["action"] == "continue"
                assert any(x["task_id"] == t3["task_id"] for x in nxt_run["candidates"])

                reg = c.onboard_auto("agent-C", name="C")
                assert reg["created"] is True and reg.get("token")
                assert reg["next_action"]["action"] == "idle"
                again = c.onboard_auto("agent-C")
                assert again["created"] is False and "token" not in again

            def t_automation_cli():
                c, _ = fresh("autocli")
                import subprocess
                script = str(_cli_entry_path())

                def run(*args):
                    return subprocess.run(
                        [sys.executable, script, "--dir", str(c.root), "--json", *args],
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
                    )

                c.task_create("agent-A", "CLI任务", write_files=["x.txt"])
                for args in (
                    ("agent", "list"),
                    ("task", "next", "--agent", "agent-A"),
                    ("inbox", "--agent", "agent-A"),
                    ("task", "recover", "--agent", "agent-A"),
                ):
                    p = run(*args)
                    assert p.returncode == 0, (args, p.returncode, p.stderr)
                    json.loads(p.stdout)

                p = run("onboard", "--agent", "agent-NEW", "--auto-register", "--name", "新会话")
                assert p.returncode == 0, p.stderr
                assert json.loads(p.stdout)["created"] is True

            def t_flow_p1_p2():
                c, _ = fresh("flow")

                # --- P1: 快照 / 产物 / 漂移 / 交接 ---
                up = c.task_create(
                    "agent-A", "上游产物任务",
                    write_files=["out/data.txt"], read_files=["in/source.txt"],
                )
                tid = up["task_id"]
                c.task_start("agent-A", tid)
                snap = c.create_start_snapshot(c.find_task(c.read_board(), tid), trigger="start")
                assert snap["files"]["out/data.txt"]["exists"] is False

                out_dir = c.workspace / "out"
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / "data.txt").write_text("v1", encoding="utf-8")

                downstream = c.task_create(
                    "agent-B", "下游消费任务", depends_on=[tid],
                )
                done = c.complete_flow(
                    "agent-A", tid, result="生成 data.txt",
                    artifacts=["out/data.txt", "out/missing.bin"], handoff=True,
                )
                assert done["status"] == "completed"
                drift = done["declaration_drift"]
                assert "out/data.txt" in drift["declared_write_changed"], drift
                assert "out/missing.bin" in drift["missing_artifacts"]
                assert any("missing.bin" in w for w in done["completion_warnings"])
                assert done["handoff_file"] and (c.root / done["handoff_file"]).exists()

                stored = c.find_task(c.read_board(), tid)
                assert stored["artifacts"] and stored["drift_summary"]
                assert stored["handoff_file"].endswith(".md")

                # --- P1: create --after/--consume-artifacts ---
                child = c.create_flow(
                    "agent-B", "自动继承产物", after=[tid], consume_artifacts=True,
                )
                assert tid in child["depends_on"]
                expected_read = c.canon_files(["out/data.txt"])[0]
                assert expected_read in child["read_files"], child["read_files"]
                assert child["inherited"]["consume_artifacts"] is True

                # --- P1: wait-next 超时 ---
                try:
                    c.wait_next("agent-A", timeout=0.2, interval=0.05)
                    raise AssertionError("无事件时 wait_next 应超时")
                except WaitTimeoutError:
                    pass

                # --- P1: wait-next 被消息唤醒 ---
                c.message_send("agent-B", "agent-A", subject="催一下", content="ok")
                wake_msg = c.wait_next("agent-A", timeout=1.0, interval=0.05)
                assert wake_msg["action"] == "read_inbox", wake_msg
                mid = c.message_list("agent-A")[0]["message_id"]
                c.message_read("agent-A", mid)

                # --- P1: wait-next 被可启动任务唤醒 ---
                ready = c.task_create("agent-A", "可直接开始")
                wake_start = c.wait_next("agent-A", timeout=1.0, interval=0.05)
                assert wake_start["action"] in ("start", "claim_or_start"), wake_start

                # --- P1: board render ---
                br = c.board_render()
                board_md = c.workspace / br["board_file"]
                assert board_md.exists() and "协作看板" in board_md.read_text(encoding="utf-8")

                # --- P2: session close 保护与强制收尾 ---
                run_task = c.task_create("agent-A", "还在跑")
                c.task_start("agent-A", run_task["task_id"])
                try:
                    c.session_close("agent-A")
                    raise AssertionError("有 in_progress 时普通 close 应拒绝")
                except ProtocolError:
                    pass
                closed = c.session_close("agent-A", force=True, handoff=True, reason="下班")
                assert closed["offline"] is True and closed["forced"] is True
                assert run_task["task_id"] in closed["released_tasks"]
                after = c.find_task(c.read_board(), run_task["task_id"])
                assert after["status"] == "waiting" and after["wait_kind"] == "owner_offline"
                assert closed["handoff_file"] and (c.root / closed["handoff_file"]).exists()

                # --- P2: maintenance auto 预览 + 执行 ---
                log = c.logs_dir / "old.log"
                log.parent.mkdir(parents=True, exist_ok=True)
                log.write_text("x", encoding="utf-8")
                old_ts = time.time() - 40 * 86400
                os.utime(log, (old_ts, old_ts))

                plan = c.maintenance_auto(dry_run=True, logs_days=30)
                assert plan["executed"] is False and plan["counts"]["old_log_files"] >= 1
                executed = c.maintenance_auto(agent="agent-A", dry_run=False, logs_days=30)
                assert executed["executed"] is True and "prune" in executed["results"]
                assert not log.exists()

                ev = c.events_list(limit=50)
                types = {e["event_type"] for e in ev["events"]}
                assert {"task_completed", "session_closed", "maintenance_executed"} <= types, types

            def t_flow_cli():
                c, tokens = fresh("flowcli")
                import subprocess
                script = str(_cli_entry_path())
                tok = tokens.get("agent-A")

                def run(*args):
                    cmd = [sys.executable, script, "--dir", str(c.root), "--json", *args]
                    if tok:
                        cmd += ["--token", tok]
                    return subprocess.run(
                        cmd, capture_output=True, text=True, encoding="utf-8",
                        errors="replace", timeout=30,
                    )

                p = run("task", "create", "--agent", "agent-A", "--title", "CLI产物",
                        "--write-files", "cli.txt")
                assert p.returncode == 0, p.stderr
                tid = json.loads(p.stdout)["task_id"]

                p = run("task", "start", "--agent", "agent-A", "--task", tid)
                assert p.returncode == 0, p.stderr
                (c.workspace / "cli.txt").write_text("hello", encoding="utf-8")

                p = run("task", "complete", "--agent", "agent-A", "--task", tid,
                        "--result", "ok", "--artifacts", "cli.txt", "--handoff")
                assert p.returncode == 0, p.stderr
                done = json.loads(p.stdout)
                assert done["handoff_file"] and done["artifacts"][0]["exists"] is True

                p = run("board", "render")
                assert p.returncode == 0, p.stderr
                assert json.loads(p.stdout)["active_tasks"] == 0

                p = run("maintenance", "auto")
                assert p.returncode == 0, p.stderr
                assert json.loads(p.stdout)["dry_run"] is True

                p = run("events", "list")
                assert p.returncode == 0, p.stderr
                assert any(e["event_type"] == "task_completed" for e in json.loads(p.stdout)["events"])

                p = run("session", "close", "--agent", "agent-A", "--force")
                assert p.returncode == 0, p.stderr
                assert json.loads(p.stdout)["offline"] is True

            def t_web_console():
                import threading
                import urllib.request
                import urllib.error
                from http.server import ThreadingHTTPServer
                from .webapp import build_handler

                c, tokens = fresh("web")
                httpd = ThreadingHTTPServer(("127.0.0.1", 0), build_handler(c))
                port = httpd.server_address[1]
                th = threading.Thread(target=httpd.serve_forever, daemon=True)
                th.start()

                def req(method, path, body=None):
                    data = None
                    headers = {}
                    if body is not None:
                        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                        headers["Content-Type"] = "application/json"
                    r = urllib.request.Request(
                        f"http://127.0.0.1:{port}{path}", data=data,
                        headers=headers, method=method,
                    )
                    try:
                        with urllib.request.urlopen(r, timeout=10) as resp:
                            raw = resp.read().decode("utf-8")
                            if "application/json" in resp.headers.get("Content-Type", ""):
                                return resp.status, json.loads(raw)
                            return resp.status, raw
                    except urllib.error.HTTPError as e:
                        raw = e.read().decode("utf-8")
                        return e.code, (json.loads(raw) if raw else {})

                try:
                    st, page = req("GET", "/")
                    assert st == 200 and "控制台" in page, st

                    st, ov = req("GET", "/api/overview")
                    assert st == 200 and ov["ok"] and len(ov["data"]["agents"]) == 2

                    st, plan = req("GET", "/api/maintenance-plan")
                    assert st == 200 and plan["data"]["dry_run"] is True

                    st, bad = req("POST", "/api/action", {"action": "nope", "agent": "agent-A"})
                    assert st == 400 and bad["ok"] is False

                    st, noagent = req("POST", "/api/action", {"action": "task_start"})
                    assert st == 400 and noagent["ok"] is False

                    # warn 模式完整任务流转
                    st, created = req("POST", "/api/action", {
                        "agent": "agent-A", "action": "task_create",
                        "payload": {"title": "Web任务", "writeFiles": ["web.txt"]},
                    })
                    assert st == 200 and created["ok"], created
                    tid = created["data"]["task_id"]

                    st, started = req("POST", "/api/action", {
                        "agent": "agent-A", "action": "task_start",
                        "payload": {"taskId": tid},
                    })
                    assert st == 200 and started["data"]["status"] == "in_progress", started

                    st, progress = req("POST", "/api/action", {
                        "agent": "agent-A", "action": "task_progress",
                        "payload": {"taskId": tid, "progress": 42,
                                    "step": "处理中", "nextAction": "继续写结果"},
                    })
                    assert st == 200 and progress["data"]["progress"] == 42, progress

                    st, hb = req("POST", "/api/action", {
                        "agent": "agent-A", "action": "agent_heartbeat",
                        "payload": {"status": "working", "step": "处理中"},
                    })
                    assert st == 200 and hb["data"]["status"] == "working", hb

                    (c.workspace / "web.txt").write_text("hi", encoding="utf-8")
                    st, done = req("POST", "/api/action", {
                        "agent": "agent-A", "action": "task_complete",
                        "payload": {"taskId": tid, "result": "ok",
                                    "artifacts": ["web.txt"], "handoff": True},
                    })
                    assert st == 200 and done["data"]["status"] == "completed", done
                    assert done["data"]["artifacts"][0]["exists"] is True
                    assert done["data"]["handoff_file"]

                    st, reopened = req("POST", "/api/action", {
                        "agent": "agent-A", "action": "task_reopen",
                        "payload": {"taskId": tid, "reason": "Web 回归验证重开"},
                    })
                    assert st == 200 and reopened["data"]["status"] == "pending", reopened
                    assert reopened["data"]["progress"] == 0

                    # 消息 + 收件箱
                    st, sent = req("POST", "/api/action", {
                        "agent": "agent-A", "action": "message_send",
                        "payload": {"to": "agent-B", "subject": "通知", "content": "x"},
                    })
                    assert st == 200 and sent["ok"], sent
                    st, ib = req("GET", "/api/inbox?agent=agent-B")
                    assert st == 200 and ib["data"]["unread_count"] == 1

                    # strict：无/错 token 拒绝，正确 token 放行
                    cfg = json.loads(c.config_path.read_text(encoding="utf-8"))
                    cfg["auth_mode"] = "strict"
                    c.config_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

                    st, denied = req("POST", "/api/action", {
                        "agent": "agent-A", "action": "task_create",
                        "payload": {"title": "无token"},
                    })
                    assert st == 400 and denied["ok"] is False and denied.get("exit_code") == 2, denied

                    st, wrong = req("POST", "/api/action", {
                        "agent": "agent-A", "token": "bad", "action": "task_create",
                        "payload": {"title": "错token"},
                    })
                    assert st == 400 and wrong["ok"] is False

                    st, okauth = req("POST", "/api/action", {
                        "agent": "agent-A", "token": tokens["agent-A"],
                        "action": "task_create", "payload": {"title": "正确token"},
                    })
                    assert st == 200 and okauth["ok"], okauth
                finally:
                    httpd.shutdown()
                    httpd.server_close()

            for name, fn in (
                ("init_atomic_session_id", t_init_atomic),
                ("task_idempotent", t_idempotent),
                ("conflict_matrix_and_warn", t_conflict_matrix),
                ("stale_steal_clears_view", t_stale_steal_view),
                ("offline_and_init_keeps_offline", t_offline_init),
                ("release_failure_soft", t_release_soft),
                ("takeover_failure_bounded", t_takeover_bounded),
                ("lock_clean_honest", t_lock_clean_honest),
                ("multi_in_progress_and_no_clobber", t_multi_in_progress),
                ("wait_kind_and_blocked_force", t_wait_kind_and_blocked_force),
                ("dependency_and_fail_propagation", t_dependency_and_propagation),
                ("archive_numbering_idempotency_read", t_archive_numbering_and_read),
                ("message_wait_heartbeat_recipient_status", t_message_wait_and_recipient),
                ("prune_archive_collision", t_prune_archive_collision),
                ("auth_strict_missing_token", t_auth_missing_token),
                ("auth_strict_wrong_and_deleted_key", t_auth_wrong_and_deleted_key),
                ("auth_init_reset_token_requires_current", t_auth_init_and_reset_token),
                ("auth_init_keeps_offline", t_auth_init_keeps_offline),
                ("await_and_conflict_release", t_await_and_conflict_release),
                ("assign_claim_unowned_reopen", t_assign_claim_unowned),
                ("paths_realpath", t_paths_realpath),
                ("doctor_no_side_effect", t_doctor_no_side_effect),
                ("upward_board_guard", t_upward_guard),
                ("cli_smoke_json_onboard", t_cli_smoke),
                ("deployed_entry_from_subdir", t_deployed_entry_from_subdir),
                ("deploy_copy_to_project_root", t_deploy_to_project_root),
                ("automation_p0_queries", t_automation_p0),
                ("automation_p0_cli", t_automation_cli),
                ("flow_p1_p2_library", t_flow_p1_p2),
                ("flow_p1_p2_cli", t_flow_cli),
                ("web_console_api", t_web_console),
            ):
                check(name, fn)
        return {
            "ok": all(r["passed"] for r in results),
            "passed": sum(1 for r in results if r["passed"]),
            "total": len(results),
            "results": results,
        }
