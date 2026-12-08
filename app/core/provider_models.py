"""从 provider 端点拉取可用模型列表。

只做一件事：给一份填好的配置，向服务端查询「有哪些模型可用」。
网络调用是阻塞的，界面层必须放到后台线程执行（见 app.workers.run_in_thread）。

各类型对应的端点：

- openai_compatible  GET {base}/v1/models  → ``{"data": [{"id": ...}]}``
- anthropic          GET {base}/v1/models  → ``{"data": [{"id": ...}]}``
- ollama             GET {base}/api/tags   → ``{"models": [{"name": ...}]}``

兼容端点的版本前缀写法不统一（有的要 ``/v1``，有的不要），所以按候选路径
依次尝试，第一个成功即返回；只有 404 会换下一个候选，其余错误直接上报。
"""

from __future__ import annotations

import httpx

from .provider_config import ProviderConfig

TIMEOUT_SECONDS = 8.0

_OPENAI_BASE = "https://api.openai.com"
_ANTHROPIC_BASE = "https://api.anthropic.com"
_OLLAMA_BASE = "http://localhost:11434"
_ANTHROPIC_VERSION = "2023-06-01"


class ModelListError(Exception):
    """拉取模型列表失败：网络不通、鉴权失败、响应格式不符都归到这里。"""


class _NotFound(ModelListError):
    """候选路径不存在（404），可以静默尝试下一个候选。"""


# ---- 公开接口 ----
def supports_model_list(type_key: str) -> bool:
    """该 provider 类型是否支持自动获取模型列表。"""
    return type_key in _FETCHERS


def list_models(config: ProviderConfig) -> list[str]:
    """返回端点声明的模型 id 列表（按名称排序、去重）。"""
    fetcher = _FETCHERS.get(config.type)
    if fetcher is None:
        raise ModelListError(f"该类型（{config.type}）不支持自动获取模型列表")
    return fetcher(config.values)


# ---- 各类 provider 的取法 ----
def _fetch_openai(values: dict[str, str]) -> list[str]:
    key = values.get("api_key", "").strip()
    if not key:
        raise ModelListError("请先填写 API Key")
    headers = {"Authorization": f"Bearer {key}"}
    return _first_success(_openai_urls(_root(values.get("base_url"), _OPENAI_BASE)), headers)


def _fetch_anthropic(values: dict[str, str]) -> list[str]:
    key = values.get("api_key", "").strip()
    if not key:
        raise ModelListError("请先填写 API Key")
    headers = {"x-api-key": key, "anthropic-version": _ANTHROPIC_VERSION}
    base = _root(values.get("base_url"), _ANTHROPIC_BASE)
    return _first_success([f"{base}/v1/models?limit=1000"], headers)


def _fetch_ollama(values: dict[str, str]) -> list[str]:
    base = _root(values.get("base_url"), _OLLAMA_BASE)
    return _first_success([f"{base}/api/tags", f"{base}/v1/models"], {})


_FETCHERS = {
    "openai_compatible": _fetch_openai,
    "anthropic": _fetch_anthropic,
    "ollama": _fetch_ollama,
}


# ---- URL 拼装 ----
def _root(value: str | None, fallback: str) -> str:
    """用户填的地址可能带尾斜杠，统一去掉；留空则用该类型的官方地址。"""
    return (value or "").strip().rstrip("/") or fallback


def _versioned(base: str) -> bool:
    """地址末段已经是版本号（/v1、/v4…）时，不再补 /v1。"""
    tail = base.rsplit("/", 1)[-1]
    return len(tail) > 1 and tail[0] == "v" and tail[1:].isdigit()


def _openai_urls(base: str) -> list[str]:
    if _versioned(base):
        return [f"{base}/models"]
    # 多数兼容网关挂在 /v1 下，但少数（含部分自建代理）直接暴露 /models
    return [f"{base}/v1/models", f"{base}/models"]


# ---- 请求与解析 ----
def _first_success(urls: list[str], headers: dict[str, str]) -> list[str]:
    failure: ModelListError | None = None
    for url in urls:
        try:
            payload = _get(url, headers)
        except _NotFound as exc:
            failure = exc
            continue
        return _extract_ids(payload, url)
    raise failure or ModelListError("没有可用的模型列表端点")


def _get(url: str, headers: dict[str, str]) -> object:
    try:
        response = httpx.get(
            url,
            headers=headers,
            timeout=TIMEOUT_SECONDS,
            follow_redirects=True,
        )
    except httpx.TimeoutException as exc:
        raise ModelListError(f"请求超时（{TIMEOUT_SECONDS:.0f}s）：{url}") from exc
    except httpx.HTTPError as exc:
        raise ModelListError(f"无法连接 {url}（{type(exc).__name__}）") from exc

    status = response.status_code
    if status == 404:
        raise _NotFound(f"{url} 不存在，请确认服务地址是否填写正确")
    if status >= 400:
        raise ModelListError(_status_message(status))

    try:
        return response.json()
    except ValueError as exc:
        raise ModelListError(f"{url} 返回的不是 JSON，这可能不是模型服务地址") from exc


def _status_message(status: int) -> str:
    if status == 401:
        return "认证失败（401）：API Key 无效或缺失"
    if status == 403:
        return "无权限（403）：该 Key 不能读取模型列表"
    if status == 429:
        return "请求过于频繁（429），请稍后再试"
    if status >= 500:
        return f"服务端错误（HTTP {status}）"
    return f"请求失败（HTTP {status}）"


def _extract_ids(payload: object, url: str) -> list[str]:
    if isinstance(payload, dict):
        rows = payload.get("data", payload.get("models"))
    else:
        rows = payload
    if not isinstance(rows, list):
        raise ModelListError(f"{url} 的响应里没有模型列表，无法解析")

    ids: list[str] = []
    for row in rows:
        if isinstance(row, dict):
            raw = row.get("id") or row.get("name") or row.get("model")
        else:
            raw = row
        text = str(raw).strip() if raw else ""
        if text:
            ids.append(text)
    return sorted(set(ids))
