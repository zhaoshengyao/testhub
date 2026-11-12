# -*- coding: utf-8 -*-
from apps.core.ws_protocol import build_websocket_patterns

from .consumers import SecRunConsumer

websocket_urlpatterns = build_websocket_patterns('security-testing', SecRunConsumer)
