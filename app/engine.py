"""任务执行、调度、流程编排、Git 同步与远程节点队列。"""

import json
import os
import posixpath
import queue
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

from app import cronutil, db, notify, remote, system
from app.config import DATA

_processes = {}
_proc_lock = threading.Lock()
_tick_lock = threading.Lock()
_jobs = {}
_job_lock = threading.Lock()
_cancels = set()
_stop = threading.Event()
_last_metric = 0.0
_syncing = set()

# 脚本在接口调用完成后打印这个标记，调度器立即停止进程并结束本次运行。
DONE_MARKER = "SCRIPTTASK_DONE"

# 日志里出现这些特征，说明接口调用失败，即使进程退出码为 0 也不能算成功。
_FAILURE_RULES = [
    (re.compile(r"Traceback \(most recent call last\)"), "traceback"),
    (re.compile(r"(?i)(?:https?(?:\s*error|/[\d.]+)?|status(?:_code|\s*code)?|\"code\"|err(?:no|or)?)\s*[=:：]?\s*(4\d\d|5\d\d)\b"), "http"),
    (re.compile(r"(?i)\b(4\d\d|5\d\d)\s+(?:client|server)\s+error\b"), "http"),
    (re.compile(r"(?i)\b(4\d\d|5\d\d)\s+(?:bad request|unauthorized|forbidden|not found|method not allowed|too many requests|internal server error|bad gateway|service unavailable|gateway timeout)\b"), "http"),
]


# 错误级别的日志行：脚本重试后仍失败，自己已经判定调用失败。
_ERROR_LINE = re.compile(r"(?:\[(?:ERROR|FATAL|CRITICAL|错误|致命)\]|(?<![A-Za-z])(?:ERROR|FATAL|CRITICAL)\s*[:：])")


def _errline_reason(line):
    text = line.strip()
    if len(text) > 120:
        text = text[:120] + "…"
    return f"日志报错：{text}"


def detect_log_failure(text):
    """日志里检测到明确失败信号时返回原因，否则返回 None。"""
    if not text:
        return None
    sample = text[-20000:]
    for pattern, kind in _FAILURE_RULES:
        match = pattern.search(sample)
        if not match:
            continue
        if kind == "traceback":
            return "日志中检测到脚本抛出异常（Traceback）"
        return f"日志中检测到接口返回 HTTP {match.group(1)}"
    for line in sample.splitlines():
        if _ERROR_LINE.search(line):
            return _errline_reason(line)
    return None


def _log_tail(path, limit=20000):
    try:
        return path.read_bytes()[-limit:].decode("utf-8", "replace")
    except OSError:
        return ""


class AppError(Exception):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.code = code


def norm_dt(value):
    if not value:
        return None
    text = str(value).strip().replace("T", " ")
    if "." in text:
        text = text.split(".", 1)[0]
    if len(text) == 16:
        text += ":00"
    datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    return text


def parse_dt(value):
    return datetime.strptime(norm_dt(value), "%Y-%m-%d %H:%M:%S")


def compute_next(schedule_type, enabled, interval_sec, cron_expr, run_at, after=None):
    if not enabled or schedule_type in (None, "", "manual"):
        return None
    after = after or datetime.now()
    if schedule_type == "interval":
        seconds = int(interval_sec or 0)
        if seconds <= 0:
            raise AppError("间隔必须大于 0 秒")
        if run_at:
            first = parse_dt(run_at)
            if first > after:
                return first.strftime("%Y-%m-%d %H:%M:%S")
        return (after + timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S")
    if schedule_type == "once":
        if not run_at:
            raise AppError("请填写一次性执行时间")
        return norm_dt(run_at)
    if schedule_type == "cron":
        try:
            nxt = cronutil.next_time(cron_expr or "", after)
        except cronutil.CronError as exc:
            raise AppError(str(exc)) from exc
        return nxt.strftime("%Y-%m-%d %H:%M:%S")
    raise AppError("未知的调度方式")


def env_map():
    values = {}
    for row in db.query("SELECT key, value FROM env_vars ORDER BY key"):
        values[row["key"]] = row["value"]
    return values


def library_path():
    try:
        row = db.one("SELECT path FROM file_libraries ORDER BY id LIMIT 1")
    except Exception:
        row = None
    if row and str(row.get("path") or "").strip():
        return str(row["path"]).strip()
    value = db.setting("file_root", "")
    if isinstance(value, dict):
        value = value.get("path") or ""
    return str(value or "").strip()


def task_cwd(task):
    work = (task.get("workdir") or "").strip()
    if work:
        return work
    if task.get("project_id"):
        project = db.one("SELECT * FROM projects WHERE id=?", (task["project_id"],))
        if project:
            return project_cwd(project)
    root = library_path()
    if root and os.path.isdir(root):
        return root
    return str(DATA)


_SCRIPT_SKIP = {".git", "__pycache__", "node_modules", ".venv", "venv", ".idea", ".mypy_cache"}


def split_command(command):
    text = (command or "").strip()
    if not text:
        return []
    try:
        return shlex.split(text, posix=(os.name != "nt"))
    except ValueError:
        return text.split()


def script_index(parts):
    if not parts:
        return None
    head = Path(parts[0]).name.lower()
    index = 0
    if head in {"python", "python.exe", "python3", "python3.exe", "py", "py.exe"} or re.fullmatch(r"python\d+(\.\d+)?(\.exe)?", head):
        index = 1
        while index < len(parts):
            token = parts[index]
            if token == "-m" or token in {"-c", "-W", "-X"}:
                return None
            if token.startswith("-") and token != "-":
                index += 1
                continue
            break
    if index >= len(parts) or parts[index].startswith("-"):
        return None
    return index


def command_script(command):
    parts = split_command(command)
    index = script_index(parts)
    return parts[index] if index is not None else ""


def _same_filename(left, right):
    a = unicodedata.normalize("NFC", left or "")
    b = unicodedata.normalize("NFC", right or "")
    if os.name == "nt":
        return a.casefold() == b.casefold()
    return a == b


def _find_script(root, name):
    found = []
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [item for item in dirnames if item not in _SCRIPT_SKIP and not item.startswith(".")]
        if len(Path(dirpath).relative_to(root).parts) > 6:
            dirnames.clear()
            continue
        matched = next((item for item in filenames if _same_filename(item, name)), "")
        if matched:
            found.append(Path(dirpath) / matched)
            if len(found) >= 8:
                break
        scanned += len(filenames)
        if scanned > 8000:
            break
    if not found:
        return None
    found.sort(key=lambda item: (len(item.parts), str(item).lower()))
    return found[0]


def resolve_script(base, token):
    token = (token or "").strip().strip('"')
    if not token:
        return ""
    if os.path.isabs(token):
        return os.path.normpath(token)
    if not base:
        return os.path.normpath(token)
    direct = os.path.normpath(os.path.join(base, token))
    if os.path.isfile(direct):
        return direct
    found = _find_script(base, Path(token).name)
    if found:
        return os.path.normpath(str(found))
    return direct


def task_script_path(task, node=None, cache=None):
    token = command_script(task.get("command") or "")
    if task.get("node_id") and node:
        base = (task.get("workdir") or "").strip() or (node.get("remote_dir") or "").strip()
        if not token:
            return base
        if token.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", token):
            return token
        if not base:
            return token
        if base.startswith("/") or ("/" in base and not re.match(r"^[A-Za-z]:", base)):
            return posixpath.normpath(posixpath.join(base.rstrip("/"), token.replace("\\", "/").lstrip("/")))
        return os.path.normpath(os.path.join(base, token))
    base = task_cwd(task)
    if not token:
        return base
    key = (os.path.normcase(os.path.normpath(base)), token)
    if cache is not None and key in cache:
        return cache[key]
    resolved = resolve_script(base, token)
    if cache is not None:
        cache[key] = resolved
    return resolved


def prepare_local_command(task):
    original = task.get("command") or ""
    base = task_cwd(task)
    parts = split_command(original)
    index = script_index(parts)
    if index is None:
        return original, base
    resolved = resolve_script(base, parts[index])
    if not resolved or not os.path.isfile(resolved):
        return original, base
    parts[index] = resolved
    head = Path(parts[0]).name.lower()
    if head in {"python", "python.exe", "python3", "python3.exe"} and task.get("_python"):
        parts[0] = task["_python"]
    explicit = (task.get("workdir") or "").strip()
    cwd = explicit if explicit and os.path.isdir(explicit) else str(Path(resolved).parent)
    return parts, cwd


def project_cwd(project):
    if not project:
        return str(DATA)
    root = Path(project["path"])
    work = (project.get("workdir") or "").strip().lstrip("/\\")
    path = (root / work) if work else root
    return str(path if path.exists() else root)


def build_environ(env_row):
    merged = os.environ.copy()
    merged.update(env_map())
    merged["PYTHONIOENCODING"] = "utf-8"
    merged["PYTHONUTF8"] = "1"
    merged["PYTHONUNBUFFERED"] = "1"
    python = system.interpreter(env_row)
    bin_dir = str(Path(python).parent)
    merged["PATH"] = bin_dir + os.pathsep + merged.get("PATH", "")
    if env_row and env_row.get("venv_path"):
        merged["VIRTUAL_ENV"] = env_row["venv_path"]
    return merged


def log_file(run_id):
    folder = DATA / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{run_id}.log"


def append_job_log(job_id, text):
    row = db.one("SELECT log FROM jobs WHERE id=?", (job_id,))
    current = (row["log"] if row else "") + text
    if len(current) > 200_000:
        current = current[-200_000:]
    db.execute("UPDATE jobs SET log=?, updated_at=? WHERE id=?", (current, db.now(), job_id))


def create_run(task, trigger, attempt=1, workflow_id=None, workflow_run_id=None, node_key="", node_name="本机", command=None):
    return db.execute(
        """INSERT INTO runs(task_id, workflow_id, workflow_run_id, node_key, node_name, status, trigger, command, attempt, log_path, created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (
            task.get("id") if task else None,
            workflow_id,
            workflow_run_id,
            node_key,
            node_name,
            "queued",
            trigger,
            command if command is not None else (task.get("command") if task else ""),
            attempt,
            "",
            db.now(),
        ),
    )


def finish_run(run_id, status, exit_code=None, error=""):
    db.execute(
        "UPDATE runs SET status=?, finished_at=?, exit_code=?, error=? WHERE id=?",
        (status, db.now(), exit_code, (error or "")[:2000], run_id),
    )


def running_count(task_id):
    row = db.one(
        "SELECT COUNT(*) AS c FROM runs WHERE task_id=? AND status IN ('queued','running')",
        (task_id,),
    )
    return row["c"] if row else 0


def deps_ready(task):
    for dep_id in db.loads(task.get("depends_on"), []):
        last = db.one("SELECT status FROM runs WHERE task_id=? ORDER BY id DESC LIMIT 1", (dep_id,))
        if not last or last["status"] != "success":
            return False
    return True


def launch_task(task_id, trigger="manual", attempt=1):
    task = db.one("SELECT * FROM tasks WHERE id=?", (task_id,))
    if not task:
        raise AppError("任务不存在", 404)
    if running_count(task_id) >= int(task.get("max_instances") or 1):
        raise AppError("已达到最大并发实例数")
    node_id = task.get("node_id") or 0
    if node_id:
        node = db.one("SELECT * FROM worker_nodes WHERE id=?", (node_id,))
        if not node:
            raise AppError("指定的工作节点不存在")
        run_id = create_run(task, trigger, attempt, node_key=str(node["id"]), node_name=node["name"])
        threading.Thread(target=_remote_task, args=(run_id, task_id, attempt), daemon=True).start()
        return run_id
    run_id = create_run(task, trigger, attempt, node_key="local", node_name="本机")
    threading.Thread(target=_local_task, args=(run_id, task_id, attempt), daemon=True).start()
    return run_id


def _enqueue(node, task, run_id):
    project = db.one("SELECT * FROM projects WHERE id=?", (task["project_id"],)) if task.get("project_id") else None
    job = {
        "run_id": run_id,
        "task_id": task["id"],
        "command": task["command"],
        "project_id": task.get("project_id"),
        "updated_at": project["updated_at"] if project else "",
        "workdir": (project or {}).get("workdir") or "",
        "timeout_sec": int(task.get("timeout_sec") or 0),
        "env": env_map(),
        "attempt": 1,
    }
    with _job_lock:
        _jobs.setdefault(node["token"], queue.Queue())
        _jobs[node["token"]].put(job)


def _local_task(run_id, task_id, attempt):
    task = db.one("SELECT * FROM tasks WHERE id=?", (task_id,))
    if not task:
        finish_run(run_id, "failed", error="任务已删除")
        return
    env_row = db.one("SELECT * FROM environments WHERE id=?", (task["env_id"],)) if task.get("env_id") else None
    task = dict(task)
    task["_python"] = system.interpreter(env_row)
    command, cwd = prepare_local_command(task)
    status, code, error = execute_command(
        run_id,
        command,
        cwd,
        build_environ(env_row),
        int(task.get("timeout_sec") or 0),
        int(task.get("silent_timeout_sec") or 0),
    )
    finish_run(run_id, status, code, error)
    _finish_task_attempt(task, status, error, attempt)


def _finish_task_attempt(task, status, error, attempt):
    db.execute("UPDATE tasks SET last_status=?, updated_at=? WHERE id=?", (status, db.now(), task["id"]))
    retries = int(task.get("retry") or 0)
    will_retry = status == "failed" and attempt <= retries
    if not will_retry and status != "stopped":
        notify.notify_run(task["name"], status, error, "重试" if attempt > 1 else "调度")
    if will_retry:
        try:
            launch_task(task["id"], "retry", attempt + 1)
        except AppError:
            notify.notify_run(task["name"], status, error, "重试")


def _remote_task(run_id, task_id, attempt):
    task = db.one("SELECT * FROM tasks WHERE id=?", (task_id,))
    node = db.one("SELECT * FROM worker_nodes WHERE id=?", (task.get("node_id"),)) if task else None
    if not task or not node:
        finish_run(run_id, "failed", error="任务或节点已删除")
        return
    workdir = (task.get("workdir") or "").strip() or (node.get("remote_dir") or "").strip()
    try:
        command = remote.with_python(task.get("command") or "", node.get("python_cmd") or "python3")
    except remote.RemoteError as exc:
        finish_run(run_id, "failed", error=str(exc))
        _finish_task_attempt(task, "failed", str(exc), attempt)
        return
    script = remote.remote_command(command, workdir, env_map())
    path = log_file(run_id)
    db.execute("UPDATE runs SET status=?, started_at=?, log_path=? WHERE id=?", ("running", db.now(), str(path), run_id))

    def register(proc):
        with _proc_lock:
            _processes[run_id] = proc

    try:
        code, output = remote.run_command(node, script, timeout=int(task.get("timeout_sec") or 0), register=register)
    except remote.RemoteError as exc:
        output, code = str(exc), 1
        status, error = "failed", str(exc)
    else:
        if run_id in _cancels:
            status, error = "stopped", "已手动停止"
        elif code == 0:
            failure = detect_log_failure(output)
            if failure:
                status, error = "failed", failure
            else:
                status, error = "success", ""
        else:
            status, error = "failed", f"退出码 {code}"
    finally:
        with _proc_lock:
            _processes.pop(run_id, None)
        _cancels.discard(run_id)
    path.write_text(output or "", encoding="utf-8", errors="replace")
    finish_run(run_id, status, code, error)
    db.execute(
        "UPDATE worker_nodes SET status=?, last_seen=? WHERE id=?",
        ("online" if status == "success" else "offline", db.now(), node["id"]),
    )
    _finish_task_attempt(task, status, error, attempt)


def execute_command(run_id, command, cwd, environ, timeout_sec, silent_timeout_sec=0):
    path = log_file(run_id)
    db.execute("UPDATE runs SET status=?, started_at=?, log_path=? WHERE id=?", ("running", db.now(), str(path), run_id))
    if not command or not str(command).strip():
        path.write_text("没有可执行的命令\n", encoding="utf-8")
        return "failed", 1, "没有可执行的命令"
    try:
        proc = system.popen_command(
            command,
            cwd=cwd if cwd and os.path.isdir(cwd) else None,
            env=environ,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            creationflags=system.hidden_creationflags(),
        )
    except OSError as exc:
        path.write_text(str(exc), encoding="utf-8")
        return "failed", 1, str(exc)
    with _proc_lock:
        _processes[run_id] = proc
    timed_out = {"value": False}
    stopped = {"value": False}

    def killer():
        if proc.poll() is None:
            timed_out["value"] = True
            system.kill_tree(proc.pid)

    timer = None
    if timeout_sec > 0:
        timer = threading.Timer(timeout_sec, killer)
        timer.daemon = True
        timer.start()
    done_marker = {"value": False}
    fatal = {"value": None}
    silent = {"value": False}
    tail = ""
    silent_minutes = silent_timeout_sec // 60
    silent_label = f"{silent_minutes} 分钟" if silent_minutes else f"{silent_timeout_sec} 秒"
    lines = queue.Queue()

    def reader():
        try:
            while True:
                chunk = proc.stdout.readline()
                if not chunk:
                    break
                lines.put(chunk)
        except (OSError, ValueError):
            pass
        finally:
            lines.put(None)

    threading.Thread(target=reader, daemon=True).start()
    try:
        with path.open("w", encoding="utf-8", errors="replace") as handle:
            while True:
                if run_id in _cancels:
                    stopped["value"] = True
                    system.kill_tree(proc.pid)
                    break
                try:
                    chunk = lines.get(timeout=silent_timeout_sec) if silent_timeout_sec > 0 else lines.get()
                except queue.Empty:
                    # 长时间没有任何输出：脚本疑似卡死，停止进程。
                    silent["value"] = True
                    handle.write(f"\n[调度器] 超过{silent_label}没有日志输出，疑似卡死，已自动停止进程\n")
                    handle.flush()
                    system.kill_tree(proc.pid)
                    break
                if chunk is None:
                    break
                text = chunk.decode("utf-8", "replace")
                handle.write(text)
                handle.flush()
                # 错误级别的日志行：脚本已判定调用失败，立即停止进程。
                if _ERROR_LINE.search(text):
                    fatal["value"] = _errline_reason(text)
                    handle.write("\n[调度器] 检测到错误日志，已自动停止进程\n")
                    handle.flush()
                    system.kill_tree(proc.pid)
                    break
                # 脚本明确打印完成标记：接口调用已结束，立即停止进程树。
                tail = (tail + text)[-4000:]
                if DONE_MARKER in tail:
                    done_marker["value"] = True
                    handle.write("\n[调度器] 检测到完成标记，已自动停止进程\n")
                    handle.flush()
                    system.kill_tree(proc.pid)
                    break
        code = proc.wait()
        stopped["value"] = stopped["value"] or run_id in _cancels
    finally:
        if timer:
            timer.cancel()
        with _proc_lock:
            _processes.pop(run_id, None)
        _cancels.discard(run_id)
    if timed_out["value"]:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"\n[超时] 已超过 {timeout_sec} 秒并结束进程\n")
        return "failed", code, f"超时（{timeout_sec} 秒）"
    if stopped["value"]:
        return "stopped", code, "已手动停止"
    if silent["value"]:
        return "failed", code, f"超过{silent_label}没有日志输出，疑似卡死"
    if fatal["value"]:
        return "failed", code, fatal["value"]
    if done_marker["value"]:
        # 完成标记触发的结束不按退出码判断，只看日志里有没有失败信号。
        failure = detect_log_failure(_log_tail(path))
        if failure:
            return "failed", code, failure
        return "success", 0, ""
    if code == 0:
        failure = detect_log_failure(_log_tail(path))
        if failure:
            return "failed", code, failure
        return "success", code, ""
    return "failed", code, f"退出码 {code}"


def stop_run(run_id):
    run = db.one("SELECT * FROM runs WHERE id=?", (run_id,))
    if not run:
        raise AppError("记录不存在", 404)
    if run["status"] not in ("queued", "running"):
        return
    _cancels.add(run_id)
    with _proc_lock:
        proc = _processes.get(run_id)
    if proc and proc.poll() is None:
        system.kill_tree(proc.pid)
    if run["status"] == "queued":
        finish_run(run_id, "stopped", error="排队时已取消")
        _cancels.discard(run_id)
    else:
        # 立即把记录标记为已停止，界面不用等执行线程收尾。
        db.execute("UPDATE runs SET status='stopped', error='已手动停止', finished_at=? WHERE id=?", (db.now(), run_id))


def poll_job(token):
    with _job_lock:
        bucket = _jobs.get(token)
        if not bucket:
            return None
        while True:
            try:
                job = bucket.get_nowait()
            except queue.Empty:
                return None
            if job.get("run_id") in _cancels:
                continue
            return job


def enqueue_syncs(node_id, project_ids):
    stamp = db.now()
    ids = []
    for project_id in project_ids:
        existing = db.one(
            "SELECT id FROM node_syncs WHERE node_id=? AND project_id=? AND status IN ('pending','syncing')",
            (node_id, project_id),
        )
        if existing:
            ids.append(existing["id"])
            continue
        sync_id = db.execute(
            """INSERT INTO node_syncs(node_id, project_id, status, message, created_at, updated_at)
               VALUES(?,?,?,?,?,?)""",
            (node_id, project_id, "pending", "", stamp, stamp),
        )
        ids.append(sync_id)
    return ids


def take_sync(node_id):
    missing = db.query(
        """SELECT s.id FROM node_syncs s
           LEFT JOIN projects p ON p.id=s.project_id
           WHERE s.node_id=? AND s.status IN ('pending','syncing') AND p.id IS NULL""",
        (node_id,),
    )
    if missing:
        stamp = db.now()
        for row in missing:
            db.execute(
                "UPDATE node_syncs SET status='failed', message=?, finished_at=?, updated_at=? WHERE id=?",
                ("项目已删除", stamp, stamp, row["id"]),
            )
    cutoff = (datetime.now() - timedelta(minutes=3)).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    row = db.one(
        """SELECT s.id, s.project_id, p.name AS project_name, p.updated_at
           FROM node_syncs s
           JOIN projects p ON p.id=s.project_id
           WHERE s.node_id=? AND (s.status='pending' OR (s.status='syncing' AND s.updated_at<=?))
           ORDER BY s.id LIMIT 1""",
        (node_id, cutoff),
    )
    if not row:
        return None
    db.execute("UPDATE node_syncs SET status='syncing', updated_at=? WHERE id=?", (db.now(), row["id"]))
    return {
        "sync_id": row["id"],
        "project_id": row["project_id"],
        "project_name": row["project_name"],
        "updated_at": row["updated_at"] or "",
    }


def finish_sync(node_id, sync_id, status, message):
    if status not in ("success", "failed"):
        status = "failed"
    stamp = db.now()
    db.execute(
        "UPDATE node_syncs SET status=?, message=?, finished_at=?, updated_at=? WHERE id=? AND node_id=?",
        (status, (message or "")[:500], stamp, stamp, int(sync_id), int(node_id)),
    )


def pending_cancels():
    return list(_cancels)


def agent_result(run_id, status, exit_code, error, log_text):
    run = db.one("SELECT * FROM runs WHERE id=?", (run_id,))
    if not run:
        return
    path = log_file(run_id)
    path.write_text(log_text or "", encoding="utf-8", errors="replace")
    if run_id in _cancels:
        status = "stopped"
    elif status == "success":
        failure = detect_log_failure(log_text)
        if failure:
            status, error = "failed", failure
    db.execute(
        "UPDATE runs SET status=?, started_at=COALESCE(started_at, ?), finished_at=?, exit_code=?, error=?, log_path=? WHERE id=?",
        (status, db.now(), db.now(), exit_code, (error or "")[:2000], str(path), run_id),
    )
    if run.get("task_id"):
        task = db.one("SELECT * FROM tasks WHERE id=?", (run["task_id"],))
        if task:
            db.execute("UPDATE tasks SET last_status=?, updated_at=? WHERE id=?", (status, db.now(), task["id"]))
            if status != "stopped":
                notify.notify_run(task["name"], status, error, run.get("trigger") or "节点")
            attempt = int(run.get("attempt") or 1)
            if status == "failed" and attempt <= int(task.get("retry") or 0):
                try:
                    launch_task(task["id"], "retry", attempt + 1)
                except AppError:
                    pass
    _cancels.discard(run_id)


def zip_project(project_id, dest):
    project = db.one("SELECT * FROM projects WHERE id=?", (project_id,))
    if not project:
        raise AppError("项目不存在", 404)
    root = Path(project["path"])
    if dest.exists():
        dest.unlink()
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as archive:
        if root.exists():
            for file in root.rglob("*"):
                if not file.is_file():
                    continue
                if any(part in {".git", "__pycache__", "node_modules", ".venv", "venv"} for part in file.parts):
                    continue
                archive.write(file, file.relative_to(root).as_posix())
    return project


def _auth_git_url(url, username, password):
    if not username:
        return url
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.port:
        host += f":{parts.port}"
    netloc = f"{quote(username)}:{quote(password or '')}@{host}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))


def sync_project(project_id):
    project = db.one("SELECT * FROM projects WHERE id=?", (project_id,))
    if not project:
        raise AppError("项目不存在", 404)
    if not project.get("git_url"):
        raise AppError("这个项目没有 Git 地址")
    branch = project.get("git_branch") or "main"
    if not all(ch.isalnum() or ch in "._/-" for ch in branch):
        raise AppError("分支名不合法")
    git = shutil.which("git")
    if not git:
        raise AppError("本机没有找到 git 命令")
    path = Path(project["path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    url = _auth_git_url(project["git_url"], project.get("git_username"), project.get("git_password"))
    if (path / ".git").exists():
        cmd = [git, "-C", str(path), "pull", "origin", branch]
    else:
        if path.exists() and any(path.iterdir()):
            raise AppError("目录不是空的，无法克隆 Git 仓库")
        if path.exists():
            path.rmdir()
        cmd = [git, "clone", "--branch", branch, "--single-branch", url, str(path)]
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=system.hidden_creationflags(), timeout=180)
    except subprocess.TimeoutExpired as exc:
        raise AppError("Git 同步超时") from exc
    message = ((done.stdout or "") + (done.stderr or "")).strip()
    status = "success" if done.returncode == 0 else "failed"
    db.execute(
        "UPDATE projects SET last_sync_at=?, last_sync_status=?, updated_at=? WHERE id=?",
        (db.now(), message[-1000:], db.now(), project_id),
    )
    if done.returncode != 0:
        raise AppError(message[-500:] or "Git 同步失败")
    return message[-1000:]


def _set_workflow_state(run_row_id, states, status=None, error="", result=None):
    fields = ["node_states=?"]
    args = [json.dumps(states, ensure_ascii=False, default=str)]
    if status:
        fields.append("status=?")
        args.append(status)
    if error:
        fields.append("error=?")
        args.append(error[:2000])
    if result is not None:
            fields.append("result=?")
            args.append(json.dumps(result, ensure_ascii=False, default=str))
    if status in ("success", "failed", "stopped"):
        fields.append("finished_at=?")
        args.append(db.now())
    args.append(run_row_id)
    db.execute(f"UPDATE workflow_runs SET {', '.join(fields)} WHERE id=?", args)


def start_workflow(workflow_id, trigger="manual", inputs=None, wait=0):
    workflow = db.one("SELECT * FROM workflows WHERE id=?", (workflow_id,))
    if not workflow:
        raise AppError("流程不存在", 404)
    graph = db.loads(workflow["graph"], {"nodes": [], "edges": []})
    if not graph.get("nodes"):
        raise AppError("流程里还没有节点")
    run_id = db.execute(
        """INSERT INTO workflow_runs(workflow_id, status, trigger, version, inputs, result, node_states, started_at, created_at)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        (
            workflow_id,
            "running",
            trigger,
            workflow.get("version") or 1,
            json.dumps(inputs or {}, ensure_ascii=False),
            "{}",
            "{}",
            db.now(),
            db.now(),
        ),
    )
    holder = {"done": threading.Event(), "row": None}

    def runner():
        try:
            _run_workflow(run_id, graph, inputs or {}, holder)
        except Exception as exc:  # noqa: BLE001
            _set_workflow_state(run_id, {}, "failed", str(exc))
        finally:
            holder["done"].set()

    threading.Thread(target=runner, daemon=True).start()
    if wait:
        holder["done"].wait(wait)
    return run_id


def _ancestors(node_id, edges):
    incoming = {}
    for edge in edges:
        incoming.setdefault(edge["to"], []).append(edge["from"])
    seen = set()
    stack = list(incoming.get(node_id, []))
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(incoming.get(cur, []))
    return seen


def _resolve_args(node, inputs, outputs, edges):
    kwargs = {}
    allowed = _ancestors(node["id"], edges) if edges is not None else set(outputs)
    for arg in node.get("args") or []:
        name = (arg.get("name") or "").strip()
        if not name:
            continue
        source = arg.get("source") or "input"
        if source == "node":
            ref = arg.get("node_id") or arg.get("ref")
            if ref not in outputs:
                raise AppError(f"节点 {node.get('name')} 缺少上游输出 {ref}")
            if edges is not None and ref not in allowed and ref != node["id"]:
                raise AppError(f"参数 {name} 只能引用上游节点")
            payload = outputs[ref]
            key = (arg.get("key") or "result").strip()
            if isinstance(payload, dict) and key in payload:
                kwargs[name] = payload[key]
            else:
                kwargs[name] = payload
        else:
            key = (arg.get("key") or name).strip()
            kwargs[name] = (inputs or {}).get(key, (inputs or {}).get(name))
    return kwargs


def _run_workflow(workflow_run_id, graph, inputs, holder):
    nodes = {node["id"]: node for node in graph.get("nodes") or []}
    edges = graph.get("edges") or []
    incoming = {node_id: 0 for node_id in nodes}
    children = {node_id: [] for node_id in nodes}
    for edge in edges:
        if edge.get("from") in nodes and edge.get("to") in nodes and edge["from"] != edge["to"]:
            incoming[edge["to"]] += 1
            children[edge["from"]].append(edge["to"])
    states = {}
    outputs = {}
    failed = {"error": ""}
    lock = threading.Lock()
    pending = {"count": len(nodes)}
    ready = [node_id for node_id, degree in incoming.items() if degree == 0]

    def finish_all(status, error=""):
        result = {"nodes": outputs}
        _set_workflow_state(workflow_run_id, states, status, error, result)
        if status in ("success", "failed"):
            wf = db.one("SELECT name FROM workflows WHERE id=(SELECT workflow_id FROM workflow_runs WHERE id=?)", (workflow_run_id,))
            notify.notify_run("流程 " + (wf["name"] if wf else str(workflow_run_id)), status, error, "流程")
        holder["done"].set()

    if not ready and nodes:
        finish_all("failed", "流程存在循环依赖")
        return

    def run_node(node_id):
        node = nodes[node_id]
        states[node_id] = {"status": "running", "started_at": db.now(), "name": node.get("name") or node_id}
        _set_workflow_state(workflow_run_id, states)
        try:
            kwargs = _resolve_args(node, inputs, outputs, edges)
            status, output, error, run_id = _execute_node(node, kwargs, workflow_run_id)
        except Exception as exc:  # noqa: BLE001 - 节点失败要写进流程状态
            status, output, error, run_id = "failed", None, str(exc), None
        with lock:
            states[node_id].update({"status": status, "finished_at": db.now(), "error": error or "", "run_id": run_id, "output": output})
            if status == "success":
                outputs[node_id] = output
                for child in children.get(node_id, []):
                    incoming[child] -= 1
                    if incoming[child] == 0 and not failed["error"]:
                        ready.append(child)
            else:
                failed["error"] = error or f"节点 {node.get('name')} 失败"
            pending["count"] -= 1
            _set_workflow_state(workflow_run_id, states)

    while pending["count"] > 0 and not failed["error"]:
        batch = list(ready)
        ready.clear()
        if not batch:
            failed["error"] = "流程存在循环依赖或上游失败"
            break
        threads = []
        for node_id in batch:
            thread = threading.Thread(target=run_node, args=(node_id,), daemon=True)
            thread.start()
            threads.append(thread)
        for thread in threads:
            thread.join()
    if failed["error"]:
        finish_all("failed", failed["error"])
    elif any(item.get("status") == "stopped" for item in states.values()):
        finish_all("stopped", "已停止")
    else:
        finish_all("success")


def _execute_node(node, kwargs, workflow_run_id):
    env_row = db.one("SELECT * FROM environments WHERE id=?", (node.get("env_id"),)) if node.get("env_id") else None
    cwd = (node.get("workdir") or "").strip()
    if not cwd and node.get("project_id"):
        project = db.one("SELECT * FROM projects WHERE id=?", (node.get("project_id"),))
        if project:
            if not env_row and project.get("env_id"):
                env_row = db.one("SELECT * FROM environments WHERE id=?", (project["env_id"],))
            cwd = project_cwd(project)
    if not cwd:
        cwd = library_path() or str(DATA)
    mode = node.get("mode") or "command"
    environ = build_environ(env_row)
    if mode == "function":
        script = (node.get("script") or "").strip()
        entry = (node.get("entry") or "main").strip()
        if not script or not entry.isidentifier():
            return "failed", None, "函数模式需要脚本路径和合法的入口函数名", None
        script_path = Path(cwd) / script
        if not script_path.exists():
            return "failed", None, f"找不到脚本 {script}", None
        runner = _write_runner(script_path, entry)
        command = f"\"{system.interpreter(env_row)}\" \"{runner}\""
        environ["WF_ARGS"] = json.dumps(kwargs, ensure_ascii=False, default=str)
    else:
        command = node.get("command") or ""
    pseudo = {"id": None, "command": command}
    run_id = create_run(pseudo, "workflow", workflow_id=node.get("workflow_id"), workflow_run_id=workflow_run_id, command=command)
    db.execute("UPDATE runs SET workflow_id=(SELECT workflow_id FROM workflow_runs WHERE id=?) WHERE id=?", (workflow_run_id, run_id))
    status, code, error = execute_command(run_id, command, cwd, environ, int(node.get("timeout_sec") or 0))
    finish_run(run_id, status, code, error)
    output = _read_result(log_file(run_id))
    return status, output, error, run_id


def _write_runner(script_path, entry):
    folder = DATA / "tmp"
    folder.mkdir(parents=True, exist_ok=True)
    runner = folder / f"call_{secrets.token_hex(8)}.py"
    runner.write_text(
        "\n".join(
            [
                "import importlib.util, json, os, sys",
                f"script = {json.dumps(str(script_path))}",
                "sys.path.insert(0, os.path.dirname(script))",
                "os.chdir(os.path.dirname(script))",
                "spec = importlib.util.spec_from_file_location('wfmod', script)",
                "mod = importlib.util.module_from_spec(spec)",
                "spec.loader.exec_module(mod)",
                f"fn = getattr(mod, {json.dumps(entry)})",
                "kwargs = json.loads(os.environ.get('WF_ARGS') or '{}')",
                "result = fn(**kwargs)",
                "print('___RESULT___')",
                "print(json.dumps({'result': result}, ensure_ascii=False, default=str))",
            ]
        ),
        encoding="utf-8",
    )
    return runner


def _read_result(path):
    if not path.exists():
        return {"result": ""}
    text = path.read_text(encoding="utf-8", errors="replace")
    marker = "___RESULT___"
    if marker in text:
        raw = text.split(marker, 1)[1].strip().splitlines()
        if raw:
            try:
                return json.loads(raw[0])
            except json.JSONDecodeError:
                return {"result": raw[0]}
    return {"result": text[-4000:]}


def tick():
    if not _tick_lock.acquire(blocking=False):
        return
    try:
        current = datetime.now()
        stamp = current.strftime("%Y-%m-%d %H:%M:%S")
        for task in db.query("SELECT * FROM tasks WHERE enabled=1 AND next_run_at IS NOT NULL AND next_run_at<=?", (stamp,)):
            if not deps_ready(task):
                continue
            if running_count(task["id"]) >= int(task.get("max_instances") or 1):
                continue
            nxt = compute_next(task["schedule_type"], 1, task.get("interval_sec"), task.get("cron_expr"), None, current)
            if task["schedule_type"] == "once":
                db.execute("UPDATE tasks SET enabled=0, next_run_at=NULL, updated_at=? WHERE id=?", (db.now(), task["id"]))
            else:
                db.execute("UPDATE tasks SET next_run_at=?, updated_at=? WHERE id=?", (nxt, db.now(), task["id"]))
            try:
                launch_task(task["id"], "schedule")
            except AppError:
                pass
        for workflow in db.query("SELECT * FROM workflows WHERE enabled=1 AND next_run_at IS NOT NULL AND next_run_at<=?", (stamp,)):
            nxt = compute_next(workflow["schedule_type"], 1, workflow.get("interval_sec"), workflow.get("cron_expr"), None, current)
            if workflow["schedule_type"] == "once":
                db.execute("UPDATE workflows SET enabled=0, next_run_at=NULL, updated_at=? WHERE id=?", (db.now(), workflow["id"]))
            else:
                db.execute("UPDATE workflows SET next_run_at=? WHERE id=?", (nxt, workflow["id"]))
            try:
                start_workflow(workflow["id"], "schedule", {})
            except AppError:
                pass
        global _last_metric
        if time.time() - _last_metric >= 30:
            _last_metric = time.time()
            stat = system.sample(DATA)
            db.execute("INSERT INTO metrics(ts, cpu, mem, disk) VALUES(?,?,?,?)", (db.now(), stat["cpu"], stat["mem"], stat["disk"]))
            db.execute("DELETE FROM metrics WHERE id NOT IN (SELECT id FROM metrics ORDER BY id DESC LIMIT 300)")
    finally:
        _tick_lock.release()


def _safe_sync(project_id):
    try:
        sync_project(project_id)
    except AppError:
        pass
    finally:
        _syncing.discard(project_id)


def scheduler():
    system.sample(DATA)
    while not _stop.is_set():
        try:
            tick()
        except Exception as exc:  # noqa: BLE001
            try:
                (DATA / "server.log").open("a", encoding="utf-8").write(f"{db.now()} scheduler {exc}\n")
            except OSError:
                pass
        _stop.wait(1)


def recover():
    stamp = db.now()
    db.execute(
        "UPDATE runs SET status='failed', error='服务重启，执行已中断', finished_at=? WHERE status='running'",
        (stamp,),
    )
    db.execute(
        "UPDATE workflow_runs SET status='failed', error='服务重启，执行已中断', finished_at=? WHERE status='running'",
        (stamp,),
    )
    db.execute(
        "UPDATE runs SET status='failed', error='服务重启，排队已取消', finished_at=? WHERE status='queued' AND node_key IN ('', 'local')",
        (stamp,),
    )
    for row in db.query("SELECT id, task_id, node_key FROM runs WHERE status='queued' AND node_key NOT IN ('', 'local')"):
        node = db.one("SELECT * FROM worker_nodes WHERE token=?", (row["node_key"],))
        task = db.one("SELECT * FROM tasks WHERE id=?", (row["task_id"],))
        if node and task:
            _enqueue(node, task, row["id"])
        else:
            finish_run(row["id"], "failed", error="工作节点已不存在")


def start():
    DATA.mkdir(parents=True, exist_ok=True)
    recover()
    threading.Thread(target=scheduler, name="scheduler", daemon=True).start()


def shutdown():
    _stop.set()
    with _proc_lock:
        procs = list(_processes.items())
    for run_id, proc in procs:
        system.kill_tree(proc.pid)
        finish_run(run_id, "stopped", error="服务关闭")
