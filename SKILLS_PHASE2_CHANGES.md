# Skill 支持二期变更说明

| 项 | 内容 |
|---|---|
| 提交 | `4caff61 Add explicit skill selection, auto-matching and hot reload (phase 2)` |
| 日期 | 2026-12-07 |
| 基线 | `f059c57`（一期：SKILL.md 发现、清单注入、`use_skill` / `read_skill_file`） |
| 范围 | 18 个文件，+1071 / −44 行（新增 5 个、修改 13 个） |
| 回归 | 全量 25 个测试文件通过，按进程退出码判定；新增 28 项用例 |
| 依赖 | 无新增依赖，`app/skills/` 仍为纯 Python、不依赖 Qt |

## 1. 变更概述

一期只提供「模型自主判断是否加载 skill」这一条路径，命中率取决于描述质量与模型判断，用户没有确定性入口。本次补齐三项能力：

1. **用户显式选择**：输入框新增多选菜单，勾选后该 skill 的完整正文随本轮任务直接生效，绕过模型判断。
2. **关键词自动预选**（默认关）：提交时按触发词与描述保守匹配，把命中项勾成「预选」，用户看得见、可取消，不静默注入。
3. **目录热更新**：监听两层 skills 目录，文件变更后自动重扫并同步界面，无需手动点「重新扫描」。

设计原则是**默认零回归**：不勾选、自动匹配开关关闭时，system prompt 与一期的对应内容逐字一致；新增行为只在用户主动选择或主动开启开关后出现。

## 2. 功能变更

### 2.1 用户显式选择

- 输入区按钮行新增「Skills (N)」按钮，弹出可多选菜单（`QWidgetAction` 包 `QListWidget`），勾选时菜单不收起；任务执行中随其它控件一并禁用。
- 勾选正文经 `AgentRuntime(selected_skill_bodies=...)` 拼到 system prompt 末尾，段落标题为「本轮用户指定的 Skills」。
- **作用域为会话内持续**：每轮提交重新注入；新建会话、切换会话、清空对话、切换工作区时清空勾选。不改 `Session` 序列化格式，也不把勾选写入持久化配置。
- 已显式加载的 skill 从按需加载清单中排除；`use_skill` 对这些名字只回「正文已在系统提示词中」且不占单轮 3 篇配额；`read_skill_file` 保持可用。
- 显式加载不产生工具调用步骤行，对话区补一条系统行标明来源（用户勾选 / 关键词预选）；因停用、删除或超限而未生效的勾选也会单独提示，避免「勾了却没生效」无反馈。
- 上限 3 篇、总 30k 字符（按正文长度 + 约 400 字符开销估算），超出部分丢弃并提示。

### 2.2 关键词自动预选

- 新增可选 frontmatter 字段 `triggers`（上限 512 字符），设置页预览中显示。
- 匹配为纯函数 `app/skills/matcher.py`：`triggers` 优先（权重 10+命中数）、`description` 片段子串兜底；中文不分词，长片段额外取前 4 字；大小写不敏感、跳过过短词、最多返回 2 个。
- 仅在「用户零手动勾选 **且** 设置开关开启」时于提交时运行；命中写回选择器成为可取消的预选，复用同一条注入链路。关闭开关时行为与一期完全一致。
- 配置项 `Settings.skills_auto_match`（QSettings 键 `skills/auto_match_enabled`），**默认 `False`**；开关位于「编辑 → 设置 → Skills」。

### 2.3 目录热更新

- 新增 `app/ui/skills_watcher.py`：`QFileSystemWatcher` + 400ms 单发 `QTimer` 防抖，监听两层根目录、各 skill 子目录与 `SKILL.md`；只发一个 `changed` 信号，扫描与界面同步仍由主窗口负责。
- 启动时预创建两层 `skills/` 目录（watcher 无法监听不存在的路径）；切换工作区时 `set_dirs()` 重挂路径。
- 变更后自动重扫，同步选择器、设置页列表与状态栏；任务运行中重扫不抢状态栏，且因工具表是提交时的快照，**只影响下一轮**。
- 设置对话框打开期间也接收 `changed` 信号，刷新列表时保留用户尚未提交的启停勾选。
- 网络盘或同步工具若不派发文件事件，仍可用设置页「重新扫描」兜底。

## 3. 关键实现决策

**正文注入 system prompt，而不是任务文本或伪造工具调用。** `AgentRuntime.run()` 返回 `messages[1:]`（剔除 system），主窗口把结果存入 `_history` 并持久化；正文若拼进 `HumanMessage` 或 `ToolMessage`，会永久留在会话里、每轮重复出现。system 段落不进历史、不参与上下文压缩、自动计入已有 `base_tokens` 口径；代价是固定占预算，因此设 3 篇 / 30k 字符硬上限，并在段落里写明「与当前任务冲突时以任务为准、不豁免审批、不改变工具能力边界」。

**监听路径整体重建。** Qt 的 `QFileSystemWatcher.removePaths()` 对磁盘上已删除的路径会失败，僵尸路径会永远留在 `directories()/files()`；实现中一旦摘除失败就整体重建 watcher，否则删掉技能包后选择器仍列着它。

**运行中隔离。** `SkillRegistry.build_tools()` 每次提交重建并闭包捕获当时的 Skill 快照，`catalog_text()` 也是提交时取的字符串，因此热更新无需加锁、天然不影响本轮。

## 4. 接口与配置变化

| 类型 | 新增 / 变更 | 说明 |
|---|---|---|
| 运行时参数 | `AgentRuntime(selected_skill_bodies: str = "")` | 空串时行为不变；追加到 `system_text` 末尾 |
| 注册表方法 | `catalog_text(exclude=...)`、`build_tools(preloaded=...)`、`selected_text(names)`、`match(task)` | 分别用于清单去重、工具去重、生成正文段落、关键词预选 |
| 模块函数 | `catalog.selected_text()`、`matcher.match_skills()` | 前者返回 `(段落, 实际生效的 Skill 列表)`，后者只返回名字 |
| 数据字段 | `Skill.triggers: str` | frontmatter 可选字段，不参与渐进式披露 |
| 配置键 | `skills/auto_match_enabled` | 布尔，默认 `False` |
| UI 接口 | `PromptInput.set_skills / selected_skills / preload_skills / clear_skill_selection`；`SettingsDialog.refresh_skills()`；`SkillsPage.reload()` | 供主窗口、watcher 联动 |
| 新增模块 | `app/skills/matcher.py`、`app/ui/skills_watcher.py`、`app/ui/widgets/skill_picker.py` | 匹配、监听、选择器各一 |

`MainWindow._resolve_selected_skills(task)` 被抽成可单测方法，集中处理「手动勾选优先 → 开关判断 → 预选写回」的顺序。

## 5. 改动文件清单

| 类别 | 文件 |
|---|---|
| 新增（5） | `app/skills/matcher.py`、`app/ui/skills_watcher.py`、`app/ui/widgets/skill_picker.py`、`tests/test_skills_stage2.py`、`tests/test_skills_stage2_ui.py` |
| 核心逻辑（6） | `app/skills/{__init__,catalog,loader,registry,tools}.py`、`app/agent/runtime.py` |
| 界面与配置（6） | `app/ui/main_window.py`、`app/ui/widgets/{__init__,prompt_input}.py`、`app/ui/dialogs/{settings_dialog,skills_page}.py`、`app/config/settings.py` |
| 文档（1） | `README.md` |

## 6. 测试与验收

新增 `test_skills_stage2.py`（15 项）与 `test_skills_stage2_ui.py`（13 项），覆盖：

- 无选择时 system prompt 与一期逐字一致；连续两轮后 `_history` 不含上一轮正文；`base_tokens` 计入正文。
- 清单排除已加载项、`use_skill` 去重且不占配额、`read_skill_file` 仍可用、3 篇 / 30k 上限与超限时提示。
- 选中项被停用或删除时静默丢弃；会话/工作区切换清空勾选。
- watcher 防抖、目录增删后的路径重挂与僵尸路径清理、运行中重扫不影响本轮、`set_dirs()` 切换。
- 自动匹配手动优先、开关默认关、命中上限与可取消、中文描述片段兜底。
- 设置页开关落盘、triggers 展示、热更新时保留未提交勾选。

全量回归：`25` 个测试文件、`FAILED=0`；按进程退出码判定，不用 `grep "^OK"`（`test_sound` 的 ffmpeg 日志会插行）。

## 7. 兼容性与已知限制

- **兼容性**：无新增依赖；不改会话存储格式、审批与 Plan 只读规则、9 种事件类型、路径沙箱与安全边界；不勾选时不改变一期的提示词与工具表。
- **行为变化**：启动时会自动创建两层 `skills/` 目录；状态栏的 Skills 数量提示改为统一由 `_sync_skills()` 输出。
- **中文匹配**：子串规则、无分词，误触发与漏触发都可能发生，故默认关闭且只做可取消预选；提高命中率最有效的手段是写清 `triggers`。
- **预算**：显式正文固定占用上下文窗口且不可压缩，靠 3 篇 / 30k 字符封顶，多篇长 skill 仍会挤压工具输出预算。
- **提示注入面**：SKILL.md 正文等同系统提示词；`edit_file` 对 `.free-code-monkey/` 的写保护仍生效，写文件与执行命令仍由既有审批闸门兜住。
- **二期未做、三期已补**：`scripts/` 执行与 `allowed-tools` / `disallowed-tools` 强制，见 `SKILLS_PHASE3_CHANGES.md`；二期也未新增真线程端到端用例，覆盖到纯链路与窗口联动。
- **二期时的边界已被三期改写**：本页「skill 不能放宽审批」「路径沙箱与安全边界不变」等表述只描述二期当时的状态；三期在用户显式授权下允许 `allowed-tools` 本轮免审批，并新增了 `run_skill_script` 执行面。

## 8. 使用方式

1. 技能包放入 `<工作区>/.free-code-monkey/skills/<name>/SKILL.md`，或用户级 `%APPDATA%/FreeCodeMonkey/FreeCodeMonkey/skills/`；目录变更后会自动重扫，也可在设置页点「重新扫描」。
2. 需要确定性使用某 skill：点输入框的「Skills」按钮勾选后发送；勾选在会话内持续有效，新建/切换会话自动清空。
3. 需要自动预选：在「编辑 → 设置 → Skills」打开「按关键词自动预选 skill」，并可在 frontmatter 里写 `triggers: [代码审查, 提交前检查]`；预选结果可在 Skills 菜单取消。

> 说明：本文件是提交 `4caff61` 的变更说明，对应二期 skill 支持的全部改动。
