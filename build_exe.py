"""把 FreeCodeMonkey 打包成 Windows exe（PyInstaller）。

用法：

    .venv\\Scripts\\python.exe build_exe.py             # 目录模式（默认，启动快）
    .venv\\Scripts\\python.exe build_exe.py --onefile   # 单文件（分发方便，启动慢）
    .venv\\Scripts\\python.exe build_exe.py --clean     # 先清掉上次的构建缓存

产物：

    dist\\FreeCodeMonkey\\FreeCodeMonkey.exe      （目录模式）
    dist\\FreeCodeMonkey.exe                     （--onefile）

打包参数的几个取舍：

- ``--windowed`` 就是 ``--noconsole``：GUI 子系统，不带命令行窗口。配套的
  stdout / 崩溃 / 子进程黑框处理在 ``app/runtime.py`` 里。
- ``tree_sitter_python`` 是 ``importlib.import_module`` 动态导入的，静态分析
  看不见，必须显式列进 hiddenimports。
- langchain / langgraph / mcp 一大家子靠动态查找子模块，用 ``--collect-all``
  整包收进去；宁可体积大一点，也别出现「打包能过、运行时报找不到模块」。
- 目录模式（默认）启动约 1-2 秒；``--onefile`` 每次启动都要把上百 MB 解包到
  temp，首屏明显变慢，所以不作为默认。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "FreeCodeMonkey"
ICON = ROOT / "app" / "ui" / "assets" / "app_icon.ico"

# 静态分析看不到的动态导入
HIDDEN_IMPORTS = [
    "tree_sitter_python",
    "tree_sitter",
    # mcp 只用到客户端；它的 CLI（mcp.cli）在导入时会 sys.exit(1)，
    # 所以不能对 mcp 用 --collect-all / --collect-submodules，只能点名具体模块。
    "mcp",
    "mcp.client",
    "mcp.client.stdio",
    "mcp.client.streamable_http",
    "mcp.shared",
]

# 需要整包收进来的动态导入重灾区
COLLECT_ALL = [
    "langchain",
    "langchain_core",
    "langchain_openai",
    "langchain_anthropic",
    "langchain_ollama",
    "langgraph",
    "tree_sitter",
    "tree_sitter_python",
]

# 运行时要读自己版本号的包（importlib.metadata）
COPY_METADATA = [
    "mcp",
    "mcp-types",
]

# 顺手扣掉的体积；这些都不参与运行（unittest 不扣：有些库会在运行时懒导入它）
EXCLUDES = [
    "tkinter",
    "pydoc_data",
    "PyQt5",
    "PySide6",
    "IPython",
    "matplotlib",
    "pandas",
]

# (源, 包内目录)。app/ui/assets 由 branding.py、app/strings 由 i18n.py 按 __file__ 定位，
# sound 由 app/ui/sound.py 按 parents[2] 定位，三者在冻结后都落在 sys._MEIPASS 下。
DATAS = [
    (ROOT / "app" / "ui" / "assets", "app/ui/assets"),
    (ROOT / "app" / "strings", "app/strings"),
    (ROOT / "sound", "sound"),
]


def build(onefile: bool, clean: bool) -> Path:
    args = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--windowed",
        "--name",
        NAME,
        "--icon",
        str(ICON),
        str(ROOT / "main.py"),
    ]
    args.append("--onefile" if onefile else "--onedir")
    if clean:
        args.append("--clean")
    for module in HIDDEN_IMPORTS:
        args += ["--hidden-import", module]
    for module in COLLECT_ALL:
        args += ["--collect-all", module]
    for dist in COPY_METADATA:
        args += ["--copy-metadata", dist]
    for module in EXCLUDES:
        args += ["--exclude-module", module]
    for src, dest in DATAS:
        args += ["--add-data", f"{src}{';' if sys.platform == 'win32' else ':'}{dest}"]

    print("运行：", " ".join(args), flush=True)
    completed = subprocess.run(args, cwd=ROOT)
    if completed.returncode != 0:
        raise SystemExit(f"PyInstaller 失败，退出码 {completed.returncode}")

    dist = ROOT / "dist"
    artifact = dist / f"{NAME}.exe" if onefile else dist / NAME / f"{NAME}.exe"
    if not artifact.is_file():
        raise SystemExit(f"构建结束但没找到产物：{artifact}")
    return artifact


def report(artifact: Path) -> None:
    if artifact.parent.name == NAME:
        total = sum(f.stat().st_size for f in artifact.parent.rglob("*") if f.is_file())
        print(f"\n产物目录：{artifact.parent}")
        print(f"可执行文件：{artifact}")
        print(f"整包体积：{total / 1024 / 1024:.1f} MB")
    else:
        print(f"\n可执行文件：{artifact}")
        print(f"体积：{artifact.stat().st_size / 1024 / 1024:.1f} MB")


def main() -> int:
    parser = argparse.ArgumentParser(description="打包 FreeCodeMonkey 为 Windows exe")
    parser.add_argument(
        "--onefile",
        action="store_true",
        help="打成单个 exe（每次启动都要解包，首屏较慢）",
    )
    parser.add_argument("--clean", action="store_true", help="构建前清掉缓存")
    args = parser.parse_args()

    artifact = build(onefile=args.onefile, clean=args.clean)
    report(artifact)
    print("\n日志位置：%LOCALAPPDATA%\\FreeCodeMonkey\\logs\\app.log")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
