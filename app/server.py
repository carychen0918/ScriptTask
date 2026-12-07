"""本地 HTTP 服务。只监听本机，浏览器窗口当作桌面界面。"""

import json
import os
import platform
import re
import time
import shutil
import subprocess
import threading
import traceback
import urllib.parse
import zipfile
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path

from app import access, assistant, cronutil, db, engine, notify, system
from app.config import APP_NAME, DATA, VERSION, WEB

MAX_BODY = 512 * 1024 * 1024
TEXT_EXT = {".py", ".txt", ".md", ".json", ".yml", ".yaml", ".ini", ".toml", ".js", ".css", ".html", ".xml", ".csv", ".cfg", ".sh", ".bat", ".ps1", ".env", ".in"}
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".idea", ".mypy_cache"}
WEEK = "一二三四五六日"


class Runtime:
    host = "127.0.0.1"
    port = 8731
    httpd = None
    stop = None
    booted = time.time()
    hour_cache = {}


def _stamp_day(days_ago=0):
    return (datetime.now() - timedelta(days=days_ago)).strftime("%Y-%m-%d")


def _public_user(user):
    return {
        "id": user["id"],
        "username": user["username"],
        "role": user["role"],
        "permissions": sorted(access.permissions(user)),
        "created_at": user["created_at"],
    }


def _mask_project(row):
    item = dict(row)
    item["has_git_password"] = bool(item.get("git_password"))
    item["git_password"] = ""
    item["collaborators"] = db.loads(item.get("collaborators"), [])
    return item


def _mask_env(row):
    item = dict(row)
    item["collaborators"] = db.loads(item.get("collaborators"), [])
    return item


def _merge_secret(new, old):
    if new is None or new == "" or str(new).startswith("******"):
        return old or ""
    if new == "-":
        return ""
    return new


def _projects_for(user):
    return [row for row in db.query("SELECT * FROM projects ORDER BY id DESC") if access.project_visible(user, row)]


def _envs_for(user):
    return [row for row in db.query("SELECT * FROM environments ORDER BY id DESC") if access.env_visible(user, row)]


def _must_project(user, project_id):
    row = db.one("SELECT * FROM projects WHERE id=?", (int(project_id),))
    if not row or not access.project_visible(user, row):
        raise engine.AppError("项目不存在", 404)
    return row


def _must_task(user, task_id):
    row = db.one("SELECT * FROM tasks WHERE id=?", (int(task_id),))
    projects = {item["id"]: item for item in db.query("SELECT * FROM projects")}
    if not row or not access.task_visible(user, row, projects):
        raise engine.AppError("任务不存在", 404)
    return row


def _inside_project(project, rel):
    rel = (rel or "").replace("\\", "/").lstrip("/")
    if not rel or rel.startswith("../") or "/../" in f"/{rel}/":
        raise engine.AppError("路径不合法")
    root = Path(project["path"]).resolve()
    target = (root / rel).resolve()
    if not system.inside(root, target):
        raise engine.AppError("路径越出了项目目录")
    return root, target, rel


def _safe_unzip(blob, dest: Path):
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(BytesIO(blob)) as archive:
        for info in archive.infolist():
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or ".." in Path(name).parts:
                raise engine.AppError("压缩包包含非法路径")
            target = (dest / name).resolve()
            if target != dest.resolve() and not system.inside(dest, target):
                raise engine.AppError("压缩包包含非法路径")
        archive.extractall(dest)
    children = [item for item in dest.iterdir() if item.name != "__MACOSX"]
    if len(children) == 1 and children[0].is_dir():
        return children[0].name
    return ""


def _slug(name):
    text = re.sub(r"[^\w\-]+", "-", name, flags=re.UNICODE).strip("-")
    return (text or "project")[:40]


def _new_dir(name):
    folder = DATA / "projects" / f"{int(datetime.now().timestamp())}-{_slug(name)}"
    folder.mkdir(parents=True, exist_ok=False)
    return folder


def _write_template(folder: Path, template: str):
    if template == "blank":
        (folder / "main.py").write_text("def main():\n    print('ok')\n    return {'ok': True}\n\nif __name__ == '__main__':\n    main()\n", encoding="utf-8")
        return
    if template == "fetch":
        (folder / "main.py").write_text(
            "import urllib.request\n\ndef main(url='https://example.com'):\n    with urllib.request.urlopen(url, timeout=20) as resp:\n        text = resp.read(800).decode('utf-8', 'replace')\n    print(text[:300])\n    return {'url': url, 'length': len(text)}\n\nif __name__ == '__main__':\n    main()\n",
            encoding="utf-8",
        )
        return
    if template == "browser":
        (folder / "main.py").write_text(
            "def main(url='https://example.com'):\n    try:\n        from playwright.sync_api import sync_playwright\n    except ImportError:\n        print('请先在环境页安装 playwright，并执行 playwright install')\n        return {'ok': False}\n    with sync_playwright() as pw:\n        browser = pw.chromium.launch(headless=True)\n        page = browser.new_page()\n        page.goto(url, timeout=30000)\n        title = page.title()\n        print(title)\n        browser.close()\n    return {'title': title, 'url': url}\n\nif __name__ == '__main__':\n    main()\n",
            encoding="utf-8",
        )
        return
    (folder / "main.py").write_text(
        "import os\nfrom datetime import datetime\n\ndef main(name='ScriptTask'):\n    print(f\"[{datetime.now():%Y-%m-%d %H:%M:%S}] hello {name}\")\n    print('APP_ENV =', os.getenv('APP_ENV', ''))\n    return {'name': name, 'env': os.getenv('APP_ENV', '')}\n\nif __name__ == '__main__':\n    print(main())\n",
        encoding="utf-8",
    )


def _parse_multipart(body, content_type):
    match = re.search(r'boundary=(?:"([^"]+)"|([^;]+))', content_type or "")
    if not match:
        raise engine.AppError("不是有效的上传数据")
    boundary = (match.group(1) or match.group(2)).strip().encode()
    parsed = {"fields": {}, "files": {}}
    for part in body.split(b"--" + boundary):
        if b"Content-Disposition" not in part:
            continue
        head, _, data = part.partition(b"\r\n\r\n")
        if data.endswith(b"\r\n"):
            data = data[:-2]
        disp = head.decode("utf-8", "replace")
        name_match = re.search(r'name="([^"]+)"', disp)
        if not name_match:
            continue
        file_match = re.search(r'filename="([^"]*)"', disp)
        if file_match and file_match.group(1):
            item = {"filename": Path(file_match.group(1)).name, "data": data}
            parsed["files"][name_match.group(1)] = item
            parsed.setdefault("file_groups", {}).setdefault(name_match.group(1), []).append(item)
        else:
            parsed["fields"][name_match.group(1)] = data.decode("utf-8", "replace")
    parsed.setdefault("file_groups", {})
    return parsed


def _task_values(data, user, existing=None):
    name = (data.get("name") or "").strip()
    command = (data.get("command") or "").strip()
    if not name:
        raise engine.AppError("请填写任务名称")
    if not command:
        raise engine.AppError("请填写执行命令")
    schedule_type = data.get("schedule_type") or "manual"
    if schedule_type not in {"manual", "interval", "once", "cron"}:
        raise engine.AppError("调度方式不正确")
    interval_sec = int(data.get("interval_sec") or 0)
    timeout_sec = int(data.get("timeout_sec") or 0)
    silent_timeout_sec = int(data.get("silent_timeout_sec") or 0)
    retry = int(data.get("retry") or 0)
    max_instances = int(data.get("max_instances") or 1)
    if not 1 <= max_instances <= 20:
        raise engine.AppError("并发实例数需要在 1 到 20 之间")
    if not 0 <= retry <= 10:
        raise engine.AppError("重试次数需要在 0 到 10 之间")
    if timeout_sec < 0 or interval_sec < 0 or silent_timeout_sec < 0:
        raise engine.AppError("时间不能为负数")
    same = db.one("SELECT id FROM tasks WHERE name=? AND id!=?", (name, int(existing["id"]) if existing else 0))
    if same:
        raise engine.AppError("已有同名任务")
    depends = []
    for item in data.get("depends_on") or []:
        depends.append(int(item))
    if existing and existing["id"] in depends:
        raise engine.AppError("任务不能依赖自己")
    node_id = int(data["node_id"]) if data.get("node_id") else None
    if node_id and not db.one("SELECT id FROM worker_nodes WHERE id=?", (node_id,)):
        raise engine.AppError("工作节点不存在")
    env_id = int(data["env_id"]) if data.get("env_id") else None
    if env_id:
        env = db.one("SELECT * FROM environments WHERE id=?", (env_id,))
        if not env or not access.env_visible(user, env):
            raise engine.AppError("环境不存在")
    enabled = 1 if data.get("enabled", True) else 0
    run_at = engine.norm_dt(data.get("run_at")) if data.get("run_at") else None
    next_run = engine.compute_next(schedule_type, enabled, interval_sec, data.get("cron_expr") or "", run_at)
    return {
        "name": name,
        "description": (data.get("description") or "").strip(),
        "project_id": None,
        "env_id": env_id,
        "command": command,
        "schedule_type": schedule_type,
        "interval_sec": interval_sec,
        "cron_expr": (data.get("cron_expr") or "").strip(),
        "run_at": run_at,
        "depends_on": json.dumps(depends),
        "enabled": enabled,
        "timeout_sec": timeout_sec,
        "retry": retry,
        "max_instances": max_instances,
        "node_id": node_id,
        "next_run_at": next_run,
        "workdir": (data.get("workdir") or "").strip()[:300],
        "silent_timeout_sec": silent_timeout_sec,
    }


def _clean_graph(graph):
    if not isinstance(graph, dict):
        raise engine.AppError("流程图格式不正确")
    nodes, seen = [], set()
    for node in graph.get("nodes") or []:
        if not isinstance(node, dict) or not node.get("id"):
            continue
        node_id = str(node["id"])[:40]
        if node_id in seen:
            continue
        seen.add(node_id)
        args = node.get("args") if isinstance(node.get("args"), list) else []
        nodes.append({
            "id": node_id,
            "name": str(node.get("name") or "节点")[:80],
            "x": int(node.get("x") or 40),
            "y": int(node.get("y") or 40),
            "project_id": int(node["project_id"]) if node.get("project_id") else None,
            "env_id": int(node["env_id"]) if node.get("env_id") else None,
            "mode": "function" if node.get("mode") == "function" else "command",
            "script": str(node.get("script") or ""),
            "entry": str(node.get("entry") or "main"),
            "command": str(node.get("command") or ""),
            "workdir": str(node.get("workdir") or "")[:300],
            "timeout_sec": int(node.get("timeout_sec") or 0),
            "args": args,
        })
    edges = []
    for edge in graph.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        src, dst = str(edge.get("from")), str(edge.get("to"))
        item = {"from": src, "to": dst}
        if src in seen and dst in seen and src != dst and item not in edges:
            edges.append(item)
    return {"nodes": nodes, "edges": edges}


def _schedule_fields(data):
    schedule_type = data.get("schedule_type") or "manual"
    if schedule_type not in {"manual", "interval", "once", "cron"}:
        raise engine.AppError("调度方式不正确")
    interval_sec = int(data.get("interval_sec") or 0)
    run_at = engine.norm_dt(data.get("run_at")) if data.get("run_at") else None
    enabled = 1 if data.get("enabled") else 0
    next_run = engine.compute_next(schedule_type, enabled, interval_sec, data.get("cron_expr") or "", run_at)
    return schedule_type, interval_sec, (data.get("cron_expr") or "").strip(), run_at, enabled, next_run


def _pip_spec(line):
    text = line.strip()
    lower = text.lower()
    for prefix in ("python3 -m pip install ", "python -m pip install ", "pip3 install ", "pip install "):
        if lower.startswith(prefix):
            return text[len(prefix):].strip()
    return text


def _dist_name(name):
    lower = (name or "").lower()
    return lower.endswith((".whl", ".tar.gz", ".zip", ".tgz", ".tar.bz2"))


def _dist_files(folder: Path):
    if not folder.is_dir():
        raise engine.AppError("离线目录不存在")
    return [item for item in sorted(folder.iterdir(), key=lambda path: path.name.lower()) if item.is_file() and _dist_name(item.name)]


def _pip(env_row, spec_text, index, job_id, offline_dir=None):
    lines = []
    for line in (spec_text or "").splitlines():
        text = _pip_spec(line)
        if text and not text.startswith("#"):
            lines.append(text)
    offline = Path(offline_dir) if offline_dir else None
    wheels = _dist_files(offline) if offline else []
    if not lines and not wheels:
        raise engine.AppError("请填写要安装的插件，或提供离线包")
    python = system.interpreter(env_row)
    if not python or not Path(python).is_file():
        raise engine.AppError(f"这个环境的解释器不存在：{python or '未设置'}")
    if Path(python).name.lower() in {"scripttask.exe", "scripttask"}:
        raise engine.AppError("这个环境指向的是 ScriptTask 本身，不是 Python。请新建环境并选择 python.exe")
    engine.append_job_log(job_id, f"环境：{env_row.get('name') or env_row.get('id')}\n解释器：{python}\n")
    if offline:
        engine.append_job_log(job_id, f"离线安装，不访问网络\n目录：{offline}\n")
    probe = subprocess.run([python, "-m", "pip", "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=system.hidden_creationflags())
    if probe.returncode != 0:
        detail = ((probe.stdout or "") + (probe.stderr or "")).strip()
        raise engine.AppError("这个环境里没有可用的 pip" + (f"：{detail[:300]}" if detail else ""))
    folder = DATA / "tmp"
    folder.mkdir(parents=True, exist_ok=True)
    cmd = [python, "-m", "pip", "install", "--disable-pip-version-check"]
    if offline:
        cmd += ["--no-index", "--find-links", str(offline)]
        if lines:
            req = folder / f"req-{job_id}.txt"
            req.write_text("\n".join(lines) + "\n", encoding="utf-8")
            cmd += ["-r", str(req)]
        else:
            cmd += [str(item) for item in wheels]
    else:
        if not lines:
            raise engine.AppError("请填写要安装的插件")
        req = folder / f"req-{job_id}.txt"
        req.write_text("\n".join(lines) + "\n", encoding="utf-8")
        cmd += ["-r", str(req)]
        if index:
            host = urllib.parse.urlparse(index).hostname
            cmd += ["-i", index]
            if host:
                cmd += ["--trusted-host", host]
    engine.append_job_log(job_id, "命令：" + " ".join(cmd) + "\n")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", creationflags=system.hidden_creationflags())
    for line in proc.stdout:
        engine.append_job_log(job_id, line)
    code = proc.wait()
    if code != 0:
        raise engine.AppError(f"pip 安装失败，退出码 {code}")


def _build_env(job_id, env_id, python_path, make_venv, packages, index):
    try:
        engine.append_job_log(job_id, f"使用解释器 {python_path}\n")
        venv_path = ""
        if make_venv:
            venv_path = str(DATA / "venvs" / str(env_id))
            if Path(venv_path).exists():
                shutil.rmtree(venv_path)
            engine.append_job_log(job_id, "正在创建虚拟环境…\n")
            done = subprocess.run([python_path, "-m", "venv", venv_path], capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=system.hidden_creationflags())
            engine.append_job_log(job_id, (done.stdout or "") + (done.stderr or ""))
            if done.returncode != 0:
                raise engine.AppError("虚拟环境创建失败")
            db.execute("UPDATE environments SET venv_path=? WHERE id=?", (venv_path, env_id))
        env_row = db.one("SELECT * FROM environments WHERE id=?", (env_id,))
        if packages.strip():
            engine.append_job_log(job_id, "正在安装依赖…\n")
            _pip(env_row, packages, index, job_id)
        db.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=?", ("success", db.now(), job_id))
    except Exception as exc:  # noqa: BLE001
        engine.append_job_log(job_id, f"\n{exc}\n")
        db.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=?", ("failed", db.now(), job_id))


class Handler(BaseHTTPRequestHandler):
    server_version = "ScriptTask/0.1"

    def log_message(self, fmt, *args):
        return

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_PUT(self):
        self._route("PUT")

    def do_DELETE(self):
        self._route("DELETE")

    def _route(self, method):
        parsed = urllib.parse.urlparse(self.path)
        self.query = urllib.parse.parse_qs(parsed.query)
        path = urllib.parse.unquote(parsed.path)
        try:
            self._guard(method)
            if not path.startswith("/api/"):
                self._static(path)
                return
            public = path in {"/api/health", "/api/login"} or path.startswith(("/api/hooks/", "/api/agent/", "/api/bots/"))
            self.user = None if public else self._session_user()
            for route_method, pattern, func in ROUTES:
                if route_method != method:
                    continue
                match = pattern.fullmatch(path)
                if match:
                    func(self, **match.groupdict())
                    return
            self.send_json({"ok": False, "error": "没有这个接口"}, 404)
        except engine.AppError as exc:
            self.send_json({"ok": False, "error": str(exc)}, exc.code)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            return
        except Exception as exc:  # noqa: BLE001
            DATA.mkdir(parents=True, exist_ok=True)
            with (DATA / "server.log").open("a", encoding="utf-8") as handle:
                handle.write(f"\n{db.now()} {exc}\n")
                traceback.print_exc(file=handle)
            self.send_json({"ok": False, "error": str(exc)}, 500)

    def _guard(self, method):
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        if Runtime.host in {"127.0.0.1", "localhost"} and host not in {"127.0.0.1", "localhost", "::1"}:
            raise engine.AppError("拒绝的主机头", 403)
        origin = self.headers.get("Origin")
        if origin and method in {"POST", "PUT", "DELETE"}:
            origin_host = (urllib.parse.urlparse(origin).hostname or "").lower()
            if origin_host and origin_host != host:
                raise engine.AppError("拒绝跨站请求", 403)

    def q(self, name, default=""):
        return (self.query.get(name) or [default])[0]

    def body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise engine.AppError("上传内容超过 80MB", 413)
        return self.rfile.read(length) if length else b""

    def json_body(self):
        raw = self.body()
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise engine.AppError("请求不是合法的 JSON") from exc
        if not isinstance(data, dict):
            raise engine.AppError("请求格式不正确")
        return data

    def send_json(self, data, code=200, cookie=None, clear_cookie=False):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        if cookie:
            self.send_header("Set-Cookie", f"st_session={cookie}; HttpOnly; Path=/; SameSite=Lax")
        if clear_cookie:
            self.send_header("Set-Cookie", "st_session=; HttpOnly; Path=/; Max-Age=0; SameSite=Lax")
        self.end_headers()
        self.wfile.write(payload)

    def send_bytes(self, payload, content_type, filename=None):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        if filename:
            quoted = urllib.parse.quote(filename)
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quoted}")
        self.end_headers()
        self.wfile.write(payload)

    def _cookies(self):
        found = {}
        for part in (self.headers.get("Cookie") or "").split(";"):
            if "=" in part:
                key, value = part.split("=", 1)
                found[key.strip()] = value.strip()
        return found

    def _session_user(self):
        token = self._cookies().get("st_session")
        if not token:
            return None
        return db.one("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=?", (token,))

    def require(self, page=None):
        if not self.user:
            raise engine.AppError("请先登录", 401)
        if page and not access.can(self.user, page):
            raise engine.AppError("没有访问权限", 403)
        return self.user

    def _static(self, path):
        rel = "index.html" if path in {"", "/"} else path.lstrip("/")
        target = (WEB / rel).resolve()
        if not system.inside(WEB, target) or not target.is_file():
            self.send_error(404)
            return
        kind = "text/html; charset=utf-8"
        if target.suffix == ".css":
            kind = "text/css; charset=utf-8"
        elif target.suffix == ".js":
            kind = "text/javascript; charset=utf-8"
        elif target.suffix == ".svg":
            kind = "image/svg+xml"
        elif target.suffix == ".png":
            kind = "image/png"
        elif target.suffix == ".ico":
            kind = "image/x-icon"
        elif target.suffix in {".jpg", ".jpeg"}:
            kind = "image/jpeg"
        self.send_bytes(target.read_bytes(), kind)


def health(h):
    h.send_json({"ok": True, "name": APP_NAME, "version": VERSION})


def login(h):
    data = h.json_body()
    user = db.one("SELECT * FROM users WHERE username=?", ((data.get("username") or "").strip(),))
    if not user or not db.check_password(data.get("password") or "", user["salt"], user["password_hash"]):
        raise engine.AppError("账号或密码不正确", 401)
    import secrets
    token = secrets.token_hex(24)
    db.execute("INSERT INTO sessions(token, user_id, created_at) VALUES(?,?,?)", (token, user["id"], db.now()))
    h.send_json({"ok": True, "user": _public_user(user)}, cookie=token)


def logout(h):
    token = h._cookies().get("st_session")
    if token:
        db.execute("DELETE FROM sessions WHERE token=?", (token,))
    h.send_json({"ok": True}, clear_cookie=True)


def me(h):
    user = h.require()
    h.send_json({"ok": True, "user": _public_user(user), "pages": [{"id": key, "label": label} for key, label in db.PAGES]})


def meta(h):
    h.require()
    h.send_json({"ok": True, "name": APP_NAME, "version": VERSION, "port": Runtime.port})


def _hour_plan(tasks):
    hours = [0] * 24
    start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    today = start.strftime("%Y-%m-%d")
    for task in tasks:
        if not task.get("enabled"):
            continue
        if task.get("schedule_type") == "cron" and task.get("cron_expr"):
            try:
                parsed = cronutil.parse(task["cron_expr"])
            except cronutil.CronError:
                continue
            cursor = start
            while cursor < end:
                if cronutil.match(parsed, cursor):
                    hours[cursor.hour] += 1
                cursor += timedelta(minutes=1)
            continue
        stamp = str(task.get("next_run_at") or "")
        if stamp.startswith(today) and len(stamp) >= 13:
            try:
                hours[int(stamp[11:13])] += 1
            except ValueError:
                pass
    return hours


def dashboard(h):
    h.require("dashboard")
    user = h.user
    projects = {row["id"]: row for row in db.query("SELECT * FROM projects")}
    tasks = [row for row in db.query("SELECT * FROM tasks") if access.task_visible(user, row, projects)]
    task_ids = {row["id"] for row in tasks}
    start = _stamp_day(0) + " 00:00:00"
    week_start = _stamp_day(6) + " 00:00:00"
    runs = db.query("SELECT id, task_id, workflow_id, status, started_at, created_at FROM runs WHERE created_at>=? ORDER BY id DESC LIMIT 1000", (week_start,))
    if user["role"] != "admin":
        visible_wf = {row["id"] for row in db.query("SELECT id, owner_id FROM workflows") if row["owner_id"] == user["id"] or user["role"] == "admin"}
        runs = [row for row in runs if row.get("task_id") in task_ids or row.get("workflow_id") in visible_wf]
    today = [row for row in runs if (row.get("started_at") or row["created_at"]) >= start]
    success = sum(1 for row in today if row["status"] == "success")
    failed = sum(1 for row in today if row["status"] == "failed")
    week = []
    for offset in range(6, -1, -1):
        day = _stamp_day(offset)
        chunk = [row for row in runs if (row.get("started_at") or row["created_at"]).startswith(day)]
        week.append({"day": day[5:], "success": sum(1 for row in chunk if row["status"] == "success"), "failed": sum(1 for row in chunk if row["status"] == "failed")})
    done = sum(item["success"] + item["failed"] for item in week)
    ok = sum(item["success"] for item in week)
    stat = system.snapshot(DATA)
    upcoming = [row for row in tasks if row.get("enabled") and row.get("next_run_at")]
    upcoming.sort(key=lambda row: row["next_run_at"])
    recent_sql = """SELECT r.*, t.name AS task_name, w.name AS workflow_name
                    FROM runs r LEFT JOIN tasks t ON t.id=r.task_id LEFT JOIN workflows w ON w.id=r.workflow_id
                    ORDER BY r.id DESC LIMIT 12"""
    recent = []
    for row in db.query(recent_sql):
        if user["role"] == "admin" or row.get("task_id") in task_ids or row.get("workflow_id"):
            if user["role"] != "admin" and row.get("task_id") and row["task_id"] not in task_ids:
                continue
            _annotate_duration(row)
            recent.append(row)
            if len(recent) >= 8:
                break
    nodes = db.query("SELECT last_seen FROM worker_nodes")
    online = 1
    for node in nodes:
        if node.get("last_seen"):
            try:
                if datetime.now() - engine.parse_dt(node["last_seen"]) < timedelta(seconds=20):
                    online += 1
            except ValueError:
                pass
    series = db.query("SELECT ts, cpu, mem, disk FROM metrics ORDER BY id DESC LIMIT 40")
    series.reverse()
    grouped = {}
    for row in db.query("SELECT task_id, status, COUNT(*) AS c FROM runs WHERE task_id IS NOT NULL GROUP BY task_id, status"):
        bucket = grouped.setdefault(row["task_id"], {"success": 0, "failed": 0})
        if row["status"] in bucket:
            bucket[row["status"]] = row["c"]
    today_map = {}
    for row in today:
        if not row.get("task_id"):
            continue
        bucket = today_map.setdefault(row["task_id"], {"success": 0, "failed": 0})
        if row["status"] in bucket:
            bucket[row["status"]] += 1
    latest = {
        row["task_id"]: row
        for row in db.query(
            """SELECT r.task_id, r.id, r.status, r.started_at, r.created_at
               FROM runs r
               JOIN (SELECT task_id, MAX(id) AS id FROM runs WHERE task_id IS NOT NULL GROUP BY task_id) m ON m.id = r.id"""
        )
    }
    task_stats = []
    for task in tasks:
        count = grouped.get(task["id"], {"success": 0, "failed": 0})
        last = latest.get(task["id"]) or {}
        today_count = today_map.get(task["id"], {"success": 0, "failed": 0})
        task_stats.append({
            "id": task["id"],
            "name": task["name"],
            "success": count["success"],
            "failed": count["failed"],
            "today_success": today_count["success"],
            "today_failed": today_count["failed"],
            "last_status": last.get("status") or "",
            "last_at": last.get("started_at") or last.get("created_at") or "",
            "last_run_id": last.get("id"),
        })
    task_stats.sort(key=lambda item: (-item["failed"], -item["success"], item["name"]))
    cached = Runtime.hour_cache.get(user["id"])
    if not cached or time.time() - cached[0] > 30:
        cached = (time.time(), _hour_plan(tasks))
        Runtime.hour_cache[user["id"]] = cached
    env_names = {row["id"]: row["name"] for row in db.query("SELECT id, name FROM environments")}
    node_names = {row["id"]: row["name"] for row in db.query("SELECT id, name FROM worker_nodes")}
    node_counts, env_counts = {}, {}
    for task in tasks:
        node_name = node_names.get(task.get("node_id"), "本机") if task.get("node_id") else "本机"
        env_name = env_names.get(task.get("env_id")) or "未指定"
        node_counts[node_name] = node_counts.get(node_name, 0) + 1
        env_counts[env_name] = env_counts.get(env_name, 0) + 1
    node_items = [{"name": "本机", "host": platform.node() or "localhost", "status": "online", "cpu": stat["cpu"], "mem": stat["mem"], "disk": stat["disk"]}]
    for node in db.query("SELECT name, address, host, port, status, last_seen, cpu, mem, disk FROM worker_nodes ORDER BY id"):
        host = node.get("address") or node.get("host") or ""
        if node.get("port"):
            host = f"{host}:{node['port']}" if host else str(node["port"])
        alive = node.get("status") == "online" or _node_online(node)
        node_items.append({"name": node.get("name") or "节点", "host": host, "status": "online" if alive else "offline", "cpu": node.get("cpu") or 0, "mem": node.get("mem") or 0, "disk": node.get("disk") or 0})
    h.send_json({
        "ok": True,
        "counts": {
            "tasks": len(tasks),
            "enabled": sum(1 for row in tasks if row["enabled"]),
            "running": db.one("SELECT COUNT(*) AS c FROM runs WHERE status='running'")["c"],
            "projects": len(_projects_for(user)),
            "nodes": db.one("SELECT COUNT(*) AS c FROM worker_nodes")["c"],
            "envs": len(_envs_for(user)),
            "nodes_online": online,
        },
        "today": {"success": success, "failed": failed, "total": len(today)},
        "rate": round(ok * 100 / done) if done else 0,
        "system": stat,
        "week": week,
        "series": series,
        "upcoming": [{"id": row["id"], "name": row["name"], "next_run_at": row["next_run_at"], "schedule_type": row["schedule_type"]} for row in upcoming[:8]],
        "recent": recent,
        "task_stats": task_stats,
        "hours": cached[1],
        "groups": {
            "nodes": [{"name": name, "count": count} for name, count in sorted(node_counts.items(), key=lambda item: -item[1])],
            "envs": [{"name": name, "count": count} for name, count in sorted(env_counts.items(), key=lambda item: -item[1])],
        },
        "nodes": node_items,
        "host": {
            "name": platform.node() or "本机",
            "system": platform.platform(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "uptime": int(time.time() - Runtime.booted),
        },
    })


def fs_list(h):
    user = h.require()
    if not any(access.can(user, page) for page in ("nodes", "envs", "files")):
        raise engine.AppError("没有访问权限", 403)
    raw = h.q("path")
    if not raw:
        drives = []
        if os.name == "nt":
            import ctypes
            mask = ctypes.windll.kernel32.GetLogicalDrives()
            drives = [f"{chr(65 + i)}:\\" for i in range(26) if mask & (1 << i)]
        else:
            drives = ["/"]
        h.send_json({"ok": True, "path": "", "parent": None, "dirs": drives})
        return
    folder = Path(raw)
    if not folder.is_dir():
        raise engine.AppError("目录不存在")
    try:
        dirs = sorted([item.name for item in folder.iterdir() if item.is_dir() and not item.name.startswith(".")], key=str.lower)
    except OSError as exc:
        raise engine.AppError(str(exc)) from exc
    parent = str(folder.parent) if folder.parent != folder else ""
    h.send_json({"ok": True, "path": str(folder), "parent": parent, "dirs": dirs})


def pythons(h):
    h.require("envs")
    h.send_json({"ok": True, "items": system.discover_pythons()})


def cron_preview(h):
    h.require("tasks")
    expr = (h.json_body().get("expr") or "").strip()
    try:
        times = cronutil.preview(expr, 5)
    except cronutil.CronError as exc:
        raise engine.AppError(str(exc)) from exc
    h.send_json({"ok": True, "times": [f"{item:%Y-%m-%d %H:%M} 周{WEEK[item.weekday()]}" for item in times]})


def _node_online(row):
    if not row or not row.get("last_seen"):
        return False
    try:
        return datetime.now() - engine.parse_dt(row["last_seen"]) < timedelta(seconds=20)
    except ValueError:
        return False


def list_tasks(h):
    h.require("tasks")
    projects = {row["id"]: row for row in db.query("SELECT * FROM projects")}
    envs = {row["id"]: row["name"] for row in db.query("SELECT id, name FROM environments")}
    nodes = {row["id"]: row for row in db.query("SELECT * FROM worker_nodes")}
    keyword = h.q("q").strip().lower()
    before = h.q("before")
    active_ids = {row["task_id"] for row in db.query("SELECT DISTINCT task_id FROM runs WHERE status IN ('running','queued') AND task_id IS NOT NULL")}
    script_cache = {}
    items = []
    for row in db.query("SELECT * FROM tasks ORDER BY id DESC"):
        if not access.task_visible(h.user, row, projects):
            continue
        if keyword and keyword not in row["name"].lower() and keyword not in (row.get("command") or "").lower():
            continue
        if before and (not row.get("next_run_at") or row["next_run_at"] > before.replace("T", " ")):
            continue
        row["depends_on"] = db.loads(row.get("depends_on"), [])
        row["project_name"] = (projects.get(row.get("project_id")) or {}).get("name", "")
        row["env_name"] = envs.get(row.get("env_id"), "")
        node = nodes.get(row.get("node_id")) if row.get("node_id") else None
        if row.get("node_id") and not node:
            row["node_name"] = "节点已删除"
            row["node_status"] = "offline"
        elif node:
            row["node_name"] = node["name"]
            row["node_status"] = "online" if _node_online(node) else "offline"
        else:
            row["node_name"] = "本机"
            row["node_status"] = "online"
        row["script_path"] = engine.task_script_path(row, node, script_cache)
        last = db.one("SELECT id, status, started_at, finished_at FROM runs WHERE task_id=? ORDER BY id DESC LIMIT 1", (row["id"],))
        row["last_run_id"] = last["id"] if last else None
        row["last_started_at"] = (last or {}).get("started_at") or ""
        row["last_finished_at"] = (last or {}).get("finished_at") or ""
        row["active"] = row["id"] in active_ids
        items.append(row)
    h.send_json({"ok": True, "items": items})


def save_task(h, id=None):
    user = h.require("tasks")
    existing = _must_task(user, id) if id else None
    values = _task_values(h.json_body(), user, existing)
    stamp = db.now()
    if existing:
        db.execute(
            """UPDATE tasks SET name=?, description=?, project_id=?, env_id=?, command=?, schedule_type=?, interval_sec=?, cron_expr=?,
               run_at=?, depends_on=?, enabled=?, timeout_sec=?, retry=?, max_instances=?, node_id=?, next_run_at=?, workdir=?, silent_timeout_sec=?, updated_at=? WHERE id=?""",
            (*values.values(), stamp, existing["id"]),
        )
        task_id = existing["id"]
    else:
        task_id = db.execute(
            """INSERT INTO tasks(name, description, project_id, env_id, command, schedule_type, interval_sec, cron_expr, run_at, depends_on,
               enabled, timeout_sec, retry, max_instances, node_id, owner_id, next_run_at, workdir, silent_timeout_sec, last_status, created_at, updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                values["name"], values["description"], values["project_id"], values["env_id"], values["command"],
                values["schedule_type"], values["interval_sec"], values["cron_expr"], values["run_at"], values["depends_on"],
                values["enabled"], values["timeout_sec"], values["retry"], values["max_instances"], values["node_id"],
                user["id"], values["next_run_at"], values["workdir"], values["silent_timeout_sec"], "", stamp, stamp,
            ),
        )
    h.send_json({"ok": True, "id": task_id, "next_run_at": values["next_run_at"]})


def _unlink_log(path):
    if not path:
        return
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


def _delete_run_rows(rows):
    for row in rows:
        if row.get("status") in ("running", "queued"):
            try:
                engine.stop_run(row["id"])
            except engine.AppError:
                pass
        _unlink_log(row.get("log_path"))
    ids = [row["id"] for row in rows]
    if not ids:
        return 0
    marks = ",".join("?" for _ in ids)
    db.execute(f"DELETE FROM runs WHERE id IN ({marks})", ids)
    return len(ids)


def _remove_task(task):
    runs = db.query("SELECT id, log_path, status FROM runs WHERE task_id=?", (task["id"],))
    _delete_run_rows(runs)
    db.execute("DELETE FROM tasks WHERE id=?", (task["id"],))


def delete_task(h, id):
    task = _must_task(h.require("tasks"), id)
    _remove_task(task)
    h.send_json({"ok": True})


def delete_tasks(h):
    """批量删除任务，选中的任务连同执行记录和日志一起删除。"""
    user = h.require("tasks")
    data = h.json_body()
    ids = []
    for raw in (data.get("ids") or []):
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            continue
    ids = list(dict.fromkeys(ids))[:100]
    if not ids:
        raise engine.AppError("请先选择要删除的任务")
    projects = {item["id"]: item for item in db.query("SELECT * FROM projects")}
    marks = ",".join("?" for _ in ids)
    removed = 0
    for task in db.query(f"SELECT * FROM tasks WHERE id IN ({marks})", ids):
        if not access.task_visible(user, task, projects):
            continue
        _remove_task(task)
        removed += 1
    h.send_json({"ok": True, "removed": removed})


def run_task(h, id):
    task = _must_task(h.require("tasks"), id)
    run_id = engine.launch_task(task["id"], "manual")
    h.send_json({"ok": True, "run_id": run_id})


def toggle_task(h, id):
    task = _must_task(h.require("tasks"), id)
    enabled = 0 if task["enabled"] else 1
    nxt = engine.compute_next(task["schedule_type"], enabled, task.get("interval_sec"), task.get("cron_expr"), task.get("run_at")) if enabled else None
    db.execute("UPDATE tasks SET enabled=?, next_run_at=?, updated_at=? WHERE id=?", (enabled, nxt, db.now(), task["id"]))
    h.send_json({"ok": True, "enabled": enabled, "next_run_at": nxt})


def list_projects(h):
    h.require("projects")
    h.send_json({"ok": True, "items": [_mask_project(row) for row in _projects_for(h.user)]})


def _insert_project(user, name, description, tags, source_type, path, workdir, env_id, git_url="", git_branch="main", git_username="", git_password="", git_interval=0, collaborators=None):
    if db.one("SELECT id FROM projects WHERE name=?", (name,)):
        raise engine.AppError("已有同名项目")
    stamp = db.now()
    return db.execute(
        """INSERT INTO projects(name, description, tags, source_type, path, workdir, env_id, git_url, git_branch, git_username, git_password,
           git_interval_sec, owner_id, collaborators, created_at, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (name, description, tags, source_type, str(path), workdir, env_id, git_url, git_branch or "main", git_username, git_password, int(git_interval or 0), user["id"], json.dumps(collaborators or []), stamp, stamp),
    )


def create_project(h):
    user = h.require("projects")
    data = h.json_body()
    name = (data.get("name") or "").strip()
    if not name:
        raise engine.AppError("请填写项目名称")
    source = data.get("source_type") or "empty"
    description = (data.get("description") or "").strip()
    tags = (data.get("tags") or "").strip()
    env_id = int(data["env_id"]) if data.get("env_id") else None
    warning = ""
    if source == "folder":
        folder = Path((data.get("path") or "").strip())
        if not folder.is_dir():
            raise engine.AppError("请选择已经存在的目录")
        project_id = _insert_project(user, name, description, tags, "folder", folder, (data.get("workdir") or "").strip(), env_id)
    elif source == "git":
        url = (data.get("git_url") or "").strip()
        if not url.startswith(("http://", "https://", "git@", "ssh://")):
            raise engine.AppError("Git 地址需要以 http://、https://、git@ 或 ssh:// 开头")
        folder = _new_dir(name)
        project_id = _insert_project(user, name, description, tags, "git", folder, "", env_id, url, data.get("git_branch") or "main", data.get("git_username") or "", data.get("git_password") or "", data.get("git_interval_sec") or 0)
        try:
            engine.sync_project(project_id)
        except engine.AppError as exc:
            warning = str(exc)
    else:
        folder = _new_dir(name)
        _write_template(folder, data.get("template") or "hello")
        project_id = _insert_project(user, name, description, tags, "empty", folder, "", env_id)
    h.send_json({"ok": True, "id": project_id, "warning": warning})


def upload_project(h, id=None):
    user = h.require("projects")
    form = _parse_multipart(h.body(), h.headers.get("Content-Type"))
    upload = form["files"].get("file")
    if not upload:
        raise engine.AppError("请选择 ZIP 文件")
    if id:
        project = _must_project(user, id)
        workdir = _safe_unzip(upload["data"], Path(project["path"]))
        if workdir and not project.get("workdir"):
            db.execute("UPDATE projects SET workdir=?, updated_at=? WHERE id=?", (workdir, db.now(), project["id"]))
        h.send_json({"ok": True, "id": project["id"], "workdir": workdir})
        return
    name = (form["fields"].get("name") or Path(upload["filename"]).stem).strip()
    if not name:
        raise engine.AppError("请填写项目名称")
    folder = _new_dir(name)
    workdir = _safe_unzip(upload["data"], folder)
    project_id = _insert_project(user, name, form["fields"].get("description", ""), form["fields"].get("tags", ""), "zip", folder, workdir, None)
    h.send_json({"ok": True, "id": project_id, "workdir": workdir})


def update_project(h, id):
    user = h.require("projects")
    project = _must_project(user, id)
    data = h.json_body()
    name = (data.get("name") or project["name"]).strip()
    if db.one("SELECT id FROM projects WHERE name=? AND id!=?", (name, project["id"])):
        raise engine.AppError("已有同名项目")
    env_id = int(data["env_id"]) if data.get("env_id") else None
    collaborators = data.get("collaborators") if isinstance(data.get("collaborators"), list) else db.loads(project.get("collaborators"), [])
    password = _merge_secret(data.get("git_password"), project.get("git_password"))
    db.execute(
        """UPDATE projects SET name=?, description=?, tags=?, workdir=?, env_id=?, git_url=?, git_branch=?, git_username=?, git_password=?,
           git_interval_sec=?, collaborators=?, updated_at=? WHERE id=?""",
        (
            name,
            (data.get("description") if data.get("description") is not None else project.get("description")) or "",
            (data.get("tags") if data.get("tags") is not None else project.get("tags")) or "",
            (data.get("workdir") if "workdir" in data else project.get("workdir")) or "",
            env_id,
            (data.get("git_url") if data.get("git_url") is not None else project.get("git_url")) or "",
            data.get("git_branch") or project.get("git_branch") or "main",
            data.get("git_username") if data.get("git_username") is not None else project.get("git_username") or "",
            password,
            int(data.get("git_interval_sec") if data.get("git_interval_sec") is not None else project.get("git_interval_sec") or 0),
            json.dumps([int(item) for item in collaborators]),
            db.now(),
            project["id"],
        ),
    )
    h.send_json({"ok": True})


def delete_project(h, id):
    project = _must_project(h.require("projects"), id)
    path = Path(project["path"])
    if project["source_type"] != "folder" and system.inside(DATA / "projects", path):
        shutil.rmtree(path, ignore_errors=True)
    db.execute("UPDATE tasks SET project_id=NULL WHERE project_id=?", (project["id"],))
    db.execute("DELETE FROM projects WHERE id=?", (project["id"],))
    h.send_json({"ok": True})


def sync_project(h, id):
    project = _must_project(h.require("projects"), id)
    message = engine.sync_project(project["id"])
    h.send_json({"ok": True, "message": message})


def project_tree(h, id):
    project = _must_project(h.require("projects"), id)
    root = Path(project["path"])
    keyword = h.q("q").strip().lower()
    items = []
    if root.exists():
        for current, dirnames, filenames in os.walk(root):
            dirnames[:] = [name for name in dirnames if name not in SKIP_DIRS]
            base = Path(current)
            for name in filenames:
                file = base / name
                rel = file.relative_to(root).as_posix()
                if keyword and keyword not in rel.lower():
                    continue
                try:
                    size = file.stat().st_size
                except OSError:
                    size = 0
                items.append({"path": rel, "name": name, "size": size})
                if len(items) >= 2000:
                    break
            if len(items) >= 2000:
                break
    h.send_json({"ok": True, "items": items, "workdir": project.get("workdir") or ""})


def _editable_text(target: Path, data: bytes):
    name = target.name
    suffix = target.suffix.lower()
    if name in {"requirements.txt", "Dockerfile", "Makefile"} or suffix in TEXT_EXT:
        return True
    if suffix:
        return False
    if b"\x00" in data[:1000]:
        return False
    return len(data) <= 1_000_000


def read_file(h, id):
    project = _must_project(h.require("projects"), id)
    _, target, rel = _inside_project(project, h.q("path"))
    if not target.is_file():
        raise engine.AppError("文件不存在", 404)
    data = target.read_bytes()
    if not _editable_text(target, data):
        raise engine.AppError("这个文件不适合在线编辑")
    if b"\x00" in data[:1000]:
        raise engine.AppError("不能编辑二进制文件")
    h.send_json({"ok": True, "path": rel, "content": data.decode("utf-8", "replace")[:1_000_000]})


def write_file(h, id):
    project = _must_project(h.require("projects"), id)
    data = h.json_body()
    _, target, rel = _inside_project(project, data.get("path"))
    content = data.get("content")
    if not isinstance(content, str) or len(content.encode("utf-8")) > 1_000_000:
        raise engine.AppError("文件内容过大或格式不对")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    db.execute("UPDATE projects SET updated_at=? WHERE id=?", (db.now(), project["id"]))
    h.send_json({"ok": True, "path": rel})


def delete_file(h, id):
    project = _must_project(h.require("projects"), id)
    _, target, _rel = _inside_project(project, h.q("path"))
    if target.is_file():
        target.unlink()
    h.send_json({"ok": True})


def search_project(h, id):
    project = _must_project(h.require("projects"), id)
    keyword = h.q("q").strip()
    if not keyword:
        raise engine.AppError("请输入要搜索的内容")
    root = Path(project["path"])
    found = []
    if root.exists():
        for current, dirnames, filenames in os.walk(root):
            dirnames[:] = [name for name in dirnames if name not in SKIP_DIRS]
            for name in filenames:
                file = Path(current) / name
                if file.suffix.lower() not in TEXT_EXT or file.stat().st_size > 1_000_000:
                    continue
                try:
                    lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    continue
                for number, line in enumerate(lines, 1):
                    if keyword.lower() in line.lower():
                        found.append({"path": file.relative_to(root).as_posix(), "line": number, "text": line[:240]})
                        if len(found) >= 80:
                            h.send_json({"ok": True, "items": found})
                            return
    h.send_json({"ok": True, "items": found})


def list_envs(h):
    h.require("envs")
    h.send_json({"ok": True, "items": [_mask_env(row) for row in _envs_for(h.user)]})


def create_env(h):
    user = h.require("envs")
    data = h.json_body()
    name = (data.get("name") or "").strip()
    python_path = (data.get("python_path") or "").strip()
    if not name or not python_path:
        raise engine.AppError("请填写环境名称和 Python 路径")
    if not Path(python_path).is_file():
        raise engine.AppError("找不到这个 Python 解释器")
    index = (data.get("pip_index") or "https://pypi.tuna.tsinghua.edu.cn/simple").strip()
    stamp = db.now()
    env_id = db.execute(
        """INSERT INTO environments(name, description, tags, python_path, venv_path, pip_index, owner_id, collaborators, created_at)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        (name, (data.get("description") or "").strip(), (data.get("tags") or "").strip(), python_path, "", index, user["id"], "[]", stamp),
    )
    job_id = db.execute(
        "INSERT INTO jobs(kind, ref_id, status, log, created_at, updated_at) VALUES(?,?,?,?,?,?)",
        ("env", env_id, "running", "", stamp, stamp),
    )
    threading.Thread(target=_build_env, args=(job_id, env_id, python_path, bool(data.get("make_venv", True)), data.get("packages") or "", index), daemon=True).start()
    h.send_json({"ok": True, "id": env_id, "job_id": job_id})


def delete_env(h, id):
    user = h.require("envs")
    row = db.one("SELECT * FROM environments WHERE id=?", (int(id),))
    if not row or not access.env_visible(user, row):
        raise engine.AppError("环境不存在", 404)
    if row.get("venv_path") and system.inside(DATA / "venvs", Path(row["venv_path"])):
        shutil.rmtree(row["venv_path"], ignore_errors=True)
    db.execute("UPDATE tasks SET env_id=NULL WHERE env_id=?", (row["id"],))
    db.execute("UPDATE projects SET env_id=NULL WHERE env_id=?", (row["id"],))
    db.execute("DELETE FROM environments WHERE id=?", (row["id"],))
    h.send_json({"ok": True})


def _pip_request(h):
    ctype = h.headers.get("Content-Type") or ""
    if "multipart/form-data" in ctype:
        form = _parse_multipart(h.body(), ctype)
        fields = form["fields"]
        return fields.get("source") or "upload", fields.get("packages") or "", (fields.get("pip_index") or "").strip(), (fields.get("offline_path") or "").strip(), form.get("file_groups", {}).get("files") or []
    data = h.json_body()
    return data.get("source") or "mirror", data.get("packages") or "", (data.get("pip_index") or "").strip(), (data.get("offline_path") or "").strip(), []


def _save_wheels(uploads):
    folder = DATA / "tmp" / f"wheels-{datetime.now().strftime('%Y%m%d%H%M%S%f')}"
    folder.mkdir(parents=True, exist_ok=True)
    saved = 0
    for item in uploads:
        name = Path(item.get("filename") or "").name
        if not name or not _dist_name(name):
            raise engine.AppError(f"只接受 whl、tar.gz、tgz、zip：{name or '未命名文件'}")
        (folder / name).write_bytes(item.get("data") or b"")
        saved += 1
    if not saved:
        raise engine.AppError("请选择要上传的离线包")
    return str(folder)


def pip_install(h, id):
    user = h.require("envs")
    row = db.one("SELECT * FROM environments WHERE id=?", (int(id),))
    if not row or not access.env_visible(user, row):
        raise engine.AppError("环境不存在", 404)
    source, packages, index, offline_path, uploads = _pip_request(h)
    if source not in {"mirror", "offline", "upload"}:
        raise engine.AppError("安装方式不正确")
    offline_dir = ""
    if source == "mirror":
        if index and not index.startswith(("http://", "https://")):
            raise engine.AppError("镜像地址需要以 http:// 或 https:// 开头")
        index = index or (row.get("pip_index") or "")
        if index:
            db.execute("UPDATE environments SET pip_index=? WHERE id=?", (index, row["id"]))
            row["pip_index"] = index
    elif source == "offline":
        if not offline_path or not Path(offline_path).is_dir():
            raise engine.AppError("请选择存在的离线目录")
        offline_dir = str(Path(offline_path))
        index = ""
    elif source == "upload":
        offline_dir = _save_wheels(uploads)
        index = ""
    stamp = db.now()
    job_id = db.execute("INSERT INTO jobs(kind, ref_id, status, log, created_at, updated_at) VALUES(?,?,?,?,?,?)", ("pip", row["id"], "running", "", stamp, stamp))

    def work():
        try:
            _pip(row, packages, index, job_id, offline_dir=offline_dir or None)
            db.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=?", ("success", db.now(), job_id))
        except Exception as exc:  # noqa: BLE001
            engine.append_job_log(job_id, f"\n{exc}\n")
            db.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=?", ("failed", db.now(), job_id))

    threading.Thread(target=work, daemon=True).start()
    h.send_json({"ok": True, "job_id": job_id})


def packages(h, id):
    user = h.require("envs")
    row = db.one("SELECT * FROM environments WHERE id=?", (int(id),))
    if not row or not access.env_visible(user, row):
        raise engine.AppError("环境不存在", 404)
    python = system.interpreter(row)
    done = subprocess.run([python, "-m", "pip", "list", "--format=json", "--disable-pip-version-check"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=system.hidden_creationflags())
    try:
        items = json.loads(done.stdout or "[]")
    except json.JSONDecodeError:
        items = []
    h.send_json({"ok": True, "items": items, "python": python})


def env_exec(h, id):
    user = h.require("envs")
    row = db.one("SELECT * FROM environments WHERE id=?", (int(id),))
    if not row or not access.env_visible(user, row):
        raise engine.AppError("环境不存在", 404)
    command = (h.json_body().get("command") or "").strip()
    if not command:
        raise engine.AppError("请输入命令")
    try:
        done = subprocess.run(command, shell=True, cwd=str(DATA), env=engine.build_environ(row), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, creationflags=system.hidden_creationflags())
    except subprocess.TimeoutExpired as exc:
        raise engine.AppError("命令超过 30 秒") from exc
    h.send_json({"ok": True, "code": done.returncode, "output": ((done.stdout or "") + (done.stderr or ""))[-20000:]})


def job_log(h, id):
    h.require()
    row = db.one("SELECT * FROM jobs WHERE id=?", (int(id),))
    if not row:
        raise engine.AppError("任务日志不存在", 404)
    h.send_json({"ok": True, "job": row})


def list_workflows(h):
    h.require("workflows")
    rows = db.query("SELECT * FROM workflows ORDER BY id DESC")
    if h.user["role"] != "admin":
        rows = [row for row in rows if row.get("owner_id") == h.user["id"]]
    for row in rows:
        row["graph"] = db.loads(row.get("graph"), {"nodes": [], "edges": []})
    h.send_json({"ok": True, "items": rows})


def save_workflow(h, id=None):
    user = h.require("workflows")
    data = h.json_body()
    existing = None
    if id:
        existing = db.one("SELECT * FROM workflows WHERE id=?", (int(id),))
        if not existing or (user["role"] != "admin" and existing.get("owner_id") != user["id"]):
            raise engine.AppError("流程不存在", 404)
    name = (data.get("name") or "").strip()
    if not name:
        raise engine.AppError("请填写流程名称")
    graph = _clean_graph(data.get("graph") or {"nodes": [], "edges": []})
    schedule_type, interval_sec, cron_expr, run_at, enabled, next_run = _schedule_fields(data)
    stamp = db.now()
    if existing:
        token = existing["hook_token"]
        if data.get("regenerate_hook"):
            import secrets
            token = secrets.token_hex(16)
        version = int(existing.get("version") or 1) + 1
        db.execute(
            """UPDATE workflows SET name=?, description=?, graph=?, schedule_type=?, cron_expr=?, interval_sec=?, run_at=?, enabled=?,
               hook_token=?, version=?, next_run_at=?, updated_at=? WHERE id=?""",
            (name, (data.get("description") or "").strip(), json.dumps(graph, ensure_ascii=False), schedule_type, cron_expr, interval_sec, run_at, enabled, token, version, next_run, stamp, existing["id"]),
        )
        workflow_id = existing["id"]
    else:
        import secrets
        workflow_id = db.execute(
            """INSERT INTO workflows(name, description, graph, schedule_type, cron_expr, interval_sec, run_at, enabled, hook_token, version, owner_id, next_run_at, created_at, updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (name, (data.get("description") or "").strip(), json.dumps(graph, ensure_ascii=False), schedule_type, cron_expr, interval_sec, run_at, enabled, secrets.token_hex(16), 1, user["id"], next_run, stamp, stamp),
        )
    h.send_json({"ok": True, "id": workflow_id})


def delete_workflow(h, id):
    user = h.require("workflows")
    row = db.one("SELECT * FROM workflows WHERE id=?", (int(id),))
    if not row or (user["role"] != "admin" and row.get("owner_id") != user["id"]):
        raise engine.AppError("流程不存在", 404)
    db.execute("DELETE FROM workflows WHERE id=?", (row["id"],))
    h.send_json({"ok": True})


def run_workflow(h, id):
    user = h.require("workflows")
    row = db.one("SELECT * FROM workflows WHERE id=?", (int(id),))
    if not row or (user["role"] != "admin" and row.get("owner_id") != user["id"]):
        raise engine.AppError("流程不存在", 404)
    data = h.json_body()
    inputs = data.get("inputs") if isinstance(data.get("inputs"), dict) else {}
    run_id = engine.start_workflow(row["id"], "manual", inputs, wait=int(data.get("wait") or 0))
    h.send_json({"ok": True, "workflow_run_id": run_id})


def workflow_runs(h, id):
    h.require("workflows")
    rows = db.query("SELECT * FROM workflow_runs WHERE workflow_id=? ORDER BY id DESC LIMIT 30", (int(id),))
    for row in rows:
        row["node_states"] = db.loads(row.get("node_states"), {})
        row["result"] = db.loads(row.get("result"), {})
        row["inputs"] = db.loads(row.get("inputs"), {})
    h.send_json({"ok": True, "items": rows})


def workflow_run(h, id):
    h.require("workflows")
    row = db.one("SELECT * FROM workflow_runs WHERE id=?", (int(id),))
    if not row:
        raise engine.AppError("运行记录不存在", 404)
    row["node_states"] = db.loads(row.get("node_states"), {})
    row["result"] = db.loads(row.get("result"), {})
    row["inputs"] = db.loads(row.get("inputs"), {})
    h.send_json({"ok": True, "item": row})


def hook(h, token):
    row = db.one("SELECT * FROM workflows WHERE hook_token=?", (token,))
    if not row:
        raise engine.AppError("Hook 不存在", 404)
    data = h.json_body()
    wait = max(0, min(int(h.q("wait", "0") or 0), 120))
    run_id = engine.start_workflow(row["id"], "hook", data, wait=wait)
    saved = db.one("SELECT * FROM workflow_runs WHERE id=?", (run_id,))
    h.send_json({"ok": True, "workflow_run_id": run_id, "status": saved["status"], "result": db.loads(saved.get("result"), {}), "error": saved.get("error") or ""})


def _sync_summaries():
    rows = db.query(
        """SELECT s.node_id, s.project_id, s.status, s.message, s.finished_at, s.created_at, p.name AS project_name
           FROM node_syncs s
           LEFT JOIN projects p ON p.id=s.project_id
           WHERE s.id IN (SELECT MAX(id) FROM node_syncs GROUP BY node_id, project_id)
           ORDER BY s.id DESC"""
    )
    grouped = {}
    for row in rows:
        grouped.setdefault(row["node_id"], []).append({
            "project_id": row["project_id"],
            "project_name": row["project_name"] or "已删除",
            "status": row["status"],
            "message": row["message"] or "",
            "finished_at": row["finished_at"] or "",
            "created_at": row["created_at"] or "",
        })
    return grouped


def _node_fields(data, existing=None):
    name = (data.get("name") or "").strip()
    if not name:
        raise engine.AppError("请填写节点名称")
    if len(name) > 80:
        raise engine.AppError("节点名称过长")
    address = (data.get("address") or data.get("host") or "").strip()[:200]
    if not address:
        raise engine.AppError("请填写节点地址")
    try:
        port = int(data.get("port") or 22)
    except (TypeError, ValueError):
        raise engine.AppError("端口不正确")
    if not 1 <= port <= 65535:
        raise engine.AppError("端口需要在 1 到 65535 之间")
    username = (data.get("username") or "").strip()[:80]
    if not username:
        raise engine.AppError("请填写账号")
    password = _merge_secret(data.get("password"), (existing or {}).get("password"))
    if not password:
        raise engine.AppError("请填写密码")
    remote_dir = (data.get("remote_dir") or "").strip()[:300]
    from app import remote
    try:
        python_cmd = remote.clean_python_cmd(data.get("python_cmd") or "python3")
    except remote.RemoteError as exc:
        raise engine.AppError(str(exc)) from exc
    remark = (data.get("remark") or "").strip()[:500]
    same = db.one("SELECT id FROM worker_nodes WHERE name=? AND id!=?", (name, int((existing or {}).get("id") or 0)))
    if same:
        raise engine.AppError("已有同名节点")
    return {
        "name": name,
        "address": address,
        "port": port,
        "username": username,
        "password": password,
        "remote_dir": remote_dir,
        "python_cmd": python_cmd,
        "remark": remark,
    }


def _public_node(row):
    item = dict(row)
    item.pop("password", None)
    item.pop("token", None)
    item["has_password"] = bool(row.get("password"))
    item["port"] = int(row.get("port") or 22)
    item["address"] = row.get("address") or ""
    item["username"] = row.get("username") or ""
    item["remote_dir"] = row.get("remote_dir") or ""
    item["python_cmd"] = row.get("python_cmd") or "python3"
    item["remark"] = row.get("remark") or ""
    item["file_sync_at"] = row.get("file_sync_at") or ""
    item["file_sync_status"] = row.get("file_sync_status") or ""
    item["local"] = False
    if _node_online(row):
        item["status"] = "online"
    elif item.get("status") not in ("online", "offline"):
        item["status"] = "offline"
    return item


def list_nodes(h):
    h.require("nodes")
    stat = system.snapshot(DATA)
    local = {
        "id": 0,
        "name": "本机",
        "platform": os.name,
        "host": "localhost",
        "address": "",
        "port": 0,
        "username": "",
        "remote_dir": "",
        "python_cmd": "",
        "remark": "未指定节点的任务在这里执行",
        "status": "online",
        "cpu": stat["cpu"],
        "mem": stat["mem"],
        "disk": stat["disk"],
        "last_seen": db.now(),
        "has_password": False,
        "file_sync_at": "",
        "file_sync_status": "",
        "local": True,
    }
    items = [local]
    for row in db.query("SELECT * FROM worker_nodes ORDER BY id"):
        items.append(_public_node(row))
    h.send_json({"ok": True, "items": items})


def create_node(h):
    h.require("nodes")
    import secrets
    fields = _node_fields(h.json_body())
    token = secrets.token_hex(16)
    node_id = db.execute(
        """INSERT INTO worker_nodes(name, token, address, port, username, password, remote_dir, python_cmd, remark, status, meta, created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (fields["name"], token, fields["address"], fields["port"], fields["username"], fields["password"], fields["remote_dir"], fields["python_cmd"], fields["remark"], "offline", "{}", db.now()),
    )
    h.send_json({"ok": True, "id": node_id, "name": fields["name"]})


def update_node(h, id):
    h.require("nodes")
    row = db.one("SELECT * FROM worker_nodes WHERE id=?", (int(id),))
    if not row:
        raise engine.AppError("节点不存在", 404)
    fields = _node_fields(h.json_body(), row)
    db.execute(
        "UPDATE worker_nodes SET name=?, address=?, port=?, username=?, password=?, remote_dir=?, python_cmd=?, remark=? WHERE id=?",
        (fields["name"], fields["address"], fields["port"], fields["username"], fields["password"], fields["remote_dir"], fields["python_cmd"], fields["remark"], row["id"]),
    )
    h.send_json({"ok": True, "id": row["id"]})


def test_node(h, id):
    h.require("nodes")
    row = db.one("SELECT * FROM worker_nodes WHERE id=?", (int(id),))
    if not row:
        raise engine.AppError("节点不存在", 404)
    from app import remote
    try:
        code, output = remote.run_command(row, "echo scripttask-ok", timeout=20)
    except remote.RemoteError as exc:
        db.execute("UPDATE worker_nodes SET status='offline', last_seen=? WHERE id=?", (db.now(), row["id"]))
        raise engine.AppError(str(exc)) from exc
    if code != 0 or "scripttask-ok" not in output:
        db.execute("UPDATE worker_nodes SET status='offline', last_seen=? WHERE id=?", (db.now(), row["id"]))
        raise engine.AppError((output or "连接失败")[-300:])
    db.execute("UPDATE worker_nodes SET status='online', last_seen=? WHERE id=?", (db.now(), row["id"]))
    h.send_json({"ok": True})


def install_node_wheels(h, id):
    h.require("nodes")
    row = db.one("SELECT * FROM worker_nodes WHERE id=?", (int(id),))
    if not row:
        raise engine.AppError("节点不存在", 404)
    path = (h.json_body().get("path") or "").strip()
    root = Path(path)
    if not path or not root.is_dir():
        raise engine.AppError("请选择已经存在的目录")
    from app import remote
    try:
        python_cmd = remote.clean_python_cmd(row.get("python_cmd") or "python3")
        wheels = remote.wheel_files(root)
    except remote.RemoteError as exc:
        raise engine.AppError(str(exc)) from exc
    if not wheels:
        raise engine.AppError("这个目录里没有 whl 文件")
    stamp = db.now()
    job_id = db.execute(
        "INSERT INTO jobs(kind, ref_id, status, log, created_at, updated_at) VALUES(?,?,?,?,?,?)",
        ("wheels", row["id"], "running", "", stamp, stamp),
    )
    preview = "\n".join(item.name for item in wheels[:80])
    if len(wheels) > 80:
        preview += "\n…"

    def work():
        try:
            engine.append_job_log(job_id, f"节点：{row['name']}\nPython：{python_cmd}\n目录：{root}\n共 {len(wheels)} 个 whl\n{preview}\n\n")
            code, output = remote.install_wheels(row, root, python_cmd)
            engine.append_job_log(job_id, (output or "") + f"\n退出码 {code}\n")
            db.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=?", ("success" if code == 0 else "failed", db.now(), job_id))
            db.execute("UPDATE worker_nodes SET status='online', last_seen=? WHERE id=?", (db.now(), row["id"]))
        except Exception as exc:  # noqa: BLE001
            engine.append_job_log(job_id, f"\n{exc}\n")
            db.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=?", ("failed", db.now(), job_id))
            db.execute("UPDATE worker_nodes SET status='offline', last_seen=? WHERE id=?", (db.now(), row["id"]))

    threading.Thread(target=work, daemon=True).start()
    h.send_json({"ok": True, "job_id": job_id, "count": len(wheels), "python": python_cmd})


def node_packages(h, id):
    h.require("nodes")
    row = db.one("SELECT * FROM worker_nodes WHERE id=?", (int(id),))
    if not row:
        raise engine.AppError("节点不存在", 404)
    from app import remote
    try:
        python_cmd = remote.clean_python_cmd(row.get("python_cmd") or "python3")
        code, output = remote.run_command(row, f"{remote.sh_quote(python_cmd)} -m pip list --disable-pip-version-check", timeout=60)
    except remote.RemoteError as exc:
        db.execute("UPDATE worker_nodes SET status='offline', last_seen=? WHERE id=?", (db.now(), row["id"]))
        raise engine.AppError(str(exc)) from exc
    if code != 0:
        raise engine.AppError((output or "无法列出插件")[-800:])
    db.execute("UPDATE worker_nodes SET status='online', last_seen=? WHERE id=?", (db.now(), row["id"]))
    h.send_json({"ok": True, "python": python_cmd, "output": output[-20000:]})


def delete_node(h, id):
    h.require("nodes")
    db.execute("UPDATE tasks SET node_id=NULL WHERE node_id=?", (int(id),))
    db.execute("DELETE FROM node_syncs WHERE node_id=?", (int(id),))
    db.execute("DELETE FROM worker_nodes WHERE id=?", (int(id),))
    h.send_json({"ok": True})


def sync_node(h, id):
    user = h.require("nodes")
    node = db.one("SELECT * FROM worker_nodes WHERE id=?", (int(id),))
    if not node:
        raise engine.AppError("节点不存在", 404)
    requested = h.json_body().get("project_ids")
    if requested:
        projects = [_must_project(user, item) for item in requested]
    else:
        projects = _projects_for(user)
    if not projects:
        raise engine.AppError("没有可同步的项目")
    ids = engine.enqueue_syncs(node["id"], [row["id"] for row in projects])
    h.send_json({"ok": True, "count": len(ids)})


def _agent_node(token):
    row = db.one("SELECT * FROM worker_nodes WHERE token=?", (token,))
    if not row:
        raise engine.AppError("节点令牌无效", 403)
    return row


def agent_heartbeat(h):
    data = h.json_body()
    row = _agent_node(data.get("token") or "")
    if not data.get("quiet"):
        db.execute(
            "UPDATE worker_nodes SET platform=?, host=?, status='online', last_seen=?, cpu=?, mem=?, disk=? WHERE id=?",
            (data.get("platform") or "", data.get("host") or "", db.now(), float(data.get("cpu") or 0), float(data.get("mem") or 0), float(data.get("disk") or 0), row["id"]),
        )
    else:
        db.execute("UPDATE worker_nodes SET status='online', last_seen=? WHERE id=?", (db.now(), row["id"]))
    h.send_json({"ok": True, "cancel": engine.pending_cancels()})


def agent_poll(h):
    data = h.json_body()
    row = _agent_node(data.get("token") or "")
    db.execute("UPDATE worker_nodes SET status='online', last_seen=? WHERE id=?", (db.now(), row["id"]))
    sync = engine.take_sync(row["id"])
    job = None
    if not sync:
        job = engine.poll_job(row["token"])
        if job:
            db.execute("UPDATE runs SET status='running', started_at=COALESCE(started_at, ?) WHERE id=?", (db.now(), job["run_id"]))
    h.send_json({"ok": True, "job": job, "sync": sync})


def agent_sync(h):
    data = h.json_body()
    row = _agent_node(data.get("token") or "")
    engine.finish_sync(row["id"], int(data.get("sync_id") or 0), data.get("status") or "failed", data.get("message") or "")
    h.send_json({"ok": True})


def agent_result(h):
    data = h.json_body()
    _agent_node(data.get("token") or "")
    engine.agent_result(int(data.get("run_id") or 0), data.get("status") or "failed", data.get("exit_code"), data.get("error") or "", data.get("log") or "")
    h.send_json({"ok": True})


def agent_bundle(h, id):
    _agent_node(h.q("token"))
    dest = DATA / "tmp" / f"project-{int(id)}.zip"
    dest.parent.mkdir(parents=True, exist_ok=True)
    engine.zip_project(int(id), dest)
    h.send_bytes(dest.read_bytes(), "application/zip", f"project-{id}.zip")


def _parse_run_time(value):
    text = (value or "").strip().replace("T", " ")
    if not text:
        return ""
    if len(text) == 16:
        text += ":00"
    return text


def _annotate_duration(row):
    start = row.get("started_at") or row.get("created_at")
    finished = row.get("finished_at")
    if finished:
        row["duration_ms"] = db.elapsed_ms(start, finished)
    elif row.get("status") == "running" and start:
        row["duration_ms"] = db.elapsed_ms(start)
    else:
        row["duration_ms"] = None
    return row


def list_runs(h):
    h.require("logs")
    status = h.q("status").strip()
    task_id = h.q("task_id").strip()
    time_from = _parse_run_time(h.q("from") or h.q("start"))
    time_to = _parse_run_time(h.q("to") or h.q("end"))
    try:
        page = max(1, int(h.q("page") or 1))
    except ValueError:
        page = 1
    try:
        page_size = int(h.q("page_size") or 10)
    except ValueError:
        page_size = 10
    page_size = min(100, max(1, page_size))

    projects = {row["id"]: row for row in db.query("SELECT * FROM projects")}
    task_rows = db.query("SELECT id, name, owner_id, project_id FROM tasks ORDER BY name COLLATE NOCASE, id DESC")
    visible_tasks = [row for row in task_rows if access.task_visible(h.user, row, projects)]
    task_options = [{"id": row["id"], "name": row["name"]} for row in visible_tasks]
    visible_ids = [row["id"] for row in visible_tasks]

    where = ["1=1"]
    args = []
    if status:
        where.append("r.status=?")
        args.append(status)
    task_q = (h.q("q") or "").strip()
    if task_q:
        escaped = task_q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("t.name LIKE ? ESCAPE '\\'")
        args.append(f"%{escaped}%")
    elif task_id:
        try:
            task_id_int = int(task_id)
        except ValueError:
            raise engine.AppError("任务编号不正确")
        if h.user["role"] != "admin" and task_id_int not in visible_ids:
            h.send_json({"ok": True, "items": [], "total": 0, "page": page, "page_size": page_size, "tasks": task_options})
            return
        where.append("r.task_id=?")
        args.append(task_id_int)
    if h.user["role"] != "admin" and not task_id:
        if visible_ids:
            placeholders = ",".join("?" for _ in visible_ids)
            where.append(f"(r.task_id IN ({placeholders}) OR r.workflow_id IS NOT NULL)")
            args.extend(visible_ids)
        else:
            where.append("r.workflow_id IS NOT NULL")
    if time_from:
        where.append("COALESCE(r.started_at, r.created_at) >= ?")
        args.append(time_from)
    if time_to:
        where.append("COALESCE(r.started_at, r.created_at) <= ?")
        args.append(time_to)

    where_sql = " AND ".join(where)
    total = db.one(
        f"""SELECT COUNT(*) AS c FROM runs r
            LEFT JOIN tasks t ON t.id=r.task_id
            WHERE {where_sql}""",
        args,
    )["c"]
    offset = (page - 1) * page_size
    if offset >= total and total > 0:
        page = max(1, (total + page_size - 1) // page_size)
        offset = (page - 1) * page_size
    items = db.query(
        f"""SELECT r.*, t.name AS task_name, w.name AS workflow_name
            FROM runs r
            LEFT JOIN tasks t ON t.id=r.task_id
            LEFT JOIN workflows w ON w.id=r.workflow_id
            WHERE {where_sql}
            ORDER BY COALESCE(r.started_at, r.created_at) DESC, r.id DESC
            LIMIT ? OFFSET ?""",
        args + [page_size, offset],
    )
    for row in items:
        _annotate_duration(row)
    h.send_json({
        "ok": True,
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "tasks": task_options,
    })


def get_run(h, id):
    h.require("logs")
    row = db.one("SELECT r.*, t.name AS task_name, w.name AS workflow_name FROM runs r LEFT JOIN tasks t ON t.id=r.task_id LEFT JOIN workflows w ON w.id=r.workflow_id WHERE r.id=?", (int(id),))
    if not row:
        raise engine.AppError("记录不存在", 404)
    _annotate_duration(row)
    h.send_json({"ok": True, "item": row})


def run_log(h, id):
    h.require("logs")
    row = db.one("SELECT * FROM runs WHERE id=?", (int(id),))
    if not row:
        raise engine.AppError("记录不存在", 404)
    text = ""
    if row.get("log_path") and Path(row["log_path"]).is_file():
        data = Path(row["log_path"]).read_bytes()
        text = data[-200_000:].decode("utf-8", "replace")
    if h.q("download") == "1":
        h.send_bytes(text.encode("utf-8"), "text/plain; charset=utf-8", f"run-{id}.log")
        return
    h.send_json({"ok": True, "text": text, "status": row["status"]})


def stop_run(h, id):
    h.require("logs")
    engine.stop_run(int(id))
    h.send_json({"ok": True})


def delete_runs(h):
    h.require("logs")
    data = h.json_body()
    raw = data.get("ids") if isinstance(data, dict) else None
    if not isinstance(raw, list) or not raw:
        raise engine.AppError("请选择要删除的记录")
    if len(raw) > 100:
        raise engine.AppError("一次最多删除 100 条")
    ids = []
    for item in raw:
        try:
            ids.append(int(item))
        except (TypeError, ValueError):
            raise engine.AppError("记录编号不正确")
    marks = ",".join("?" for _ in ids)
    rows = db.query(
        f"""SELECT r.id, r.log_path, r.status, r.task_id, r.workflow_id, t.owner_id, t.project_id
            FROM runs r LEFT JOIN tasks t ON t.id=r.task_id
            WHERE r.id IN ({marks})""",
        ids,
    )
    projects = {row["id"]: row for row in db.query("SELECT * FROM projects")}
    allowed = []
    for row in rows:
        if h.user["role"] == "admin":
            allowed.append(row)
            continue
        if row.get("task_id") and access.task_visible(h.user, row, projects):
            allowed.append(row)
            continue
        if row.get("workflow_id") and not row.get("task_id"):
            allowed.append(row)
    if not allowed:
        raise engine.AppError("没有可删除的记录", 404)
    count = _delete_run_rows(allowed)
    h.send_json({"ok": True, "count": count})


def list_vars(h):
    h.require("vars")
    items = []
    for row in db.query("SELECT * FROM env_vars ORDER BY key"):
        item = dict(row)
        if item.get("secret"):
            item["value"] = ""
            item["masked"] = True
        items.append(item)
    h.send_json({"ok": True, "items": items})


def save_var(h):
    h.require("vars")
    data = h.json_body()
    key = (data.get("key") or "").strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key or ""):
        raise engine.AppError("变量名只能包含字母、数字和下划线，且不能以数字开头")
    existing = db.one("SELECT * FROM env_vars WHERE key=?", (key,))
    value = data.get("value")
    if existing and (value is None or value == ""):
        value = existing["value"]
    if value is None:
        value = ""
    secret = 1 if data.get("secret") else 0
    db.execute(
        "INSERT INTO env_vars(key, value, secret, updated_at) VALUES(?,?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, secret=excluded.secret, updated_at=excluded.updated_at",
        (key, str(value), secret, db.now()),
    )
    h.send_json({"ok": True})


def delete_var(h, id):
    h.require("vars")
    db.execute("DELETE FROM env_vars WHERE id=?", (int(id),))
    h.send_json({"ok": True})


def _library_row(id):
    row = db.one("SELECT * FROM file_libraries WHERE id=?", (int(id),))
    if not row:
        raise engine.AppError("资源库不存在", 404)
    return row


def _library_root(row):
    root = Path(row["path"]).expanduser()
    if not root.is_dir():
        raise engine.AppError("资源库目录不存在")
    return root.resolve()


def _library_target(root, rel):
    text = str(rel or "").replace("\\", "/").strip().strip("/")
    if not text or text.startswith("/") or ".." in Path(text).parts:
        raise engine.AppError("路径不正确")
    target = (root / text).resolve()
    if not system.inside(root, target):
        raise engine.AppError("路径越出了资源库")
    return target, Path(text).as_posix()


def _walk_library(root, limit=5000):
    items = []
    truncated = False
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort(key=str.lower)
        filenames.sort(key=str.lower)
        current = Path(dirpath)
        rel_dir = current.relative_to(root).as_posix()
        if rel_dir not in {"", "."}:
            items.append({"path": rel_dir, "type": "dir", "size": 0})
        for name in filenames:
            file = current / name
            try:
                size = file.stat().st_size
            except OSError:
                continue
            items.append({"path": file.relative_to(root).as_posix(), "type": "file", "size": size})
            if len(items) >= limit:
                return items, True
        if len(items) >= limit:
            truncated = True
            break
    return items, truncated


def _library_fields(data, existing=None):
    name = (data.get("name") or "").strip()
    path = (data.get("path") or "").strip()
    if not name:
        raise engine.AppError("请填写资源库名称")
    if len(name) > 80:
        raise engine.AppError("资源库名称过长")
    if not path or not Path(path).is_dir():
        raise engine.AppError("请选择已经存在的目录")
    path = str(Path(path).expanduser().resolve())
    same_name = db.one("SELECT id FROM file_libraries WHERE name=? AND id!=?", (name, int((existing or {}).get("id") or 0)))
    if same_name:
        raise engine.AppError("已有同名资源库")
    same_path = db.one("SELECT id FROM file_libraries WHERE path=? AND id!=?", (path, int((existing or {}).get("id") or 0)))
    if same_path:
        raise engine.AppError("这个目录已经是一个资源库")
    return name, path


def library_preview(h):
    h.require("files")
    path = (h.q("path") or "").strip()
    if not path or not Path(path).is_dir():
        raise engine.AppError("请选择已经存在的目录")
    items, truncated = _walk_library(Path(path), limit=400)
    h.send_json({"ok": True, "path": str(Path(path)), "items": items, "truncated": truncated})


def list_libraries(h):
    h.require("files")
    h.send_json({"ok": True, "items": db.query("SELECT * FROM file_libraries ORDER BY id DESC")})


def create_library(h):
    h.require("files")
    name, path = _library_fields(h.json_body())
    stamp = db.now()
    lib_id = db.execute(
        "INSERT INTO file_libraries(name, path, last_sync_status, created_at, updated_at) VALUES(?,?,?,?,?)",
        (name, path, "", stamp, stamp),
    )
    h.send_json({"ok": True, "id": lib_id})


def update_library(h, id):
    h.require("files")
    row = _library_row(id)
    name, path = _library_fields(h.json_body(), row)
    db.execute("UPDATE file_libraries SET name=?, path=?, updated_at=? WHERE id=?", (name, path, db.now(), row["id"]))
    h.send_json({"ok": True})


def delete_library(h, id):
    h.require("files")
    _library_row(id)
    db.execute("DELETE FROM file_libraries WHERE id=?", (int(id),))
    h.send_json({"ok": True})


def library_tree(h, id):
    h.require("files")
    row = _library_row(id)
    root = _library_root(row)
    items, truncated = _walk_library(root)
    h.send_json({"ok": True, "library": row, "items": items, "truncated": truncated})


def library_file(h, id):
    h.require("files")
    row = _library_row(id)
    root = _library_root(row)
    target, rel = _library_target(root, h.q("path"))
    if not target.is_file():
        raise engine.AppError("文件不存在", 404)
    try:
        size = target.stat().st_size
    except OSError as exc:
        raise engine.AppError("无法读取文件") from exc
    if size > 2_000_000:
        raise engine.AppError("文件超过 2MB，不能在线编辑")
    data = target.read_bytes()
    if b"\x00" in data[:8192]:
        raise engine.AppError("这是二进制文件，不能在线编辑")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise engine.AppError("这个文件不是 UTF-8 文本，不能在线编辑") from exc
    h.send_json({"ok": True, "path": rel, "content": text})


def save_library_file(h, id):
    h.require("files")
    row = _library_row(id)
    root = _library_root(row)
    body = h.json_body()
    target, rel = _library_target(root, body.get("path"))
    if target.exists() and target.is_dir():
        raise engine.AppError("这是文件夹，不能按文件保存")
    content = body.get("content")
    if content is None:
        content = ""
    if not isinstance(content, str):
        raise engine.AppError("文件内容不正确")
    if len(content.encode("utf-8")) > 2_000_000:
        raise engine.AppError("文件超过 2MB，不能在线保存")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")
    db.execute("UPDATE file_libraries SET updated_at=? WHERE id=?", (db.now(), row["id"]))
    h.send_json({"ok": True, "path": rel})


def library_folder(h, id):
    h.require("files")
    row = _library_row(id)
    root = _library_root(row)
    target, rel = _library_target(root, h.json_body().get("path"))
    if target.exists() and not target.is_dir():
        raise engine.AppError("同名文件已存在")
    target.mkdir(parents=True, exist_ok=True)
    db.execute("UPDATE file_libraries SET updated_at=? WHERE id=?", (db.now(), row["id"]))
    h.send_json({"ok": True, "path": rel})


def delete_library_entry(h, id):
    h.require("files")
    row = _library_row(id)
    root = _library_root(row)
    target, _rel = _library_target(root, h.q("path"))
    if target == root:
        raise engine.AppError("不能删除资源库根目录")
    if target.is_dir():
        shutil.rmtree(target)
    elif target.is_file():
        target.unlink()
    else:
        raise engine.AppError("文件不存在", 404)
    db.execute("UPDATE file_libraries SET updated_at=? WHERE id=?", (db.now(), row["id"]))
    h.send_json({"ok": True})


def sync_library_nodes(h, id):
    h.require("files")
    row = _library_row(id)
    root = _library_root(row)
    raw_ids = h.json_body().get("node_ids") or []
    if not isinstance(raw_ids, list) or not raw_ids:
        raise engine.AppError("请至少选择一个节点")
    nodes = []
    for item in raw_ids:
        try:
            node_id = int(item)
        except (TypeError, ValueError):
            raise engine.AppError("节点不正确")
        node = db.one("SELECT * FROM worker_nodes WHERE id=?", (node_id,))
        if not node:
            raise engine.AppError("节点不存在", 404)
        nodes.append(node)
    stamp = db.now()
    job_id = db.execute(
        "INSERT INTO jobs(kind, ref_id, status, log, created_at, updated_at) VALUES(?,?,?,?,?,?)",
        ("library-sync", row["id"], "running", "", stamp, stamp),
    )
    lib_id = row["id"]
    lib_name = row["name"]

    def work():
        from app import remote
        ok = 0
        notes = []
        try:
            engine.append_job_log(job_id, f"资源库：{lib_name}\n目录：{root}\n同步全部文件到 {len(nodes)} 个节点\n\n")
            for node in nodes:
                engine.append_job_log(job_id, f"—— {node['name']} ——\n")
                try:
                    remote.sync_dir(node, root, node.get("remote_dir") or "")
                    ok += 1
                    notes.append(f"{node['name']} 已同步")
                    engine.append_job_log(job_id, "已同步\n")
                    db.execute(
                        "UPDATE worker_nodes SET file_sync_status=?, file_sync_at=?, status='online', last_seen=? WHERE id=?",
                        (f"{lib_name} 已同步", db.now(), db.now(), node["id"]),
                    )
                except remote.RemoteError as exc:
                    message = str(exc)[:300]
                    notes.append(f"{node['name']} 失败")
                    engine.append_job_log(job_id, message + "\n")
                    db.execute(
                        "UPDATE worker_nodes SET file_sync_status=?, file_sync_at=?, status='offline', last_seen=? WHERE id=?",
                        (message, db.now(), db.now(), node["id"]),
                    )
            status = "success" if ok == len(nodes) else "failed"
            summary = "；".join(notes)[:500]
            engine.append_job_log(job_id, f"\n完成 {ok}/{len(nodes)}\n")
            db.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=?", (status, db.now(), job_id))
            db.execute(
                "UPDATE file_libraries SET last_sync_at=?, last_sync_status=?, updated_at=? WHERE id=?",
                (db.now(), summary, db.now(), lib_id),
            )
        except Exception as exc:  # noqa: BLE001
            engine.append_job_log(job_id, f"\n{exc}\n")
            db.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=?", ("failed", db.now(), job_id))

    threading.Thread(target=work, daemon=True).start()
    h.send_json({"ok": True, "job_id": job_id})


def list_vault(h):
    h.require("files")
    h.send_json({"ok": True, "items": db.query("SELECT * FROM vault_files ORDER BY id DESC")})


def upload_vault(h):
    h.require("files")
    form = _parse_multipart(h.body(), h.headers.get("Content-Type"))
    upload = form["files"].get("file")
    if not upload:
        raise engine.AppError("请选择文件")
    folder = DATA / "vault"
    folder.mkdir(parents=True, exist_ok=True)
    safe_name = Path(upload["filename"]).name
    target = folder / f"{int(datetime.now().timestamp())}-{safe_name}"
    target.write_bytes(upload["data"])
    file_id = db.execute(
        "INSERT INTO vault_files(name, path, size, note, created_at) VALUES(?,?,?,?,?)",
        (safe_name, str(target), len(upload["data"]), form["fields"].get("note", ""), db.now()),
    )
    h.send_json({"ok": True, "id": file_id, "path": str(target)})


def download_vault(h, id):
    h.require("files")
    row = db.one("SELECT * FROM vault_files WHERE id=?", (int(id),))
    if not row or not Path(row["path"]).is_file():
        raise engine.AppError("文件不存在", 404)
    h.send_bytes(Path(row["path"]).read_bytes(), "application/octet-stream", row["name"])


def delete_vault(h, id):
    h.require("files")
    row = db.one("SELECT * FROM vault_files WHERE id=?", (int(id),))
    if row and Path(row["path"]).is_file() and system.inside(DATA / "vault", Path(row["path"])):
        Path(row["path"]).unlink()
    db.execute("DELETE FROM vault_files WHERE id=?", (int(id),))
    h.send_json({"ok": True})


def get_notify(h):
    h.require("notify")
    cfg = db.setting("notify", {}) or {}
    email = dict(cfg.get("email") or {})
    email["password"] = ""
    email["has_password"] = bool((cfg.get("email") or {}).get("password"))
    dingtalk = dict(cfg.get("dingtalk") or {})
    dingtalk["secret"] = ""
    dingtalk["has_secret"] = bool((cfg.get("dingtalk") or {}).get("secret"))
    h.send_json({"ok": True, "notify": {"email": email, "dingtalk": dingtalk, "feishu": cfg.get("feishu") or {}, "wecom": cfg.get("wecom") or {}, "on_success": bool(cfg.get("on_success")), "on_failure": bool(cfg.get("on_failure", True))}})


def save_notify(h):
    h.require("notify")
    old = db.setting("notify", {}) or {}
    data = h.json_body()
    email = data.get("email") or {}
    dingtalk = data.get("dingtalk") or {}
    cfg = {
        "email": {
            "host": email.get("host") or "",
            "port": int(email.get("port") or 465),
            "ssl": bool(email.get("ssl", True)),
            "user": email.get("user") or "",
            "password": _merge_secret(email.get("password"), (old.get("email") or {}).get("password")),
            "mail_from": email.get("mail_from") or "",
            "mail_to": email.get("mail_to") or "",
        },
        "dingtalk": {"webhook": (dingtalk.get("webhook") or ""), "secret": _merge_secret(dingtalk.get("secret"), (old.get("dingtalk") or {}).get("secret"))},
        "feishu": {"webhook": (data.get("feishu") or {}).get("webhook") or ""},
        "wecom": {"webhook": (data.get("wecom") or {}).get("webhook") or ""},
        "on_success": bool(data.get("on_success")),
        "on_failure": bool(data.get("on_failure", True)),
    }
    db.set_setting("notify", cfg)
    h.send_json({"ok": True})


def test_notify(h):
    h.require("notify")
    channel = h.json_body().get("channel") or "dingtalk"
    cfg = db.setting("notify", {}) or {}
    present = {
        "email": (cfg.get("email") or {}).get("host") and (cfg.get("email") or {}).get("mail_to"),
        "dingtalk": (cfg.get("dingtalk") or {}).get("webhook"),
        "feishu": (cfg.get("feishu") or {}).get("webhook"),
        "wecom": (cfg.get("wecom") or {}).get("webhook"),
    }
    if not present.get(channel):
        raise engine.AppError("请先保存这一路通知的地址")
    errors = notify.send_channels("ScriptTask 测试消息\n如果你看到这条消息，通知通道是通的。", [channel])
    if errors:
        raise engine.AppError("；".join(errors))
    h.send_json({"ok": True})


def list_users(h):
    h.require("users")
    h.send_json({"ok": True, "items": [_public_user(row) for row in db.query("SELECT * FROM users ORDER BY id")], "pages": [{"id": key, "label": label} for key, label in db.PAGES]})


def save_user(h, id=None):
    actor = h.require("users")
    data = h.json_body()
    username = (data.get("username") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-\u4e00-\u9fff]{2,32}", username or ""):
        raise engine.AppError("用户名需要 2 到 32 位")
    role = "admin" if data.get("role") == "admin" else "user"
    perms = [item for item in (data.get("permissions") or []) if item in {key for key, _ in db.PAGES}]
    if id:
        row = db.one("SELECT * FROM users WHERE id=?", (int(id),))
        if not row:
            raise engine.AppError("用户不存在", 404)
        if db.one("SELECT id FROM users WHERE username=? AND id!=?", (username, row["id"])):
            raise engine.AppError("用户名已存在")
        if row["id"] == actor["id"] and role != "admin":
            raise engine.AppError("不能取消自己的管理员身份")
        db.execute("UPDATE users SET username=?, role=?, permissions=? WHERE id=?", (username, role, json.dumps(perms), row["id"]))
        password = data.get("password") or ""
        if password:
            if len(password) < 4:
                raise engine.AppError("密码至少 4 位")
            salt, digest = db.hash_password(password)
            db.execute("UPDATE users SET salt=?, password_hash=? WHERE id=?", (salt, digest, row["id"]))
        h.send_json({"ok": True, "id": row["id"]})
        return
    if db.one("SELECT id FROM users WHERE username=?", (username,)):
        raise engine.AppError("用户名已存在")
    password = data.get("password") or ""
    if len(password) < 4:
        raise engine.AppError("密码至少 4 位")
    salt, digest = db.hash_password(password)
    user_id = db.execute(
        "INSERT INTO users(username, password_hash, salt, role, permissions, created_at) VALUES(?,?,?,?,?,?)",
        (username, digest, salt, role, json.dumps(perms), db.now()),
    )
    h.send_json({"ok": True, "id": user_id})


def delete_user(h, id):
    actor = h.require("users")
    if int(id) == actor["id"]:
        raise engine.AppError("不能删除当前登录的用户")
    admins = db.one("SELECT COUNT(*) AS c FROM users WHERE role='admin'")["c"]
    row = db.one("SELECT * FROM users WHERE id=?", (int(id),))
    if row and row["role"] == "admin" and admins <= 1:
        raise engine.AppError("至少保留一个管理员")
    db.execute("DELETE FROM sessions WHERE user_id=?", (int(id),))
    db.execute("DELETE FROM users WHERE id=?", (int(id),))
    h.send_json({"ok": True})


def assistant_chat(h):
    user = h.require("assistant")
    data = h.json_body()
    result = assistant.chat(user, data.get("message") or "", data.get("history") or [])
    h.send_json({"ok": True, **result})


def bot_inbound(h):
    data = h.json_body()
    token = h.q("token") or h.headers.get("X-Bot-Token") or data.get("token") or ""
    if token != (db.setting("bot_token", "") or ""):
        raise engine.AppError("机器人令牌不正确", 403)
    if data.get("type") == "url_verification" or (data.get("challenge") and not data.get("text")):
        h.send_json({"challenge": data.get("challenge")})
        return
    text = data.get("text") or ""
    if isinstance(text, dict):
        text = text.get("content") or ""
    event = ((data.get("event") or {}).get("message") or {}).get("content")
    if event and not text:
        try:
            text = json.loads(event).get("text") or ""
        except json.JSONDecodeError:
            text = str(event)
    admin = db.one("SELECT * FROM users WHERE role='admin' ORDER BY id LIMIT 1")
    result = assistant.chat(admin, text or "", [])
    h.send_json({"ok": True, "reply": result["reply"], "msgtype": "text", "text": {"content": result["reply"]}})


def get_settings(h):
    h.require("settings")
    llm = db.setting("llm", {}) or {}
    h.send_json({
        "ok": True,
        "version": VERSION,
        "data_dir": str(DATA),
        "theme": db.setting("theme", "light"),
        "log_keep_days": db.setting("log_keep_days", 30),
        "bot_token": db.setting("bot_token", ""),
        "llm": {"enabled": bool(llm.get("enabled")), "base_url": llm.get("base_url") or "", "model": llm.get("model") or "", "has_key": bool(llm.get("api_key")), "api_key": ""},
    })


def save_settings(h):
    h.require("settings")
    data = h.json_body()
    if "theme" in data:
        db.set_setting("theme", "dark" if data.get("theme") == "dark" else "light")
    if "log_keep_days" in data:
        db.set_setting("log_keep_days", max(1, int(data.get("log_keep_days") or 30)))
    if data.get("rotate_bot"):
        import secrets
        db.set_setting("bot_token", secrets.token_hex(12))
    if "llm" in data:
        old = db.setting("llm", {}) or {}
        llm = data.get("llm") or {}
        db.set_setting("llm", {
            "enabled": bool(llm.get("enabled")),
            "base_url": (llm.get("base_url") or old.get("base_url") or "").rstrip("/"),
            "model": llm.get("model") or old.get("model") or "gpt-4o-mini",
            "api_key": _merge_secret(llm.get("api_key"), old.get("api_key")),
        })
    h.send_json({"ok": True})


def cleanup(h):
    h.require("settings")
    days = max(1, int(h.json_body().get("days") or db.setting("log_keep_days", 30) or 30))
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    for row in db.query("SELECT log_path FROM runs WHERE created_at<? AND status NOT IN ('running','queued')", (cutoff,)):
        if row.get("log_path") and Path(row["log_path"]).is_file():
            Path(row["log_path"]).unlink(missing_ok=True)
    db.execute("DELETE FROM runs WHERE created_at<? AND status NOT IN ('running','queued')", (cutoff,))
    db.execute("DELETE FROM workflow_runs WHERE created_at<? AND status NOT IN ('running','queued')", (cutoff,))
    db.execute("DELETE FROM metrics WHERE ts<?", (cutoff,))
    h.send_json({"ok": True})


def shutdown(h):
    h.require("settings")
    h.send_json({"ok": True})
    if Runtime.stop:
        threading.Thread(target=Runtime.stop, daemon=True).start()


ROUTES = [
    ("GET", re.compile(r"^/api/health$"), health),
    ("POST", re.compile(r"^/api/login$"), login),
    ("POST", re.compile(r"^/api/logout$"), logout),
    ("GET", re.compile(r"^/api/me$"), me),
    ("GET", re.compile(r"^/api/meta$"), meta),
    ("GET", re.compile(r"^/api/dashboard$"), dashboard),
    ("GET", re.compile(r"^/api/fs$"), fs_list),
    ("GET", re.compile(r"^/api/pythons$"), pythons),
    ("POST", re.compile(r"^/api/cron/preview$"), cron_preview),
    ("GET", re.compile(r"^/api/tasks$"), list_tasks),
    ("POST", re.compile(r"^/api/tasks$"), save_task),
    ("POST", re.compile(r"^/api/tasks/delete$"), delete_tasks),
    ("PUT", re.compile(r"^/api/tasks/(?P<id>\d+)$"), save_task),
    ("DELETE", re.compile(r"^/api/tasks/(?P<id>\d+)$"), delete_task),
    ("POST", re.compile(r"^/api/tasks/(?P<id>\d+)/run$"), run_task),
    ("POST", re.compile(r"^/api/tasks/(?P<id>\d+)/toggle$"), toggle_task),
    ("GET", re.compile(r"^/api/envs$"), list_envs),
    ("POST", re.compile(r"^/api/envs$"), create_env),
    ("DELETE", re.compile(r"^/api/envs/(?P<id>\d+)$"), delete_env),
    ("POST", re.compile(r"^/api/envs/(?P<id>\d+)/pip$"), pip_install),
    ("GET", re.compile(r"^/api/envs/(?P<id>\d+)/packages$"), packages),
    ("POST", re.compile(r"^/api/envs/(?P<id>\d+)/exec$"), env_exec),
    ("GET", re.compile(r"^/api/jobs/(?P<id>\d+)$"), job_log),
    ("GET", re.compile(r"^/api/workflows$"), list_workflows),
    ("POST", re.compile(r"^/api/workflows$"), save_workflow),
    ("PUT", re.compile(r"^/api/workflows/(?P<id>\d+)$"), save_workflow),
    ("DELETE", re.compile(r"^/api/workflows/(?P<id>\d+)$"), delete_workflow),
    ("POST", re.compile(r"^/api/workflows/(?P<id>\d+)/run$"), run_workflow),
    ("GET", re.compile(r"^/api/workflows/(?P<id>\d+)/runs$"), workflow_runs),
    ("GET", re.compile(r"^/api/workflow-runs/(?P<id>\d+)$"), workflow_run),
    ("POST", re.compile(r"^/api/hooks/(?P<token>[A-Fa-f0-9]+)$"), hook),
    ("GET", re.compile(r"^/api/nodes$"), list_nodes),
    ("POST", re.compile(r"^/api/nodes$"), create_node),
    ("PUT", re.compile(r"^/api/nodes/(?P<id>\d+)$"), update_node),
    ("DELETE", re.compile(r"^/api/nodes/(?P<id>\d+)$"), delete_node),
    ("POST", re.compile(r"^/api/nodes/(?P<id>\d+)/test$"), test_node),
    ("POST", re.compile(r"^/api/nodes/(?P<id>\d+)/wheels$"), install_node_wheels),
    ("GET", re.compile(r"^/api/nodes/(?P<id>\d+)/packages$"), node_packages),
    ("POST", re.compile(r"^/api/agent/heartbeat$"), agent_heartbeat),
    ("POST", re.compile(r"^/api/agent/poll$"), agent_poll),
    ("POST", re.compile(r"^/api/agent/sync$"), agent_sync),
    ("POST", re.compile(r"^/api/agent/result$"), agent_result),
    ("GET", re.compile(r"^/api/agent/bundle/(?P<id>\d+)$"), agent_bundle),
    ("GET", re.compile(r"^/api/runs$"), list_runs),
    ("POST", re.compile(r"^/api/runs/delete$"), delete_runs),
    ("GET", re.compile(r"^/api/runs/(?P<id>\d+)$"), get_run),
    ("GET", re.compile(r"^/api/runs/(?P<id>\d+)/log$"), run_log),
    ("POST", re.compile(r"^/api/runs/(?P<id>\d+)/stop$"), stop_run),
    ("GET", re.compile(r"^/api/vars$"), list_vars),
    ("POST", re.compile(r"^/api/vars$"), save_var),
    ("DELETE", re.compile(r"^/api/vars/(?P<id>\d+)$"), delete_var),
    ("GET", re.compile(r"^/api/library-preview$"), library_preview),
    ("GET", re.compile(r"^/api/libraries$"), list_libraries),
    ("POST", re.compile(r"^/api/libraries$"), create_library),
    ("PUT", re.compile(r"^/api/libraries/(?P<id>\d+)$"), update_library),
    ("DELETE", re.compile(r"^/api/libraries/(?P<id>\d+)$"), delete_library),
    ("GET", re.compile(r"^/api/libraries/(?P<id>\d+)/tree$"), library_tree),
    ("GET", re.compile(r"^/api/libraries/(?P<id>\d+)/file$"), library_file),
    ("PUT", re.compile(r"^/api/libraries/(?P<id>\d+)/file$"), save_library_file),
    ("POST", re.compile(r"^/api/libraries/(?P<id>\d+)/folder$"), library_folder),
    ("DELETE", re.compile(r"^/api/libraries/(?P<id>\d+)/entry$"), delete_library_entry),
    ("POST", re.compile(r"^/api/libraries/(?P<id>\d+)/sync$"), sync_library_nodes),
    ("GET", re.compile(r"^/api/vault$"), list_vault),
    ("POST", re.compile(r"^/api/vault$"), upload_vault),
    ("GET", re.compile(r"^/api/vault/(?P<id>\d+)/download$"), download_vault),
    ("DELETE", re.compile(r"^/api/vault/(?P<id>\d+)$"), delete_vault),
    ("GET", re.compile(r"^/api/notify$"), get_notify),
    ("PUT", re.compile(r"^/api/notify$"), save_notify),
    ("POST", re.compile(r"^/api/notify/test$"), test_notify),
    ("GET", re.compile(r"^/api/users$"), list_users),
    ("POST", re.compile(r"^/api/users$"), save_user),
    ("PUT", re.compile(r"^/api/users/(?P<id>\d+)$"), save_user),
    ("DELETE", re.compile(r"^/api/users/(?P<id>\d+)$"), delete_user),
    ("POST", re.compile(r"^/api/assistant$"), assistant_chat),
    ("POST", re.compile(r"^/api/bots/inbound$"), bot_inbound),
    ("GET", re.compile(r"^/api/settings$"), get_settings),
    ("PUT", re.compile(r"^/api/settings$"), save_settings),
    ("POST", re.compile(r"^/api/maintenance/cleanup$"), cleanup),
    ("POST", re.compile(r"^/api/shutdown$"), shutdown),
]


def make_server(host, port):
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    return httpd
