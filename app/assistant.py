"""本地指令助手。设置了兼容 OpenAI 的接口时，未识别的问题会转给模型。"""

import json
import re
import urllib.request

from app import access, db, engine, system
from app.config import DATA

_UNITS = {"秒": 1, "分钟": 60, "小时": 3600, "天": 86400}


def chat(user, message, history=None):
    text = (message or "").strip()
    if not text:
        raise engine.AppError("请输入内容")
    local = _local(user, text)
    if local:
        return local
    llm = db.setting("llm", {}) or {}
    if llm.get("enabled") and llm.get("api_key") and llm.get("base_url"):
        return _llm(user, text, history or [], llm)
    return {"reply": _help()}


def _help():
    return (
        "可以直接说这些话：\n"
        "· 系统状态\n"
        "· 列出任务 / 列出失败任务 / 列出项目\n"
        "· 运行任务 示例：打印时间\n"
        "· 暂停任务 名称，或 启用任务 名称\n"
        "· 创建任务 每日问候 每 5 分钟 命令 python main.py 项目 hello\n"
        "未识别的问题可以在「设置」里接上兼容 OpenAI 的模型后再问。"
    )


def _tasks(user):
    projects = {row["id"]: row for row in db.query("SELECT * FROM projects")}
    return [row for row in db.query("SELECT * FROM tasks ORDER BY id DESC") if access.task_visible(user, row, projects)]


def _projects(user):
    return [row for row in db.query("SELECT * FROM projects ORDER BY id DESC") if access.project_visible(user, row)]


def _find_task(user, name):
    name = name.strip().strip("。")
    rows = _tasks(user)
    exact = [row for row in rows if row["name"] == name]
    if exact:
        return exact[0]
    fuzzy = [row for row in rows if name and name in row["name"]]
    if len(fuzzy) == 1:
        return fuzzy[0]
    if not fuzzy:
        raise engine.AppError(f"没有找到任务「{name}」")
    names = "、".join(row["name"] for row in fuzzy[:8])
    raise engine.AppError(f"匹配到多个任务：{names}")


def _local(user, text):
    if any(word in text for word in ("帮助", "你能做什么", "怎么用")):
        return {"reply": _help()}
    if any(word in text for word in ("系统状态", "概览", "监控", "CPU", "cpu", "运行情况")):
        stat = system.snapshot(DATA)
        running = db.one("SELECT COUNT(*) AS c FROM runs WHERE status='running'")["c"]
        return {"reply": f"本机 CPU {stat['cpu']}% ，内存 {stat['mem']}% ，磁盘 {stat['disk']}% 。正在运行的记录 {running} 条。"}
    if "项目" in text and any(word in text for word in ("列出", "有哪些", "列表")):
        rows = _projects(user)
        if not rows:
            return {"reply": "还没有项目。"}
        return {"reply": "项目：\n" + "\n".join(f"· {row['name']}（{row['source_type']}）" for row in rows)}
    if "失败" in text and "任务" in text:
        failed = [row for row in _tasks(user) if row.get("last_status") == "failed"]
        if not failed:
            return {"reply": "最近没有失败的任务。"}
        return {"reply": "失败任务：\n" + "\n".join(f"· {row['name']}" for row in failed)}
    if "任务" in text and any(word in text for word in ("列出", "有哪些", "列表", "全部")):
        rows = _tasks(user)
        if not rows:
            return {"reply": "还没有任务。"}
        lines = [f"· {row['name']} / {row['schedule_type']} / {row.get('last_status') or '未运行'}" for row in rows]
        return {"reply": "任务：\n" + "\n".join(lines)}
    matched = re.search(r"(?:运行|执行|启动)任务\s*[：:]?\s*(.+)", text)
    if matched:
        if not access.can(user, "tasks"):
            raise engine.AppError("没有任务权限", 403)
        task = _find_task(user, matched.group(1))
        run_id = engine.launch_task(task["id"], "manual")
        return {"reply": f"已开始运行「{task['name']}」，记录编号 {run_id}。"}
    matched = re.search(r"(?:暂停|停用|禁用)任务\s*[：:]?\s*(.+)", text)
    if matched:
        if not access.can(user, "tasks"):
            raise engine.AppError("没有任务权限", 403)
        task = _find_task(user, matched.group(1))
        db.execute("UPDATE tasks SET enabled=0, next_run_at=NULL, updated_at=? WHERE id=?", (db.now(), task["id"]))
        return {"reply": f"已暂停「{task['name']}」。"}
    matched = re.search(r"(?:启用|恢复|打开)任务\s*[：:]?\s*(.+)", text)
    if matched:
        if not access.can(user, "tasks"):
            raise engine.AppError("没有任务权限", 403)
        task = _find_task(user, matched.group(1))
        nxt = engine.compute_next(task["schedule_type"], 1, task.get("interval_sec"), task.get("cron_expr"), task.get("run_at"))
        db.execute("UPDATE tasks SET enabled=1, next_run_at=?, updated_at=? WHERE id=?", (nxt, db.now(), task["id"]))
        return {"reply": f"已启用「{task['name']}」。" + (f"下次执行 {nxt}。" if nxt else "")}
    if text.startswith("创建任务") or text.startswith("新建任务"):
        return _create(user, text)
    return None


def _create(user, text):
    if not access.can(user, "tasks"):
        raise engine.AppError("没有任务权限", 403)
    body = re.sub(r"^(创建|新建)任务", "", text).strip()
    command_match = re.search(r"命令\s+(.+?)(?:\s+项目\s+\S+\s*)?$", body)
    if not command_match:
        raise engine.AppError("请带上命令，例如：创建任务 每日问候 每 5 分钟 命令 python main.py 项目 hello")
    command = command_match.group(1).strip()
    head = body[: command_match.start()].replace("命令", "").strip()
    interval = re.search(r"每\s*(\d+)\s*(秒|分钟|小时|天)", head)
    cron = re.search(r"((?:\S+\s+){4}\S+)$", head)
    schedule_type, interval_sec, cron_expr = "manual", 0, ""
    name = head
    if interval:
        schedule_type = "interval"
        interval_sec = int(interval.group(1)) * _UNITS[interval.group(2)]
        name = head[: interval.start()].strip()
    elif cron and len(cron.group(1).split()) == 5 and any(ch in cron.group(1) for ch in "*/,"):
        schedule_type = "cron"
        cron_expr = cron.group(1)
        name = head[: cron.start()].strip()
    name = re.sub(r"\s+", "", name) if " " not in name else name.strip()
    if not name:
        raise engine.AppError("请在「创建任务」后面写上任务名称")
    project_id = None
    env_id = None
    project_match = re.search(r"项目\s+(\S+)", text)
    if project_match:
        project_name = project_match.group(1).strip("。")
        found = [row for row in _projects(user) if row["name"] == project_name]
        if not found:
            raise engine.AppError(f"没有找到项目「{project_name}」")
        project_id = found[0]["id"]
        env_id = found[0].get("env_id")
    if db.one("SELECT id FROM tasks WHERE name=?", (name,)):
        raise engine.AppError("已有同名任务")
    nxt = engine.compute_next(schedule_type, 1, interval_sec, cron_expr, None)
    stamp = db.now()
    task_id = db.execute(
        """INSERT INTO tasks(name, description, project_id, env_id, command, schedule_type, interval_sec, cron_expr, enabled,
           timeout_sec, retry, max_instances, owner_id, next_run_at, last_status, created_at, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (name, "由助手创建", project_id, env_id, command, schedule_type, interval_sec, cron_expr, 1, 0, 0, 1, user["id"], nxt, "", stamp, stamp),
    )
    extra = f"下次执行 {nxt}。" if nxt else "需要手动运行。"
    return {"reply": f"已创建任务「{name}」（编号 {task_id}）。{extra}"}


def _llm(user, text, history, llm):
    stat = system.snapshot(DATA)
    names = "、".join(row["name"] for row in _tasks(user)[:30]) or "无"
    projects = "、".join(row["name"] for row in _projects(user)[:30]) or "无"
    system_prompt = (
        "你是 ScriptTask 桌面调度台的助手，用简体中文回答。"
        f"当前 CPU {stat['cpu']}%，内存 {stat['mem']}%，磁盘 {stat['disk']}%。"
        f"可见任务：{names}。可见项目：{projects}。"
        "如果用户明确要求运行、暂停、启用或创建任务，在回复最后单独一行输出："
        'ACTION {"action":"run_task|pause_task|resume_task|create_task","name":"","command":"","project":"","every":"5分钟"}'
        "。不需要操作时不要输出 ACTION。"
    )
    messages = [{"role": "system", "content": system_prompt}]
    for item in history[-8:]:
        if item.get("role") in ("user", "assistant") and item.get("content"):
            messages.append({"role": item["role"], "content": str(item["content"])[:2000]})
    messages.append({"role": "user", "content": text})
    payload = {"model": llm.get("model") or "gpt-4o-mini", "messages": messages, "temperature": 0.2}
    url = llm["base_url"].rstrip("/") + "/chat/completions"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {llm['api_key']}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = data["choices"][0]["message"]["content"]
    except Exception as exc:  # noqa: BLE001
        raise engine.AppError(f"模型接口调用失败：{exc}") from exc
    action_line = None
    kept = []
    for line in content.splitlines():
        if line.strip().startswith("ACTION "):
            action_line = line.strip()[7:]
        else:
            kept.append(line)
    reply = "\n".join(kept).strip() or "已处理。"
    if action_line and access.can(user, "tasks"):
        try:
            action = json.loads(action_line)
            reply += "\n" + _apply_action(user, action)
        except (json.JSONDecodeError, engine.AppError, KeyError) as exc:
            reply += f"\n（操作未执行：{exc}）"
    return {"reply": reply}


def _apply_action(user, action):
    name = action.get("name") or ""
    kind = action.get("action")
    if kind == "run_task":
        task = _find_task(user, name)
        run_id = engine.launch_task(task["id"], "manual")
        return f"已运行「{task['name']}」，记录 {run_id}。"
    if kind == "pause_task":
        task = _find_task(user, name)
        db.execute("UPDATE tasks SET enabled=0, next_run_at=NULL WHERE id=?", (task["id"],))
        return f"已暂停「{task['name']}」。"
    if kind == "resume_task":
        task = _find_task(user, name)
        nxt = engine.compute_next(task["schedule_type"], 1, task.get("interval_sec"), task.get("cron_expr"), task.get("run_at"))
        db.execute("UPDATE tasks SET enabled=1, next_run_at=? WHERE id=?", (nxt, task["id"]))
        return f"已启用「{task['name']}」。"
    if kind == "create_task":
        every = action.get("every") or ""
        sentence = f"创建任务 {name} {('每 ' + every) if every else ''} 命令 {action.get('command') or 'python main.py'}"
        if action.get("project"):
            sentence += f" 项目 {action['project']}"
        return _create(user, sentence)["reply"]
    return "没有可执行的操作。"
