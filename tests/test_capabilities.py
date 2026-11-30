"""推理强度能力判定：只按模型自带的能力表决定能不能选。

不联网，也不依赖 Qt：判定结果纯由 provider 类型 + 模型名得出。
运行：.venv\\Scripts\\python.exe tests\\test_capabilities.py
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import reasoning_effort_support


def openai_values(model: str) -> dict[str, str]:
    return {"name": "t", "api_key": "sk-test", "model": model}


def anthropic_values(model: str) -> dict[str, str]:
    return {"name": "t", "api_key": "sk-test", "model": model}


class EffortSupportTest(unittest.TestCase):
    def test_ollama_hides_the_option(self) -> None:
        """Ollama 接口没有推理强度参数，整行不显示。"""
        support = reasoning_effort_support("ollama", {"model": "qwen2.5-coder"})
        self.assertEqual(support.mode, "hidden")
        self.assertTrue(support.reason)

    def test_third_party_endpoint_is_not_assumed(self) -> None:
        """兼容端点背后的模型不在能力表里时，不硬传参数。"""
        support = reasoning_effort_support("openai_compatible", openai_values("deepseek-chat"))
        self.assertEqual(support.mode, "off")
        self.assertIn("deepseek-chat", support.reason)

    def test_official_openai_reasoning_model_is_supported(self) -> None:
        support = reasoning_effort_support("openai_compatible", openai_values("gpt-5"))
        self.assertEqual(support.mode, "on")
        self.assertIn("high", support.levels)

    def test_old_claude_models_are_rejected(self) -> None:
        """老一代 Claude 不支持 output_config.effort，不能让用户白选。"""
        support = reasoning_effort_support("anthropic", anthropic_values("claude-sonnet-4-5"))
        self.assertEqual(support.mode, "off")

    def test_new_claude_models_expose_levels(self) -> None:
        support = reasoning_effort_support("anthropic", anthropic_values("claude-sonnet-5"))
        self.assertEqual(support.mode, "on")
        # 界面只提供低 / 中 / 高三档，能力表里的 xhigh、max 不出现
        self.assertEqual(support.levels, ("low", "medium", "high"))

    def test_broken_config_does_not_raise(self) -> None:
        """缺必填项时只降级成「不可用」，不能挡住 provider 切换。"""
        support = reasoning_effort_support("openai_compatible", {"name": "t"})
        self.assertEqual(support.mode, "off")


if __name__ == "__main__":
    unittest.main(verbosity=2)
