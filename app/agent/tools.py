"""Agent 可用的文件与命令工具。

设计要点：
- 一切路径都被限制在工作区根目录内，越界直接返回可读错误，让模型自己纠正；
- 工具失败不抛异常到上层，而是返回文本错误，模型能看到并重试；
- 读类工具放行，写文件与执行命令标记为需要审批；
- 输出一律截断，避免工具结果撑爆上下文。
"""

from __future__ import annotations

import fnmatch
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

from app.constants import STORE_DIR_NAME
from app.i18n import tr

from .changes import SKIP_DIRS, FileChange, changed_files, snapshot

MAX_READ_LINES = 400
MAX_LIST_ENTRIES = 300
MAX_GREP_LINES = 80
MAX_OUTPUT_CHARS = 12000
MAX_FILE_BYTES = 2 * 1024 * 1024

DANGER_WRITE = "write"
DANGER_EXEC = "exec"


class ToolError(Exception):
    """可预期的工具失败：消息会原样回给模型。"""


@dataclass(frozen=True)
class Tool:
    """一个工具的定义与实现。"""

    name: str
    description: str
    parameters: dict[str, Any]
    func: Callable[[dict[str, Any]], str] = field(repr=False)
    requires_approval: bool = False
    danger: str = ""
    # 结果不参与上下文压缩：skill 正文这类「执行到一半不能忘」的指令用得上。
    # 豁免是有代价的，配套的长度/数量上限由工具自己负责。
    pin_results: bool = False
    # 审批卡的补充信息：args → (脚本等目标的绝对路径, 附在参数预览后的说明)。
    # 工具本身在审批之前不会执行，所以由 runtime 主动调用这个只读钩子。
    approval_detail: Callable[[dict[str, Any]], tuple[str, str]] | None = field(
        default=None, repr=False
    )
    # 禁止「本任务内不再询问」：按具体目标逐个确认的工具（skill 脚本）用
    no_remember: bool = False

    def schema(self) -> dict[str, Any]:
        """OpenAI 函数调用格式，主流 provider 都能直接接受。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


def _require_text(args: dict[str, Any], key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ToolError(tr("agent.tools._require_text.1", key))
    return value


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    head = limit * 2 // 5
    tail = limit - head
    removed = len(text) - limit
    return tr("agent.tools._truncate.1", text[:head], removed, text[-tail:])


def _human_size(size: int) -> str:
    if size < 1024:
        return f"{size}B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f}K"
    return f"{size / (1024 * 1024):.1f}M"


class Workspace:
    """工作区：绑定一个根目录，并对外提供工具集合。

    read_only=True 时只暴露不需要审批的读类工具，供 Plan 模式使用。
    extra_tools 用于注入外部工具（MCP server 等）：内置工具优先，
    同名的外部工具会被跳过，避免覆盖沙箱内的实现。
    allowed_tool_names 是三期 skill 的提交时预裁剪：给出本轮允许出现的
    工具名集合，None 表示不裁剪（无权限声明时行为与旧版完全一致）。
    """

    def __init__(
        self,
        root: Path | str,
        read_only: bool = False,
        extra_tools: list[Tool] | None = None,
        allowed_tool_names: set[str] | None = None,
    ) -> None:
        self._root = Path(root).expanduser().resolve()
        if not self._root.is_dir():
            raise ValueError(tr("agent.tools.Workspace.__init__.1", self._root))
        self._read_only = read_only
        tools = self._build_tools()
        if extra_tools:
            existing = {tool.name for tool in tools}
            tools.extend(tool for tool in extra_tools if tool.name not in existing)
        if read_only:
            tools = [tool for tool in tools if not tool.requires_approval]
        if allowed_tool_names is not None:
            tools = [tool for tool in tools if tool.name in allowed_tool_names]
        self._tools: list[Tool] = tools
        # edit_file 的增删行数：相对路径 → (新增行, 删除行)，供任务结束时的
        # 改动清单补充细节；真正哪些文件变了由快照差异决定。
        self._edits: dict[str, tuple[int, int]] = {}

    @property
    def root(self) -> Path:
        return self._root

    @property
    def read_only(self) -> bool:
        return self._read_only

    def tools(self) -> list[Tool]:
        return list(self._tools)

    def schemas(self) -> list[dict[str, Any]]:
        return [tool.schema() for tool in self._tools]

    def pinned_tools(self) -> set[str]:
        """结果不可被上下文压缩的工具名，交给 runtime 的 compact_messages。"""
        return {tool.name for tool in self._tools if tool.pin_results}

    def get(self, name: str) -> Tool | None:
        return next((tool for tool in self._tools if tool.name == name), None)

    def call(self, name: str, args: dict[str, Any]) -> str:
        """执行工具。任何失败都转成文本，不向调用方抛异常。"""
        tool = self.get(name)
        if tool is None:
            available = tr("punctuation.list_sep").join(t.name for t in self._tools)
            return tr("agent.tools.Workspace.call.1", name, available)
        if not isinstance(args, dict):
            args = {}
        try:
            result = tool.func(args)
        except ToolError as exc:
            return tr("agent.tools.Workspace.call.2", exc)
        except Exception as exc:  # noqa: BLE001 - 工具异常统一回给模型
            return tr("agent.tools.Workspace.call.3", type(exc).__name__, exc)
        # pin_results 的工具自己保证输出上限（skill 正文/资源）。再统一截一次
        # 会把不可压缩的指令中段永久切掉，模型也没法重新调用取回。
        return result if tool.pin_results else _truncate(result)

    # ---- 路径工具 ----
    # 公共包装：语法工具（syntax.py）需要复用同一套路径沙箱与遍历规则，
    # 直接暴露三个薄方法，避免把安全逻辑复制成第二份。
    def rel(self, path: Path) -> str:
        return self._rel(path)

    def resolve(self, raw: str | None, *, allow_missing: bool = False) -> Path:
        return self._resolve(raw, allow_missing=allow_missing)

    def iter_files(self, base: Path) -> Iterator[Path]:
        return self._iter_files(base)

    def _rel(self, path: Path) -> str:
        if path == self._root:
            return "."
        try:
            return path.relative_to(self._root).as_posix()
        except ValueError:
            return path.as_posix()

    def _resolve(self, raw: str | None, *, allow_missing: bool = False) -> Path:
        text = (raw or ".").strip() or "."
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            candidate = self._root / candidate
        try:
            resolved = candidate.resolve()
        except OSError as exc:
            raise ToolError(tr("agent.tools.Workspace._resolve.1", raw, exc)) from exc
        if resolved != self._root and not resolved.is_relative_to(self._root):
            raise ToolError(
                tr("agent.tools.Workspace._resolve.2", raw, self._root)
            )
        if not allow_missing and not resolved.exists():
            raise ToolError(tr("agent.tools.Workspace._resolve.3", raw))
        return resolved

    def _iter_files(self, base: Path) -> Iterator[Path]:
        if base.is_file():
            yield base
            return
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for name in sorted(filenames):
                yield Path(dirpath) / name

    # ---- 改动记录 ----
    def snapshot(self) -> dict[str, tuple[int, int]]:
        """拍一份文件快照；runtime 用开始/结束两份快照算这一轮改了什么。"""
        return snapshot(self._root)

    def reset_edits(self) -> None:
        """开始新的一轮：清掉上一轮留下的编辑明细。"""
        self._edits.clear()

    def file_changes(self, before: dict[str, tuple[int, int]]) -> list[FileChange]:
        """按快照差异汇总本轮改动，并补上 edit_file 记下的行数。"""
        return changed_files(before, snapshot(self._root), self._edits)

    def _note_edit(self, rel_path: str, added: int, removed: int) -> None:
        previous = self._edits.get(rel_path, (0, 0))
        self._edits[rel_path] = (previous[0] + added, previous[1] + removed)

    # ---- 工具实现 ----
    def _read_file(self, args: dict[str, Any]) -> str:
        path = self._resolve(_require_text(args, "path"))
        if path.is_dir():
            raise ToolError(tr("agent.tools.Workspace._read_file.1", self._rel(path)))

        try:
            raw = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise ToolError(tr("agent.tools.Workspace._read_file.2")) from exc
        except OSError as exc:
            raise ToolError(tr("agent.tools.Workspace._read_file.3", exc)) from exc

        lines = raw.splitlines()
        total = len(lines)
        if total == 0:
            return tr("agent.tools.Workspace._read_file.4", self._rel(path))

        start = max(1, _as_int(args.get("start_line"), 1))
        end_value = _as_int(args.get("end_line"), 0)
        end = total if end_value <= 0 else min(end_value, total)
        if start > total:
            raise ToolError(tr("agent.tools.Workspace._read_file.5", start, total))
        if end < start:
            raise ToolError(tr("agent.tools.Workspace._read_file.6", end, start))

        # 单次最多 400 行，避免一次占满上下文
        clipped_end = min(end, start + MAX_READ_LINES - 1)
        body = "\n".join(
            f"{number:>5}\t{lines[number - 1]}" for number in range(start, clipped_end + 1)
        )
        header = tr("agent.tools.Workspace._read_file.7", self._rel(path), total, start, clipped_end)
        if clipped_end < total:
            footer = tr("agent.tools.Workspace._read_file.8", total - clipped_end, clipped_end + 1)
        else:
            footer = ""
        return f"{header}\n{body}{footer}"

    def _list_dir(self, args: dict[str, Any]) -> str:
        base = self._resolve(args.get("path") or ".")
        if not base.is_dir():
            raise ToolError(tr("agent.tools.Workspace._list_dir.1", self._rel(base)))
        depth = max(1, min(_as_int(args.get("depth"), 1), 3))

        lines: list[str] = [f"# {self._rel(base)}{tr('punctuation.lparen')}depth={depth}{tr('punctuation.rparen')}"]
        queue: list[tuple[Path, int]] = [(base, 0)]
        truncated = False
        while queue and not truncated:
            current, level = queue.pop(0)
            try:
                entries = sorted(
                    current.iterdir(), key=lambda p: (p.is_file(), p.name.lower())
                )
            except OSError as exc:
                lines.append(tr("agent.tools.Workspace._list_dir.2", '  ' * level, exc))
                continue
            indent = "  " * level
            for entry in entries:
                if len(lines) >= MAX_LIST_ENTRIES:
                    truncated = True
                    break
                if entry.is_dir():
                    if entry.name in SKIP_DIRS:
                        continue
                    lines.append(f"{indent}{entry.name}/")
                    if level + 1 < depth:
                        queue.append((entry, level + 1))
                else:
                    try:
                        size = entry.stat().st_size
                    except OSError:
                        size = 0
                    lines.append(f"{indent}{entry.name}  {_human_size(size)}")
        if truncated:
            lines.append(tr("agent.tools.Workspace._list_dir.3", MAX_LIST_ENTRIES))
        return "\n".join(lines)

    def _grep(self, args: dict[str, Any]) -> str:
        pattern = _require_text(args, "pattern")
        base = self._resolve(args.get("path") or ".")
        glob_filter = (args.get("glob") or "").strip()
        context = max(0, min(_as_int(args.get("context_lines"), 0), 3))
        try:
            regex = re.compile(pattern)
        except re.error as exc:
            raise ToolError(tr("agent.tools.Workspace._grep.1", exc)) from exc

        output: list[str] = []
        hit_total = 0
        truncated = False

        for path in self._iter_files(base):
            if len(output) >= MAX_GREP_LINES:
                truncated = True
                break
            if glob_filter and not self._match_glob(path, glob_filter):
                continue
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    continue
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            lines = text.splitlines()
            hits = [index for index, line in enumerate(lines) if regex.search(line)]
            if not hits:
                continue

            hit_total += len(hits)
            hit_set = set(hits)
            rel = self._rel(path)
            shown = sorted(
                {
                    neighbour
                    for index in hits
                    for neighbour in range(
                        max(0, index - context), min(len(lines), index + context + 1)
                    )
                }
            )
            previous: int | None = None
            for index in shown:
                if len(output) >= MAX_GREP_LINES:
                    truncated = True
                    break
                if previous is not None and index - previous > 1:
                    output.append("--")
                separator = ":" if index in hit_set else "-"
                output.append(f"{rel}{separator}{index + 1}{separator} {lines[index].rstrip()}")
                previous = index

        if hit_total == 0:
            hint = tr("agent.tools.Workspace._grep.2")
            if glob_filter:
                hint += tr("agent.tools.Workspace._grep.3", glob_filter)
            return tr("agent.tools.Workspace._grep.4", pattern, hint)

        header = tr("agent.tools.Workspace._grep.5", pattern, hit_total)
        footer = tr("agent.tools.Workspace._grep.6") if truncated else ""
        return "\n".join([header, *output]) + footer

    def _match_glob(self, path: Path, pattern: str) -> bool:
        return fnmatch.fnmatch(path.name, pattern) or fnmatch.fnmatch(self._rel(path), pattern)

    def _is_app_data(self, path: Path) -> bool:
        """是否落在应用数据目录（会话、skill 定义）里。"""
        try:
            rel = path.relative_to(self._root)
        except ValueError:
            return False
        return bool(rel.parts) and rel.parts[0] == STORE_DIR_NAME

    def _edit_file(self, args: dict[str, Any]) -> str:
        raw_path = _require_text(args, "path")
        old_string = args.get("old_string")
        new_string = args.get("new_string")
        if not isinstance(old_string, str) or not isinstance(new_string, str):
            raise ToolError(tr("agent.tools.Workspace._edit_file.1"))

        path = self._resolve(raw_path, allow_missing=True)
        # SKILL.md 正文等同系统提示词：不能让模型通过 edit_file 改写自己的指令。
        # 该目录也不参与改动快照，放任写入会变成「改了却看不见」。
        if self._is_app_data(path):
            raise ToolError(
                tr("agent.tools.Workspace._edit_file.2", STORE_DIR_NAME)
            )

        # 新建文件：old_string 为空且目标不存在
        if not path.exists():
            if old_string != "":
                raise ToolError(
                    tr("agent.tools.Workspace._edit_file.3", raw_path)
                )
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(new_string, encoding="utf-8")
            except OSError as exc:
                raise ToolError(tr("agent.tools.Workspace._edit_file.4", exc)) from exc
            lines = len(new_string.splitlines())
            self._note_edit(self._rel(path), lines, 0)
            return tr("agent.tools.Workspace._edit_file.5", self._rel(path), lines)

        if path.is_dir():
            raise ToolError(tr("agent.tools.Workspace._edit_file.6", self._rel(path)))
        if old_string == "":
            raise ToolError(tr("agent.tools.Workspace._edit_file.7"))

        try:
            original = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ToolError(tr("agent.tools.Workspace._edit_file.8", exc)) from exc

        occurrences = original.count(old_string)
        if occurrences == 0:
            raise ToolError(
                tr("agent.tools.Workspace._edit_file.9")
            )
        if occurrences > 1:
            raise ToolError(
                tr("agent.tools.Workspace._edit_file.10", occurrences)
            )

        updated = original.replace(old_string, new_string, 1)
        try:
            path.write_text(updated, encoding="utf-8")
        except OSError as exc:
            raise ToolError(tr("agent.tools.Workspace._edit_file.11", exc)) from exc

        old_lines = len(old_string.splitlines())
        new_lines = len(new_string.splitlines())
        self._note_edit(self._rel(path), new_lines, old_lines)
        delta = new_lines - old_lines
        sign = f"{delta:+d}" if delta else "±0"
        return tr("agent.tools.Workspace._edit_file.12", self._rel(path), sign, len(updated.splitlines()))

    def _run_command(self, args: dict[str, Any]) -> str:
        command = _require_text(args, "command")
        timeout = max(1, min(_as_int(args.get("timeout"), 60), 600))
        try:
            completed = subprocess.run(
                command,
                shell=True,
                cwd=str(self._root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                stdin=subprocess.DEVNULL,
                # 窗口化运行（pythonw）时不加这个，每条命令都会闪一个黑框。
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            raise ToolError(
                tr("agent.tools.Workspace._run_command.1", timeout)
            )
        except OSError as exc:
            raise ToolError(tr("agent.tools.Workspace._run_command.2", exc)) from exc

        stdout = completed.stdout.strip()
        stderr = completed.stderr.strip()
        parts = [tr("agent.tools.Workspace._run_command.3", completed.returncode)]
        parts.append(f"--- stdout ---\n{stdout or tr("agent.tools.Workspace._run_command.4")}")
        if stderr:
            parts.append(f"--- stderr ---\n{stderr}")
        return "\n".join(parts)

    # ---- 注册 ----
    def _build_tools(self) -> list[Tool]:
        # 局部 import：syntax.py 反过来需要 Tool / Workspace，模块级导入会形成循环。
        from .syntax import build_syntax_tools

        return [
            Tool(
                name="read_file",
                description=(
                    tr("agent.tools.Workspace._build_tools.1")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": tr("agent.tools.Workspace._build_tools.2"),
                        },
                        "start_line": {
                            "type": "integer",
                            "description": tr("agent.tools.Workspace._build_tools.3"),
                        },
                        "end_line": {"type": "integer", "description": tr("agent.tools.Workspace._build_tools.4")},
                    },
                    "required": ["path"],
                },
                func=self._read_file,
            ),
            Tool(
                name="list_dir",
                description=(
                    tr("agent.tools.Workspace._build_tools.5")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": tr("agent.tools.Workspace._build_tools.6")},
                        "depth": {"type": "integer", "description": tr("agent.tools.Workspace._build_tools.7")},
                    },
                    "required": [],
                },
                func=self._list_dir,
            ),
            Tool(
                name="grep",
                description=(
                    tr("agent.tools.Workspace._build_tools.8")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "pattern": {"type": "string", "description": tr("agent.tools.Workspace._build_tools.9")},
                        "path": {"type": "string", "description": tr("agent.tools.Workspace._build_tools.10")},
                        "glob": {
                            "type": "string",
                            "description": tr("agent.tools.Workspace._build_tools.11"),
                        },
                        "context_lines": {
                            "type": "integer",
                            "description": tr("agent.tools.Workspace._build_tools.12"),
                        },
                    },
                    "required": ["pattern"],
                },
                func=self._grep,
            ),
            Tool(
                name="edit_file",
                description=(
                    tr("agent.tools.Workspace._build_tools.13")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": tr("agent.tools.Workspace._build_tools.14")},
                        "old_string": {
                            "type": "string",
                            "description": tr("agent.tools.Workspace._build_tools.15"),
                        },
                        "new_string": {"type": "string", "description": tr("agent.tools.Workspace._build_tools.16")},
                    },
                    "required": ["path", "old_string", "new_string"],
                },
                func=self._edit_file,
                requires_approval=True,
                danger=DANGER_WRITE,
            ),
            Tool(
                name="run_command",
                description=(
                    tr("agent.tools.Workspace._build_tools.17")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "command": {"type": "string", "description": tr("agent.tools.Workspace._build_tools.18")},
                        "timeout": {
                            "type": "integer",
                            "description": tr("agent.tools.Workspace._build_tools.19"),
                        },
                    },
                    "required": ["command"],
                },
                func=self._run_command,
                requires_approval=True,
                danger=DANGER_EXEC,
            ),
        ] + build_syntax_tools(self)
