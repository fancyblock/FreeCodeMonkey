"""推理强度能力判定：按 provider 类型开放，模型能力表只用于收窄档位。

不联网，也不依赖 Qt：能力表缺失时使用界面支持的通用档位。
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

    def test_third_party_endpoint_uses_common_levels(self) -> None:
        """兼容端点背后的模型不在能力表里时，仍开放通用档位。"""
        support = reasoning_effort_support("openai_compatible", openai_values("deepseek-chat"))
        self.assertEqual(support.mode, "on")
        self.assertEqual(support.levels, ("low", "medium", "high"))

    def test_official_openai_reasoning_model_is_supported(self) -> None:
        support = reasoning_effort_support("openai_compatible", openai_values("gpt-5"))
        self.assertEqual(support.mode, "on")
        self.assertIn("high", support.levels)

    def test_deepseek_models_keep_the_option_enabled(self) -> None:
        """DeepSeek 是否被静态能力表收录，都不应把下拉框置灰。"""
        for model in ("deepseek-chat", "deepseek-reasoner", "deepseek-flash", "deepseek-v4-pro"):
            with self.subTest(model=model):
                support = reasoning_effort_support("openai_compatible", openai_values(model))
                self.assertEqual(support.mode, "on")
                self.assertIn("high", support.levels)

    def test_old_claude_models_use_common_levels(self) -> None:
        """Anthropic provider 开放推理强度，能力表缺失时使用通用档位。"""
        support = reasoning_effort_support("anthropic", anthropic_values("claude-sonnet-4-5"))
        self.assertEqual(support.mode, "on")
        self.assertEqual(support.levels, ("low", "medium", "high"))

    def test_new_claude_models_expose_levels(self) -> None:
        support = reasoning_effort_support("anthropic", anthropic_values("claude-sonnet-5"))
        self.assertEqual(support.mode, "on")
        # 界面只提供低 / 中 / 高三档，能力表里的 xhigh、max 不出现
        self.assertEqual(support.levels, ("low", "medium", "high"))

    def test_broken_config_does_not_raise(self) -> None:
        """缺必填项时回退到通用档位，不能挡住 provider 切换。"""
        support = reasoning_effort_support("openai_compatible", {"name": "t"})
        self.assertEqual(support.mode, "on")
        self.assertEqual(support.levels, ("low", "medium", "high"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
