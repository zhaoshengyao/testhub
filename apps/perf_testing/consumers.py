# -*- coding: utf-8 -*-
from apps.core.ws_protocol import TaskRunConsumer


class PerfRunConsumer(TaskRunConsumer):
    """性能测试执行详情实时推送。

    group 名 ``perf_run_<run_id>``，路由 ``/ws/perf-testing/runs/<run_id>/``。
    实时日志可能暴露目标环境 URL 与接口路径，要求登录（JWT Cookie 中间件已接入）。
    """
    group_prefix = 'perf'
    url_kwarg = 'run_id'
    require_auth = True
