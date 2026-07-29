import logging

from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, BasePermission, SAFE_METHODS

from .models import AIProviderConfig
from .serializers import AIProviderConfigSerializer, AIProviderConfigDetailSerializer
from .ai_engine import AIProviderEngine, PROVIDER_INFO

logger = logging.getLogger(__name__)


class IsAdminForWrite(BasePermission):
    """
    AI Provider 配置为平台级全局配置，影响整个助手的出网与凭据。
    读操作（list/retrieve/active/状态查询）允许任意已登录用户；
    写操作（create/update/partial_update/destroy/activate/test_connection）仅限管理员，
    防止普通用户篡改平台 AI 出网地址或注入凭据造成 SSRF / 滥用。
    """
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if request.method in SAFE_METHODS:
            return True
        return bool(user.is_staff or user.is_superuser)


class AIProviderConfigViewSet(viewsets.ModelViewSet):
    """AI Provider 配置管理ViewSet"""
    queryset = AIProviderConfig.objects.all()
    permission_classes = [IsAdminForWrite]

    def get_serializer_class(self):
        if self.action in ['list', 'retrieve']:
            return AIProviderConfigDetailSerializer
        return AIProviderConfigSerializer

    def list(self, request):
        """获取所有配置列表"""
        configs = self.get_queryset()
        serializer = AIProviderConfigDetailSerializer(configs, many=True)
        return Response({
            'configs': serializer.data,
            'active_config': None,
        })

    @action(detail=False, methods=['get'])
    def active(self, request):
        """获取当前激活的配置"""
        active_config = AIProviderConfig.get_active_config()
        if active_config:
            serializer = AIProviderConfigDetailSerializer(active_config)
            return Response(serializer.data)
        return Response({'message': '未找到激活的配置'}, status=status.HTTP_404_NOT_FOUND)

    @action(detail=False, methods=['post'])
    def activate(self, request, pk=None):
        """激活指定配置"""
        config_id = request.data.get('id')
        if not config_id:
            return Response({'error': 'id是必填项'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            config = AIProviderConfig.objects.get(pk=config_id)
        except AIProviderConfig.DoesNotExist:
            return Response({'error': '配置不存在'}, status=status.HTTP_404_NOT_FOUND)

        # 将其他配置设为不激活
        AIProviderConfig.objects.exclude(pk=config_id).update(is_active=False)
        config.is_active = True
        config.save()

        serializer = AIProviderConfigDetailSerializer(config)
        return Response(serializer.data)

    def create(self, request):
        """创建新配置"""
        # 如果设置为激活，先将其他配置设为不激活
        if request.data.get('is_active', False):
            AIProviderConfig.objects.update(is_active=False)

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(AIProviderConfigDetailSerializer(serializer.instance).data,
                        status=status.HTTP_201_CREATED)

    def update(self, request, pk=None, partial=False):
        """更新配置"""
        instance = self.get_object()

        # 如果设置为激活，先将其他配置设为不激活
        if request.data.get('is_active', False):
            AIProviderConfig.objects.exclude(pk=pk).update(is_active=False)

        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(AIProviderConfigDetailSerializer(instance).data)

    def partial_update(self, request, pk=None):
        return self.update(request, pk=pk, partial=True)

    @action(detail=False, methods=['post'])
    def test_connection(self, request):
        """测试 AI Provider 连接"""
        provider_type = request.data.get('provider_type')
        api_url = request.data.get('api_url', '')
        api_key = request.data.get('api_key', '')
        model_name = request.data.get('model_name', '')
        extra_config = request.data.get('extra_config', {})

        if not provider_type:
            return Response(
                {'error': 'provider_type是必填项'},
                status=status.HTTP_400_BAD_REQUEST
            )

        result = AIProviderEngine.test_provider_connection(
            provider_type=provider_type,
            api_url=api_url,
            api_key=api_key,
            model_name=model_name,
            extra_config=extra_config,
        )

        if result['success']:
            return Response(result)
        return Response(result, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['get'])
    def supported_providers(self, request):
        """获取支持的 Provider 列表"""
        providers = AIProviderEngine.get_supported_providers()
        return Response(providers)

    @action(detail=False, methods=['get'])
    def provider_status(self, request):
        """获取当前 AI Provider 状态"""
        info = AIProviderEngine.get_active_config_info()
        return Response(info)
