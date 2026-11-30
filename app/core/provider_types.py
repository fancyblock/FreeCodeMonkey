"""Provider 类型定义与字段元数据。

新增一类 provider 时，在此登记类型、表单字段与模型工厂即可，
界面层会根据字段元数据自动生成表单，无需改动 UI 代码。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Callable

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI


@dataclass(frozen=True)
class FieldSpec:
    """一个表单字段的规格。"""

    name: str
    label: str
    required: bool = True
    secret: bool = False
    placeholder: str = ""
    default: str = ""


@dataclass(frozen=True)
class ProviderTypeSpec:
    """一种 provider 类型的完整规格。"""

    key: str
    label: str
    fields: tuple[FieldSpec, ...]
    model_factory: Callable[[dict[str, str], str], BaseChatModel]
    # 用于连接验证的测试消息
    probe_message: str = "hi"
    # 该类型是否有「推理强度」这一概念；没有时界面直接不显示这个选项
    supports_effort: bool = True


@dataclass(frozen=True)
class EffortSupport:
    """推理强度下拉框在当前 provider / 模型上的可用性。

    mode   on=可选 off=显示但置灰（固定为默认） hidden=整行不显示
    levels mode 为 on 时真正可选的档位
    reason off / hidden 时给用户看的原因
    """

    mode: str = "hidden"
    levels: tuple[str, ...] = ()
    reason: str = ""


# 界面里只提供这三档；模型声明的档位多于这些时按交集取
EFFORT_LEVELS = ("low", "medium", "high")


def _openai_factory(values: dict[str, str], effort: str = "") -> BaseChatModel:
    kwargs: dict[str, Any] = {
        "model": values["model"],
        "api_key": values["api_key"],
        "temperature": 0,
    }
    if effort:
        # 只选「默认」时不传，避免不支持该参数的接口报错
        kwargs["reasoning_effort"] = effort
    if values.get("base_url"):
        kwargs["base_url"] = values["base_url"].rstrip("/")
    return ChatOpenAI(**kwargs)


def _anthropic_factory(values: dict[str, str], effort: str = "") -> BaseChatModel:
    kwargs: dict[str, Any] = {
        "model_name": values["model"],
        "api_key": values["api_key"],
        "temperature": 0,
    }
    if effort:
        # Anthropic 通过 output_config.effort 生效，同样只在显式选择时传
        kwargs["reasoning_effort"] = effort
    # Anthropic 兼容接口（如代理）可自定义 base_url
    return ChatAnthropic(**kwargs)


def _ollama_factory(values: dict[str, str], effort: str = "") -> BaseChatModel:
    # Ollama 没有统一的推理强度参数，忽略选择，按模型自身默认运行
    kwargs: dict[str, Any] = {
        "model": values["model"],
        "temperature": 0,
    }
    if values.get("base_url"):
        kwargs["base_url"] = values["base_url"].rstrip("/")
    return ChatOllama(**kwargs)


PROVIDER_TYPES: dict[str, ProviderTypeSpec] = {
    "openai_compatible": ProviderTypeSpec(
        key="openai_compatible",
        label="OpenAI 兼容接口",
        fields=(
            FieldSpec("name", "名称", placeholder="例如：DeepSeek"),
            FieldSpec("base_url", "Base URL", required=False,
                      placeholder="https://api.deepseek.com/v1"),
            FieldSpec("api_key", "API Key", secret=True,
                      placeholder="sk-..."),
            FieldSpec("model", "模型", placeholder="deepseek-chat"),
            FieldSpec("context_window", "上下文窗口（tokens）", required=False,
                      default="128000", placeholder="128000"),
        ),
        model_factory=_openai_factory,
    ),
    "anthropic": ProviderTypeSpec(
        key="anthropic",
        label="Anthropic (Claude)",
        fields=(
            FieldSpec("name", "名称", placeholder="例如：Claude"),
            FieldSpec("api_key", "API Key", secret=True,
                      placeholder="sk-ant-..."),
            FieldSpec("model", "模型", placeholder="claude-sonnet-4-5"),
            FieldSpec("context_window", "上下文窗口（tokens）", required=False,
                      default="200000", placeholder="200000"),
        ),
        model_factory=_anthropic_factory,
    ),
    "ollama": ProviderTypeSpec(
        key="ollama",
        label="Ollama（本地）",
        supports_effort=False,
        fields=(
            FieldSpec("name", "名称", placeholder="例如：本地 Ollama"),
            FieldSpec("base_url", "服务地址", required=False,
                      default="http://localhost:11434",
                      placeholder="http://localhost:11434"),
            FieldSpec("model", "模型", placeholder="qwen2.5-coder"),
            FieldSpec("context_window", "上下文窗口（tokens）", required=False,
                      default="32768", placeholder="32768"),
        ),
        model_factory=_ollama_factory,
    ),
}


def get_spec(type_key: str) -> ProviderTypeSpec:
    try:
        return PROVIDER_TYPES[type_key]
    except KeyError as exc:
        raise ValueError(f"未知的 provider 类型：{type_key!r}") from exc


def _declared_effort_levels(model: BaseChatModel) -> tuple[str, ...]:
    """从模型自带的能力表里取推理强度档位。

    langchain 的 openai / anthropic 包各自内置了 models.dev 的能力数据，
    构造模型时会填进 ``profile``。表里没有这个模型（例如第三方兼容端点、
    老版本 Claude）时拿不到，返回空表示「未声明支持」。
    """
    profile = getattr(model, "profile", None)
    if not isinstance(profile, Mapping):
        return ()
    raw = profile.get("reasoning_effort_levels")
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(level for level in raw if level in EFFORT_LEVELS)


def reasoning_effort_support(type_key: str, values: dict[str, str]) -> EffortSupport:
    """判断当前 provider / 模型能不能选推理强度，供界面决定显示方式。

    不联网：只用模型构造时读到的静态能力表。任何探测失败都按「不可用」处理，
    不能因为读不到能力表就挡住界面或让切换 provider 崩掉。
    """
    spec = get_spec(type_key)
    if not spec.supports_effort:
        return EffortSupport(mode="hidden", reason=f"{spec.label} 没有推理强度参数")
    try:
        model = spec.model_factory(values, "")
        levels = _declared_effort_levels(model)
    except Exception:  # noqa: BLE001 - 配置不全 / 依赖内部结构变化都按不可用处理
        return EffortSupport(mode="off", reason="无法读取该模型的能力信息，已固定为默认")
    if not levels:
        name = values.get("model", "").strip() or "当前模型"
        return EffortSupport(mode="off", reason=f"「{name}」未声明推理强度参数，已固定为默认")
    return EffortSupport(mode="on", levels=levels)
