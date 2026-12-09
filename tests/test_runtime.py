"""无控制台运行适配（app.runtime）的测试。

这里的用例都在「假装没有控制台」的前提下跑：把 ``sys.stdout`` / ``sys.stderr``
临时置 None，模拟 pythonw 的进程环境，跑完立刻还原，不影响其它测试。
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import runtime


class NullWriter:
    """模拟 PyInstaller ``--windowed`` 引导装上的空写对象（按类名识别）。"""

    def write(self, text: str) -> int:
        return len(text)

    def flush(self) -> None:
        return None


class WindowedRunTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        log_dir = Path(tmp.name)
        for name, value in (("LOG_DIR", log_dir), ("LOG_FILE", log_dir / "app.log")):
            patcher = mock.patch.object(runtime, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # 全局标记复位，保证每个用例都从「未准备」开始。
        self.addCleanup(setattr, runtime, "_prepared", False)

    def test_console_run_does_nothing(self) -> None:
        self.assertIsNone(runtime.prepare_gui_run())
        self.assertFalse(runtime.LOG_FILE.exists())

    def test_windowed_run_captures_output_and_crashes(self) -> None:
        dialog = mock.Mock()
        with mock.patch.object(runtime, "_show_crash_dialog", dialog):
            with mock.patch.object(sys, "stdout", None), mock.patch.object(
                sys, "stderr", None
            ):
                original_hook = sys.excepthook
                sink = None
                try:
                    self.assertEqual(runtime.prepare_gui_run(), runtime.LOG_FILE)
                    # 标准流被接上，print() 不再抛 AttributeError
                    print("stdout still works")
                    try:
                        raise ValueError("boom")
                    except ValueError:
                        sys.excepthook(*sys.exc_info())
                finally:
                    sys.excepthook = original_hook
                    sink = sys.stdout
        if sink is not None:
            sink.close()

        text = runtime.LOG_FILE.read_text(encoding="utf-8")
        self.assertIn("stdout still works", text)
        self.assertIn("ValueError: boom", text)
        # 崩溃要弹窗告知用户，而不是无声退出
        dialog.assert_called_once()

    def test_pyinstaller_null_writer_is_detected(self) -> None:
        """打包后的 --windowed 程序标准流不是 None，而是吞掉写入的 NullWriter。"""
        fake = NullWriter()
        with mock.patch.object(sys, "stdout", fake), mock.patch.object(
            sys, "stderr", fake
        ):
            sink = None
            try:
                self.assertEqual(runtime.prepare_gui_run(), runtime.LOG_FILE)
                self.assertIsNot(sys.stdout, fake)  # 黑洞被换成了真文件
                print("rescued from null writer")
            finally:
                sink = sys.stdout
        if sink is not None:
            sink.close()

        self.assertIn(
            "rescued from null writer",
            runtime.LOG_FILE.read_text(encoding="utf-8"),
        )


class HideChildConsoleTests(unittest.TestCase):
    def test_patch_is_applied_once_and_keeps_popen_usable(self) -> None:
        if sys.platform != "win32":
            self.skipTest("仅 Windows 需要隐藏子进程控制台")
        original = subprocess.Popen.__init__  # type: ignore[attr-defined]
        self.addCleanup(setattr, subprocess.Popen, "__init__", original)

        runtime.hide_child_console_windows()
        runtime.hide_child_console_windows()  # 幂等：重复调用不应层层包装
        self.assertTrue(
            getattr(subprocess.Popen.__init__, "_fcm_hides_console", False)
        )

        completed = subprocess.run(
            [sys.executable, "-c", "print('ok')"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(completed.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
