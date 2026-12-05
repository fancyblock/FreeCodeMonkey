"""MCP server 配置：单条 stdio 连接的可持久化表示。

与 ``core/provider_config.py`` 保持同一套写法：dataclass 承载数据，
Store 负责 JSON 编解码，界面只读写属性。

第一版只支持 stdio 传输（本机子进程）。``transport`` 字段留在这里是为了
将来加 Streamable HTTP 时不必改存储格式，界面暂不暴露。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field

DEFAULT_TIMEOUT_SECONDS = 120
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 3600

# 目前只实现了 stdio；其它取值会被 from_dict 归一到 stdio
TRANSPORT_STDIO = "stdio"


def _as_int(value: object, default: int) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _as_str_list(value: object) -> list[str]:
    """兼容三种来源：JSON 数组、单个字符串、其它脏数据。"""
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _as_str_dict(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        str(key).strip(): str(item)
        for key, item in value.items()
        if str(key).strip()
    }


@dataclass
class McpServerConfig:
    """一条已保存的 MCP server 配置。

    id           稳定唯一标识，工具命名与调用都靠它定位连接
    name         展示名，同时参与工具名前缀（会被清洗成合法标识符）
    command      启动 server 的可执行文件，例如 npx / uvx / python
    args         传给 command 的参数，每项独立成行
    env          额外环境变量，与当前进程环境合并
    cwd          子进程工作目录；留空表示继承应用进程的当前目录
    enabled      关掉后不连接，也不暴露任何工具
    auto_approve 该 server 的工具免审批；默认关闭，因为它绕过了工作区路径沙箱
    timeout      单次调用的超时秒数
    """

    id: str
    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str = ""
    enabled: bool = True
    auto_approve: bool = False
    timeout: int = DEFAULT_TIMEOUT_SECONDS
    transport: str = TRANSPORT_STDIO

    @classmethod
    def create(
        cls,
        name: str,
        command: str,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        cwd: str = "",
        enabled: bool = True,
        auto_approve: bool = False,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
    ) -> "McpServerConfig":
        return cls(
            id=uuid.uuid4().hex,
            name=name,
            command=command,
            args=list(args or []),
            env=dict(env or {}),
            cwd=cwd,
            enabled=enabled,
            auto_approve=auto_approve,
            timeout=timeout,
        )

    @property
    def label(self) -> str:
        return self.name.strip() or self.command.strip() or "(未命名)"

    @property
    def call_timeout(self) -> int:
        """夹到合理区间的超时秒数。"""
        return max(MIN_TIMEOUT_SECONDS, min(self.timeout, MAX_TIMEOUT_SECONDS))

    def validate(self) -> None:
        """保存前的校验。只检查结构性问题，不验证命令是否真的能跑。"""
        if not self.name.strip():
            raise ValueError("server 名称不能为空")
        if not self.command.strip():
            raise ValueError(f"[{self.label}] 缺少启动命令")

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "command": self.command,
            "args": list(self.args),
            "env": dict(self.env),
            "cwd": self.cwd,
            "enabled": self.enabled,
            "auto_approve": self.auto_approve,
            "timeout": self.timeout,
            "transport": TRANSPORT_STDIO,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "McpServerConfig":
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex),
            name=str(data.get("name", "")),
            command=str(data.get("command", "")),
            args=_as_str_list(data.get("args", [])),
            env=_as_str_dict(data.get("env", {})),
            cwd=str(data.get("cwd", "")),
            enabled=bool(data.get("enabled", True)),
            auto_approve=bool(data.get("auto_approve", False)),
            timeout=_as_int(data.get("timeout", DEFAULT_TIMEOUT_SECONDS), DEFAULT_TIMEOUT_SECONDS),
            transport=TRANSPORT_STDIO,
        )


class McpServerStore:
    """配置列表的 JSON 编解码。脏数据一律跳过，不让一条坏配置拖垮整张表。"""

    @staticmethod
    def loads(raw: str) -> list[McpServerConfig]:
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        result: list[McpServerConfig] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                config = McpServerConfig.from_dict(item)
                config.validate()
            except ValueError:
                continue
            result.append(config)
        return result

    @staticmethod
    def dumps(configs: list[McpServerConfig]) -> str:
        return json.dumps([config.to_dict() for config in configs], ensure_ascii=False)


def parse_args(text: str) -> list[str]:
    """把「每行一个参数」的文本解析成列表。

    不用 shlex：Windows 路径里的反斜杠会被当成转义符吃掉，
    而 MCP 的 args 本来就是数组，按行输入最不容易出错。
    """
    return [line.strip() for line in text.splitlines() if line.strip()]


def format_args(args: list[str]) -> str:
    return "\n".join(args)


def parse_env(text: str) -> dict[str, str]:
    """把 ``KEY=VALUE`` 多行文本解析成字典；空行与 # 注释忽略。"""
    env: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, separator, value = stripped.partition("=")
        key = key.strip()
        if not key or not separator:
            continue
        env[key] = value.strip()
    return env


def format_env(env: dict[str, str]) -> str:
    return "\n".join(f"{key}={value}" for key, value in env.items())
