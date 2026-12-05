"""ScriptTask 桌面入口。双击或安装后从快捷方式启动。"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from app.config import APP_NAME, DATA, VERSION
from app import agent, assistant, db, engine, notify  # noqa: F401  打包时需要把这些模块带上
from app.server import Runtime, make_server


def _say(text):
    try:
        print(text, flush=True)
    except Exception:
        pass


def _alert(text):
    _say(text)
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, text, APP_NAME, 0x40)
        except Exception:
            pass


def _browser():
    candidates = []
    if os.name == "nt":
        program = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        program86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        local = os.environ.get("LOCALAPPDATA", "")
        candidates = [
            Path(program) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(program86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(local) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(program) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ]
    for item in candidates:
        if item.is_file():
            return str(item)
    return ""


def _open_window(url):
    browser = _browser()
    if browser:
        subprocess.Popen([browser, f"--app={url}", "--window-size=1280,840"])
        return
    webbrowser.open(url)


def _lan_ip():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
    except OSError:
        ip = ""
    finally:
        sock.close()
    if ip and not ip.startswith("127."):
        return ip
    return "127.0.0.1"


def _listen_host(argv):
    chosen = _arg(argv, "--host") or os.environ.get("SCRIPTTASK_HOST", "").strip()
    if chosen:
        return chosen
    return _lan_ip()


def _listen_port(argv):
    raw = _arg(argv, "--port") or os.environ.get("SCRIPTTASK_PORT", "").strip() or "8731"
    return int(raw)


def _page_host(bind_host):
    if bind_host in {"0.0.0.0", "::", ""}:
        return _lan_ip()
    return bind_host


def _healthy(host, port):
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=0.8) as resp:
            return resp.status == 200
    except Exception:
        return False


def _read_instance():
    path = DATA / "instance.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--agent" in argv:
        from app.agent import serve
        master = _arg(argv, "--master")
        token = _arg(argv, "--token")
        name = _arg(argv, "--name") or os.environ.get("COMPUTERNAME") or "worker"
        if not master or not token:
            _alert("代理节点需要 --master 和 --token")
            return 2
        serve(master, token, name)
        return 0

    host = _listen_host(argv)
    port = _listen_port(argv)
    no_window = "--no-window" in argv
    existing = _read_instance()
    existing_host = (existing or {}).get("host") or host
    if existing and (_healthy(existing_host, existing.get("port", 0)) or _healthy("127.0.0.1", existing.get("port", 0))):
        if not no_window:
            _open_window(f"http://{_page_host(existing_host)}:{existing['port']}/")
        return 0

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    db.init_db()
    engine.start()
    httpd = None
    last_error = None
    for candidate in range(port, port + 20):
        try:
            httpd = make_server(host, candidate)
            port = candidate
            break
        except OSError as exc:
            last_error = exc
    if httpd is None:
        _alert(f"端口被占用，无法启动：{last_error}")
        return 1
    Runtime.host = host
    Runtime.port = port
    Runtime.httpd = httpd
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "instance.json").write_text(json.dumps({"pid": os.getpid(), "host": host, "port": port}), encoding="utf-8")
    thread = threading.Thread(target=httpd.serve_forever, name="http", daemon=True)
    thread.start()
    url = f"http://{_page_host(host)}:{port}/"
    stopped = threading.Event()

    def stop():
        def later():
            time.sleep(0.25)
            try:
                httpd.shutdown()
            except Exception:
                pass
            engine.shutdown()
            stopped.set()
        threading.Thread(target=later, daemon=True).start()

    Runtime.stop = stop
    _say(f"{APP_NAME} {VERSION} 已启动 {url}")
    if no_window:
        try:
            while not stopped.wait(0.5):
                pass
        except KeyboardInterrupt:
            stop()
            stopped.wait(2)
        return 0
    _open_window(url)
    try:
        while not stopped.wait(0.5):
            pass
    except KeyboardInterrupt:
        stop()
        stopped.wait(2)
    return 0


def _arg(argv, name):
    if name in argv:
        index = argv.index(name)
        if index + 1 < len(argv):
            return argv[index + 1]
    return ""


if __name__ == "__main__":
    raise SystemExit(main())
