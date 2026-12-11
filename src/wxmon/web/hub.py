"""SSE 广播中枢：把监控线程产生的事件推给所有已连接的浏览器。"""
from __future__ import annotations

import asyncio
import threading
from typing import Any, Optional


class EventHub:
    def __init__(self, max_queue: int = 500):
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._subs: set[asyncio.Queue] = set()
        self._max_queue = max_queue
        self._lock = threading.Lock()

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    # 可从任意线程调用
    def publish(self, item: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._fanout, item)
        except RuntimeError:
            pass

    def _fanout(self, item: dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(item)
            except asyncio.QueueFull:
                # 客户端太慢，丢掉最旧的一条再塞
                try:
                    q.get_nowait()
                    q.put_nowait(item)
                except Exception:
                    pass

    # 以下在事件循环内使用
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self._max_queue)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subs.discard(q)

    @property
    def subscribers(self) -> int:
        with self._lock:
            return len(self._subs)
