"""通过本机 OpenSSH 连接其他服务器。密码只在临时问询脚本里用一次。"""

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

from app import system
from app.config import DATA


class RemoteError(Exception):
    pass


def sh_quote(value):
    text = str(value)
    return "'" + text.replace("'", "'\"'\"'") + "'"


_PY_BAD = set("\n\r\t\"'`$;|&<>(){}[]")


def clean_python_cmd(value, default="python3"):
    text = (value or "").strip() or default
    if not text or len(text) > 200 or text.startswith("-") or any(ch in _PY_BAD for ch in text):
        raise RemoteError("Python 命令不正确，请填写 python、python3 或解释器的绝对路径")
    if not re.fullmatch(r"[A-Za-z0-9_.:/\\ -]+", text):
        raise RemoteError("Python 命令不正确，请填写 python、python3 或解释器的绝对路径")
    return text


def with_python(command, python_cmd):
    """命令以 python 或 python3 开头时，换成这台节点自己的解释器。"""
    cmd = clean_python_cmd(python_cmd)
    text = command or ""
    match = re.match(r"^(\s*)(python3?)(?=\s|$)", text)
    if not match:
        return text
    return text[:match.start(2)] + cmd + text[match.end(2):]


def wheel_files(root):
    base = Path(root)
    if not base.is_dir():
        raise RemoteError("目录不存在")
    found = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [name for name in dirnames if name not in {".git", "__pycache__"} and not name.startswith(".")]
        for name in filenames:
            if name.lower().endswith(".whl"):
                found.append(Path(dirpath) / name)
                if len(found) > 400:
                    raise RemoteError("whl 超过 400 个，请分成多个目录安装")
    return found


def remote_command(command, workdir, env):
    parts = []
    for key, value in (env or {}).items():
        if not key or not (key[0].isalpha() or key[0] == "_"):
            continue
        if not all(ch.isalnum() or ch == "_" for ch in key):
            continue
        parts.append(f"export {key}={sh_quote(value)}")
    if workdir:
        parts.append(f"cd {sh_quote(workdir)}")
    parts.append(command)
    return " && ".join(parts)


def _require_ssh():
    ssh = shutil.which("ssh")
    if not ssh:
        raise RemoteError("本机没有找到 ssh，请先安装 OpenSSH 客户端")
    return ssh


def _target(node):
    host = (node.get("address") or node.get("host") or "").strip()
    user = (node.get("username") or "").strip()
    password = node.get("password") or ""
    if not host or not user:
        raise RemoteError("节点缺少地址或账号")
    if not password:
        raise RemoteError("节点没有密码")
    try:
        port = int(node.get("port") or 22)
    except (TypeError, ValueError):
        raise RemoteError("节点端口不正确")
    if not 1 <= port <= 65535:
        raise RemoteError("节点端口不正确")
    return host, user, password, port


def _askpass_env(password):
    folder = DATA / "tmp"
    folder.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(8)
    secret = folder / f"pw-{token}.txt"
    secret.write_text(password, encoding="utf-8")
    reader = folder / f"ask-{token}.py"
    reader.write_text(
        "import pathlib, sys\n"
        f"sys.stdout.write(pathlib.Path({json.dumps(str(secret))}).read_text(encoding='utf-8'))\n",
        encoding="utf-8",
    )
    files = [secret, reader]
    if os.name == "nt":
        script = folder / f"ask-{token}.cmd"
        script.write_text(f'@echo off\r\n"{sys.executable}" "{reader}"\r\n', encoding="utf-8")
        files.append(script)
        ask = script
    else:
        script = folder / f"ask-{token}.sh"
        script.write_text(f"#!/bin/sh\nexec {sh_quote(sys.executable)} {sh_quote(str(reader))}\n", encoding="utf-8")
        script.chmod(0o700)
        files.append(script)
        ask = script
    env = os.environ.copy()
    env["SSH_ASKPASS"] = str(ask)
    env["SSH_ASKPASS_REQUIRE"] = "force"
    env["DISPLAY"] = env.get("DISPLAY") or "localhost:0"

    def cleanup():
        for path in files:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    return env, cleanup


def _ssh_cmd(node, remote):
    ssh = _require_ssh()
    host, user, _password, port = _target(node)
    return [
        ssh,
        "-p",
        str(port),
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "PreferredAuthentications=password,keyboard-interactive",
        "-o",
        "NumberOfPasswordPrompts=1",
        "-o",
        "ConnectTimeout=20",
        f"{user}@{host}",
        remote,
    ]


def run_command(node, command, timeout=0, register=None):
    _target(node)
    env, cleanup = _askpass_env(node.get("password") or "")
    try:
        proc = subprocess.Popen(
            _ssh_cmd(node, command),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=system.hidden_creationflags(),
        )
    except OSError as exc:
        cleanup()
        raise RemoteError(str(exc)) from exc
    if register:
        register(proc)
    try:
        out, _unused = proc.communicate(timeout=timeout if timeout else None)
    except subprocess.TimeoutExpired:
        system.kill_tree(proc.pid)
        proc.communicate()
        raise RemoteError(f"超时（{timeout} 秒）")
    finally:
        cleanup()
    text = (out or b"").decode("utf-8", "replace")
    return proc.returncode if proc.returncode is not None else 1, text


def sync_dir(node, local_root, remote_dir, timeout=300):
    remote_dir = (remote_dir or "").strip()
    if not remote_dir:
        raise RemoteError("节点没有填写远程目录")
    root = Path(local_root)
    if not root.is_dir():
        raise RemoteError("服务器目录不存在")
    tar = shutil.which("tar")
    if not tar:
        raise RemoteError("本机没有找到 tar，无法打包目录")
    _target(node)
    remote = f"mkdir -p {sh_quote(remote_dir)} && tar -C {sh_quote(remote_dir)} -xf -"
    env, cleanup = _askpass_env(node.get("password") or "")
    tar_proc = subprocess.Popen(
        [tar, "-C", str(root), "-cf", "-", "."],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=system.hidden_creationflags(),
    )
    try:
        ssh_proc = subprocess.Popen(
            _ssh_cmd(node, remote),
            stdin=tar_proc.stdout,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=system.hidden_creationflags(),
        )
    except OSError as exc:
        system.kill_tree(tar_proc.pid)
        cleanup()
        raise RemoteError(str(exc)) from exc
    if tar_proc.stdout:
        tar_proc.stdout.close()
    try:
        out, _unused = ssh_proc.communicate(timeout=timeout)
        tar_err = b""
        if tar_proc.stderr:
            tar_err = tar_proc.stderr.read() or b""
        tar_code = tar_proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        system.kill_tree(ssh_proc.pid)
        system.kill_tree(tar_proc.pid)
        raise RemoteError(f"同步超时（{timeout} 秒）")
    finally:
        cleanup()
    text = ((out or b"") + tar_err).decode("utf-8", "replace").strip()
    if tar_code != 0 or ssh_proc.returncode not in (0, None):
        raise RemoteError(text[-500:] or "同步失败")
    return text[-500:]


def install_wheels(node, local_root, python_cmd, timeout=600):
    cmd = clean_python_cmd(python_cmd)
    files = wheel_files(local_root)
    if not files:
        raise RemoteError("这个目录里没有 whl 文件")
    tar = shutil.which("tar")
    if not tar:
        raise RemoteError("本机没有找到 tar，无法打包 whl")
    root = Path(local_root)
    rels = [item.relative_to(root).as_posix() for item in files]
    folder = DATA / "tmp"
    folder.mkdir(parents=True, exist_ok=True)
    listing = folder / f"wheels-{secrets.token_hex(8)}.txt"
    listing.write_text("\n".join(rels) + "\n", encoding="utf-8")
    quoted = sh_quote(cmd)
    remote = (
        'dir=$(mktemp -d /tmp/scripttask-wheels.XXXXXX) || exit 1; '
        'tar -C "$dir" -xf -; '
        'tar_code=$?; '
        'if [ "$tar_code" -ne 0 ]; then rm -rf "$dir"; exit "$tar_code"; fi; '
        f'find "$dir" -type f -name "*.whl" -print0 | xargs -0 -- {quoted} -m pip install --disable-pip-version-check --no-index --no-deps --find-links "$dir"; '
        'code=$?; rm -rf "$dir"; exit "$code"'
    )
    _target(node)
    env, cleanup = _askpass_env(node.get("password") or "")
    tar_proc = None
    ssh_proc = None
    out = b""
    tar_err = b""
    tar_code = 1
    try:
        try:
            tar_proc = subprocess.Popen(
                [tar, "-C", str(root), "-cf", "-", "-T", str(listing)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=system.hidden_creationflags(),
            )
            ssh_proc = subprocess.Popen(
                _ssh_cmd(node, remote),
                stdin=tar_proc.stdout,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                creationflags=system.hidden_creationflags(),
            )
        except OSError as exc:
            if tar_proc:
                system.kill_tree(tar_proc.pid)
            raise RemoteError(str(exc)) from exc
        if tar_proc.stdout:
            tar_proc.stdout.close()
        try:
            out, _unused = ssh_proc.communicate(timeout=timeout)
            tar_err = tar_proc.stderr.read() if tar_proc.stderr else b""
            tar_code = tar_proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            system.kill_tree(ssh_proc.pid)
            system.kill_tree(tar_proc.pid)
            raise RemoteError(f"安装超时（{timeout} 秒）")
    finally:
        cleanup()
        try:
            listing.unlink(missing_ok=True)
        except OSError:
            pass
    text = ((out or b"") + b"\n" + (tar_err or b"")).decode("utf-8", "replace").strip()
    code = ssh_proc.returncode if ssh_proc and ssh_proc.returncode is not None else 1
    if tar_code not in (0, None) and code == 0:
        code = tar_code or 1
    return code, text[-20000:]
