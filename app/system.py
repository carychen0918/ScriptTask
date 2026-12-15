"""本机资源、解释器探测与进程树结束。不依赖第三方库。"""

import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

_cpu_prev = None
_sample = {"cpu": 0.0, "mem": 0.0, "disk": 0.0, "disk_free_gb": 0.0, "disk_total_gb": 0.0}


def _windows_times():
    import ctypes

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

    def to_int(value):
        return (value.dwHighDateTime << 32) + value.dwLowDateTime

    idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
    ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
    idle_v, kernel_v, user_v = to_int(idle), to_int(kernel), to_int(user)
    return idle_v, kernel_v + user_v


def _linux_times():
    parts = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()
    nums = [int(item) for item in parts[1:]]
    idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
    total = sum(nums)
    return idle, total


def _memory():
    if os.name == "nt":
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
        return {"percent": float(stat.dwMemoryLoad), "total": int(stat.ullTotalPhys), "avail": int(stat.ullAvailPhys)}
    info = {}
    for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
        key, value = line.split(":", 1)
        info[key] = float(value.strip().split()[0])
    total = info.get("MemTotal", 1)
    avail = info.get("MemAvailable", 0)
    return {"percent": round((total - avail) * 100 / total, 1), "total": int(total * 1024), "avail": int(avail * 1024)}


def sample(path):
    """采样 CPU、内存、磁盘。CPU 使用与上次采样的差值，因此第一次接近 0。"""
    global _cpu_prev
    reader = _windows_times if os.name == "nt" else _linux_times
    current = reader()
    cpu = 0.0
    if _cpu_prev:
        idle_d = current[0] - _cpu_prev[0]
        total_d = current[1] - _cpu_prev[1]
        if total_d > 0:
            cpu = round((1 - idle_d / total_d) * 100, 1)
            cpu = max(0.0, min(100.0, cpu))
    _cpu_prev = current
    usage = shutil.disk_usage(path)
    mem = _memory()
    _sample.update(
        {
            "cpu": cpu,
            "mem": round(mem["percent"], 1),
            "mem_total_gb": round(mem["total"] / (1024 ** 3), 2),
            "mem_avail_gb": round(mem["avail"] / (1024 ** 3), 2),
            "cores": os.cpu_count() or 1,
            "disk": round(usage.used * 100 / usage.total, 1) if usage.total else 0,
            "disk_free_gb": round(usage.free / (1024 ** 3), 2),
            "disk_total_gb": round(usage.total / (1024 ** 3), 2),
        }
    )
    return dict(_sample)


def snapshot(path):
    if _sample["disk_total_gb"] == 0:
        sample(path)
    else:
        mem = _memory()
        _sample["mem"] = round(mem["percent"], 1)
        _sample["mem_total_gb"] = round(mem["total"] / (1024 ** 3), 2)
        _sample["mem_avail_gb"] = round(mem["avail"] / (1024 ** 3), 2)
        _sample["cores"] = os.cpu_count() or 1
        usage = shutil.disk_usage(path)
        _sample["disk"] = round(usage.used * 100 / usage.total, 1) if usage.total else 0
        _sample["disk_free_gb"] = round(usage.free / (1024 ** 3), 2)
        _sample["disk_total_gb"] = round(usage.total / (1024 ** 3), 2)
    return dict(_sample)


def discover_pythons():
    found = []

    def add(path):
        if not path:
            return
        candidate = Path(path)
        if candidate.is_file() and str(candidate) not in found:
            found.append(str(candidate))

    add(sys.executable)
    if os.name == "nt":
        try:
            out = subprocess.check_output(["py", "-0p"], text=True, encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
            for line in out.splitlines():
                pieces = line.strip().split()
                if pieces:
                    add(pieces[-1])
        except (OSError, subprocess.CalledProcessError):
            pass
        try:
            out = subprocess.check_output(["where.exe", "python"], text=True, encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
            for line in out.splitlines():
                add(line.strip())
        except (OSError, subprocess.CalledProcessError):
            pass
    else:
        for name in ("python3", "python"):
            located = shutil.which(name)
            add(located)
    return found


def kill_tree(pid):
    if not pid:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        try:
            os.kill(pid, 15)
            time.sleep(0.2)
            os.kill(pid, 9)
        except OSError:
            pass


def venv_python(venv_path):
    root = Path(venv_path)
    if os.name == "nt":
        return root / "Scripts" / "python.exe"
    return root / "bin" / "python"


def interpreter(env_row):
    if not env_row:
        return sys.executable
    if env_row.get("venv_path"):
        path = venv_python(env_row["venv_path"])
        if path.exists():
            return str(path)
    return env_row.get("python_path") or sys.executable


def inside(root, target):
    root = Path(root).resolve()
    target = Path(target).resolve()
    return target == root or root in target.parents


def hidden_creationflags():
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


_SHELL_META = re.compile(r"[&|<>^]")


def command_invocation(command):
    """把命令拆成参数列表，避免 Windows 命令行按系统代码页弄坏中文文件名。

    含管道、重定向时仍走 shell。Windows 上把整条命令作为 cmd.exe 的一个参数传入，
    不再套一层会被代码页转坏的引号。
    """
    if isinstance(command, (list, tuple)):
        return list(command), False
    text = str(command or "")
    if _SHELL_META.search(text):
        if os.name == "nt":
            return ["cmd.exe", "/d", "/s", "/c", text], False
        return text, True
    parts = shlex.split(text, posix=(os.name != "nt")) if text.strip() else []
    if not parts:
        return text, True
    return parts, False


def popen_command(command, **kwargs):
    argv, shell = command_invocation(command)
    return subprocess.Popen(argv, shell=shell, **kwargs)
