# -*- coding: utf-8 -*-
from apps.core.ws_protocol import TaskRunConsumer


class SecRunConsumer(TaskRunConsumer):
    """安全扫描执行实时推送。

    group 名 ``security_run_<run_id>``，路由 ``/ws/security-testing/runs/<run_id>/``。
    实时事件含 **Finding 摘要 + 源码文件路径**（``Finding.raw`` 不外推，但 target/location
    已暴露目录结构），属敏感信息，**必须登录**（JWT Cookie 中间件已接入）。
    """

    group_prefix = 'security'
    url_kwarg = 'run_id'
    require_auth = True
