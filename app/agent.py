"""轻量工作节点。主动向主控拉取任务，不需要 Docker。"""

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from app import system
from app.config import DATA


def _request(method, url, payload=None, timeout=30):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
        if not body:
            return {}
        return json.loads(body.decode("utf-8"))


def _download(master, token, project_id, updated_at, cache: Path, force=False):
    stamp = cache / ".stamp"
    if not force and stamp.exists() and stamp.read_text(encoding="utf-8").strip() == (updated_at or "") and any(cache.iterdir()):
        return
    url = f"{master}/api/agent/bundle/{project_id}?token={token}"
    with urllib.request.urlopen(url, timeout=120) as resp:
        blob = resp.read()
    if cache.exists():
        for child in cache.iterdir():
            if child.is_file():
                child.unlink()
            else:
                shutil.rmtree(child, ignore_errors=True)
    cache.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        root = cache.resolve()
        for info in archive.infolist():
            target = (root / info.filename).resolve()
            if target != root and root not in target.parents:
                raise ValueError("项目压缩包路径非法")
        archive.extractall(cache)
    stamp.write_text(updated_at or "", encoding="utf-8")


def _sync_project(master, token, sync, cache_root):
    try:
        cache = cache_root / str(sync["project_id"])
        _download(master, token, sync["project_id"], sync.get("updated_at") or "", cache, force=True)
        status, message = "success", "已同步 " + (sync.get("project_name") or "")
    except Exception as exc:  # noqa: BLE001 - 同步失败要回报主控
        status, message = "failed", str(exc)
    try:
        _request(
            "POST",
            f"{master}/api/agent/sync",
            {"token": token, "sync_id": sync.get("sync_id"), "status": status, "message": message},
        )
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
        pass


def _run(master, token, job, cwd):
    env = os.environ.copy()
    env.update(job.get("env") or {})
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    timeout = int(job.get("timeout_sec") or 0)
    try:
        proc = subprocess.Popen(
            job.get("command") or "",
            shell=True,
            cwd=cwd if cwd and os.path.isdir(cwd) else None,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            creationflags=system.hidden_creationflags(),
        )
    except OSError as exc:
        return "failed", 1, str(exc), str(exc)
    chunks = []
    stopped = {"value": False}

    def watch():
        started = time.time()
        while proc.poll() is None:
            if timeout and time.time() - started > timeout:
                system.kill_tree(proc.pid)
                stopped["value"] = "timeout"
                return
            try:
                data = _request("POST", f"{master}/api/agent/heartbeat", {"token": token, "quiet": True})
                if job["run_id"] in (data.get("cancel") or []):
                    stopped["value"] = "cancel"
                    system.kill_tree(proc.pid)
                    return
            except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
                pass
            time.sleep(2)

    threading.Thread(target=watch, daemon=True).start()
    while True:
        piece = proc.stdout.read(4096)
        if not piece:
            break
        chunks.append(piece)
    code = proc.wait()
    log = b"".join(chunks).decode("utf-8", "replace")[-500_000:]
    if stopped["value"] == "timeout":
        return "failed", code, "超时", log
    if stopped["value"] == "cancel":
        return "stopped", code, "已在主控停止", log
    if code == 0:
        return "success", code, "", log
    return "failed", code, f"退出码 {code}", log


def serve(master, token, name):
    master = master.rstrip("/")
    cache_root = DATA / "agent_cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    host = socket.gethostname()
    platform = sys.platform
    print(f"工作节点已连接 {master} ，名称 {name}")
    while True:
        try:
            stat = system.sample(cache_root)
            _request(
                "POST",
                f"{master}/api/agent/heartbeat",
                {"token": token, "name": name, "platform": platform, "host": host, "cpu": stat["cpu"], "mem": stat["mem"], "disk": stat["disk"]},
            )
            data = _request("POST", f"{master}/api/agent/poll", {"token": token})
            sync = data.get("sync")
            if sync:
                _sync_project(master, token, sync, cache_root)
                continue
            job = data.get("job")
            if not job:
                time.sleep(2)
                continue
            cwd = None
            if job.get("project_id"):
                cache = cache_root / str(job["project_id"])
                _download(master, token, job["project_id"], job.get("updated_at") or "", cache)
                work = (job.get("workdir") or "").lstrip("/\\")
                cwd = str(cache / work) if work else str(cache)
            status, code, error, log = _run(master, token, job, cwd)
            _request(
                "POST",
                f"{master}/api/agent/result",
                {"token": token, "run_id": job["run_id"], "status": status, "exit_code": code, "error": error, "log": log},
            )
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"与主控通信失败：{exc}")
            time.sleep(5)
