"""FreeCodeMonkey 应用入口。

运行方式二选一：

- ``python main.py``：带控制台，traceback 直接打在窗口里，调试用。
- 双击 ``run_silent.vbs``：用 ``pythonw`` 启动，全程没有命令行窗口。
"""

from __future__ import annotations

import sys

# 必须在 PyQt6 与其它 app 模块之前：pythonw 下进程没有控制台，sys.stdout /
# sys.stderr 是 None，任何在导入期往标准流写东西的库都会抛 AttributeError。
# 有控制台时这一步是空操作。
from app import runtime

runtime.prepare_gui_run()

from PyQt6.QtWidgets import QApplication  # noqa: E402  必须在 runtime 之后

from app import i18n  # noqa: E402
from app.config import Settings  # noqa: E402
from app.constants import APP_NAME, APP_ORG, APP_VERSION, THEME_SYSTEM  # noqa: E402


def main() -> int:
    # 设置组织与应用名，确保 QSettings 存储位置稳定
    QApplication.setOrganizationName(APP_ORG)
    QApplication.setApplicationName(APP_NAME)
    QApplication.setApplicationVersion(APP_VERSION)

    app = QApplication(sys.argv)
    settings = Settings()
    # 语言必须在导入界面与提示词模块之前定下来：不少模块在导入时就会取文案，
    # 之后再改就来不及了。切换语言后的重启会走到这里读取新设置。
    i18n.set_locale(settings.locale)

    from app.core import ProviderManager  # noqa: PLC0415
    from app.ui import MainWindow  # noqa: PLC0415
    from app.ui.branding import app_icon  # noqa: PLC0415
    from app.ui.theme import apply_theme_mode  # noqa: PLC0415

    # 风格、字体与全局样式表都按持久化的主题模式装好
    apply_theme_mode(app, settings.theme_mode)

    # 跟随系统模式：系统深浅色切换时 Qt 会发信号，重刷整份样式表
    def _on_system_scheme_changed() -> None:
        if settings.theme_mode == THEME_SYSTEM:
            apply_theme_mode(app, settings.theme_mode)

    app.styleHints().colorSchemeChanged.connect(_on_system_scheme_changed)
    # 图标设在应用级：窗口、对话框、任务栏都会跟着用
    app.setWindowIcon(app_icon())
    manager = ProviderManager(settings)
    window = MainWindow(settings, manager)
    window.show()

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
