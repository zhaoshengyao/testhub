# -*- coding: utf-8 -*-
import logging

from channels.db import database_sync_to_async

from apps.core.ws_protocol import TaskRunConsumer

logger = logging.getLogger('site_explorer')


class AutomationFlowConsumer(TaskRunConsumer):
    """自动化编排详情实时推送。

    group 名 ``automation_flow_flow_<uuid>``，路由 ``/ws/automation-flow/flow/<uuid>/``。
    实时日志可能包含目标环境 URL，要求登录 + 对象级可见校验
    （B5：仅 creator / 项目成员 / 管理员可订阅，口径同 views.get_queryset，v3 §3.9）。
    """
    group_prefix = 'automation_flow_flow'
    url_kwarg = 'flow_id'
    require_auth = True

    @database_sync_to_async
    def _user_can_view(self, flow_id, user):
        from django.db.models import Q

        from apps.automation_flow.models import AutomationFlowRun

        # 不存在 → False；存在且（creator 或 项目成员）→ True；管理员已在调用方短路
        return AutomationFlowRun.objects.filter(
            Q(id=flow_id), Q(creator=user) | Q(project__members=user),
        ).exists()

    async def connect(self):
        # 对象级校验（登录校验由基类 connect 负责，这里先做更细的可见性判断）
        flow_id = self.scope.get('url_route', {}).get('kwargs', {}).get(self.url_kwarg)
        user = self.scope.get('user')
        if user and getattr(user, 'is_authenticated', False) and flow_id:
            try:
                allowed = await self._user_can_view(flow_id, user)
            except Exception:  # noqa: BLE001 —— 校验异常一律拒绝订阅
                logger.exception('automation_flow ws 可见性校验异常 flow_id=%s', flow_id)
                allowed = False
            if not allowed:
                await self.close(code=4003)
                return
        await super().connect()
