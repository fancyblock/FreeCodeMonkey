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

from app.i18n import tr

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
        raise ModelListError(tr("core.provider_models.list_models.1", config.type))
    return fetcher(config.values)


# ---- 各类 provider 的取法 ----
def _fetch_openai(values: dict[str, str]) -> list[str]:
    key = values.get("api_key", "").strip()
    if not key:
        raise ModelListError(tr("core.provider_models._fetch_openai.1"))
    headers = {"Authorization": f"Bearer {key}"}
    return _first_success(_openai_urls(_root(values.get("base_url"), _OPENAI_BASE)), headers)


def _fetch_anthropic(values: dict[str, str]) -> list[str]:
    key = values.get("api_key", "").strip()
    if not key:
        raise ModelListError(tr("core.provider_models._fetch_anthropic.1"))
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
    raise failure or ModelListError(tr("core.provider_models._first_success.1"))


def _get(url: str, headers: dict[str, str]) -> object:
    try:
        response = httpx.get(
            url,
            headers=headers,
            timeout=TIMEOUT_SECONDS,
            follow_redirects=True,
        )
    except httpx.TimeoutException as exc:
        raise ModelListError(tr("core.provider_models._get.1", TIMEOUT_SECONDS, url)) from exc
    except httpx.HTTPError as exc:
        raise ModelListError(tr("core.provider_models._get.2", url, type(exc).__name__)) from exc

    status = response.status_code
    if status == 404:
        raise _NotFound(tr("core.provider_models._get.3", url))
    if status >= 400:
        raise ModelListError(_status_message(status))

    try:
        return response.json()
    except ValueError as exc:
        raise ModelListError(tr("core.provider_models._get.4", url)) from exc


def _status_message(status: int) -> str:
    if status == 401:
        return tr("core.provider_models._status_message.1")
    if status == 403:
        return tr("core.provider_models._status_message.2")
    if status == 429:
        return tr("core.provider_models._status_message.3")
    if status >= 500:
        return tr("core.provider_models._status_message.4", status)
    return tr("core.provider_models._status_message.5", status)


def _extract_ids(payload: object, url: str) -> list[str]:
    if isinstance(payload, dict):
        rows = payload.get("data", payload.get("models"))
    else:
        rows = payload
    if not isinstance(rows, list):
        raise ModelListError(tr("core.provider_models._extract_ids.1", url))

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
