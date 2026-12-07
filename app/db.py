"""SQLite 存储。单连接加锁，适合本机桌面进程。"""

import hashlib
import json
import secrets
import sqlite3
import threading
from datetime import datetime

from app.config import DATA

_lock = threading.RLock()
_conn = None

PAGES = [
    ("dashboard", "总览"),
    ("tasks", "任务"),
    ("envs", "环境"),
    ("workflows", "流程"),
    ("nodes", "节点"),
    ("logs", "记录"),
    ("files", "文件资源库"),
    ("vars", "变量"),
    ("notify", "通知"),
    ("users", "用户"),
    ("assistant", "助手"),
    ("settings", "设置"),
]


def now():
    # Keep millisecond precision so run durations can show 毫秒.
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def parse_stamp(value):
    text = str(value or "").strip().replace("T", " ", 1)
    if len(text) < 19:
        return None
    try:
        base = datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    frac = text[20:26] if len(text) > 20 and text[19] == "." else ""
    digits = "".join(ch for ch in frac if ch.isdigit())[:6]
    if digits:
        base = base.replace(microsecond=int(digits.ljust(6, "0")))
    return base


def elapsed_ms(start, end=None):
    """Elapsed milliseconds between two server timestamps.

    Both values are naive wall-clock strings from now(). Passing no end
    uses datetime.now(), the same clock, so a browser timezone cannot
    add or remove hours.
    """
    start_dt = parse_stamp(start)
    if start_dt is None:
        return None
    end_dt = datetime.now() if end is None else parse_stamp(end)
    if end_dt is None:
        return None
    delta = (end_dt - start_dt).total_seconds()
    if delta < 0:
        return None
    return int(round(delta * 1000))


def loads(text, fallback):
    if not text:
        return fallback
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return fallback


def connect():
    global _conn
    if _conn is None:
        DATA.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(DATA / "scripttask.db", check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA foreign_keys=ON")
        _conn.execute("PRAGMA busy_timeout=5000")
    return _conn


def query(sql, args=()):
    with _lock:
        cur = connect().execute(sql, args)
        return [dict(row) for row in cur.fetchall()]


def one(sql, args=()):
    rows = query(sql, args)
    return rows[0] if rows else None


def execute(sql, args=()):
    with _lock:
        cur = connect().execute(sql, args)
        connect().commit()
        return cur.lastrowid


def executemany(sql, seq):
    with _lock:
        connect().executemany(sql, seq)
        connect().commit()


def setting(key, default=None):
    row = one("SELECT value FROM settings WHERE key=?", (key,))
    if not row:
        return default
    return loads(row["value"], row["value"])


def set_setting(key, value):
    payload = json.dumps(value, ensure_ascii=False)
    execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, payload),
    )


def hash_password(password, salt=None):
    if salt is None:
        salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return salt, digest.hex()


def check_password(password, salt, digest):
    _, new_digest = hash_password(password, salt)
    return secrets.compare_digest(new_digest, digest)


def init_db():
    with _lock:
        con = connect()
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                salt TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                permissions TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                tags TEXT DEFAULT '',
                source_type TEXT NOT NULL DEFAULT 'empty',
                path TEXT NOT NULL,
                workdir TEXT DEFAULT '',
                env_id INTEGER,
                git_url TEXT DEFAULT '',
                git_branch TEXT DEFAULT 'main',
                git_username TEXT DEFAULT '',
                git_password TEXT DEFAULT '',
                git_interval_sec INTEGER DEFAULT 0,
                last_sync_at TEXT,
                last_sync_status TEXT DEFAULT '',
                owner_id INTEGER,
                collaborators TEXT DEFAULT '[]',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS environments (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                tags TEXT DEFAULT '',
                python_path TEXT NOT NULL,
                venv_path TEXT DEFAULT '',
                pip_index TEXT DEFAULT '',
                owner_id INTEGER,
                collaborators TEXT DEFAULT '[]',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                project_id INTEGER,
                env_id INTEGER,
                command TEXT NOT NULL,
                workdir TEXT DEFAULT '',
                schedule_type TEXT NOT NULL DEFAULT 'manual',
                interval_sec INTEGER DEFAULT 0,
                cron_expr TEXT DEFAULT '',
                run_at TEXT,
                depends_on TEXT DEFAULT '[]',
                enabled INTEGER DEFAULT 1,
                timeout_sec INTEGER DEFAULT 0,
                retry INTEGER DEFAULT 0,
                max_instances INTEGER DEFAULT 1,
                node_id INTEGER,
                owner_id INTEGER,
                next_run_at TEXT,
                last_status TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY,
                task_id INTEGER,
                workflow_id INTEGER,
                workflow_run_id INTEGER,
                node_key TEXT DEFAULT '',
                node_name TEXT DEFAULT '',
                status TEXT NOT NULL,
                trigger TEXT DEFAULT 'manual',
                command TEXT DEFAULT '',
                attempt INTEGER DEFAULT 1,
                started_at TEXT,
                finished_at TEXT,
                exit_code INTEGER,
                error TEXT DEFAULT '',
                log_path TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS workflows (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                graph TEXT NOT NULL DEFAULT '{"nodes":[],"edges":[]}',
                schedule_type TEXT DEFAULT 'manual',
                cron_expr TEXT DEFAULT '',
                interval_sec INTEGER DEFAULT 0,
                run_at TEXT,
                enabled INTEGER DEFAULT 0,
                hook_token TEXT NOT NULL,
                version INTEGER DEFAULT 1,
                owner_id INTEGER,
                next_run_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS workflow_runs (
                id INTEGER PRIMARY KEY,
                workflow_id INTEGER NOT NULL,
                status TEXT NOT NULL,
                trigger TEXT DEFAULT 'manual',
                version INTEGER DEFAULT 1,
                inputs TEXT DEFAULT '{}',
                result TEXT DEFAULT '{}',
                node_states TEXT DEFAULT '{}',
                error TEXT DEFAULT '',
                started_at TEXT,
                finished_at TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS worker_nodes (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                token TEXT NOT NULL UNIQUE,
                platform TEXT DEFAULT '',
                host TEXT DEFAULT '',
                address TEXT DEFAULT '',
                port INTEGER DEFAULT 22,
                username TEXT DEFAULT '',
                password TEXT DEFAULT '',
                remote_dir TEXT DEFAULT '',
                python_cmd TEXT DEFAULT 'python3',
                remark TEXT DEFAULT '',
                file_sync_at TEXT,
                file_sync_status TEXT DEFAULT '',
                status TEXT DEFAULT 'offline',
                last_seen TEXT,
                cpu REAL DEFAULT 0,
                mem REAL DEFAULT 0,
                disk REAL DEFAULT 0,
                meta TEXT DEFAULT '{}',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS node_syncs (
                id INTEGER PRIMARY KEY,
                node_id INTEGER NOT NULL,
                project_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                message TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT
            );
            CREATE TABLE IF NOT EXISTS env_vars (
                id INTEGER PRIMARY KEY,
                key TEXT UNIQUE NOT NULL,
                value TEXT NOT NULL,
                secret INTEGER DEFAULT 0,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS file_libraries (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                path TEXT NOT NULL,
                last_sync_at TEXT,
                last_sync_status TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS vault_files (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                path TEXT NOT NULL,
                size INTEGER DEFAULT 0,
                note TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY,
                kind TEXT NOT NULL,
                ref_id INTEGER,
                status TEXT NOT NULL,
                log TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS metrics (
                id INTEGER PRIMARY KEY,
                ts TEXT NOT NULL,
                cpu REAL,
                mem REAL,
                disk REAL
            );
            CREATE INDEX IF NOT EXISTS idx_runs_task ON runs(task_id, id);
            CREATE INDEX IF NOT EXISTS idx_runs_created ON runs(created_at);
            CREATE INDEX IF NOT EXISTS idx_tasks_next ON tasks(enabled, next_run_at);
            CREATE INDEX IF NOT EXISTS idx_node_syncs ON node_syncs(node_id, status, id);
            """
        )
        _migrate(con)
        con.commit()
    seed()


def _add_column(con, table, name, decl):
    cols = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
    if name not in cols:
        con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def _migrate(con):
    _add_column(con, "worker_nodes", "address", "TEXT DEFAULT ''")
    _add_column(con, "worker_nodes", "remark", "TEXT DEFAULT ''")
    _add_column(con, "worker_nodes", "port", "INTEGER DEFAULT 22")
    _add_column(con, "worker_nodes", "username", "TEXT DEFAULT ''")
    _add_column(con, "worker_nodes", "password", "TEXT DEFAULT ''")
    _add_column(con, "worker_nodes", "remote_dir", "TEXT DEFAULT ''")
    _add_column(con, "worker_nodes", "python_cmd", "TEXT DEFAULT 'python3'")
    _add_column(con, "worker_nodes", "file_sync_at", "TEXT")
    _add_column(con, "worker_nodes", "file_sync_status", "TEXT DEFAULT ''")
    _add_column(con, "tasks", "workdir", "TEXT DEFAULT ''")
    _add_column(con, "tasks", "silent_timeout_sec", "INTEGER DEFAULT 0")
    con.execute(
        """CREATE TABLE IF NOT EXISTS file_libraries (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            path TEXT NOT NULL,
            last_sync_at TEXT,
            last_sync_status TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    _import_legacy_library(con)


def _import_legacy_library(con):
    count = con.execute("SELECT COUNT(*) FROM file_libraries").fetchone()[0]
    if count:
        return
    row = con.execute("SELECT value FROM settings WHERE key='file_root'").fetchone()
    if not row:
        return
    try:
        path = json.loads(row[0])
    except (TypeError, json.JSONDecodeError):
        path = row[0]
    if isinstance(path, dict):
        path = path.get("path") or ""
    path = str(path or "").strip()
    if not path:
        return
    stamp = now()
    con.execute(
        "INSERT INTO file_libraries(name, path, last_sync_status, created_at, updated_at) VALUES(?,?,?,?,?)",
        ("默认资源库", path, "", stamp, stamp),
    )


def seed():
    if one("SELECT id FROM users LIMIT 1"):
        return
    from app.config import DATA as data_dir
    import sys

    salt, digest = hash_password("admin123")
    admin_id = execute(
        "INSERT INTO users(username, password_hash, salt, role, permissions, created_at) VALUES(?,?,?,?,?,?)",
        ("admin", digest, salt, "admin", json.dumps([key for key, _ in PAGES]), now()),
    )
    project_dir = data_dir / "projects" / "hello"
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "main.py").write_text(
        "\n".join(
            [
                "import os",
                "from datetime import datetime",
                "",
                "def main(name='ScriptTask'):",
                "    print(f\"[{datetime.now():%Y-%m-%d %H:%M:%S}] hello {name}\")",
                "    print('APP_ENV =', os.getenv('APP_ENV', ''))",
                "    return {'name': name, 'env': os.getenv('APP_ENV', '')}",
                "",
                "if __name__ == '__main__':",
                "    print(main())",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (project_dir / "requirements.txt").write_text("# 在环境页安装依赖，例如：\n# requests\n", encoding="utf-8")
    stamp = now()
    project_id = execute(
        """INSERT INTO projects(name, description, tags, source_type, path, workdir, owner_id, collaborators, created_at, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        ("hello", "示例项目：打印时间并读取环境变量", "示例", "empty", str(project_dir), "", admin_id, "[]", stamp, stamp),
    )
    env_id = execute(
        """INSERT INTO environments(name, description, tags, python_path, venv_path, pip_index, owner_id, collaborators, created_at)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        ("本机 Python", "启动本程序时使用的解释器，未创建虚拟环境", "系统", sys.executable, "", "https://pypi.tuna.tsinghua.edu.cn/simple", admin_id, "[]", stamp),
    )
    execute("UPDATE projects SET env_id=? WHERE id=?", (env_id, project_id))
    execute(
        """INSERT INTO tasks(name, description, project_id, env_id, command, schedule_type, enabled, timeout_sec, retry, max_instances, owner_id, last_status, created_at, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("示例：打印时间", "手动运行 hello/main.py", project_id, env_id, "python main.py", "manual", 1, 60, 0, 1, admin_id, "", stamp, stamp),
    )
    graph = {
        "nodes": [
            {
                "id": "n1",
                "name": "打招呼",
                "x": 80,
                "y": 90,
                "project_id": project_id,
                "env_id": env_id,
                "mode": "function",
                "script": "main.py",
                "entry": "main",
                "command": "python main.py",
                "timeout_sec": 60,
                "args": [{"name": "name", "source": "input", "key": "name"}],
            }
        ],
        "edges": [],
    }
    execute(
        """INSERT INTO workflows(name, description, graph, schedule_type, enabled, hook_token, version, owner_id, created_at, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        ("示例流程", "调用 main(name)", json.dumps(graph, ensure_ascii=False), "manual", 0, secrets.token_hex(16), 1, admin_id, stamp, stamp),
    )
    execute(
        "INSERT INTO env_vars(key, value, secret, updated_at) VALUES(?,?,?,?)",
        ("APP_ENV", "dev", 0, stamp),
    )
    set_setting(
        "notify",
        {
            "email": {"host": "", "port": 465, "ssl": True, "user": "", "password": "", "mail_from": "", "mail_to": ""},
            "dingtalk": {"webhook": "", "secret": ""},
            "feishu": {"webhook": ""},
            "wecom": {"webhook": ""},
            "on_success": False,
            "on_failure": True,
        },
    )
    set_setting("llm", {"enabled": False, "base_url": "https://api.openai.com/v1", "api_key": "", "model": "gpt-4o-mini"})
    set_setting("theme", "light")
    set_setting("log_keep_days", 30)
    set_setting("bot_token", secrets.token_hex(12))
