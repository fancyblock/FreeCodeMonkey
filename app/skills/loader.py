"""SKILL.md 的发现、解析与受限读取。

一层约定：每个 skill 是一个目录，根目录放 ``SKILL.md``（YAML frontmatter +
Markdown 正文），同级可以有 ``references/``（只读参考文件）与 ``scripts/``
（可执行脚本）。

这里刻意不引入 PyYAML：frontmatter 只需要标量、简单列表与多行 ``- item``
列表，手写解析器足够覆盖生态里绝大多数 SKILL.md，且不会执行任何代码。
复杂 YAML（嵌套映射、锚点）解析不出来时，该 skill 会被标为不可用并给出
原因，而不是悄悄按错误内容加载。

路径安全：所有资源读取都从 skill 根目录出发，resolve 之后必须仍落在根目录内，
因此 ``..``、绝对路径与指到外面的符号链接一律拒绝。脚本进一步限定在
``scripts/`` 子目录内，且只允许固定解释器映射里的扩展名。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from app.constants import APP_NAME, APP_ORG, STORE_DIR_NAME
from app.i18n import tr

from .permissions import parse_tool_names
from .scripts import SCRIPT_DIR_NAME, discover_scripts, script_path as _script_path

SKILL_FILE = "SKILL.md"
SKILLS_DIR_NAME = "skills"
SCOPE_WORKSPACE = "workspace"
SCOPE_USER = "user"
SCOPES = (SCOPE_WORKSPACE, SCOPE_USER)

MAX_SKILL_CHARS = 20_000       # 单篇正文，超了截断并明确告知模型
MAX_DESCRIPTION_CHARS = 1_024
MAX_RESOURCE_BYTES = 512 * 1024
MAX_RESOURCE_CHARS = 20_000    # 工具返回给模型的上限（Workspace 还会再截一次）
MAX_RESOURCE_LIST = 50
MAX_TRIGGERS_CHARS = 512       # frontmatter 的可选触发词，超出截断

# 只读文本资源：二进制、图片、可执行文件不进模型上下文
TEXT_SUFFIXES = {
    ".md", ".txt", ".rst", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs", ".c", ".h",
    ".cpp", ".cs", ".sql", ".sh", ".bat", ".ps1", ".html", ".css", ".xml",
    ".csv", ".env", ".gitignore",
}

_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_KEY_PATTERN = re.compile(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$")


class SkillParseError(ValueError):
    """SKILL.md 结构不合法。"""


class SkillResourceError(ValueError):
    """资源路径越界或文件不可读。"""


@dataclass(frozen=True)
class SkillIssue:
    """一份没能加载的 skill；设置页用它显示原因，不影响其它 skill。"""

    path: Path
    reason: str


@dataclass(frozen=True)
class Skill:
    """一份已解析的 skill。正文在发现阶段就读入内存（有长度上限）。"""

    name: str
    description: str
    scope: str
    root: Path
    skill_file: Path
    body: str = ""
    # frontmatter 的可选 triggers：给关键词自动预选用，不参与渐进式披露
    triggers: str = ""
    # 三期的权限声明：allowed-tools 是预授权（须用户授权且仅本轮），
    # disallowed-tools 才是收紧。空元组表示「不施加任何约束」。
    allowed_tools: tuple[str, ...] = ()
    disallowed_tools: tuple[str, ...] = ()
    # scripts/ 下可执行脚本的相对路径清单（发现阶段扫描，不来自 frontmatter）
    scripts: tuple[str, ...] = ()
    truncated: bool = False

    @property
    def skill_id(self) -> str:
        """稳定 id，用于禁用状态、授权状态与双层覆盖比较。"""
        return f"{self.scope}:{self.name}"

    @property
    def scope_label(self) -> str:
        return tr("skills.loader.Skill.scope_label.1") if self.scope == SCOPE_WORKSPACE else tr("skills.loader.Skill.scope_label.2")

    @property
    def has_permissions(self) -> bool:
        return bool(self.allowed_tools or self.disallowed_tools)

    @property
    def resources(self) -> list[str]:
        """可按需读取的只读参考文件（相对 skill 根目录）。

        ``scripts/`` 下的文件刻意不列进来：它们是执行单元，列在附属文件里
        会诱使模型把脚本源码当成规范文档读。脚本清单见 :attr:`scripts`。
        """
        base = self.root.resolve()
        found: list[str] = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith(".") and d != "__pycache__" and d != SCRIPT_DIR_NAME
            )
            for filename in sorted(filenames):
                if filename.startswith(".") or filename == SKILL_FILE:
                    continue
                path = Path(dirpath) / filename
                if path.suffix.lower() not in TEXT_SUFFIXES:
                    continue
                found.append(path.relative_to(base).as_posix())
                if len(found) >= MAX_RESOURCE_LIST:
                    return found
        return found

    def script_path(self, raw: str) -> Path:
        """把模型给的脚本路径收敛到 ``<root>/scripts/`` 内；失败抛 ScriptError。"""
        return _script_path(self, raw)

    def resource_path(self, raw: str) -> Path:
        """把模型给的相对路径收敛到 skill 根目录内。"""
        text = (raw or "").strip()
        if not text:
            raise SkillResourceError(tr("skills.loader.Skill.resource_path.1"))
        candidate = Path(text)
        if candidate.is_absolute() or candidate.drive or ".." in candidate.parts:
            raise SkillResourceError(tr("skills.loader.Skill.resource_path.2", raw))
        if candidate.suffix.lower() not in TEXT_SUFFIXES:
            raise SkillResourceError(
                tr("skills.loader.Skill.resource_path.3", candidate.suffix or tr("skills.loader.Skill.resource_path.7"))
            )
        base = self.root.resolve()
        try:
            resolved = (base / candidate).resolve()
        except OSError as exc:
            raise SkillResourceError(tr("skills.loader.Skill.resource_path.4", raw, exc)) from exc
        if resolved != base and not resolved.is_relative_to(base):
            raise SkillResourceError(tr("skills.loader.Skill.resource_path.5", raw))
        if not resolved.is_file():
            raise SkillResourceError(tr("skills.loader.Skill.resource_path.6", raw))
        return resolved

    def read_resource(self, raw: str) -> str:
        """读一份附属文本文件；失败一律转成可读错误文本。"""
        path = self.resource_path(raw)
        if path.stat().st_size > MAX_RESOURCE_BYTES:
            raise SkillResourceError(
                tr("skills.loader.Skill.read_resource.1", MAX_RESOURCE_BYTES // 1024, raw)
            )
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as exc:
            raise SkillResourceError(tr("skills.loader.Skill.read_resource.2", raw)) from exc
        except OSError as exc:
            raise SkillResourceError(tr("skills.loader.Skill.read_resource.3", exc)) from exc
        if len(text) > MAX_RESOURCE_CHARS:
            text = (
                text[:MAX_RESOURCE_CHARS].rstrip()
                + tr("skills.loader.Skill.read_resource.4", MAX_RESOURCE_CHARS)
            )
        return f"# {self.name}/{path.relative_to(self.root.resolve()).as_posix()}\n{text}"


def workspace_skills_dir(root: Path | str) -> Path:
    """工作区级 skill 目录：与 sessions.json 同一个应用数据目录。"""
    return Path(root) / STORE_DIR_NAME / SKILLS_DIR_NAME


def default_user_skills_dir() -> Path:
    """用户级 skill 目录（纯 Python 版，与 QStandardPaths.AppDataLocation 对齐）。

    UI 层应显式传入用 ``QStandardPaths`` 算出的目录；这个函数给无 Qt 的调用方
    与测试一个一致的默认值。
    """
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        return base / APP_ORG / APP_NAME / SKILLS_DIR_NAME
    return Path.home() / ".config" / APP_NAME / SKILLS_DIR_NAME


# ---- frontmatter ----
def _scalar(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return text[1:-1]
    if text.startswith("[") and text.endswith("]"):
        return ", ".join(part.strip() for part in text[1:-1].split(",") if part.strip())
    return text


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """拆出 frontmatter 与正文。

    只认标量、单行 ``[a, b]``、多行 ``- a`` 列表与折叠文本（``>`` / ``|``）；
    嵌套映射、锚点等复杂结构仍按「跳过该行」处理，不把整份 skill 判死。
    多行列表会拼成与单行列表相同的 ``"a, b"`` 字符串，调用方用
    :func:`parse_tool_names` 还原成元组。
    """
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        raise SkillParseError(tr("skills.loader.parse_frontmatter.1"))
    end = -1
    for index in range(1, len(lines)):
        if lines[index].strip() in ("---", "..."):
            end = index
            break
    if end < 0:
        raise SkillParseError(tr("skills.loader.parse_frontmatter.2"))

    meta: dict[str, str] = {}
    folded_key = ""
    folded: list[str] = []
    list_key = ""
    list_items: list[str] = []

    def flush() -> None:
        nonlocal folded_key, folded, list_key, list_items
        if folded_key:
            meta[folded_key] = " ".join(folded).strip()
            folded_key, folded = "", []
        if list_key:
            meta[list_key] = ", ".join(list_items)
            list_key, list_items = "", []

    for line in lines[1:end]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if list_key and (stripped == "-" or stripped.startswith("- ")):
            item = stripped[1:].strip()
            if item:
                list_items.append(_scalar(item))
            continue
        if line[:1].isspace() and folded_key:
            folded.append(stripped)
            continue
        flush()
        matched = _KEY_PATTERN.match(stripped)
        if not matched:
            # 复杂 YAML 行：跳过而不是把整份 skill 判死
            continue
        key, value = matched.group(1), matched.group(2).strip()
        if value in (">", "|", ">-", "|-", ">+", "|+"):
            folded_key = key
            continue
        if value == "":
            # 空值：后面跟 - item 就是多行列表，否则落成空串（与旧行为一致）
            list_key = key
            continue
        meta[key] = _scalar(value)
    flush()

    return meta, "\n".join(lines[end + 1:]).strip()


def load_skill(directory: Path, scope: str) -> Skill:
    """解析一个 skill 目录；任何结构问题都抛 SkillParseError。"""
    skill_file = directory / SKILL_FILE
    if not skill_file.is_file():
        raise SkillParseError(tr("skills.loader.load_skill.1", SKILL_FILE))
    try:
        raw = skill_file.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SkillParseError(tr("skills.loader.load_skill.2")) from exc
    except OSError as exc:
        raise SkillParseError(tr("skills.loader.load_skill.3", exc)) from exc

    meta, body = parse_frontmatter(raw)
    name = meta.get("name", "").strip()
    description = meta.get("description", "").strip()
    triggers = meta.get("triggers", "").strip()[:MAX_TRIGGERS_CHARS]
    # 官方字段带连字符；连字符在 _KEY_PATTERN 里是合法 key 字符
    allowed_tools = parse_tool_names(meta.get("allowed-tools", ""))
    disallowed_tools = parse_tool_names(meta.get("disallowed-tools", ""))
    if not name:
        raise SkillParseError(tr("skills.loader.load_skill.4"))
    if not _NAME_PATTERN.match(name):
        raise SkillParseError(tr("skills.loader.load_skill.5", name))
    if name != directory.name:
        raise SkillParseError(tr("skills.loader.load_skill.6", name, directory.name))
    if not description:
        raise SkillParseError(tr("skills.loader.load_skill.7"))
    if not body:
        raise SkillParseError(tr("skills.loader.load_skill.8"))

    truncated = len(body) > MAX_SKILL_CHARS
    if truncated:
        body = (
            body[:MAX_SKILL_CHARS].rstrip()
            + tr("skills.loader.load_skill.9", MAX_SKILL_CHARS)
        )
    return Skill(
        name=name,
        description=description[:MAX_DESCRIPTION_CHARS],
        scope=scope,
        root=directory.resolve(),
        skill_file=skill_file.resolve(),
        body=body,
        triggers=triggers,
        allowed_tools=allowed_tools,
        disallowed_tools=disallowed_tools,
        scripts=discover_scripts(directory.resolve()),
        truncated=truncated,
    )


def discover_dir(base: Path, scope: str) -> tuple[list[Skill], list[SkillIssue]]:
    """扫描一层子目录。目录不存在是正常情况，不创建、不报错。"""
    skills: list[Skill] = []
    issues: list[SkillIssue] = []
    if not base.is_dir():
        return skills, issues
    for directory in sorted(p for p in base.iterdir() if p.is_dir()):
        if directory.name.startswith("."):
            continue
        try:
            skills.append(load_skill(directory, scope))
        except SkillParseError as exc:
            issues.append(SkillIssue(path=directory, reason=str(exc)))
        except OSError as exc:  # 权限 / 坏链接：单个目录失败不影响整批
            issues.append(SkillIssue(path=directory, reason=tr("skills.loader.discover_dir.1", exc)))
    return skills, issues
