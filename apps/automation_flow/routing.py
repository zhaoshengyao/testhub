# -*- coding: utf-8 -*-
from django.urls import re_path

from .consumers import AutomationFlowConsumer

# flow 主键是 UUID，不走 build_websocket_patterns 的 \d+ 正则
websocket_urlpatterns = [
    re_path(r'^ws/automation-flow/flow/(?P<flow_id>[0-9a-f-]{36})/$', AutomationFlowConsumer.as_asgi()),
]
