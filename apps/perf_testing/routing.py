# -*- coding: utf-8 -*-
from apps.core.ws_protocol import build_websocket_patterns

from .consumers import PerfRunConsumer

websocket_urlpatterns = build_websocket_patterns('perf-testing', PerfRunConsumer)
