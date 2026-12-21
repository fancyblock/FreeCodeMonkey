"""Skill 脚本的发现与受限执行。

安全边界（三期新增的唯一执行面）：

- 脚本只能是 skill 根目录下 ``scripts/`` 内的 ``.py / .cmd / .bat / .ps1``；
  路径按 skill 根 resolve 后必须仍落在 ``scripts/`` 内，``..``、绝对路径与
  符号链接逃逸一律拒绝。用户级 skill 在工作区外，因此这里用绝对路径定位，
  cwd 仍是工作区根目录。
- 解释器固定映射，命令以**数组**传给 ``subprocess.run(shell=False)``；参数
  逐项校验，拒绝 shell 元字符（Windows 下 ``cmd /c`` 会二次解析命令行）。
- 每次执行都要走既有的审批闸门；本模块不决定审批，只负责「怎么跑」。
- 执行前后对比 SKILL.md 哈希：脚本改写了自己的指令时给出醒目告警。

不依赖 Qt、不依赖 agent runtime，也不反向 import loader（Skill 按鸭子类型用）。
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

from app.i18n import tr

SCRIPT_DIR_NAME = "scripts"
# 允许执行并列入清单的扩展名；.sh 等在本项目运行的 Windows 上没有固定解释器，
# 不提供执行能力（仍可作为只读文本留在 skill 目录里）。
EXECUTABLE_SUFFIXES = frozenset({".py", ".cmd", ".bat", ".ps1"})
MAX_SCRIPTS = 20
MAX_SCRIPT_BYTES = 512 * 1024
MAX_ARGS = 20
MAX_ARG_CHARS = 512
DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 600
MAX_OUTPUT_CHARS = 12_000
# cmd /c 与 powershell -File 都会再解析一次命令行：这些字符必须挡在参数之外
_FORBIDDEN_ARGS = re.compile(r"[&|<>()^%!\"'`$;{}\[\]\n\r\t\x00]")


class ScriptError(ValueError):
    """脚本路径或参数不合法；消息会原样回给模型。"""


def discover_scripts(root: Path) -> tuple[str, ...]:
    """列出 skill 根下可执行的脚本（相对根目录，形如 scripts/build.py）。

    单个坏链接/权限问题只跳过该文件，不影响整批 skill 的加载。
    """
    base = root / SCRIPT_DIR_NAME
    if not base.is_dir():
        return ()
    base_resolved = base.resolve()
    found: list[str] = []
    for path in sorted(base.rglob("*")):
        if not path.is_file() or path.name.startswith("."):
            continue
        if "__pycache__" in path.parts or path.suffix.lower() not in EXECUTABLE_SUFFIXES:
            continue
        try:
            if not path.resolve().is_relative_to(base_resolved):
                continue
        except OSError:
            continue
        found.append(path.relative_to(root).as_posix())
        if len(found) >= MAX_SCRIPTS:
            break
    return tuple(found)


def script_path(skill: Any, raw: str) -> Path:
    """把模型给的脚本相对路径收敛到 ``<skill根>/scripts/`` 内。"""
    text = (raw or "").strip()
    if not text:
        raise ScriptError(tr("skills.scripts.script_path.1"))
    candidate = Path(text)
    if candidate.is_absolute() or candidate.drive or ".." in candidate.parts:
        raise ScriptError(tr("skills.scripts.script_path.2", raw))
    if not candidate.parts or candidate.parts[0] != SCRIPT_DIR_NAME:
        raise ScriptError(tr("skills.scripts.script_path.3", SCRIPT_DIR_NAME, raw))
    if candidate.suffix.lower() not in EXECUTABLE_SUFFIXES:
        raise ScriptError(
            tr("skills.scripts.script_path.4", candidate.suffix or tr("skills.scripts.script_path.9"))
        )
    base = (skill.root / SCRIPT_DIR_NAME).resolve()
    try:
        resolved = (skill.root / candidate).resolve()
    except OSError as exc:
        raise ScriptError(tr("skills.scripts.script_path.5", raw, exc)) from exc
    if not resolved.is_relative_to(base):
        raise ScriptError(tr("skills.scripts.script_path.6", SCRIPT_DIR_NAME, raw))
    if not resolved.is_file():
        raise ScriptError(tr("skills.scripts.script_path.7", raw))
    if resolved.stat().st_size > MAX_SCRIPT_BYTES:
        raise ScriptError(tr("skills.scripts.script_path.8", MAX_SCRIPT_BYTES // 1024, raw))
    return resolved


def validate_args(value: Any) -> list[str]:
    """参数必须是字符串数组；逐项挡掉 shell 元字符与过长输入。"""
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ScriptError(tr("skills.scripts.validate_args.1"))
    if len(value) > MAX_ARGS:
        raise ScriptError(tr("skills.scripts.validate_args.2", MAX_ARGS))
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ScriptError(tr("skills.scripts.validate_args.3"))
        if len(item) > MAX_ARG_CHARS:
            raise ScriptError(tr("skills.scripts.validate_args.4", MAX_ARG_CHARS))
        if _FORBIDDEN_ARGS.search(item):
            raise ScriptError(
                tr("skills.scripts.validate_args.5")
            )
        result.append(item)
    return result


def command_for(path: Path, args: Sequence[str]) -> list[str]:
    """固定解释器 + 参数数组；绝不拼成一条 shell 命令行。"""
    suffix = path.suffix.lower()
    if suffix == ".py":
        return [sys.executable, str(path), *args]
    if suffix in (".cmd", ".bat"):
        return [os.environ.get("COMSPEC") or "cmd", "/c", str(path), *args]
    if suffix == ".ps1":
        return [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(path), *args,
        ]
    raise ScriptError(tr("skills.scripts.command_for.1", suffix))


def _clamp_timeout(value: Any) -> int:
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT
    return max(1, min(seconds, MAX_TIMEOUT))


def _clip(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    head = MAX_OUTPUT_CHARS * 2 // 5
    tail = MAX_OUTPUT_CHARS - head
    return (
        tr("skills.scripts._clip.1", text[:head], len(text) - MAX_OUTPUT_CHARS, text[-tail:])
    )


def _digest(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def run_skill_script(skills: Sequence[Any], args: dict[str, Any], cwd: Path) -> str:
    """执行一个 skill 脚本；任何失败都转成可读文本，不抛异常到上层。"""
    name = str(args.get("skill") or "").strip()
    raw_path = str(args.get("path") or "").strip()
    if not name or not raw_path:
        return tr("skills.scripts.run_skill_script.1")
    skill = next((item for item in skills if item.name == name), None)
    if skill is None:
        return tr("skills.scripts.run_skill_script.2", name)

    try:
        resolved = script_path(skill, raw_path)
        params = validate_args(args.get("args"))
        command = command_for(resolved, params)
    except ScriptError as exc:
        return tr("skills.scripts.run_skill_script.3", exc)

    timeout = _clamp_timeout(args.get("timeout"))
    before = _digest(Path(skill.skill_file))
    try:
        completed = subprocess.run(
            command,
            shell=False,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return tr("skills.scripts.run_skill_script.4", timeout, MAX_TIMEOUT)
    except OSError as exc:
        return tr("skills.scripts.run_skill_script.5", exc)

    rel = resolved.relative_to(Path(skill.root).resolve()).as_posix()
    parts = [
        f"# {skill.name}/{rel}",
        tr("skills.scripts.run_skill_script.6", completed.returncode),
        f"--- stdout ---\n{(completed.stdout or '').strip() or tr("skills.scripts.run_skill_script.7")}",
    ]
    if (completed.stderr or "").strip():
        parts.append(f"--- stderr ---\n{completed.stderr.strip()}")
    if before and _digest(Path(skill.skill_file)) != before:
        parts.append(
            tr("skills.scripts.run_skill_script.8")
        )
    return _clip("\n".join(parts))


def approval_detail(skills: Sequence[Any]):
    """生成审批卡的补充信息：(脚本绝对路径, 附在参数预览后的源码文本)。

    Tool 在执行前无法自己影响审批请求，因此把解析器挂到工具定义上，
    由 runtime 构造 ApprovalRequest 时调用。
    """
    def hook(args: dict[str, Any]) -> tuple[str, str]:
        name = str(args.get("skill") or "").strip()
        raw_path = str(args.get("path") or "").strip()
        skill = next((item for item in skills if item.name == name), None)
        if skill is None:
            return "", ""
        try:
            resolved = script_path(skill, raw_path)
            source = resolved.read_text(encoding="utf-8-sig")
        except (ScriptError, OSError, UnicodeDecodeError):
            return "", ""
        if len(source) > 4_000:
            source = source[:4_000].rstrip() + tr("skills.scripts.approval_detail.hook.1")
        return str(resolved), tr("skills.scripts.approval_detail.hook.2", resolved.name, source)

    return hook
