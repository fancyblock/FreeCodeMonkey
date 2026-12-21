"""把 MCP 的异步客户端桥接成同步调用。

AgentRuntime 在工作线程里同步执行工具，而 mcp SDK 是异步的。这里起一条专用
线程跑 asyncio 事件循环，并让所有 MCP 操作都在**同一个常驻协程**里串行执行。

为什么必须同一个协程：SDK 内部用 anyio 的取消作用域管理子进程与 task group，
而 anyio 要求 enter / exit 落在同一个 task，否则关闭时会抛
``Attempted to exit cancel scope in a different task than it was entered in``。
把连接、列工具、调用、关闭全部投递给一个常驻 supervisor，就天然满足这条约束。

代价是所有 MCP 调用串行。这与 runtime 本身串行调用工具的行为一致，不构成
额外限制，换来的是不必为每个 server 维护独立的 task 生命周期。
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from typing import Awaitable, Callable, TypeVar

from app.i18n import tr

_T = TypeVar("_T")

# 循环启动的最长等待：超过这个时间说明线程根本没跑起来
START_TIMEOUT_SECONDS = 10.0


class BridgeError(RuntimeError):
    """桥接层不可用（未启动、已关闭、线程异常）。"""


class BridgeTimeout(BridgeError):
    """等待异步结果超时。

    注意：超时只是让调用方不再等待，协程本身可能仍在跑（asyncio 的
    run_coroutine_threadsafe 取消不保证中断已进入 await 的代码）。
    调用方应把该 server 标记为不健康，而不是反复重试。
    """


class AsyncBridge:
    """一条专用线程 + 一个常驻 supervisor 协程。"""

    def __init__(self, name: str = "mcp-loop") -> None:
        self._name = name
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._closed = False

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._closed

    # ---- 生命周期 ----
    def start(self, timeout: float = START_TIMEOUT_SECONDS) -> None:
        """启动循环线程；已在运行时是幂等的，关闭后可以重新启动。"""
        if self._thread is not None:
            if self._thread.is_alive() and not self._closed:
                return
            if self._thread.is_alive():
                # 上一个循环还卡在某个 await 上：再起一条线程会出现两个循环，
                # 宁可报错让调用方决定，也不要制造难查的竞态。
                raise BridgeError(tr("mcp.bridge.AsyncBridge.start.1"))
            # 线程已经结束：清掉旧状态，按全新实例处理
            self._thread = None
            self._loop = None
            self._queue = None

        self._closed = False
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            raise BridgeError(tr("mcp.bridge.AsyncBridge.start.2", timeout))

    def shutdown(self, timeout: float = 10.0) -> bool:
        """让 supervisor 退出并回收线程。返回线程是否真的结束了。

        从未启动过时是空操作——调用方可以在任何阶段放心调用。
        返回 False 说明还有调用卡在 await 上；线程是 daemon，进程退出时
        会被一并回收，调用方不必在这里死等。
        """
        if self._thread is None:
            return True
        if self._closed:
            return not self._thread.is_alive()
        self._closed = True
        loop, queue, thread = self._loop, self._queue, self._thread
        if loop is None or queue is None:
            return not thread.is_alive()
        try:
            loop.call_soon_threadsafe(queue.put_nowait, None)
        except RuntimeError:
            # 循环已经停了
            return not thread.is_alive()
        thread.join(timeout)
        return not thread.is_alive()

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._queue = asyncio.Queue()
        self._ready.set()
        try:
            loop.run_until_complete(self._supervisor())
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:  # noqa: BLE001 - 收尾失败不该影响进程退出
                pass
            loop.close()

    async def _supervisor(self) -> None:
        """串行执行提交上来的协程，直到收到 None 退出。"""
        assert self._queue is not None
        while True:
            job = await self._queue.get()
            if job is None:
                return
            factory, future = job
            if not future.set_running_or_notify_cancel():
                continue
            try:
                result = await factory()
            except BaseException as exc:  # noqa: BLE001 - 原样交回调用方
                if not future.cancelled():
                    future.set_exception(exc)
            else:
                if not future.cancelled():
                    future.set_result(result)

    # ---- 提交 ----
    def submit(
        self,
        factory: Callable[[], Awaitable[_T]],
        timeout: float | None = None,
    ) -> _T:
        """把协程工厂交给 supervisor 执行，并同步等待结果。

        传工厂而不是协程对象：协程必须在循环线程里创建，否则会绑定到错误的
        事件循环。``timeout`` 为 None 表示一直等（内部调用请务必给超时）。
        """
        loop, queue = self._loop, self._queue
        if loop is None or queue is None or self._closed:
            raise BridgeError(tr("mcp.bridge.AsyncBridge.submit.1"))

        future: concurrent.futures.Future = concurrent.futures.Future()
        try:
            loop.call_soon_threadsafe(queue.put_nowait, (factory, future))
        except RuntimeError as exc:
            raise BridgeError(tr("mcp.bridge.AsyncBridge.submit.2", exc)) from exc

        try:
            return future.result(timeout)
        except concurrent.futures.TimeoutError as exc:
            future.cancel()
            raise BridgeTimeout(
                tr("mcp.bridge.AsyncBridge.submit.3", timeout) if timeout else tr("mcp.bridge.AsyncBridge.submit.4")
            ) from exc
