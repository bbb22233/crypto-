"""Job 心跳 context manager（兼用 sync / async with）。

用法::

    with heartbeat_scope(store, "scan"):
        await do_scan()

或::

    async with heartbeat_scope(store, "scan"):
        await do_scan()

进入时写 ``last_started_at`` 与 ``status=running``；正常退出写 ``ok``；
异常退出写 ``error`` + 错误消息 + 同时写一条 system_event 级别 error。
异常**不**被吞掉，会向上抛。
"""

from __future__ import annotations

import logging
from typing import Optional

log = logging.getLogger(__name__)


class heartbeat_scope:
    def __init__(self, store, job_name: str):
        self.store = store
        self.job_name = job_name
        self.error: Optional[BaseException] = None

    # 同步 with
    def __enter__(self):
        try:
            self.store.heartbeat_start(self.job_name)
        except Exception as exc:                       # noqa: BLE001
            log.warning("heartbeat_start 失败 %s: %s", self.job_name, exc)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self._finish(exc_val)
        return False                       # 不吞异常

    # 异步 with
    async def __aenter__(self):
        return self.__enter__()

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return self.__exit__(exc_type, exc_val, exc_tb)

    def _finish(self, exc):
        try:
            if exc is None:
                self.store.heartbeat_finish(self.job_name, "ok")
            else:
                msg = f"{type(exc).__name__}: {exc}"[:500]
                self.store.heartbeat_finish(self.job_name, "error", error=msg)
                try:
                    self.store.write_event(
                        f"job_error:{self.job_name}", "error", msg)
                except Exception as evt_exc:           # noqa: BLE001
                    log.warning("write_event 失败 %s: %s",
                                  self.job_name, evt_exc)
        except Exception as exc2:                      # noqa: BLE001
            log.warning("heartbeat_finish 失败 %s: %s", self.job_name, exc2)
