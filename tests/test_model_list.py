"""模型列表拉取：URL 拼装、响应解析与错误映射。

用 127.0.0.1 的临时 HTTP 服务扮演 provider 端点，不依赖外网。
运行：.venv\\Scripts\\python.exe tests\\test_model_list.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import (
    ModelListError,
    ProviderConfig,
    ProviderManager,
    list_models,
    supports_model_list,
)

OPENAI_PAYLOAD = {"data": [{"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}]}
OLLAMA_PAYLOAD = {"models": [{"name": "qwen2.5-coder:7b"}, {"name": "llama3:8b"}]}


class _Handler(BaseHTTPRequestHandler):
    """按 routes 表返回预置响应，并把收到的路径与鉴权头记下来。"""

    routes: dict[str, tuple[int, object]] = {}
    seen: list[tuple[str, str]] = []

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        _Handler.seen.append((self.path, self.headers.get("Authorization", "")))
        status, payload = _Handler.routes.get(
            self.path.split("?")[0], (404, {"error": "not found"})
        )
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        """静音测试输出。"""


class ModelListTest(unittest.TestCase):
    server: ThreadingHTTPServer
    base_url: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        _Handler.routes = {}
        _Handler.seen = []

    # ---- 类型开关 ----
    def test_supported_types(self) -> None:
        for type_key in ("openai_compatible", "anthropic", "ollama"):
            self.assertTrue(supports_model_list(type_key))
        self.assertFalse(supports_model_list("no_such_type"))

    def test_unknown_type_is_rejected(self) -> None:
        config = ProviderConfig(id="x", type="no_such_type", values={"model": "m"})
        with self.assertRaises(ModelListError):
            list_models(config)

    def test_openai_requires_api_key(self) -> None:
        config = ProviderConfig(
            id="x", type="openai_compatible", values={"base_url": self.base_url}
        )
        with self.assertRaises(ModelListError) as ctx:
            list_models(config)
        self.assertIn("API Key", str(ctx.exception))

    # ---- OpenAI 兼容 ----
    def test_openai_lists_models_with_bearer_token(self) -> None:
        _Handler.routes = {"/v1/models": (200, OPENAI_PAYLOAD)}
        config = ProviderConfig(
            id="x",
            type="openai_compatible",
            values={"base_url": self.base_url, "api_key": "sk-test", "model": ""},
        )
        self.assertEqual(list_models(config), ["deepseek-chat", "deepseek-reasoner"])
        self.assertEqual(_Handler.seen[0][0], "/v1/models")
        self.assertEqual(_Handler.seen[0][1], "Bearer sk-test")

    def test_openai_falls_back_when_v1_prefix_absent(self) -> None:
        """少数网关直接暴露 /models，/v1/models 返回 404 时自动降级。"""
        _Handler.routes = {"/models": (200, OPENAI_PAYLOAD)}
        config = ProviderConfig(
            id="x",
            type="openai_compatible",
            values={"base_url": self.base_url + "/", "api_key": "sk-test"},
        )
        self.assertEqual(len(list_models(config)), 2)
        self.assertEqual([p for p, _ in _Handler.seen], ["/v1/models", "/models"])

    def test_versioned_base_url_is_not_double_prefixed(self) -> None:
        """地址里已经写了 /v1 时不再补 /v1。"""
        _Handler.routes = {"/v1/models": (200, OPENAI_PAYLOAD)}
        config = ProviderConfig(
            id="x",
            type="openai_compatible",
            values={"base_url": self.base_url + "/v1", "api_key": "sk-test"},
        )
        list_models(config)
        self.assertEqual([p for p, _ in _Handler.seen], ["/v1/models"])

    def test_unauthorized_is_reported_clearly(self) -> None:
        _Handler.routes = {"/v1/models": (401, {"error": "bad key"})}
        config = ProviderConfig(
            id="x",
            type="openai_compatible",
            values={"base_url": self.base_url, "api_key": "sk-wrong"},
        )
        with self.assertRaises(ModelListError) as ctx:
            list_models(config)
        self.assertIn("401", str(ctx.exception))

    def test_unreachable_host_is_reported(self) -> None:
        config = ProviderConfig(
            id="x",
            type="openai_compatible",
            values={"base_url": "http://127.0.0.1:1", "api_key": "sk-test"},
        )
        with self.assertRaises(ModelListError) as ctx:
            list_models(config)
        self.assertIn("无法连接", str(ctx.exception))

    # ---- Ollama ----
    def test_ollama_reads_api_tags(self) -> None:
        _Handler.routes = {"/api/tags": (200, OLLAMA_PAYLOAD)}
        config = ProviderConfig(
            id="x", type="ollama", values={"base_url": self.base_url, "model": ""}
        )
        self.assertEqual(list_models(config), ["llama3:8b", "qwen2.5-coder:7b"])
        self.assertEqual([p for p, _ in _Handler.seen], ["/api/tags"])

    # ---- 解析 ----
    def test_response_without_model_list_is_rejected(self) -> None:
        _Handler.routes = {"/v1/models": (200, {"unexpected": True})}
        config = ProviderConfig(
            id="x",
            type="openai_compatible",
            values={"base_url": self.base_url, "api_key": "sk-test"},
        )
        with self.assertRaises(ModelListError):
            list_models(config)


class ModelFetchUiTest(unittest.TestCase):
    """设置对话框里的「获取模型」按钮：点击后异步拉取并弹出模型菜单。"""

    @classmethod
    def setUpClass(cls) -> None:
        from PyQt6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        from PyQt6.QtCore import QSettings

        from app.config import Settings
        from app.mcp import McpClientManager

        _Handler.routes = {"/v1/models": (200, OPENAI_PAYLOAD)}
        _Handler.seen = []
        self._tmp = tempfile.TemporaryDirectory()
        qsettings = QSettings(
            str(Path(self._tmp.name) / "settings.ini"), QSettings.Format.IniFormat
        )
        self.settings = Settings(qsettings)
        self._mcp = McpClientManager()
        self._dialog = None

    def tearDown(self) -> None:
        if self._dialog is not None:
            self._dialog.close()
        self._mcp.close_all()
        self._tmp.cleanup()

    def _dialog_with_form(self):
        from app.ui.dialogs.settings_dialog import SettingsDialog

        dialog = SettingsDialog(
            ProviderManager(self.settings), self._mcp, self.settings
        )
        self._dialog = dialog
        dialog._on_add()  # 默认选中的类型是第一个：OpenAI 兼容接口
        return dialog

    def _wait(self, predicate, timeout: float = 8.0) -> bool:
        from PyQt6.QtWidgets import QApplication

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            QApplication.processEvents()
            if predicate():
                return True
            time.sleep(0.02)
        return predicate()

    def test_model_field_has_fetch_button(self) -> None:
        dialog = self._dialog_with_form()
        self.assertIsNotNone(dialog._fetch_button)
        # 模型字段仍是普通输入框，取值逻辑不用改
        self.assertIn("model", dialog._field_edits)

    def test_click_fetches_and_offers_models(self) -> None:
        dialog = self._dialog_with_form()
        dialog._field_edits["base_url"].setText(self.base_url)
        dialog._field_edits["api_key"].setText("sk-test")

        offered: list[str] = []
        dialog._show_model_menu = lambda models: offered.extend(models)
        dialog._fetch_button.click()

        self.assertTrue(self._wait(lambda: bool(offered)))
        self.assertEqual(offered, ["deepseek-chat", "deepseek-reasoner"])
        self.assertIn("已获取 2 个模型", dialog._test_result.text())
        self.assertTrue(dialog._fetch_button.isEnabled())

    def test_failure_is_shown_inline(self) -> None:
        _Handler.routes = {"/v1/models": (401, {"error": "bad key"})}
        dialog = self._dialog_with_form()
        dialog._field_edits["base_url"].setText(self.base_url)
        dialog._field_edits["api_key"].setText("sk-wrong")

        dialog._fetch_button.click()
        self.assertTrue(self._wait(lambda: "失败" in dialog._test_result.text()))
        self.assertIn("401", dialog._test_result.text())
        self.assertTrue(dialog._fetch_button.isEnabled())


if __name__ == "__main__":
    unittest.main(verbosity=2)