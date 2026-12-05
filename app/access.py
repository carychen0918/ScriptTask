"""登录用户的页面权限和数据可见范围。"""

from app import db


def permissions(user):
    if not user:
        return set()
    if user.get("role") == "admin":
        return {key for key, _ in db.PAGES}
    return set(db.loads(user.get("permissions"), []))


def can(user, page):
    return page in permissions(user)


def project_visible(user, project):
    if not user or not project:
        return False
    if user.get("role") == "admin" or project.get("owner_id") == user.get("id"):
        return True
    return user.get("id") in db.loads(project.get("collaborators"), [])


def env_visible(user, env):
    if not user or not env:
        return False
    if user.get("role") == "admin" or env.get("owner_id") == user.get("id"):
        return True
    return user.get("id") in db.loads(env.get("collaborators"), [])


def task_visible(user, task, projects):
    if not user or not task:
        return False
    if user.get("role") == "admin" or task.get("owner_id") == user.get("id"):
        return True
    project = projects.get(task.get("project_id"))
    return project_visible(user, project) if project else False
