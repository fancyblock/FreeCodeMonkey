"""无控制台运行（pythonw / 窗口化 exe）所需的运行环境适配。

用 ``python.exe`` 启动进程会自带一个黑色控制台窗口。想让它消失，标准做法是换成
``pythonw.exe``（或打包成 ``--noconsole`` 的 exe），但那样会连带三个副作用：

1. ``sys.stdout`` / ``sys.stderr`` 变成 ``None``。任何 ``print()``、任何往
   stderr 写日志的第三方库都会抛 ``AttributeError``。
2. 未捕获异常没有地方打印 traceback，用户只看到程序闪一下。
3. 父进程没有控制台，它拉起的控制台型子进程（``cmd /c``、MCP stdio server、
   skill 脚本）会各自新开一个黑框。

``prepare_gui_run()`` 一次把这三件事抹平。当前进程本来就有控制台时（``python.exe``
下调试、跑 pytest）它什么都不做，行为完全不变。
"""

from __future__ import annotations

import os
import subprocess
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

_APP_ROOT = Path(__file__).resolve().parent.parent

# 日志落在仓库根目录下，和会话存储同级；.gitignore 已经忽略这个目录与 *.log。
LOG_DIR = _APP_ROOT / ".free-code-monkey" / "logs"
LOG_FILE = LOG_DIR / "app.log"

_prepared = False


def log_file() -> Path:
    """窗口化运行时标准输出的落盘位置。"""
    return LOG_FILE


def prepare_gui_run() -> Path | None:
    """把进程调整成「没有控制台」也能正常跑的状态。

    返回日志文件路径；当前进程本来就有控制台（用 ``python.exe`` 启动）时返回
    ``None``，表示没有做任何改动。重复调用没有副作用。
    """
    global _prepared

    # 窗口化进程没有控制台，两个标准流都是 None；只要少一个就按窗口化处理。
    if sys.stdout is not None and sys.stderr is not None:
        return None  # 有控制台，一切照旧
    if _prepared:
        return LOG_FILE

    _prepared = True
    _redirect_std_streams()
    _install_excepthook()
    hide_child_console_windows()
    return LOG_FILE


# ---- 标准流 ----------------------------------------------------------------


def _open_sink() -> Any:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        return open(LOG_FILE, "a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        # 连日志都写不了时退到 nul，至少别让 print() 崩掉。
        return open(os.devnull, "a", encoding="utf-8")


def _redirect_std_streams() -> None:
    sink = _open_sink()
    if sys.stdout is None:
        sys.stdout = sink
    if sys.stderr is None:
        sys.stderr = sink


# ---- 崩溃上报 --------------------------------------------------------------


def _write_log(message: str) -> None:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {message}\n")
    except OSError:
        pass


def _install_excepthook() -> None:
    def hook(exc_type: type[BaseException], exc: BaseException, tb: Any) -> None:
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        _write_log(f"未捕获异常：\n{text}")
        _show_crash_dialog(exc_type, exc, text)

    sys.excepthook = hook


def _show_crash_dialog(
    exc_type: type[BaseException], exc: BaseException, text: str
) -> None:
    """GUI 已经起来就弹窗告知，否则只留日志。"""
    try:
        from PyQt6.QtWidgets import QApplication, QMessageBox
    except ImportError:
        return
    if QApplication.instance() is None:
        return

    box = QMessageBox()
    box.setIcon(QMessageBox.Icon.Critical)
    box.setWindowTitle("FreeCodeMonkey 出错了")
    box.setText(f"{exc_type.__name__}: {exc}")
    box.setInformativeText(f"详细信息已写入日志：\n{LOG_FILE}")
    box.setDetailedText(text)
    box.exec()


# ---- 子进程黑框 ------------------------------------------------------------


def hide_child_console_windows() -> None:
    """给所有子进程默认补上 ``CREATE_NO_WINDOW``。

    父进程没有控制台时，控制台型子进程会各自分配一个新控制台窗口。这里在
    ``subprocess.Popen`` 这一层统一注入标志位——``asyncio`` / ``anyio`` 拉子进程
    （MCP stdio server 就走这条路）最终也落到 ``Popen``，所以一处覆盖全部。
    调用方显式传了 ``creationflags`` 就尊重调用方的选择。
    """
    if sys.platform != "win32":
        return

    original = subprocess.Popen.__init__  # type: ignore[attr-defined]
    if getattr(original, "_fcm_hides_console", False):
        return

    def patched(self: Any, *args: Any, **kwargs: Any) -> None:
        # 位置参数已经写到 startupinfo / creationflags 那一档时无法安全注入，放行。
        if len(args) < 13 and not kwargs.get("creationflags"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        original(self, *args, **kwargs)

    patched._fcm_hides_console = True  # type: ignore[attr-defined]
    subprocess.Popen.__init__ = patched  # type: ignore[method-assign]
