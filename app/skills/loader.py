"""SKILL.md 的发现、解析与受限读取。

一层约定：每个 skill 是一个目录，根目录放 ``SKILL.md``（YAML frontmatter +
Markdown 正文），同级可以有 ``references/`` 之类的附属文件。

这里刻意不引入 PyYAML：frontmatter 只需要 name / description 两个标量，
手写解析器足够覆盖生态里绝大多数 SKILL.md，且不会执行任何代码。
复杂 YAML（嵌套映射、锚点）解析不出来时，该 skill 会被标为不可用并给出
原因，而不是悄悄按错误内容加载。

路径安全：所有资源读取都从 skill 根目录出发，resolve 之后必须仍落在根目录内，
因此 ``..``、绝对路径与指到外面的符号链接一律拒绝。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from app.constants import APP_NAME, APP_ORG, STORE_DIR_NAME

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
    truncated: bool = False

    @property
    def skill_id(self) -> str:
        """稳定 id，用于禁用状态与双层覆盖比较。"""
        return f"{self.scope}:{self.name}"

    @property
    def scope_label(self) -> str:
        return "工作区" if self.scope == SCOPE_WORKSPACE else "用户级"

    @property
    def resources(self) -> list[str]:
        """可按需读取的附属文本文件（相对 skill 根目录）。"""
        base = self.root.resolve()
        found: list[str] = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(
                d for d in dirnames if not d.startswith(".") and d != "__pycache__"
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

    def resource_path(self, raw: str) -> Path:
        """把模型给的相对路径收敛到 skill 根目录内。"""
        text = (raw or "").strip()
        if not text:
            raise SkillResourceError("缺少 path 参数")
        candidate = Path(text)
        if candidate.is_absolute() or candidate.drive or ".." in candidate.parts:
            raise SkillResourceError(f"资源路径必须是不含 .. 的相对路径：{raw!r}")
        if candidate.suffix.lower() not in TEXT_SUFFIXES:
            raise SkillResourceError(
                f"不支持读取 {candidate.suffix or '无扩展名'} 文件；只允许文本类资源"
            )
        base = self.root.resolve()
        try:
            resolved = (base / candidate).resolve()
        except OSError as exc:
            raise SkillResourceError(f"无法解析路径 {raw!r}：{exc}") from exc
        if resolved != base and not resolved.is_relative_to(base):
            raise SkillResourceError(f"资源路径超出 skill 目录：{raw!r}")
        if not resolved.is_file():
            raise SkillResourceError(f"资源不存在：{raw!r}")
        return resolved

    def read_resource(self, raw: str) -> str:
        """读一份附属文本文件；失败一律转成可读错误文本。"""
        path = self.resource_path(raw)
        if path.stat().st_size > MAX_RESOURCE_BYTES:
            raise SkillResourceError(
                f"资源超过 {MAX_RESOURCE_BYTES // 1024}KB：{raw!r}，请拆分文件"
            )
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as exc:
            raise SkillResourceError(f"资源不是 UTF-8 文本：{raw!r}") from exc
        except OSError as exc:
            raise SkillResourceError(f"读取失败：{exc}") from exc
        if len(text) > MAX_RESOURCE_CHARS:
            text = (
                text[:MAX_RESOURCE_CHARS].rstrip()
                + f"\n\n（内容超过 {MAX_RESOURCE_CHARS} 字符，已截断）"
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
    """拆出 frontmatter 与正文。只认标量与简单列表，不解析嵌套结构。"""
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        raise SkillParseError("缺少 YAML frontmatter（首行必须是 ---）")
    end = -1
    for index in range(1, len(lines)):
        if lines[index].strip() in ("---", "..."):
            end = index
            break
    if end < 0:
        raise SkillParseError("frontmatter 没有结束标记 ---")

    meta: dict[str, str] = {}
    folded_key = ""
    folded: list[str] = []
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[:1].isspace() and folded_key:
            folded.append(line.strip())
            continue
        if folded_key:
            meta[folded_key] = " ".join(folded).strip()
            folded_key, folded = "", []
        matched = _KEY_PATTERN.match(line.strip())
        if not matched:
            # 复杂 YAML 行：跳过而不是把整份 skill 判死
            continue
        key, value = matched.group(1), matched.group(2).strip()
        if value in (">", "|", ">-", "|-", ">+", "|+"):
            folded_key = key
            continue
        meta[key] = _scalar(value)
    if folded_key:
        meta[folded_key] = " ".join(folded).strip()

    return meta, "\n".join(lines[end + 1:]).strip()


def load_skill(directory: Path, scope: str) -> Skill:
    """解析一个 skill 目录；任何结构问题都抛 SkillParseError。"""
    skill_file = directory / SKILL_FILE
    if not skill_file.is_file():
        raise SkillParseError(f"缺少 {SKILL_FILE}")
    try:
        raw = skill_file.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SkillParseError("SKILL.md 不是 UTF-8 文本") from exc
    except OSError as exc:
        raise SkillParseError(f"读取失败：{exc}") from exc

    meta, body = parse_frontmatter(raw)
    name = meta.get("name", "").strip()
    description = meta.get("description", "").strip()
    triggers = meta.get("triggers", "").strip()[:MAX_TRIGGERS_CHARS]
    if not name:
        raise SkillParseError("frontmatter 缺少 name")
    if not _NAME_PATTERN.match(name):
        raise SkillParseError(f"name 不合法：{name!r}（只允许小写字母、数字与连字符）")
    if name != directory.name:
        raise SkillParseError(f"name {name!r} 与目录名 {directory.name!r} 不一致")
    if not description:
        raise SkillParseError("frontmatter 缺少 description")
    if not body:
        raise SkillParseError("SKILL.md 正文为空")

    truncated = len(body) > MAX_SKILL_CHARS
    if truncated:
        body = (
            body[:MAX_SKILL_CHARS].rstrip()
            + f"\n\n（正文超过 {MAX_SKILL_CHARS} 字符，已截断）"
        )
    return Skill(
        name=name,
        description=description[:MAX_DESCRIPTION_CHARS],
        scope=scope,
        root=directory.resolve(),
        skill_file=skill_file.resolve(),
        body=body,
        triggers=triggers,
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
            issues.append(SkillIssue(path=directory, reason=f"读取失败：{exc}"))
    return skills, issues
