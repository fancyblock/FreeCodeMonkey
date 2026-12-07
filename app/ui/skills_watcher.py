"""Skills 目录的文件监听：变更后防抖重扫，交给主窗口同步界面。

``QFileSystemWatcher`` 有两个坑，这里集中处理：
- 它不递归，也不接受不存在的路径 → 启动时先建目录，并把「根目录 +
  各 skill 子目录 + SKILL.md」都挂进监听表；
- 编辑器保存常常是「删掉再重建」，文件被移除后 watcher 会自动停止监听
  它 → 每次收到信号都重挂一遍路径，再重启防抖计时。

只发一个 ``changed`` 信号，不读文件、不碰 registry：扫描与界面同步都属于
主窗口的职责，方便在无目录环境下单测。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QFileSystemWatcher, QObject, QTimer, pyqtSignal


class SkillsWatcher(QObject):
    """监听两层 skills 目录；连续变更合并成一次 changed。"""

    changed = pyqtSignal()

    def __init__(
        self,
        dirs: list[Path],
        parent: QObject | None = None,
        debounce_ms: int = 400,
    ) -> None:
        super().__init__(parent)
        self._dirs = list(dirs)
        self._watcher = QFileSystemWatcher(self)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(max(0, debounce_ms))
        self._timer.timeout.connect(self._emit_changed)
        self._watcher.directoryChanged.connect(self._on_change)
        self._watcher.fileChanged.connect(self._on_change)
        self.failed_paths: list[str] = []
        self._ensure_dirs()
        self.rebind()

    def _emit_changed(self) -> None:
        self.changed.emit()

    def watched(self) -> list[str]:
        return [*self._watcher.directories(), *self._watcher.files()]

    def watching(self, path: Path | str) -> bool:
        return str(path) in set(self.watched())

    def _ensure_dirs(self) -> None:
        # watcher 无法监听不存在的目录；建失败就安静跳过，扫描仍返回空结果
        for base in self._dirs:
            try:
                base.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass

    def rebind(self) -> None:
        """按当前目录结构重算监听表，只增删差异部分。"""
        wanted: set[str] = set()
        for base in self._dirs:
            if not base.is_dir():
                continue
            wanted.add(str(base))
            try:
                children = sorted(base.iterdir())
            except OSError:
                continue
            for child in children:
                if not child.is_dir() or child.name.startswith("."):
                    continue
                wanted.add(str(child))
                skill_md = child / "SKILL.md"
                if skill_md.is_file():
                    wanted.add(str(skill_md))

        existing = set(self._watcher.directories()) | set(self._watcher.files())
        stale = existing - wanted
        fresh = wanted - existing
        if stale:
            failed = self._watcher.removePaths(sorted(stale))
            if failed:
                # 目录/文件已从磁盘消失时 Qt 的 removePaths 会失败，僵尸路径
                # 会永远留在 directories()/files() 里；整体换一个 watcher 更可靠
                self._reset_watcher(wanted)
                return
        self.failed_paths = (
            list(self._watcher.addPaths(sorted(fresh))) if fresh else []
        )

    def _reset_watcher(self, wanted: set[str]) -> None:
        """用现有路径集合重建 watcher；先断开旧信号，避免重复触发。"""
        old = self._watcher
        for signal in (old.directoryChanged, old.fileChanged):
            try:
                signal.disconnect(self._on_change)
            except TypeError:
                pass
        watcher = QFileSystemWatcher(self)
        watcher.directoryChanged.connect(self._on_change)
        watcher.fileChanged.connect(self._on_change)
        self.failed_paths = list(watcher.addPaths(sorted(wanted)))
        self._watcher = watcher
        old.deleteLater()

    def _on_change(self, _path: str) -> None:
        # 目录增删会改变需要监听的路径集合；文件被替换后旧监听也会失效
        self.rebind()
        self._timer.start()

    def set_dirs(self, dirs: list[Path]) -> None:
        """切换工作区后重挂监听路径；旧路径会作为 stale 被移除。"""
        self._dirs = list(dirs)
        self._timer.stop()
        self._ensure_dirs()
        self.rebind()

    def stop(self) -> None:
        self._timer.stop()
        paths = self.watched()
        if paths:
            self._watcher.removePaths(paths)
