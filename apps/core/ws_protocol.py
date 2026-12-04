"""
统一 WebSocket 事件协议 —— 性能测试 / 安全扫描 / MQTT 三模块共用。

为什么需要这一层
----------------
三个模块的实时推送本质是同一件事：任务跑起来后，把日志 / 进度 / 采样 / 结束
推给前端。各写一套会导致前端要写三套解析逻辑。这里统一：

- **事件结构**（方案 §4.2）：``{"type": "log"|"progress"|"status"|"sample"|"done", ...}``
- **group 命名**：``<module>_run_<run_id>``，如 ``perf_run_42``
- **推送入口**：``push_task_event()`` —— Redis 不可用时要吞掉异常，
  **绝不能让推送失败把正在跑的任务搞崩**。

⚠️ 与 channels 的 `type` 键冲突
---------------------------------
``group_send(group, event)`` 中的 ``event["type"]`` 是 **channels 的 handler 名**，
而业务事件自己也有 ``type``（log / progress / sample / done）。二者会互相覆盖。

现有 ``AppExecutionConsumer`` 直接 ``send_json(event)`` 把所有字段平铺发出去，
靠 handler 名（execution_log）兼任业务类型 —— 本模块不这么做：

    统一传 ``{"type": "task_event", "event": {原始事件}}``，
    consumer 只把内层的 ``event`` 发给前端。

这样前端拿到的就是干净的业务事件，且新增事件类型无需改 consumer。

配套动作（易漏）
----------------
新模块的 consumer **必须注册到 `backend/asgi.py`**，否则根本连不上。
当前 asgi.py 只注册了 app_automation 路由，落地时按方案 §4.2 新建 `backend/routing.py` 聚合。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Union

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from channels.middleware import BaseMiddleware
from django.urls import re_path

from apps.core.long_task import (
    EVENT_DONE,
    EVENT_LOG,
    EVENT_PROGRESS,
    EVENT_SAMPLE,
    EVENT_STATUS,
)

logger = logging.getLogger(__name__)

#: channels 的 handler 名（对应 TaskRunConsumer.task_event 方法）
TASK_EVENT_HANDLER = 'task_event'

__all__ = [
    'EVENT_LOG', 'EVENT_PROGRESS', 'EVENT_STATUS', 'EVENT_SAMPLE', 'EVENT_DONE',
    'TASK_EVENT_HANDLER', 'task_group', 'push_task_event', 'apush_task_event',
    'push_log', 'push_status', 'push_progress', 'push_sample', 'push_done',
    'TaskRunConsumer', 'build_websocket_patterns',
]


# --------------------------------------------------------------------------- #
# group 与推送
# --------------------------------------------------------------------------- #

def task_group(module: str, run_id: Union[int, str]) -> str:
    """统一的 WS group 名：``<module>_run_<run_id>``。"""
    return f'{module}_run_{run_id}'


def _wrap(module: str, run_id: Union[int, str], event: Dict[str, Any]) -> tuple:
    group = task_group(module, run_id)
    payload = {k: v for k, v in event.items() if k != 'type'}
    if event.get('type'):
        payload['type'] = event['type']
    payload.setdefault('run_id', run_id)
    payload.setdefault('module', module)
    return group, {'type': TASK_EVENT_HANDLER, 'event': payload}


def push_task_event(module: str, run_id: Union[int, str], event: Dict[str, Any]) -> bool:
    """同步上下文推送一条事件（Celery task、Django 视图里用这个）。

    返回是否推送成功。**失败只记日志，不抛异常** —— Redis/Channels 不可用时
    任务本身应继续跑完，实时推送是增强而非关键路径。
    """
    try:
        from channels.layers import get_channel_layer
        channel_layer = get_channel_layer()
        if channel_layer is None:
            logger.debug('CHANNEL_LAYERS 未配置，跳过 WS 推送（module=%s run=%s）', module, run_id)
            return False
        group, payload = _wrap(module, run_id, event)
        async_to_sync(channel_layer.group_send)(group, payload)
        return True
    except Exception as exc:  # noqa: BLE001 - 推送失败绝不能中断任务
        logger.warning('WS 推送失败（已忽略）module=%s run=%s type=%s: %s',
                       module, run_id, event.get('type'), exc)
        return False


async def apush_task_event(module: str, run_id: Union[int, str], event: Dict[str, Any]) -> bool:
    """异步上下文（AsyncConsumer / async 视图）用的推送版本。"""
    try:
        from channels.layers import get_channel_layer
        channel_layer = get_channel_layer()
        if channel_layer is None:
            return False
        group, payload = _wrap(module, run_id, event)
        await channel_layer.group_send(group, payload)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning('WS 推送失败（已忽略）module=%s run=%s: %s', module, run_id, exc)
        return False


# --------------------------- 便捷方法 --------------------------- #

def push_log(module: str, run_id: Union[int, str], message: str, level: str = 'info') -> bool:
    return push_task_event(module, run_id, {'type': EVENT_LOG, 'level': level, 'message': message})


def push_status(module: str, run_id: Union[int, str], status: str) -> bool:
    return push_task_event(module, run_id, {'type': EVENT_STATUS, 'status': status})


def push_progress(module: str, run_id: Union[int, str], percent: float, stage: str = '',
                  detail: str = '') -> bool:
    evt = {'type': EVENT_PROGRESS, 'percent': percent}
    if stage:
        evt['stage'] = stage
    if detail:
        evt['detail'] = detail
    return push_task_event(module, run_id, evt)


def push_sample(module: str, run_id: Union[int, str], data: Dict[str, Any]) -> bool:
    return push_task_event(module, run_id, {'type': EVENT_SAMPLE, 'data': data})


def push_done(module: str, run_id: Union[int, str], summary: Optional[Dict[str, Any]] = None) -> bool:
    return push_task_event(module, run_id, {'type': EVENT_DONE, 'summary': summary or {}})


# --------------------------------------------------------------------------- #
# Consumer 基类
# --------------------------------------------------------------------------- #

class TaskRunConsumer(AsyncJsonWebsocketConsumer):
    """三模块共用的 WS consumer 基类。

    子类只需声明两个类属性::

        class PerfRunConsumer(TaskRunConsumer):
            group_prefix = 'perf'      # → group 名 perf_run_<id>
            url_kwarg = 'run_id'       # 路由里的参数名
    """

    #: group 前缀，如 perf / security / mqtt
    group_prefix: str = ''
    #: 路由中的运行 ID 参数名
    url_kwarg: str = 'run_id'
    #: 是否要求已登录。默认 False —— 与现有 AppExecutionConsumer 行为一致。
    #: 已接入 ``JWTCookieAuthMiddleware``（从 httpOnly Cookie 解 access_token 填充
    #: scope['user']），因此三模块的 consumer 子类**应当显式设为 True**（P3）：
    #: 实时日志含源码路径 / MQTT payload，不能任何人知道 run_id 就能订阅。
    require_auth: bool = False

    async def connect(self) -> None:
        try:
            kwargs = self.scope.get('url_route', {}).get('kwargs', {})
            self.run_id = kwargs.get(self.url_kwarg)
            if self.run_id is None:
                logger.warning('WS 连接缺少 %s 参数，拒绝连接', self.url_kwarg)
                await self.close(code=4000)
                return

            user = self.scope.get('user')
            if self.require_auth and not (user and getattr(user, 'is_authenticated', False)):
                logger.warning('未认证的 WS 连接被拒绝: group_prefix=%s run=%s',
                               self.group_prefix, self.run_id)
                await self.close(code=4001)
                return

            self.group_name = task_group(self.group_prefix, self.run_id)
            await self.channel_layer.group_add(self.group_name, self.channel_name)
            await self.accept()
            logger.info('WS 连接建立: group=%s', self.group_name)
        except Exception as exc:  # noqa: BLE001
            logger.error('WS 连接失败: %s', exc)
            await self.close()

    async def disconnect(self, close_code) -> None:
        try:
            group = getattr(self, 'group_name', None)
            if group:
                await self.channel_layer.group_discard(group, self.channel_name)
        except Exception as exc:  # noqa: BLE001
            logger.error('WS 断开处理失败: %s', exc)

    async def task_event(self, event: Dict[str, Any]) -> None:
        """接收 group_send 的消息，只把内层业务事件发给前端。"""
        try:
            payload = event.get('event') or {}
            await self.send_json(payload)
        except Exception as exc:  # noqa: BLE001
            logger.error('WS 推送事件失败: %s', exc)

    async def receive_json(self, content: Dict[str, Any], **kwargs) -> None:
        """前端主动发来的消息。

        基类不做处理 —— 各模块按需覆写（例如 MQTT 调试台的"停止监听"）。
        默认忽略，避免未覆写时抛异常打断连接。
        """
        logger.debug('忽略前端 WS 消息: %s', content)


def build_websocket_patterns(url_prefix: str, consumer, kwarg: str = 'run_id'):
    """生成模块 routing.py 所需的 urlpatterns。

    ``url_prefix`` 形如 ``perf-testing``，最终路由 ``^ws/perf-testing/runs/(?P<run_id>\\d+)/$``。
    """
    return [
        re_path(rf'^ws/{url_prefix}/runs/(?P<{kwarg}>\d+)/$', consumer.as_asgi()),
    ]


# --------------------------------------------------------------------------- #
# JWT 鉴权中间件（P3）
# --------------------------------------------------------------------------- #

def _cookie_value(scope: Dict[str, Any], name: str) -> Optional[str]:
    """从 ASGI scope 的 headers 里解析指定 Cookie 的值。"""
    for header in scope.get('headers', []):
        if header[0] == b'cookie':
            for part in header[1].decode('utf-8', errors='ignore').split(';'):
                part = part.strip()
                if '=' in part:
                    key, _, value = part.partition('=')
                    if key == name:
                        return value
    return None


@database_sync_to_async
def _user_from_access_token(token: str):
    """用 SimpleJWT 解码 access_token 并查回 user；任何失败都返回匿名用户。"""
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import AnonymousUser
    from rest_framework_simplejwt.exceptions import TokenError
    from rest_framework_simplejwt.tokens import AccessToken

    try:
        access = AccessToken(token)  # 验证签名 / 过期 / token_type 必须为 access
        user_id = access.get('user_id')
    except (TokenError, KeyError, ValueError):
        return AnonymousUser()
    User = get_user_model()
    try:
        return User.objects.get(pk=user_id)
    except User.DoesNotExist:
        return AnonymousUser()


class JWTCookieAuthMiddleware(BaseMiddleware):
    """从 httpOnly Cookie 的 ``access_token`` 解出用户并填入 ``scope['user']``。

    为什么需要它：前端把 JWT 放在 httpOnly Cookie，而 ``AuthMiddlewareStack`` 只走
    Django session（本项目前端不用 session），导致 ``scope['user']`` 恒为匿名 ——
    这正是 ``TaskRunConsumer.require_auth`` 一直只能挂 False 的根因。

    接入后 ``require_auth=True`` 即可真正生效。**本中间件必须包在 AuthMiddlewareStack
    之内、紧贴 URLRouter**：这样 AuthMiddleware 先按 session 填充，本中间件随后用
    JWT Cookie 覆盖，最终「JWT Cookie 优先、session 兜底」。

    用法（asgi.py）::

        "websocket": AuthMiddlewareStack(
            JWTCookieAuthMiddleware(
                URLRouter(...)
            )
        ),
    """

    async def __call__(self, scope, receive, send):
        token = _cookie_value(scope, 'access_token')
        if token:
            scope['user'] = await _user_from_access_token(token)
        return await super().__call__(scope, receive, send)
