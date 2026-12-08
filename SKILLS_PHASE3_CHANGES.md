# Skills 三期变更说明：工具权限与脚本执行

> 基线：`818e897`（一期 `f059c57` + 二期 `4caff61` + 两份文档提交）。
> 全量回归：28 个测试文件、`FAILED=0`（按进程退出码判定）。无新增依赖。

## 1. 范围与定性

三期不是「补两个功能」，而是**重新定义 skill 的权限语义**：

| 能力 | 一/二期 | 三期 |
|---|---|---|
| `scripts/` | 只作为文本资源列出、只读 | 可执行，但走专用工具与逐次审批 |
| `allowed-tools` | 解析但忽略，提示词明确「不生效」 | 生态语义的**本轮预授权免审批**，须用户在设置页按 skill 授权 |
| `disallowed-tools` | 无 | 真正的工具收紧，双层强制 |

四项既定决策：两项全做且先约束后执行；生态语义 + 用户授权；提交时预裁剪 + 运行时拦截；专用工具 + 每次审批。

## 2. 权限模型

一条四层裁决链，顺序不可交换：

1. `Workspace(read_only=True)` 与 runtime 的 Plan 分支——写工具根本不进 schema。
2. **skill 权限裁决**（三期插入点）：`disallowed-tools` 命中即返回可读错误，不弹审批卡。
3. 审批闸门：`allowed-tools` 且已授权的工具本轮跳过，其它照常逐次确认。
4. 工具执行。

规则细节：

- `allowed-tools` **不是白名单**。它是预授权，且必须先在「编辑 → 设置 → Skills」勾选「信任该 skill 的 allowed-tools」（持久开关，默认全关，按 `skill_id` 存 `skills/granted_json`）。免审批效果每轮提交重新计算，不写进会话、不跨轮保留。
- `disallowed-tools` 与授权无关，声明即生效；**deny 优先于 allow**。
- 多个激活 skill：deny 取并集、allow 取交集；未授权或没声明 `allowed-tools` 的 skill 不参与交集，避免把整轮锁死。交集为空时预授权为空、写操作仍需确认，并在对话区给出说明。
- `use_skill` / `read_skill_file` 是受保护工具，不能被禁用；MCP 工具与 `run_skill_script` 一律不豁免审批；`mcp__<server>__*` 可用，`mcp__*` 拒绝。
- 无权限字段时零回归：system prompt 与工具表逐字不变（有专门回归用例）。

**为什么分两层强制**：`_bind_tools()` 在提交时一次性绑定 schema，循环中途不能改。因此显式选择/预选的 skill 在提交时按 `allowed_tool_names` 裁剪（模型看不到被禁工具）；模型自行 `use_skill` 加载的 skill 通过 `on_activate` 回调原地更新策略对象，由 `_handle_call()` 在 Plan 检查之后、审批之前运行时拦截。后者会白跑一步，是覆盖按需加载路径的固有代价。

## 3. 脚本执行

`app/skills/scripts.py` 是三期新增的**唯一执行面**：

- 路径：只接受 `scripts/` 下的相对路径，按 skill 根 resolve 后校验越界；拒绝 `..`、绝对路径、符号链接逃逸与不在清单里的文件。执行清单与参考文件清单已拆分，`read_skill_file` 不再把脚本当规范读。
- 解释器固定：`.py` → `sys.executable`，`.cmd/.bat` → `cmd /c`，`.ps1` → `powershell -File`；命令与参数以数组传给 `subprocess.run(shell=False)`，参数逐项挡掉 shell 元字符（最多 20 项 × 512 字符）。
- 运行环境：cwd 固定工作区根，超时 60 秒（上限 600），输出 12000 字符截断；用户级 skill 的脚本在工作区外，按绝对路径定位。
- 审批：`run_skill_script` 标 `requires_approval=True` + `DANGER_EXEC`，Plan 模式自动不可见。确认卡显示脚本绝对路径、来源、参数与源码预览（4000 字符）；`ApprovalRequest.allow_remember=False` 与 `Tool.no_remember` 在审批卡和 `AgentBridge` 两侧同时禁用「不再询问」——否则按工具名缓存的记忆会一次放行本轮所有 skill 的所有脚本。
- 哈希校验：执行前后比对 SKILL.md，脚本改写自身指令时给出醒目告警，但不阻止。

## 4. 解析与配置

- `parse_frontmatter` 补受限多行列表（`- item`），仍零依赖；带参数权限规则如 `Bash(git add *)` 整段丢弃，只保留工具名粒度。
- `Skill`（frozen dataclass）新增 `allowed_tools` / `disallowed_tools` / `scripts` 三个带默认值的字段；`resources` 只列参考文本文件。
- `Settings.granted_skills_json` 与 `dump_granted` / `parse_granted`（按 `skill_id`）；`SkillsPage` 展示权限字段、脚本清单与逐 skill 授权复选框，仅对声明了 `allowed-tools` 的 skill 可勾选。

## 5. 接口变化（均带默认值，旧调用不受影响）

| 位置 | 新增 |
|---|---|
| `Tool` | `approval_detail(args) -> (source_path, extra_detail)`、`no_remember` |
| `ApprovalRequest` | `source_path`、`allow_remember=True` |
| `Workspace` | `allowed_tool_names: set[str] \| None` |
| `AgentRuntime` | `skill_policy: SkillPolicy \| None` |
| `build_skill_tools` | `on_activate`、`workspace_root` |
| `SkillRegistry` | `build_tools(on_activate, workspace_root)`、`dump_granted`/`parse_granted` |
| `summarize_call` | `run_skill_script` 分支 |

不变：会话存储格式、9 种事件类型、`compact_messages`/pinned 逻辑、双层目录与热更新、依赖数量。

## 6. 改动文件

- **新增 5 个**：`app/skills/permissions.py`、`app/skills/scripts.py`、`tests/test_skills_stage3.py`、`tests/test_skills_stage3_runtime.py`、`tests/test_skills_stage3_ui.py`。
- **修改 15 个**：`app/agent/{approval,prompts,runtime,tools}.py`、`app/config/settings.py`、`app/skills/{__init__,catalog,loader,registry,tools}.py`、`app/ui/{agent_bridge,main_window}.py`、`app/ui/widgets/approval_panel.py`、`app/ui/dialogs/skills_page.py`、`README.md`。
- 合计 20 个文件，约 +530 / −91 行（不含新增文件）。

## 7. 测试与验收

新增 43 项用例（23 核心 + 12 runtime + 8 UI）：

- 解析：多行列表、单行/折叠兼容、空字段、无权限字段零回归、granted JSON 往返。
- 权限：交集/并集、deny 优先、空交集回退、MCP 与脚本永不预授权、受保护工具、提交时预裁剪、`available` 未填充时不裁剪。
- 循环：预授权跳过审批、未授权仍弹卡、预裁剪后模型看不到工具、按需 `use_skill` 激活后的运行时拦截、Plan 下预授权不能获得写权限、免审批不跨轮、正文不进 history。
- 脚本：固定解释器数组、路径越界与注入参数拒绝、哈希告警、审批卡绝对路径与源码、拒绝后不执行、Plan 下不可见。
- 界面：授权勾选落盘与重开回显、切换 skill 不串状态、审批卡与审批通道双层禁用 remember、普通工具仍可记忆。

全量回归按进程退出码判定（不用 `grep "^OK"`，`test_sound` 的 ffmpeg 日志会插行）。

## 8. 兼容性与已知限制

- **语义偏离**：官方 `allowed-tools` 无需额外授权；本项目加了用户信任开关，现成技能包里的该字段默认不生效，需在设置页逐 skill 勾选。这是有意的安全取舍。
- **粒度**：权限只到工具名，没有 `Bash(git add *)` 这类参数级规则；`mcp__*` 通配一律拒绝。
- **软拦截消耗步骤**：按需加载的 skill 越权调用会回灌错误文本，模型可能重试。
- **脚本无沙箱**：解释器固定、参数不经 shell 只收窄注入面；脚本内部可访问用户权限所及的任何文件并改写 SKILL.md（仅有哈希告警）。审批是唯一闸门。
- **提示注入面不变**：SKILL.md 正文等同系统提示词；`edit_file` 对 `.free-code-monkey/` 的写保护仍生效。
- **未做**：真线程端到端的脚本执行用例（覆盖到 tools 层与假模型循环）、网络盘热更新的兜底轮询。

> 说明：本文件是三期 skill 权限与脚本执行的变更说明；二期改动见 `SKILLS_PHASE2_CHANGES.md`。
