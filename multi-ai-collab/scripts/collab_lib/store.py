#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Collab 的基础状态、凭证、锁与目录访问。"""

from __future__ import annotations

from .common import *

class StoreMixin:
        def __init__(self, root):
            self.root = Path(root).expanduser().resolve()
            self.workspace = self.root.parent
            self.lock_dir = self.root / "lock"
            self.agents_dir = self.root / "agents"
            self.logs_dir = self.root / "logs"
            self.inbox_dir = self.root / "inbox"
            self.cred_dir = self.root / ".credentials"
            self.archive_dir = self.root / "archive"
            self.config_path = self.root / "config.json"
            self.board_json = self.root / "task-board.json"
            self.board_md = self.root / "task-board.md"

        def ensure_dirs(self):
            for directory in (self.root, self.lock_dir, self.agents_dir, self.logs_dir, self.inbox_dir):
                directory.mkdir(parents=True, exist_ok=True)

        def load_config(self) -> dict:
            cfg = dict(DEFAULT_CONFIG)
            if self.config_path.exists():
                data = read_json(self.config_path)
                if isinstance(data, dict):
                    for key in DEFAULT_CONFIG:
                        if key in data:
                            cfg[key] = data[key]
            return cfg

        def require_agent_id(self, agent) -> str:
            if not isinstance(agent, str) or not AGENT_RE.match(agent):
                raise ProtocolError(f"非法 agent_id: {agent!r}（仅允许字母、数字、_ . -）")
            return agent

        @staticmethod
        def norm_tid(task_id: str) -> str:
            return str(task_id or "").strip().upper()

        def canon_files(self, items):
            out, seen = [], set()
            for item in items or []:
                key = canonical_path(item, self.workspace)
                if key and key not in seen:
                    seen.add(key)
                    out.append(key)
            return out

        def log(self, agent: str, level: str, message: str):
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            safe_agent = agent if AGENT_RE.match(str(agent or "")) else "system"
            line = f"{now().strftime('%Y-%m-%d %H:%M:%S')} [{level}] {safe_agent} {message}\n"
            with open(self.logs_dir / f"{safe_agent}.log", "a", encoding="utf-8", newline="\n") as f:
                f.write(line)

        def credential_path(self, agent: str) -> Path:
            return self.cred_dir / f"{self.require_agent_id(agent)}.key"

        def issue_token(self, agent: str, reset: bool = False):
            path = self.credential_path(agent)
            if path.exists() and not reset:
                return None
            path.parent.mkdir(parents=True, exist_ok=True)
            token = secrets.token_hex(16)
            atomic_write_text(path, token + "\n")
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            return token

        def verify_identity(self, agent: str, token=None):
            """鉴权：strict 模式 fail-closed；off/warn 缺凭证或 token 时按策略记录后放行。"""
            self.require_agent_id(agent)
            cfg = self.load_config()
            mode = str(cfg.get("auth_mode", "warn")).lower()
            path = self.credential_path(agent)
            stored = None
            if path.exists():
                try:
                    stored = path.read_text(encoding="utf-8").strip()
                except OSError:
                    stored = None
            supplied = token if token is not None else os.environ.get("COLLAB_TOKEN")
            if supplied is not None and str(supplied) != "":
                if not stored:
                    raise ProtocolError(f"身份校验失败: agent {agent} 尚无凭证（凭证文件缺失），拒绝该 token")
                if not hmac.compare_digest(str(supplied).strip(), stored):
                    raise ProtocolError(f"身份校验失败: agent {agent} 提供的 token 不匹配")
                return True
            if mode == "strict":
                hint = "凭证文件缺失，请由管理员处理" if not stored else "请提供 --token 或 COLLAB_TOKEN"
                raise ProtocolError(
                    f"身份校验失败: auth_mode=strict，agent {agent} 需要有效 token（{hint}）"
                )
            if stored is None:
                if mode == "warn":
                    self.log("system", "WARN", f"agent {agent} 缺少凭证文件（auth_mode=warn，已放行）")
                return True
            if mode == "warn":
                self.log("system", "WARN", f"agent {agent} 未提供 token（auth_mode=warn，已放行）")
            return True

        def require_reset_token(self, agent: str, token=None):
            """重置凭证必须提供当前有效 token（任何 auth_mode 下都强制）。"""
            path = self.credential_path(agent)
            stored = None
            if path.exists():
                try:
                    stored = path.read_text(encoding="utf-8").strip()
                except OSError:
                    stored = None
            supplied = token if token is not None else os.environ.get("COLLAB_TOKEN")
            if not stored:
                raise ProtocolError(f"身份校验失败: agent {agent} 凭证文件缺失，无法重置 token，请联系管理员")
            if supplied is None or str(supplied) == "":
                raise ProtocolError(f"身份校验失败: --reset-token 必须提供当前 --token 或 COLLAB_TOKEN")
            if not hmac.compare_digest(str(supplied).strip(), stored):
                raise ProtocolError(f"身份校验失败: agent {agent} 提供的当前 token 不匹配，凭证未被重置")
            return True

        def agent_path(self, agent: str) -> Path:
            return self.agents_dir / f"{self.require_agent_id(agent)}.json"

        def load_agent(self, agent: str, required: bool = True):
            path = self.agent_path(agent)
            if not path.exists():
                if required:
                    raise ProtocolError(f"agent 未注册: {agent}（请先运行 init --agent {agent}）")
                return None
            return read_json(path)

        def write_agent(self, agent: str, data: dict):
            atomic_write_json(self.agent_path(agent), data)

        def update_agent(self, agent: str, *, heartbeat: bool = True, **fields):
            with self.agent_file_lock(agent, "更新 agent 状态"):
                data = self.load_agent(agent)
                if heartbeat:
                    data["last_heartbeat_at"] = now_iso()
                data["pid"] = os.getpid()
                data.update(fields)
                self.write_agent(agent, data)
                return data

        @contextlib.contextmanager
        def agent_file_lock(self, agent: str, purpose: str):
            """对 agents/<agent>.json 的读-改-写加短锁，避免并发覆盖心跳/字段。"""
            self.require_agent_id(agent)
            with self.hold_lock(f"agent-{agent}", "system", purpose, wait=5.0, touch_agent=False):
                yield

        def modify_agent(self, agent: str, purpose: str, fn, heartbeat=False):
            """在 agent 文件锁内读-改-写；fn(data) 可原地修改并返回附加结果。"""
            with self.agent_file_lock(agent, purpose):
                data = self.load_agent(agent)
                if heartbeat:
                    data["last_heartbeat_at"] = now_iso()
                    data["pid"] = os.getpid()
                result = fn(data)
                self.write_agent(agent, data)
                return result

        def _new_agent(self, agent: str, display_name: str) -> dict:
            stamp = now_iso()
            return {
                "agent_id": agent,
                "display_name": display_name or agent,
                "session_id": f"session-{now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}",
                "pid": os.getpid(),
                "started_at": stamp,
                "last_heartbeat_at": stamp,
                "status": "idle",
                "current_task_id": None,
                "current_step": None,
                "current_files": [],
                "next_action": None,
                "last_completed_action": None,
                "errors": [],
                "lock_held": None,
            }

        def agent_alive(self, agent: str, cfg=None) -> bool:
            cfg = cfg or self.load_config()
            try:
                data = self.load_agent(agent, required=False)
            except ProtocolError:
                return False
            if not data:
                return False
            if (data.get("status") or "") == "offline":
                return False
            hb = parse_iso(data.get("last_heartbeat_at"))
            if hb is None:
                return False
            return (now() - hb).total_seconds() <= float(cfg["heartbeat_timeout_seconds"])

        def _read_lock_file(self, lock_path: Path):
            owner_file = Path(lock_path) / "owner.json"
            if not owner_file.exists():
                return None
            try:
                with open(owner_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return data if isinstance(data, dict) else None
            except (OSError, json.JSONDecodeError):
                return None

        def _lock_is_stale(self, lock_path: Path, cfg) -> bool:
            owner = self._read_lock_file(lock_path)
            if owner is None:
                try:
                    age = time.time() - lock_path.stat().st_mtime
                except OSError:
                    return False
                return age > 5.0
            expires = parse_iso(owner.get("expires_at"))
            if expires is None:
                try:
                    age = time.time() - lock_path.stat().st_mtime
                except OSError:
                    return False
                return age > float(cfg["lock_ttl_seconds"])
            return now() >= expires

        def _takeover_lock(self, lock_path: Path, name: str, agent: str) -> bool:
            target = self.lock_dir / f".stale-{name}-{uuid.uuid4().hex[:8]}"
            try:
                os.rename(lock_path, target)
            except OSError as exc:
                self.log("system", "WARN", f"接管过期锁 {name}.lock 失败: {exc}")
                return False
            owner = self._read_lock_file(target)
            old_agent = owner.get("agent_id") if owner else "未知"
            old_lock_id = owner.get("lock_id") if owner else "未知"
            self.log("system", "WARN", f"接管过期锁 {name}.lock: 原持有者={old_agent} lock_id={old_lock_id} 接管者={agent}")
            shutil.rmtree(target, ignore_errors=True)
            return True

        def _set_agent_lock(self, agent: str, meta):
            path = self.agents_dir / f"{agent}.json"
            if not AGENT_RE.match(str(agent or "")) or not path.exists():
                return
            try:
                with self.agent_file_lock(agent, "记录 lock_held"):
                    data = read_json(path)
                    data["lock_held"] = meta
                    self.write_agent(agent, data)
            except (ProtocolError, OSError):
                pass

        def _release_lock(self, lock_path: Path, name: str, lock_id: str) -> bool:
            owner = self._read_lock_file(lock_path)
            if owner is None:
                self.log("system", "WARN", f"锁 {name}.lock 在持锁期间消失（可能被接管/清理），跳过释放")
                return False
            if owner.get("lock_id") != lock_id:
                self.log("system", "WARN", f"锁 {name}.lock 已被他人接管（当前 lock_id={owner.get('lock_id')}），跳过释放")
                return False
            target = self.lock_dir / f".release-{name}-{uuid.uuid4().hex[:8]}"
            try:
                os.rename(lock_path, target)
            except OSError as exc:
                self.log("system", "WARN", f"释放锁 {name}.lock 失败: {exc}")
                return False
            shutil.rmtree(target, ignore_errors=True)
            return True

        @contextlib.contextmanager
        def hold_lock(self, name: str, agent: str, purpose: str, wait=None, ttl=None, touch_agent=True):
            cfg = self.load_config()
            wait = float(cfg["lock_wait_seconds"]) if wait is None else float(wait)
            ttl = float(cfg["lock_ttl_seconds"]) if ttl is None else float(ttl)
            self.ensure_dirs()
            lock_path = self.lock_dir / f"{name}.lock"
            lock_id = f"{agent}-{now().strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
            deadline = time.monotonic() + max(0.0, wait)
            notified = False
            takeover_failures = 0
            while True:
                try:
                    os.mkdir(lock_path)
                    break
                except FileExistsError:
                    stale = self._lock_is_stale(lock_path, cfg)
                    if stale:
                        if self._takeover_lock(lock_path, name, agent):
                            continue
                        takeover_failures += 1
                        if takeover_failures >= MAX_TAKEOVER_FAILURES:
                            owner = self._read_lock_file(lock_path)
                            holder = owner.get("agent_id") if owner else "未知"
                            raise LockTimeoutError(
                                f"过期锁 {name}.lock 连续 {takeover_failures} 次接管失败（疑似被占用/无权限），已放弃等待；holder={holder}"
                            )
                    if time.monotonic() >= deadline:
                        owner = self._read_lock_file(lock_path)
                        holder = owner.get("agent_id") if owner else "未知"
                        purpose_text = owner.get("purpose") if owner else None
                        suffix = "（过期锁接管失败，疑似被占用）" if stale else ""
                        raise LockTimeoutError(
                            f"等待锁 {name}.lock 超时（{wait:.0f}s）{suffix}，持有者={holder} "
                            f"lock_id={owner.get('lock_id') if owner else '未知'} purpose={purpose_text}"
                        )
                    if not notified:
                        print(f"[等待] 锁 {name}.lock 被占用，等待释放中...", file=sys.stderr)
                        notified = True
                    remaining = max(0.05, deadline - time.monotonic())
                    time.sleep(min(float(cfg["lock_poll_seconds"]), remaining))
                except OSError as exc:
                    raise ProtocolError(f"无法创建锁目录 {lock_path}: {exc}")

            meta = {
                "lock_id": lock_id,
                "agent_id": agent,
                "acquired_at": now_iso(),
                "expires_at": (now() + timedelta(seconds=ttl)).isoformat(timespec="seconds"),
                "purpose": purpose,
                "pid": os.getpid(),
            }
            try:
                atomic_write_json(lock_path / "owner.json", meta)
            except Exception:
                shutil.rmtree(lock_path, ignore_errors=True)
                raise
            if touch_agent:
                self._set_agent_lock(agent, meta)
            try:
                yield meta
            finally:
                try:
                    self._release_lock(lock_path, name, lock_id)
                except Exception as exc:
                    try:
                        self.log("system", "ERROR", f"释放锁 {name}.lock 异常: {exc}")
                    except Exception:
                        pass
                if touch_agent:
                    try:
                        self._set_agent_lock(agent, None)
                    except Exception:
                        pass

        def scan_locks(self):
            cfg = self.load_config()
            out = []
            if not self.lock_dir.exists():
                return out
            for p in sorted(self.lock_dir.iterdir()):
                if not p.is_dir() or p.name.startswith("."):
                    continue
                name = p.name[:-5] if p.name.endswith(".lock") else p.name
                out.append({"name": name, "holder": self._read_lock_file(p), "expired": self._lock_is_stale(p, cfg)})
            return out

        def lock_clean(self) -> dict:
            cfg = self.load_config()
            result = {"cleaned": [], "failed": []}
            if not self.lock_dir.exists():
                return result
            for p in sorted(self.lock_dir.iterdir()):
                if not p.is_dir() or p.name.startswith("."):
                    continue
                if not self._lock_is_stale(p, cfg):
                    continue
                name = p.name[:-5] if p.name.endswith(".lock") else p.name
                owner = self._read_lock_file(p)
                item = {"name": name, "old_owner": owner.get("agent_id") if owner else None, "old_lock_id": owner.get("lock_id") if owner else None}
                if self._takeover_lock(p, name, "system"):
                    result["cleaned"].append(item)
                else:
                    result["failed"].append(item)
            return result
