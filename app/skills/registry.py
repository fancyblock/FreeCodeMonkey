"""Skill 注册表：双层发现、覆盖、禁用状态与工具/清单的统一出口。

不依赖 Qt：用户级目录由调用方传入（UI 层用 QStandardPaths 算），
禁用状态用纯字符串集合表示，JSON 编解码在这里提供，Settings 只存一个字符串。

同名 skill 以工作区级为准（项目约定优先于个人习惯），被覆盖的名字记在
``overridden`` 里，设置页可以提示用户。

右侧面板的「本会话取消」不写配置：``set_session_excluded()`` 只影响
``available``，以及由它派生出的清单、工具表、显式正文与关键词预选。
"""

from __future__ import annotations

import json
from pathlib import Path

from .catalog import catalog_text as _catalog_text
from .catalog import selected_text as _selected_text
from .loader import (
    SCOPE_USER,
    SCOPE_WORKSPACE,
    Skill,
    SkillIssue,
    default_user_skills_dir,
    discover_dir,
    workspace_skills_dir,
)
from .matcher import match_skills
from .tools import build_skill_tools


def parse_disabled(raw: str) -> set[str]:
    """QSettings 里的禁用列表；脏数据一律跳过。"""
    if not raw:
        return set()
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return set()
    if not isinstance(data, list):
        return set()
    return {item for item in data if isinstance(item, str) and item.strip()}


def dump_disabled(ids: set[str] | list[str]) -> str:
    return json.dumps(sorted(set(ids)), ensure_ascii=False)


def parse_granted(raw: str) -> set[str]:
    """用户信任 allowed-tools 的 skill id 集合；脏数据一律跳过。"""
    return parse_disabled(raw)  # 与禁用列表同为 id 字符串集合，容错规则一致


def dump_granted(ids: set[str] | list[str]) -> str:
    return dump_disabled(ids)


class SkillRegistry:
    """一次扫描的结果。工作区切换或设置页改动后调用 ``refresh()``。"""

    def __init__(
        self,
        workspace_root: Path | str,
        user_dir: Path | str | None = None,
        disabled: set[str] | None = None,
    ) -> None:
        self._workspace_root = Path(workspace_root)
        self._user_dir = Path(user_dir) if user_dir is not None else default_user_skills_dir()
        self._disabled = set(disabled or ())
        self._skills: list[Skill] = []
        self._issues: list[SkillIssue] = []
        self._overridden: list[str] = []
        # 本会话取消的 skill_id：只影响清单/工具表/正文注入，不写配置、不跨进程
        self._session_excluded: set[str] = set()
        self.refresh()

    # ---- 路径 ----
    @property
    def workspace_dir(self) -> Path:
        return workspace_skills_dir(self._workspace_root)

    @property
    def user_dir(self) -> Path:
        return self._user_dir

    @property
    def skills(self) -> list[Skill]:
        """全部成功解析的 skill（含被禁用的），按名称排序。"""
        return list(self._skills)

    @property
    def enabled(self) -> list[Skill]:
        return [s for s in self._skills if s.skill_id not in self._disabled]

    @property
    def issues(self) -> list[SkillIssue]:
        return list(self._issues)

    @property
    def overridden(self) -> list[str]:
        """被工作区级同名 skill 覆盖掉的用户级名字。"""
        return list(self._overridden)

    @property
    def disabled(self) -> set[str]:
        return set(self._disabled)

    @property
    def available(self) -> list[Skill]:
        """本会话可用：设置页已启用 ∩ 右侧面板未取消。

        这是提交任务时唯一该用的集合——清单、工具表、显式正文与关键词
        预选都以它为准。空排除集合时与 :attr:`enabled` 完全一致。
        """
        if not self._session_excluded:
            return self.enabled
        return [
            skill
            for skill in self._skills
            if skill.skill_id not in self._disabled
            and skill.skill_id not in self._session_excluded
        ]

    @property
    def session_excluded(self) -> set[str]:
        return set(self._session_excluded)

    def set_session_excluded(self, ids: set[str] | list[str]) -> None:
        """换会话或用户在右侧面板改勾选时调用；脏数据一律跳过。"""
        self._session_excluded = {
            item for item in ids if isinstance(item, str) and item.strip()
        }

    def get(self, name: str) -> Skill | None:
        return next((s for s in self.enabled if s.name == name), None)

    # ---- 扫描 ----
    def refresh(
        self,
        *,
        workspace_root: Path | str | None = None,
        disabled: set[str] | None = None,
    ) -> None:
        """重扫两层目录。扫描期间读失败只记录 issue，不抛异常到 UI。"""
        if workspace_root is not None:
            self._workspace_root = Path(workspace_root)
        if disabled is not None:
            self._disabled = set(disabled)

        user_skills, user_issues = discover_dir(self._user_dir, SCOPE_USER)
        space_skills, space_issues = discover_dir(self.workspace_dir, SCOPE_WORKSPACE)

        by_name = {skill.name: skill for skill in user_skills}
        workspace_names = {skill.name for skill in space_skills}
        self._overridden = sorted(name for name in workspace_names if name in by_name)
        for skill in space_skills:  # 工作区优先
            by_name[skill.name] = skill

        self._skills = sorted(by_name.values(), key=lambda s: s.name)
        self._issues = [*user_issues, *space_issues]

    # ---- 输出 ----
    # 四个出口统一走 available：右侧面板取消的 skill 在本会话里既不出现在
    # system 清单、也不进工具表，模型无法借历史里的名字把它调回来。
    def catalog_text(self, exclude: set[str] | None = None) -> str:
        """本会话可按需加载的清单；exclude 是已显式加载正文的名字。"""
        return _catalog_text(self.available, exclude=exclude)

    def build_tools(
        self,
        preloaded: set[str] | None = None,
        on_activate=None,  # noqa: ANN001 - Callable[[Skill], None]，避免 Qt 依赖
        workspace_root: Path | str | None = None,
    ) -> list:
        """按本会话可用 skill 构造只读工具（含脚本工具）。"""
        return build_skill_tools(
            self.available,
            preloaded=preloaded,
            on_activate=on_activate,
            workspace_root=workspace_root,
        )

    def selected_text(self, names: list[str]) -> tuple[str, list[Skill]]:
        """把用户勾选的名字拼成 system 段落。

        已停用、不存在或本会话已取消的名字静默丢弃；返回
        ``(段落, 实际生效的 skill)``，后者用于界面提示与工具去重。
        """
        by_name = {skill.name: skill for skill in self.available}
        picked = [by_name[name] for name in dict.fromkeys(names) if name in by_name]
        return _selected_text(picked)

    def match(self, task: str) -> list[str]:
        """在本会话可用 skill 里做关键词预选；最多 2 个。"""
        return match_skills(task, self.available)
