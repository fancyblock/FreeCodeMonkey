# FreeCodeMonkey

#### 介绍

一个跑在本机的编程智能体：能读懂你的项目、改代码、跑命令，并把过程实时显示出来。
支持多家 LLM，没有额外订阅限制。写文件和执行命令**逐次征得你同意**。

#### 工作方式

```
用户任务 ──▶ 模型推理 ──▶ 工具调用 ──┬─ 只读 ──▶ 直接执行
                                    └─ 写/执行 ──▶ 输入区确认 ──▶ 执行
                                            ▲              │
                                            └── 结果回灌 ───┘
                                                   │
                                          无工具调用 ──▶ 最终回答
```

- ReAct 循环，单轮最多 300 步；同一操作连续失败两次，提示词要求模型换思路。
- **Plan / Build**：输入框左侧可切换模式，Plan 只暴露只读工具（读文件、列目录、搜代码），先出修改计划；Build 才能改文件、跑命令。
- **推理强度**：模式右边可选 默认 / 低 / 中 / 高，选非默认值时以 `reasoning_effort` 传给模型。
  档位由模型能力表决定（langchain 内置的 models.dev 数据）：模型没声明支持时置灰并说明原因，
  发送时一律按默认；Ollama 没有这个概念，整个选项不显示；「默认」不传任何参数。
- **上下文占用条**：发送按钮左侧实时显示本次请求的估算 token 占模型上下文窗口的比例，≥60% 变橙、≥85% 变红。
- **token 用量**：进度条左边显示这一轮模型的输入 / 输出 token（`↑ 12.3k ↓ 1.8k`），
  悬停看本轮明细与会话累计；换会话时跟着换成那一轮的。数值取 provider 回报的用量，
  模型不回报时按字符估算并加 `≈`。累计随会话存盘，关掉程序再打开还在。
- **MCP 工具**：在「编辑 → 设置 → MCP Server」里配置 MCP server（stdio 或
  Streamable HTTP），它提供的工具会以 `mcp__<server>__<tool>` 的名字交给模型，
  调用同样要你确认。Plan 模式不暴露 MCP 工具；完全信任的 server 可以关掉逐次确认。
- **Skills**：把 `SKILL.md` 技能包放进工作区 `.free-code-monkey/skills/` 或用户级目录。
  启动时只把「名称 + 一句话描述」交给模型；模型判断任务匹配时才用 `use_skill` 读取完整指令，
  需要规范文档再用 `read_skill_file` 读附属文件。要强制使用某个技能，也可在输入框的
  「Skills (N)」菜单里勾选，正文随本轮任务直接生效；勾选在会话内持续有效。
  主窗口最右侧的可滚动 Skills 栏列出两层目录里的全部技能包，勾选控制**该 skill 在本会话
  是否可用**（默认全选，取消后连工具表都不再出现）；「编辑 → Skills 面板」可隐藏这一栏。
  在「编辑 → 设置 → Skills」启停、预览、重新扫描，开启关键词自动预选，并可对单个
  skill 授权 `allowed-tools` 预豁免审批；技能包 `scripts/` 下的脚本可由
  `run_skill_script` 执行，每次都需单独确认。
- **规则（Rules，项目级 + 全局）**：在工作区 `.free-code-monkey/rules/` 下放独立的 `*.md` 文件
  （与 `sessions.json` 分开）是项目级规则，每条规则一份，文件名就是规则名，正文可选带
  `description` 的 frontmatter；用户级应用数据目录的 `rules/` 下放的是**全局规则**，对所有
  工作区生效。同名时项目级覆盖全局。启用的规则在每轮任务开始时注入 system prompt
  （先「项目规则」、后「全局规则」，Plan 与 Build 都生效），不占工具表、不进会话历史。
  在「编辑 → 设置 → 规则」里管理：顶部「范围」切换项目级 / 全局，列表勾选启用 / 停用，
  「新建 / 保存 / 删除」直接读写规则文件，修改后下一轮任务生效。
- 每次工具调用都以步骤行形式出现在对话区，你能看清它在做什么。
- **本轮文件修改**：这一轮改过文件（`edit_file` 写入、或 `run_command` 生成/删除的），
  结束时会在对话最后列出清单：新建 / 修改 / 删除的路径与行数变化。整轮没动过文件就不显示。
- **多会话**：左侧「会话」列表保存当前工作区的所有会话，双击切换到某一轮；切换时对话区、
  提示词列表和 agent 的记忆一起换成那一轮的。输入框左下「新建会话」开一段新对话，
  旧的留在列表里随时切回；右键某一项可以删除（会先确认）。会话会存到本地，
  关掉程序再打开还在。
- **会话跟随工作区**：每个工作区有自己的会话列表与提示词，各存在自己目录下的
  `.free-code-monkey/sessions.json` 里；切换工作区时，会话列表、提示词列表和对话区
  会一起换成目标工作区的。新工作区从一轮空白会话开始，切回来时原来的记录还在。
  右键会话可以「移动到其他工作区」，两边的文件会一起更新。
- **任务队列**：对话区右侧（Skills 栏左边）是任务队列栏，排着待发送到本会话的任务。
  列表跟着会话走，和会话存在同一份 `sessions.json` 里；点最上方的「启用队列」按钮后，本会话
  一空闲就自动发送队首任务并把它移出列表，直到队列空、出错或你点「停止」。同一个按钮在启用后
  变成红色的「暂停队列」，点一下即停。新增、删除、
  编辑只在队列暂停时可用：底部输入框加任务，双击条目改描述，右键删除；「清空队列」一次
  删掉全部（会先弹确认框，默认按钮是「取消」）。每条任务在
  加入时记下当时的模式、推理强度与权限档位作为快照，之后改输入框不影响已排队的任务——
  否则加了任务再把权限切到「完全访问」，队列就会一路无人审核地跑下去。启用期间输入框
  整体置灰，手动发送让位给队列；出错或停止会自动暂停（状态栏写明还剩几个），重新点
  「启用队列」即从队首继续。启用状态不跨启动继承，重开程序一律是暂停。
- **进行中标记**：正在跑任务的那一轮会在列表里加粗并在左侧亮一个蓝点。
- **导出会话**：会话列表下方两个按钮，「导出当前会话」存成一个 md，
  「导出全部会话」把当前工作区里所有有内容的会话按时间顺序合成一份 md。导出内容包含
  问答、agent 的执行步骤与工具输出。
- 左侧「提示词」列表按顺序记录当前会话的每条提示词，点击即可跳回对话区对应位置并高亮。
- 左侧文件树只读：目录展开时才读盘，双击文件看带行号的内容。它不做改名或删除，
  写操作仍然只走 agent 的审批通道；agent 改过文件的任务结束后，树会自动刷新。
- 随时可以点「停止」，在两个步骤之间生效。
- 声音与任务栏提醒：任务跑完播 `sound/mission_complete_strong_2s.mp3`，需要你确认时
  播 `sound/question_confirmation_strong_1_5s.mp3`；窗口不在前台时任务栏按钮会一直闪，
  直到切回窗口（Windows），任务出错中断同样会闪——不用一直盯着屏幕等。

#### 软件架构

基于 PyQt6 + LangChain 的分层架构，界面与业务逻辑解耦：

```
main.py                          应用入口
app/
├── constants.py                 全局常量
├── config/settings.py           QSettings 持久化配置（含工作区路径）
├── i18n.py                      字符串表：tr(key, *args) 取文案并格式化模板
├── strings/zh-CN.json          界面 / 提示文案表（键 = 模块.作用域.序号）
├── i18n.py                      字符串表：tr(key, *args) 取文案并格式化模板
├── strings/zh-CN.json          界面 / 提示文案表（键 = 模块.作用域.序号）
├── core/                        LLM Provider 管理（与 agent 无关）
│   ├── provider_types.py        类型元数据 + LangChain 模型工厂
│   ├── provider_config.py       配置模型 + JSON 编解码
│   ├── provider_models.py       按端点拉取可用模型列表（/v1/models、/api/tags）
│   └── provider_manager.py      增删查、持久化、连接验证、模型列表
├── mcp/                         ★ MCP 客户端（stdio / Streamable HTTP）
│   ├── config.py                server 配置 + JSON 编解码
│   ├── bridge.py                异步循环线程 + 常驻协程：把异步 SDK 桥成同步调用
│   ├── client.py                连接管理、工具清单、同步 call_tool
│   └── tools.py                 MCP 工具 → agent Tool（命名、审批、结果前缀）
├── skills/                      ★ SKILL.md 技能包（与界面无关）
│   ├── loader.py                frontmatter 解析、双层发现、受限资源读取
│   ├── catalog.py               清单 + 用户显式选中正文的 system 段落
│   ├── matcher.py               关键词自动预选（triggers + 描述兜底）
│   ├── permissions.py           allowed/disallowed-tools 裁决与交集规则
│   ├── scripts.py               脚本发现、固定解释器映射与受限执行
│   ├── tools.py                 use_skill / read_skill_file / run_skill_script
│   └── registry.py              双层合并、同名覆盖、禁用、会话级可用过滤与预选
├── rules/                       ★ 规则（项目级 + 全局，与界面无关）
│   ├── loader.py                规则目录约定、名称校验、frontmatter / 正文解析与上限
│   ├── store.py                 新建 / 保存 / 删除规则文件（校验后写入规则目录）
│   └── registry.py              双层扫描、同名覆盖、停用过滤与「项目规则 / 全局规则」段落
├── agent/                       ★ 编程智能体（不依赖 Qt，可无界面运行）
│   ├── events.py                事件定义（步骤/工具/结果/结束）
│   ├── approval.py              审批协议 + 测试用放行/拒绝通道
│   ├── changes.py               一轮任务的文件改动（快照差异 + edit_file 行数）
│   ├── usage.py                 读取模型回报的 token 用量，缺省时按字符估算
│   ├── tools.py                 8 个内置工具与工作区路径约束（含应用数据目录写保护）
│   ├── syntax.py                tree-sitter 解析：outline/read_symbol/syntax_check
│   ├── prompts.py               系统提示词（行为纪律 + Skills 使用约定）
│   └── runtime.py               ReAct 循环（清单/正文注入 + 不可压缩指令 + 权限裁决）
├── workers/task_worker.py       通用异步任务封装（QThread）
└── ui/
    ├── main_window.py           装配：工作区 + Provider + 事件渲染
    ├── agent_bridge.py          跨线程审批通道（工作线程 ↔ 界面线程）
    ├── skills_watcher.py        Skills 目录监听：防抖、重挂路径、切换工作区
    ├── rules_watcher.py         规则目录监听（项目级 + 全局）：扁平 *.md 文件，防抖与重挂路径
    ├── theme.py                 ★ 样式层：语义色令牌 + 字体 + 全局 QSS
    ├── icons.py                 内联 SVG 图标（颜色跟随令牌，无需资源文件）
    ├── branding.py              应用图标（窗口 / 任务栏）
    ├── assets/                  app_icon.ico（多尺寸）与 app_icon.png
    ├── sessions.py              ★ 会话模型；按工作区存放（含旧数据迁移与回退）
    ├── sound.py                 界面提示音：任务完成 / 需要确认（QMediaPlayer）
    ├── attention.py             任务栏闪烁：完成 / 待确认 / 出错时招手（FlashWindowEx）
    ├── export.py                会话导出为 Markdown
    ├── widgets/                 对话视图（含步骤流）、文件树、会话列表、提示词列表、
    │                            输入区（确认卡 + Skills 多选菜单）、
    │                            顶栏 MCP 开关下拉、任务队列栏、右侧 Skills 会话勾选栏（QScrollArea）
    └── dialogs/                 Provider / MCP / Skills / 规则 设置页、文件预览
```

#### 文本与字符串表

界面、报错、导出文档以及给模型的提示词都不再写死在代码里，统一放在 `app/strings/zh-CN.json`，由 `app/i18n.py` 的 `tr()` 按 key 读取。
key 的格式是「模块路径.类/函数.序号」（如 `ui.main_window.MainWindow._build_ui.12`）；带占位符的模板用 `{0}`、`{1}`，传给 `tr(key, *args)` 的参数按位置填充，不传参数时原样返回模板（供调用方后续自己 `.format`）。

改文案只需编辑这份 JSON；新增语言时复制一份同名 JSON（如 `en-US.json`），并用环境变量 `FREECODEMONKEY_LOCALE` 指定语言标识即可，找不到对应表会回落到 `zh-CN`。`tests/test_i18n.py` 会守卫「源码引用的 key 都存在」和「代码里没有残留中文硬编码」。

#### 文本与字符串表

界面、报错、导出文档以及给模型的提示词都不再写死在代码里，统一放在 `app/strings/zh-CN.json`，由 `app/i18n.py` 的 `tr()` 按 key 读取。
key 的格式是「模块路径.类/函数.序号」（如 `ui.main_window.MainWindow._build_ui.12`）；带占位符的模板用 `{0}`、`{1}`，传给 `tr(key, *args)` 的参数按位置填充，不传参数时原样返回模板（供调用方后续自己 `.format`）。

改文案只需编辑这份 JSON；新增语言时复制一份同名 JSON（如 `en-US.json`），并用环境变量 `FREECODEMONKEY_LOCALE` 指定语言标识即可，找不到对应表会回落到 `zh-CN`。`tests/test_i18n.py` 会守卫「源码引用的 key 都存在」和「代码里没有残留中文硬编码」。

#### 界面与主题

配色、圆角、字号都以语义令牌的形式集中在 `app/ui/theme.py`，在 `main.py` 里
一次性应用（Fusion 风格 + `QFont` 中文字体回退链 + 一份全局样式表）。界面代码
只负责用 `palette()` 取色和给控件打语义属性（`role="section"`、`state="danger"`、
`level="warn"` 等），**不写控件级样式**——QSS 会向子控件继承，散着写很难保持一致。

对话区是 `QTextBrowser` + 富文本，受引擎能力限制（不支持圆角、阴影、左/单独边框），
所以用户消息用「两格表格」做出浅底 + 左侧强调条；分隔线用 1px 字号空段落而不是
`<hr>`（`<hr>` 会画成带上下边框的空 frame，出现两条线）。

要加暗色主题，只需在 `theme.py` 里补一个 `Palette` 实例并调用 `apply_theme(app, 新色板)`；
注意已渲染进对话区的 HTML 不会自动变色，需要按记录重放。

#### 应用图标

窗口与任务栏图标由 `app/ui/assets/app_icon.ico` 提供，在 `main.py` 里用
`app.setWindowIcon(...)` 挂在应用级，窗口和对话框都自动继承。ICO 内包含
16/20/24/32/40/48/64/128/256 九种尺寸，Windows 会按当前缩放比例挑选，
不需要运行时缩放。

仓库根目录的 `icon.png` 是图标源图。当前这份 `assets/` 由它处理后得到：
去掉了右下角的生成水印，并按拟合出的圆角半径重建了该处轮廓。以后要换图标，
替换源图后重新导出这两种文件即可。将来用 PyInstaller 打包时，把
`app/ui/assets/app_icon.ico` 传给 `--icon` 就能让 exe 也用同一个图标。

关键边界：`app/agent` 里没有一行 Qt 代码。循环只依赖两个注入项——事件回调与审批通道。
界面负责把事件画出来、把审批弹出来，其余都在 agent 侧，因此可以脱离 GUI 直接测试。

#### 可用工具

| 工具 | 作用 | 需要审批 |
|------|------|----------|
| `read_file` | 读文本文件，带行号，单次最多 400 行，支持分段 | 否 |
| `list_dir` | 列目录结构，最多 3 层，自动跳过 `.git`、`.venv`、`node_modules` 等 | 否 |
| `grep` | 正则搜索文件内容，支持 `glob` 过滤与上下文行 | 否 |
| `edit_file` | 精确字符串替换，`old_string` 必须唯一 | **是** |
| `run_command` | 在工作区根目录执行 shell 命令（Windows 为 cmd） | **是** |
| `outline` | 用语法树列出类 / 函数骨架与行号，可按名称过滤，适合先看结构 | 否 |
| `read_symbol` | 按符号名（支持 `Class.method`）读取整段源码，带行号 | 否 |
| `syntax_check` | 语法检查，报告 `ERROR` / `MISSING` 节点的行号与源码片段 | 否 |

`edit_file` 兼做新建：文件不存在且 `old_string` 传空串时，按 `new_string` 创建文件。

后三个工具基于 tree-sitter，**只解析 Python**，属于语法级信息：没有类型推导，
也没有跨文件引用索引。结果是结构化行号，不会把整份文件塞进上下文。

有可用 skill 时还会注入 `use_skill` 与 `read_skill_file` 两个只读工具（免审批，
Plan 模式同样可用）；技能包带 `scripts/` 时额外注册 `run_skill_script`（需审批，
Plan 模式不可见）。详见下节。

#### MCP 工具

在「编辑 → 设置 → MCP Server」里添加 server，支持两种传输：

| 传输 | 需要填 | 适用场景 |
|---|---|---|
| stdio | 启动命令（`npx` / `uvx` / `python`）、每行一个参数，按需补环境变量与工作目录 | 本机子进程，覆盖绝大多数现成 server |
| Streamable HTTP | 端点地址，如 `http://127.0.0.1:8000/mcp` | 内网或自建的**无鉴权**端点 |

表单会按传输方式切换字段：选 HTTP 时命令、参数、环境变量、工作目录整组隐藏，
只剩名称与地址。HTTP 分支不发送自定义请求头，也不处理 OAuth 授权流程，因此需要
Bearer token 的托管服务暂不支持。点「测试连接」会真的连一次、读一次工具清单；
失败时错误会被展开成可读原因（`Not Found`、`ConnectError`），而不是 SDK 抛出的
一句 `unhandled errors in a TaskGroup`。

配好之后不必每次都进设置：顶栏「工作区」右边的 `MCP` 下拉会列出所有 server 与实时
状态（`3 个工具` / `未连接` / `连接失败` / `已禁用`），勾选框直接开关单个 server，
关掉的不连接、也不向模型提供工具；末项「配置 MCP Server…」直接跳到设置里的这一页。
开关只改配置并触发一次重连，任务正在执行时会挂起，等这一轮结束后再按新配置重连。

已连接 server 的工具以 `mcp__<server>__<tool>` 的形式交给模型：

- `<server>` 是设置里起的名字（清洗成合法标识符），整体超长会截断到 64 字符
  （OpenAI 对工具名的硬限制）；
- 默认每次调用都要确认，审批卡显示 `MCP:<server> · 参数`；
- 关掉「逐次确认」后该 server 的工具直接执行——MCP server 不受工作区路径限制，
  只对完全信任的 server 开启；
- Plan 模式一律不注入 MCP 工具：协议里的 `readOnlyHint` 只是提示，规范明确要求
  客户端不得据此做安全决策；
- 调用超时（默认 120 秒）或连接断开后，该 server 会被标记失效并提示重新连接，
  不会反复往一个死掉的连接里投任务；
- 工具清单在连接时读一次，server 运行中新增的工具要重连才可见。

#### Skills

采用 Claude Code / WorkBuddy 生态的 `SKILL.md` 目录格式，可直接复用现成的技能包：

```
<skill 目录>/<name>/
├── SKILL.md            # 必需：YAML frontmatter + Markdown 正文
├── references/         # 可选：按需读取的规范、模板等文本文件
└── scripts/            # 可选：可执行脚本（.py/.cmd/.bat/.ps1）
```

```markdown
---
name: code-review
description: 提交前的代码审查清单，涉及改动评审时使用
triggers: [代码审查, review]
allowed-tools:
  - edit_file
  - run_command
disallowed-tools:
  - grep
---

## 步骤
1. 先读 references/checklist.md
2. 逐项检查改动并给出结论
```

frontmatter 必需 `name`（小写字母/数字/连字符，且必须与目录名一致）与 `description`；
可选 `triggers`（供关键词自动预选）、`allowed-tools`、`disallowed-tools`（见下）。
解析器是零依赖的受限实现，只认标量、单行 `[a, b]` 与多行 `- item` 列表，
不执行任何代码；嵌套映射、锚点等复杂 YAML 仍不支持。带参数权限规则
（如官方的 `Bash(git add *)`）本项目没有等价物，会被丢弃，只保留工具名粒度。
解析失败的目录不会拖垮其它 skill，设置页会列出具体原因。

**两层目录**：工作区级 `<工作区>/.free-code-monkey/skills/` 与用户级
`%APPDATA%/FreeCodeMonkey/FreeCodeMonkey/skills/`（由「打开用户级目录」按钮创建）。
同名时工作区级覆盖用户级。工作区级与会话文件同处应用数据目录，该目录被 `.gitignore`
与 `SKIP_DIRS` 排除，因此 skill 不随 git 共享，`list_dir` / `grep` / 文件树 / 本轮改动清单
都看不到它——技能内容请到「编辑 → 设置 → Skills」页预览。

**右侧面板：本会话可用**

主窗口最右侧是可滚动的 Skills 勾选栏（它的左边紧邻任务队列栏），按「工作区 / 用户级」
分组列出全部技能包，
包括设置页停用的（这类项置灰、不可勾）。默认全部勾选，勾选表示**该 skill 在当前
会话可用**；取消后它既不进 system 清单，也不会出现在 `use_skill`、
`read_skill_file` 与 `run_skill_script` 的工具表里，模型无法再把它加载回来。
选择按会话保存在内存里：切回某一轮会恢复它自己的选择；新建会话、切换工作区或
「清空对话」都回到全部可用。它不写配置、不影响其它会话，也不是启用/停用开关。

三处状态各管一件事，互不覆盖：

| 位置 | 管什么 | 生效范围 |
|---|---|---|
| 右侧 Skills 面板 | 本会话能不能用这个 skill | 本会话（内存，不落盘） |
| 输入框「Skills (N)」菜单 | 本轮要不要强制注入正文 | 本轮（会话内持续勾选） |
| 「编辑 → 设置 → Skills」 | 全局启用/停用、`allowed-tools` 信任授权 | 持久写入 QSettings |

输入框菜单只列本会话可用的 skill；任务执行中面板勾选框置灰（本轮工具表已绑定），
改动从下一轮生效。分隔条可拖宽拖窄，「编辑 → Skills 面板」可以直接隐藏这一栏。

**三种触发方式**

1. **模型按需加载**（默认）：系统提示词只放清单（名称 + 一句话描述）→ 模型判断匹配时调
   `use_skill(name)` 取回正文与附属文件清单 → 需要时用 `read_skill_file(skill, path)`
   读取具体文件。两个工具只读、免审批，Plan 模式也能用；路径按 skill 根目录 resolve
   后校验，拒绝 `..`、绝对路径与符号链接逃逸，只放行文本类文件。
2. **用户显式选择**：输入框的「Skills (N)」按钮是多选菜单，勾选后正文作为 system
   prompt 追加段落**直接注入本轮**，不再依赖模型判断。它不进会话历史、不占
   `use_skill` 配额、不参与压缩；已加载的名字从清单里移除，`use_skill` 对它们只回
   一句提示。勾选在会话内持续有效，新建/切换会话或换工作区时清空。显式加载不产生
   工具步骤行，对话区会补一条系统行确认生效。
3. **关键词自动预选**（默认关）：在设置页开启后，仅当你一个 skill 都没手动勾选时，
   按 `triggers` / 描述片段匹配任务文本，最多预选 2 个并写回菜单；命中会在对话区
   标注来源，可取消后重新发送。**不会静默注入**正文。

**工具权限（`allowed-tools` / `disallowed-tools`）**

语义按生态惯例：`allowed-tools` 是**本轮预授权免审批**，不是工具白名单。它只有在
「编辑 → 设置 → Skills」里对该 skill 勾选「信任 allowed-tools」后才生效（持久的
用户信任开关，默认全部关闭）；免审批效果每次提交任务重新计算、不写进会话、不跨轮
保留。`disallowed-tools` 才是真正的收紧，命中的工具本轮不可用，**deny 优先于 allow**。
多个激活 skill 时 deny 取并集、allow 取交集（都取更保守的一侧）；未授权或没声明
`allowed-tools` 的 skill 不参与交集，避免把整轮锁死。`use_skill` / `read_skill_file`
受保护、不能被禁用；MCP 工具与 `run_skill_script` 一律不豁免审批；Plan 模式的只读
边界不受任何字段影响。没有权限字段时，提示词与工具表与二期逐字一致。

强制分两层：显式选择/预选的 skill 在提交时按 `disallowed-tools` **裁剪工具 schema**
（模型看不到被禁工具）；模型自行 `use_skill` 加载的 skill 因 schema 已绑定，改由
runtime 在 Plan 检查之后、审批之前**运行时拦截**，越权调用返回可读错误且不弹确认卡。
`mcp__<server>__*` 这种按 server 的通配可用，`mcp__*` 一律拒绝。

**脚本执行（`scripts/`）**

技能包带可执行脚本时会注册 `run_skill_script(skill, path, args, timeout)`：只接受
`use_skill` 列出的 `scripts/` 下相对路径，按 skill 根 resolve 后校验越界；解释器固定
映射（`.py` → 当前 Python，`.cmd/.bat` → `cmd /c`，`.ps1` → `powershell -File`），
命令与参数用数组传递、**不经 shell 拼接**，参数拒绝 shell 元字符；cwd 是工作区根，
超时 60 秒（上限 600），输出按 12000 字符截断。每次执行都要确认，确认卡显示脚本
**绝对路径、来源 skill、参数与源码预览**，「本任务内不再询问」在界面与跨线程审批
通道两层都被禁用。执行前后比对 SKILL.md 哈希，脚本改写自身指令时会给出醒目告警。

> 脚本没有沙箱：用户级 skill 的脚本位于工作区之外，能读写你用户权限所及的任何文件，
> 也可能改写 SKILL.md。**审批确认是唯一闸门**，只放你信任的技能包。

| 限额 | 值 |
|---|---|
| 清单 | 50 项 / 8000 字符，单条描述 200 字符 |
| 单篇正文 | 20k 字符（超出截断并提示） |
| `use_skill` 单轮激活 | 3 篇 |
| 用户显式选择 | 3 篇 / 合计 30k 字符（system 段不可压缩，必须封顶） |
| 关键词自动预选 | 最多 2 个 |
| 单个资源 | 512KB / 20k 字符 |
| 可执行脚本 | 每 skill 20 个 / 单文件 512KB / 参数 20 项 × 512 字符 |
| 审批卡源码预览 | 4000 字符 |

技能正文与其资源在上下文压缩中被标记为**不可压缩**：长任务里普通工具输出会被
按预算替换成占位符，技能指令则始终保留，避免执行到一半「忘了」规范。同理，这两个
工具的结果也不走 `Workspace` 的 12000 字符统一截断（否则中段会被永久切掉），
改由上表的长度限额负责。显式选择的正文在 system prompt 里，同样不参与压缩，
且计入上下文进度条的基线。

在「编辑 → 设置 → Skills」可以勾选启停、只读预览正文（含 `triggers`、`allowed-tools`、
`disallowed-tools` 与脚本清单）、重新扫描、打开两个目录、开启关键词自动预选，以及
对声明了 `allowed-tools` 的 skill 单独勾选信任授权。启用状态存 `skills/disabled_json`，
自动匹配开关存 `skills/auto_match_enabled`，授权状态存 `skills/granted_json`（按
`skill_id`）。授权是持久开关，免审批效果仍只在每轮任务内计算。
两层目录由 `QFileSystemWatcher` 监听（约 400ms 防抖）：新增/删除技能包或改
`SKILL.md` 会自动重扫并同步右侧面板、输入框选择器与设置页；任务运行中的重扫
只影响下一轮，本轮工具表是提交时的快照。工作区切换会重挂监听路径、重扫工作区级
目录，并把会话级的取消选择复位为全部可用。

> SKILL.md 正文等同系统提示词，只放你信任的技能包；脚本执行与 `allowed-tools`
> 预授权都建立在这份信任之上。skill 永远不能越过 Plan 只读，也不能为 MCP 工具或
> 自身脚本免除审批。

#### 安全边界

- **路径限制**：所有路径解析后必须落在工作区内，越界直接返回错误文本，不会执行。
- **Plan 模式只读**：Plan 只注册读类工具，写文件与执行命令在模型侧不可见；runtime 另有一道拦截，模型强行调用也会被拒绝且不触发审批。
- **上下文预算**：按模型上下文窗口的 70% 估算 token（全局缺省 256k 窗口 → 约 179k tokens；按类型默认 128k 则约 90k，按 CJK / 代码混合估算），超出时从最旧的工具输出开始替换成占位提示（模型可重新调用工具取回），不删除消息，避免工具调用链失配。预算随「上下文窗口」设置联动，`AgentRuntime(context_budget=..., context_char_ceiling=...)` 可显式覆盖。
- **字符兜底**：token 估算对 base64、压缩过的 JS、非 CJK 非拉丁文字会低估，因此再按「预算 token × 2」设一道字符硬上限（全局缺省 358k 字符），超了就按同样顺序裁剪，防止估算失误把窗口撑爆。
- **审批**：写文件、执行命令与 skill 脚本每次都要确认——确认卡直接出现在输入框上方，不打断视野；默认焦点在「拒绝」上，Esc 也按拒绝处理；勾选「本任务内不再询问」后同类放行。唯一的例外是用户在设置页按 skill 授权过的 `allowed-tools`，其预授权只在本轮生效；skill 脚本与 MCP 工具不提供「不再询问」。
- **MCP 工具默认需审批**：MCP server 是外部进程，能力不受工作区路径沙箱约束，
  能读写哪里由它自己决定。默认每次调用都要确认，只有显式关掉「逐次确认」才自动执行。
- **拒绝可反馈**：拒绝结果会作为工具消息回灌，模型知道被拒并会换方案，而不是假装成功。
- **输出截断**：工具返回最长 12000 字符，grep 最多 80 行，避免撑爆上下文。
- **超时**：命令默认 60 秒、上限 600 秒，超时强制终止。
- **Skill 加载只读、执行另算**：`use_skill` / `read_skill_file` 免审批，资源路径按 skill 根
  目录 resolve 后校验越界，只放行文本类文件；`edit_file` 拒绝写 `.free-code-monkey/`，
  避免模型改写自己的 skill 与项目规则（提示词自修改）且改动不进清单。`run_skill_script` 是唯一新增
  执行面：路径限 `scripts/`、参数数组不经 shell、每次单独审批、禁用「不再询问」，执行
  前后校验 SKILL.md 哈希并告警。`run_command` 仍能写该目录，由审批确认兜住。
- **Skill 权限只收紧不放宽边界**：`disallowed-tools` 在提交时裁剪 schema、在运行时拦截
  越权调用（位置在 Plan 检查之后、审批之前）；`allowed-tools` 只对本轮已授权 skill 的
  指定工具免审批，MCP 工具、`run_skill_script` 与 Plan 模式一律不受影响。
- **不可压缩内容有预算代价**：技能正文与资源不参与 `compact_messages` 的裁剪，
  占用固定预算，因此设了清单、正文、激活数与资源大小四道上表所列限额。

没有沙箱：`run_command` 的能力等同于你在终端里的权限。审批确认是唯一的闸门。

#### 支持的 Provider 类型

| 类型 | 适用对象 | 必填项 |
|------|----------|--------|
| OpenAI 兼容接口 | OpenAI、DeepSeek、通义、智谱、Moonshot 等 | API Key、模型；Base URL 可选 |
| Anthropic | Claude 系列 | API Key、模型 |
| Ollama | 本地部署模型 | 模型；服务地址默认 localhost:11434 |

每种类型的表单都有可选的「上下文窗口（tokens）」字段，用于计算进度条百分比；留空时按类型默认值（128k / 200k / 32k），未配置 provider 时按全局缺省 256k。

**自动获取模型列表**：填好 Base URL（或 Ollama 服务地址）与 API Key 后，点模型字段右侧的
「获取模型」，程序在后台线程按类型请求端点并把结果以下拉菜单列出，选中即填入模型字段。
OpenAI 兼容类型按 `/v1/models` → `/models` 顺序尝试（地址已带版本号时只拼一次），
Ollama 走 `/api/tags`，Anthropic 走 `/v1/models`；8 秒超时，401/404/响应格式异常都显示为
可直接读懂的失败原因，不影响已有配置。

扩展新类型：在 `provider_types.py` 的 `PROVIDER_TYPES` 中登记字段元数据与模型工厂，
设置对话框会自动生成对应表单，无需改动 UI 代码。

配置以 JSON 存于 QSettings（API Key 明文保存在本机当前用户配置下），支持多条并存。

> 工具调用依赖模型的 function calling 能力。不支持 `bind_tools` 的模型会直接报错并提示。

#### 使用说明

```bash
# 首次运行：创建虚拟环境并安装依赖
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt

# 日常使用（Windows）：双击 run_silent.vbs，用 pythonw 启动，没有命令行窗口
# 调试用：python.exe 启动会保留控制台，traceback 直接打在窗口里
.venv\Scripts\python.exe main.py
```

**为什么有两个启动入口**：`python.exe` 是控制台程序，直接跑一定带一个黑框；
`run_silent.vbs` 用 `pythonw.exe`（窗口化解释器）起 `main.py`，全程没有窗口。
无控制台时 `sys.stdout` 是 `None`，所以 `app/runtime.py` 里做了三件事：把标准流
重定向到 `.free-code-monkey/logs/app.log`、装 excepthook（崩溃写日志并弹窗，
而不是无声退出）、给所有子进程补 `CREATE_NO_WINDOW`（否则 agent 执行的命令、
MCP stdio server、skill 脚本会各自闪一个黑框）。退出码非 0 时 `run_silent.vbs`
自己也会弹窗提示。

要发给不装 Python 的人，用 PyInstaller 打成窗口化 exe（`--windowed` 就是
「不要命令行窗口」的打包开关，参数细节都在 `build_exe.py` 里）：

```bash
.venv\Scripts\python.exe -m pip install pyinstaller
.venv\Scripts\python.exe build_exe.py            # 目录模式：dist\FreeCodeMonkey\，启动 1-2 秒
.venv\Scripts\python.exe build_exe.py --onefile  # 单文件：dist\FreeCodeMonkey.exe，启动要解包
```

默认目录模式的启动速度明显更好，分发时把 `dist\FreeCodeMonkey\` 整个目录压成 zip
即可。`--onefile` 出来的单文件方便传，但每次启动都要把上百 MB 解包到 temp，首屏会
慢几秒。两种模式下崩溃日志都在 `%LOCALAPPDATA%\FreeCodeMonkey\logs\app.log`
（冻结后 `__file__` 指向临时解包目录，所以日志没放在程序旁边）。

1. 进入「编辑 → 设置」，点「添加」创建 Provider，选类型、填表单，可先「测试连接」再保存。
2. 顶部「使用模型」切换配置；「工作区」下拉框切换用过的目录，选「选择目录…」指定 agent 可以操作的项目根目录；最右边的 `MCP` 下拉随时查看连接状态并开关单个 server。
3. 在下方描述任务，`Ctrl+Enter` 发送。先选 **Plan** 让它只读分析并给出修改计划，确认后再切到 **Build** 让它动手；agent 会先探索再动手，危险操作会在输入框上方等你确认。
4. 想换个话题就点「新建会话」；左侧「会话」列表双击切回任意一轮，对话区和提示词会一起换。
   「编辑 → 清空对话」只清掉当前这一轮的内容，会话本身还留在列表里。
5. 顶部切换工作区时，会话列表、提示词列表和对话区会一起换成那个目录自己的记录；
   各工作区的会话互不混杂。
6. 要用 MCP server：进「编辑 → 设置 → MCP Server」添加。stdio 填名称、启动命令、
   每行一个参数；HTTP 只需名称与端点地址。点「测试连接」确认能读到工具，再点「完成」。
   主窗口会在后台连接，状态栏会报连上几个服务、共多少工具。
7. 要用 skill：进「编辑 → 设置 → Skills」，点「打开工作区目录」或「打开用户级目录」，
   把技能包（含 `SKILL.md`）放进对应的 `skills/` 文件夹。目录现在会自动监听，
   放进去后列表自己刷新；也可手动点「重新扫描」。勾选框控制启用，设置页右侧可预览
   正文，状态栏会报当前可用数量。
   主窗口最右侧的 Skills 栏按会话勾选：默认全部可用，取消某项后它这一会话都不再
   出现；切回别的会话会恢复那一轮自己的选择。
   默认由模型按需加载；要强制使用，在输入框点「Skills」按钮勾选后发送即可
   （会话内持续生效）。想让程序按 `triggers` 自动预选，在设置页打开
   「按关键词自动预选 skill」——它只做可取消的预选，不会悄悄注入正文。
   技能包带 `scripts/` 且声明了 `allowed-tools` 时，预览里能看到脚本清单与权限字段；
   只有在该页勾选「信任 allowed-tools」后，声明的工具本轮才可免审批（默认全部关闭），
   脚本执行则始终逐次确认。

会话跟着工作区走：每个工作区目录下有一个 `.free-code-monkey/sessions.json`，
只装这个目录的会话。把项目目录拷走、备份或换台机器，记录就一起带过去了；
反过来，删掉项目目录也会连带删掉它的会话。

- agent 看不到这个目录：文件树不显示，`list_dir` / `grep` 也搜不到它，
  本轮改动清单同样不计入里面写盘的会话文件。
- 工作区不可写时（只读盘、权限不足、网络盘掉线）自动退回应用数据目录下的
  `workspaces/<目录名-哈希>/sessions.json`，状态栏会提示一次。
- 旧版本把所有工作区存在
  `%APPDATA%\FreeCodeMonkey\FreeCodeMonkey\sessions.json` 里。首次打开某个工作区时，
  程序会把属于它的会话认领过来，**旧文件只读不动**，留作备份；
  改判结论记在旁边的 `legacy_claims.json` 里，避免同一轮会话被多个工作区重复认领。

#### 测试

```bash
.venv\Scripts\python.exe tests\test_agent_loop.py    # 循环与工具，用假模型，不需要 API Key
.venv\Scripts\python.exe tests\test_codeintel.py     # 语法工具：结构、符号、语法检查
.venv\Scripts\python.exe tests\test_model_list.py    # 模型列表：URL 拼装、解析、错误映射与设置页按钮
.venv\Scripts\python.exe tests\test_ui_smoke.py      # 界面装配，offscreen，不需要显示器
.venv\Scripts\python.exe tests\test_ui_run.py        # 端到端：线程 → 审批 → 回灌 → 渲染
.venv\Scripts\python.exe tests\test_file_tree.py     # 文件树懒加载与预览弹窗
.venv\Scripts\python.exe tests\test_changes.py       # 本轮文件改动：快照差异、清单展示与导出
.venv\Scripts\python.exe tests\test_usage.py         # token 用量：读取、累加、标签与会话存盘
.venv\Scripts\python.exe tests\test_attention.py     # 任务栏闪烁：何时闪、何时不闪
.venv\Scripts\python.exe tests\test_mcp_client.py    # MCP 客户端：配置、异步桥接、真实 stdio 连接
.venv\Scripts\python.exe tests\test_mcp_http.py      # HTTP 传输：配置校验、真实端点连接与失败提示
.venv\Scripts\python.exe tests\test_mcp_tools.py     # MCP 工具适配：命名、审批属性、结果前缀
.venv\Scripts\python.exe tests\test_mcp_settings.py  # 设置页：页签、字段切换、校验拦截与落盘
.venv\Scripts\python.exe tests\test_mcp_window.py      # 设置变更后重连、窗口状态栏
.venv\Scripts\python.exe tests\test_mcp_picker.py      # 顶栏 MCP 下拉：状态文字、开关落盘、设置入口
.venv\Scripts\python.exe tests\test_mcp_end_to_end.py # 端到端：模型调用 MCP 工具
.venv\Scripts\python.exe tests\test_skills.py         # Skills：frontmatter、双层发现、路径越界、清单与工具
.venv\Scripts\python.exe tests\test_skills_runtime.py # 清单注入、pinned 豁免、假模型端到端、写保护
.venv\Scripts\python.exe tests\test_skills_settings.py # 设置页：启停落盘、重扫、错误显示、工作区重扫
.venv\Scripts\python.exe tests\test_skills_stage2.py   # 二期：显式注入、历史隔离、配额去重、匹配规则
.venv\Scripts\python.exe tests\test_skills_stage2_ui.py # 二期界面：选择器、目录监听、开关、窗口联动
.venv\Scripts\python.exe tests\test_skills_stage3.py # 三期：多行列表、权限交集、脚本路径与注入防护
.venv\Scripts\python.exe tests\test_skills_stage3_runtime.py # 三期循环：预授权、运行时拦截、Plan 只读、脚本审批
.venv\Scripts\python.exe tests\test_skills_stage3_ui.py # 三期界面：授权落盘、审批卡与通道禁用 remember
.venv\Scripts\python.exe tests\test_skills_session_panel.py # 右侧面板：会话级勾选、提交链路过滤与会话隔离
.venv\Scripts\python.exe tests\test_rules.py          # 规则（项目级 + 全局）：发现解析、读写、覆盖、注入、设置页与窗口接线
```

`test_ui_run.py` 里唯一被替换的是模型，线程、跨线程信号、确认卡交互、事件渲染都是真的。
它覆盖了「允许修改」和「拒绝修改」两条路径。

#### 已知限制

- 没有 token 级流式输出：中间步骤实时可见，但最终回答是一次性出现的。
- 对话历史只存在内存里，关闭即失；超过 40 条会自动截断。
- 文件预览是一次性快照：打开时读一次，之后文件变了不会自己跟着变，重新双击即可。
  单个目录超过 500 条只显示前 500 条。
- 没有沙箱与网络白名单，安全全靠审批。
- 只有语法级理解：没有 LSP，不支持跳转定义、跨文件引用分析或类型推导；
  tree-sitter 目前只接了 Python（加语言只需在 `syntax.py` 的 `GRAMMARS` 里登记）。
- `langgraph` 已在依赖中但未使用，保留给将来需要多 agent 或断点续跑时替换 `runtime.py`。
- 会话面板取消某个 skill 只对之后的轮次生效：之前 `use_skill` 取回的正文仍在会话历史里
  （技能正文不可压缩），模型仍看得到旧指令。要彻底清掉请新建会话或用「编辑 → 清空对话」。
- Skills 的 frontmatter 解析器只支持标量、单行列表与受限的多行 `- item` 列表；嵌套映射、
  锚点、带参数权限规则（`Bash(git add *)`）仍不兼容，需要完整兼容时再引入 `PyYAML`。
  权限粒度只到工具名，没有参数级规则；`mcp__*` 这类通配一律拒绝。
- 脚本执行没有沙箱：解释器固定、参数不经 shell 只是收窄了注入面，脚本内部仍可读写用户
  权限所及的任何文件并改写 SKILL.md（有哈希告警，但无法阻止）。审批确认是唯一闸门。
- 关键词自动匹配是子串规则、不做中文分词：描述含糊时仍可能漏触发或误触发，
  所以默认关闭且只做可取消的预选。显式选择的正文在 system prompt 中不可压缩，
  多篇长技能会持续占用上下文预算（靠 3 篇 / 30k 字符上限缓解）。
- 目录监听依赖 `QFileSystemWatcher`：网络盘或某些同步工具可能不派发变更事件，
  此时用设置页「重新扫描」兜底。
- Skill 目录在 `.free-code-monkey/` 内，被 `.gitignore` 忽略：默认不随 git 共享。
  要团队共享需在目标项目的 `.gitignore` 里把 `.free-code-monkey/` 改成
  `.free-code-monkey/*`，再加 `!.free-code-monkey/skills/` 与
  `!.free-code-monkey/skills/**` 两条例外。
- 项目规则放在 `.free-code-monkey/rules/`，默认也被 `.gitignore` 忽略，团队共享
  需按上面的方式加 `!.free-code-monkey/rules/` 与 `!.free-code-monkey/rules/**` 例外。
  全局规则放在用户级应用数据目录的 `rules/`（Windows：`%APPDATA%\FreeCodeMonkey\FreeCodeMonkey\rules\`，
  Linux：`~/.config/FreeCodeMonkey/rules/`），对所有工作区生效，不进任何仓库；同名时项目规则覆盖全局规则（被覆盖的全局规则不加载，设置页标出）。
  停用名单按规则名记在本机 QSettings（`rules/disabled_json`），项目级与全局共用，
  不写进规则文件，换机器不同步。启用规则全部是「总是」模式，没有按路径匹配或
  `@` 手动引用：两层合计总条数上限 50、总长上限 24k 字符、单条正文上限 8k 字符，
  超出部分不加载并在段落末尾注明；规则只在每轮任务开始时注入，改完对下一轮生效，
  正在跑的轮次不受影响。
- MCP 支持 stdio 与 Streamable HTTP 两种传输。HTTP 分支只面向无鉴权端点：不发送
  自定义请求头，也没有 OAuth 授权流程，需要令牌的托管服务用不了。装 `mcp` 依赖时
  如果本机 pip 源没同步到该包，需要临时指定官方源：
  `pip install -i https://pypi.org/simple "mcp>=2.3,<3"`。

#### 两个踩过的坑（改代码前先读）

1. **`QThread` 句柄不能提前释放**：`WorkerHandle` 一旦被回收，PyQt 会连同运行中的 `QThread`
   一起销毁，Qt 直接 abort 整个进程——没有 Python 异常，窗口凭空消失。所以句柄只在
   `thread.finished` 之后释放，`task_worker` 里还有一层模块级注册表兜底。
2. **信号不能命名为 `event`**：它会遮蔽 `QObject.event()`。同线程直连还能跑，
   一旦跨线程队列投递就会抛 `TypeError: native Qt signal is not callable` 并 abort。
   所以叫 `agent_event`。
