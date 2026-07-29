import json
import logging

from rest_framework import viewsets, permissions, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django.http import StreamingHttpResponse

from .models import AIProviderConfig, AssistantSession, ChatMessage
from .serializers import (
    AIProviderConfigDetailSerializer,
    AIProviderConfigSerializer,
    AssistantSessionCreateSerializer,
    AssistantSessionListSerializer,
    AssistantSessionSerializer,
    ChatMessageSerializer,
)
from .ai_engine import AIProviderEngine

logger = logging.getLogger(__name__)


class AssistantSessionViewSet(viewsets.ModelViewSet):
    """智能助手会话视图集"""
    permission_classes = [permissions.IsAuthenticated]

    def get_serializer_class(self):
        if self.action in ['update', 'partial_update']:
            return AssistantSessionCreateSerializer
        if self.action == 'list':
            return AssistantSessionListSerializer
        return AssistantSessionSerializer

    def get_queryset(self):
        return AssistantSession.objects.filter(user=self.request.user)

    def create(self, request, *args, **kwargs):
        """创建会话 - 使用创建序列化器输入，返回完整会话数据"""
        serializer = AssistantSessionCreateSerializer(
            data=request.data, context={'request': request}
        )
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        # 返回完整会话数据（包含 provider_name 等字段）
        instance = serializer.instance
        output_serializer = AssistantSessionListSerializer(instance)
        headers = self.get_success_headers(output_serializer.data)
        return Response(output_serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    @action(detail=True, methods=['get'])
    def messages(self, request, pk=None):
        """获取会话的聊天消息"""
        session = self.get_object()
        messages = session.chat_messages.all()
        serializer = ChatMessageSerializer(messages, many=True)
        return Response(serializer.data)


class ChatViewSet(viewsets.ViewSet):
    """聊天功能ViewSet - 支持阻塞和流式响应"""
    permission_classes = [permissions.IsAuthenticated]

    @action(detail=False, methods=['post'])
    def send_message(self, request):
        """发送消息到 AI Provider（阻塞模式）"""
        session_id = request.data.get('session_id')
        message = request.data.get('message')

        if not session_id or not message:
            return Response(
                {'error': 'session_id和message都是必填项'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # 获取会话
        try:
            session = AssistantSession.objects.get(
                session_id=session_id,
                user=request.user
            )
        except AssistantSession.DoesNotExist:
            return Response(
                {'error': '会话不存在'},
                status=status.HTTP_404_NOT_FOUND
            )

        # 获取激活的 AI Provider
        config = AIProviderConfig.get_active_config()
        if not config:
            return Response(
                {'error': '未配置AI Provider，请先在配置中心配置'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # 获取 Provider 实例
        try:
            provider = AIProviderEngine.get_provider_from_config(config)
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        # 获取历史消息（最近10轮）
        history_messages = list(
            session.chat_messages.filter(role__in=['user', 'assistant'])
            .order_by('-created_at')[:20]
            .values('role', 'content')
        )
        history_messages.reverse()  # 按时间正序

        # 保存用户消息
        user_message = ChatMessage.objects.create(
            session=session,
            role='user',
            content=message,
            provider_name=config.provider_type,
            model_name=config.model_name,
            conversation_id=session.conversation_id,
        )

        # 调用 AI Provider
        result = provider.chat(
            message=message,
            conversation_id=session.conversation_id,
            user_id=str(request.user.id),
            history=history_messages,
        )

        if result.error:
            # 删除已保存的用户消息（因为没有成功回复）
            user_message.delete()
            return Response(
                {'error': result.error},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        # 更新会话的 conversation_id
        if result.conversation_id and not session.conversation_id:
            session.conversation_id = result.conversation_id
            session.save()

        # 保存助手回复
        assistant_message = ChatMessage.objects.create(
            session=session,
            role='assistant',
            content=result.content,
            conversation_id=result.conversation_id,
            message_id=result.message_id,
            provider_name=config.provider_type,
            model_name=config.model_name,
            token_usage=result.usage,
        )

        return Response({
            'user_message': ChatMessageSerializer(user_message).data,
            'assistant_message': ChatMessageSerializer(assistant_message).data,
            'conversation_id': result.conversation_id,
            'provider': config.provider_type,
            'model': config.model_name,
        })

    @action(detail=False, methods=['post'])
    def send_message_stream(self, request):
        """发送消息到 AI Provider（流式模式）- 返回 SSE 流"""
        session_id = request.data.get('session_id')
        message = request.data.get('message')

        if not session_id or not message:
            return Response(
                {'error': 'session_id和message都是必填项'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # 获取会话
        try:
            session = AssistantSession.objects.get(
                session_id=session_id,
                user=request.user
            )
        except AssistantSession.DoesNotExist:
            return Response(
                {'error': '会话不存在'},
                status=status.HTTP_404_NOT_FOUND
            )

        # 获取激活的 AI Provider
        config = AIProviderConfig.get_active_config()
        if not config:
            return Response(
                {'error': '未配置AI Provider，请先在配置中心配置'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # 获取 Provider 实例
        try:
            provider = AIProviderEngine.get_provider_from_config(config)
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        # 获取历史消息
        history_messages = list(
            session.chat_messages.filter(role__in=['user', 'assistant'])
            .order_by('-created_at')[:20]
            .values('role', 'content')
        )
        history_messages.reverse()

        # 保存用户消息
        user_message = ChatMessage.objects.create(
            session=session,
            role='user',
            content=message,
            provider_name=config.provider_type,
            model_name=config.model_name,
            conversation_id=session.conversation_id,
        )

        def stream_generator():
            """SSE 流式生成器"""
            full_content = ''
            conv_id = None
            msg_id = None
            usage = {}

            try:
                for sse_event in provider.chat_stream(
                    message=message,
                    conversation_id=session.conversation_id,
                    user_id=str(request.user.id),
                    history=history_messages,
                ):
                    yield sse_event

                    # 解析 SSE 事件以收集完整内容
                    if sse_event.startswith('data: '):
                        try:
                            event_data = json.loads(sse_event[6:])
                            event_type = event_data.get('type')

                            if event_type == 'token':
                                full_content += event_data.get('content', '')
                            elif event_type == 'done':
                                full_content = event_data.get('content', full_content)
                                conv_id = event_data.get('conversation_id')
                                msg_id = event_data.get('message_id')
                                usage = event_data.get('usage', {})
                            elif event_type == 'error':
                                # 流式出错，删除用户消息
                                user_message.delete()
                        except json.JSONDecodeError:
                            pass

            except Exception as e:
                logger.error(f'SSE stream error: {str(e)}')
                yield f'data: {json.dumps({"type": "error", "content": f"Stream error: {str(e)}"})}\n\n'
                user_message.delete()
                return

            # 流结束后保存助手回复
            if full_content:
                # 更新会话 conversation_id
                if conv_id and not session.conversation_id:
                    session.conversation_id = conv_id
                    session.save()

                ChatMessage.objects.create(
                    session=session,
                    role='assistant',
                    content=full_content,
                    conversation_id=conv_id,
                    message_id=msg_id,
                    provider_name=config.provider_type,
                    model_name=config.model_name,
                    token_usage=usage,
                )

        response = StreamingHttpResponse(
            stream_generator(),
            content_type='text/event-stream',
        )
        response['Cache-Control'] = 'no-cache'
        response['X-Accel-Buffering'] = 'no'
        return response
