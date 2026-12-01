# -*- coding: utf-8 -*-
from apps.core.ws_protocol import TaskRunConsumer


class AutomationFlowConsumer(TaskRunConsumer):
    """自动化编排详情实时推送。

    group 名 ``automation_flow_flow_<uuid>``，路由 ``/ws/automation-flow/flow/<uuid>/``。
    实时日志可能包含目标环境 URL，要求登录。
    """
    group_prefix = 'automation_flow_flow'
    url_kwarg = 'flow_id'
    require_auth = True
