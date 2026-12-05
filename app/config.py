import os
import sys
from pathlib import Path

APP_NAME = "ScriptTask"
VERSION = "0.1.0"

if getattr(sys, "frozen", False):
    BUNDLE = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    ROOT = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ScriptTask"
else:
    BUNDLE = Path(__file__).resolve().parent.parent
    ROOT = BUNDLE

DATA = ROOT / "data"
WEB = BUNDLE / "web"
