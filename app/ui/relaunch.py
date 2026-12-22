"""切换语言后的应用重启：按原命令行参数拉起一个新进程。

开发运行（``python main.py``）与 PyInstaller 冻结后的可执行文件，参数形态不同：
前者需要把解释器与脚本路径都带上，后者只需可执行文件本身加原参数。
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence

from PyQt6.QtCore import QProcess


def relaunch_command(
    argv: Sequence[str] | None = None,
    executable: str | None = None,
    frozen: bool | None = None,
) -> tuple[str, list[str]]:
    """返回重新启动当前应用所需的 ``(可执行文件, 参数列表)``。"""
    args = list(sys.argv if argv is None else argv)
    program = executable or sys.executable
    is_frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    # 冻结后的 argv[0] 就是可执行文件自身，不能再作为参数传一次
    return program, args[1:] if is_frozen else args


def relaunch(working_dir: str | None = None) -> bool:
    """在后台拉起新的应用进程；新进程成功启动返回 True。"""
    program, args = relaunch_command()
    ok, _pid = QProcess.startDetached(program, args, working_dir or os.getcwd())
    return bool(ok)
