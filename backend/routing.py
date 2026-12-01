# -*- coding: utf-8 -*-
"""WebSocket 路由聚合。

方案 §4.2：各模块在各自 ``routing.py`` 定义路由，这里聚合成一份，
``asgi.py`` 指向本模块（不要把新路由塞进 app_automation/routing.py）。
"""
from apps.app_automation import routing as app_automation_routing
from apps.automation_flow import routing as automation_flow_routing
from apps.perf_testing import routing as perf_testing_routing
from apps.security_testing import routing as security_testing_routing

websocket_urlpatterns = (
    app_automation_routing.websocket_urlpatterns
    + automation_flow_routing.websocket_urlpatterns
    + perf_testing_routing.websocket_urlpatterns
    + security_testing_routing.websocket_urlpatterns
)
