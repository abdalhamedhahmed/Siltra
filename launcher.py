#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
launcher.py - entry point for the frozen Slitra EXE (and for `python launcher.py` from source).

It sets the Windows AppUserModelID (so the taskbar uses the Slitra icon/identity), redirects
stdout/stderr and unhandled exceptions to %LOCALAPPDATA%\\Slitra\\slitra.log, then starts the
same window + controller used when running slitra_controller.py directly.
"""
import os
import sys
import traceback
from datetime import datetime

# When frozen, PyInstaller extracts the bundled modules/data under sys._MEIPASS.
_BASE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
if _BASE_DIR not in sys.path:
    sys.path.insert(0, _BASE_DIR)


def log_path():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "Slitra", "slitra.log")


def _set_app_user_model_id():
    if os.name != "nt":
        return
    try:
        import ctypes
        from app_info import APP_NAME, APP_VERSION
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("%s.%s" % (APP_NAME, APP_VERSION))
    except Exception:
        pass


def _open_log():
    path = log_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        return open(path, "a", encoding="utf-8", buffering=1)
    except OSError:
        return None


def main():
    log = _open_log()
    if log is not None:
        sys.stdout = log
        sys.stderr = log
        print("\n=== Slitra start %s ===" % datetime.now().isoformat(timespec="seconds"))

    _set_app_user_model_id()
    try:
        from slitra_controller import create_app_and_window
        app, window, controller = create_app_and_window()
        window.showMaximized()
        return app.exec()
    except Exception:
        traceback.print_exc()
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox
            if QApplication.instance() is not None:
                QMessageBox.critical(
                    None, "Slitra",
                    "Slitra could not start.\n\nDetails were written to:\n%s" % log_path())
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
