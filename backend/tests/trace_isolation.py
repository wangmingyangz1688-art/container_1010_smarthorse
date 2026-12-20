"""测试专用的 Trace 隔离工具。

背景：路由在构造 `RunTrace` 时会读 `get_settings().trace_viewer_enabled`。如果
开发机上的 `backend/.env` 打开了观测查看器（`TRACE_VIEWER_ENABLED=true`），那么
**任何直接调用路由函数的测试都会真的写入生产观测库**，在用户的运行历史里留下
伪造的运行（例如"agent 模式 / 2ms / 5 个事件 / 0 个节点"）。这类污染很难被发现，
因为它只出现在运行了测试的机器上。

用法：在直接调用路由的测试类里加一行

    class SomeRouteTests(unittest.TestCase):
        def setUp(self):
            start_trace_isolation(self)
            ...

它把观测出口显式关掉，因此测试既不需要知道宿主机配置，也不会写任何真实数据。
注意 Python 3.10 没有 ``TestCase.enterContext``，因此这里用显式 patch + addCleanup。
"""

from contextlib import contextmanager
from typing import Iterator
from unittest.mock import patch

from app.api.routes import activity


@contextmanager
def disable_trace_sink() -> Iterator[None]:
    """在 with 块内让请求级 Trace 不向观测注册表投递事件。"""
    with patch.object(activity, "_trace_event_sink", return_value=None):
        yield


def start_trace_isolation(test_case) -> None:
    """在测试的 setUp 里调用：关闭观测出口，并在测试结束时自动还原。

    Python 3.10 的 ``unittest.TestCase`` 没有 ``enterContext``，因此显式
    start/stop 并交给 ``addCleanup`` 收尾。
    """
    patcher = patch.object(activity, "_trace_event_sink", return_value=None)
    patcher.start()
    test_case.addCleanup(patcher.stop)


@contextmanager
def isolated_trace_store(store) -> Iterator[None]:
    """把观测出口指向给定的 TraceStore（需要断言写入内容时使用）。"""
    with patch.object(activity, "_trace_event_sink", return_value=store.publish):
        yield
