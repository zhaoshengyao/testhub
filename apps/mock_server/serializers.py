from rest_framework import serializers
from django.contrib.auth import get_user_model
from .models import MockProject, MockRoute, MockLog

User = get_user_model()

from apps.users.serializers import UserNestedSerializer as UserSerializer


# ============================================================
# MockProject
# ============================================================

class MockProjectSerializer(serializers.ModelSerializer):
    owner = UserSerializer(read_only=True)
    members = UserSerializer(many=True, read_only=True)
    member_ids = serializers.ListField(
        child=serializers.IntegerField(), write_only=True, required=False
    )
    route_count = serializers.SerializerMethodField()
    request_count_today = serializers.SerializerMethodField()
    mock_url = serializers.SerializerMethodField()

    class Meta:
        model = MockProject
        fields = [
            'id', 'name', 'description', 'project_key', 'status',
            'base_url', 'cors_enabled', 'owner', 'members', 'member_ids',
            'route_count', 'request_count_today', 'mock_url',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['project_key', 'created_at', 'updated_at']

    def get_route_count(self, obj):
        return obj.routes.filter(is_active=True).count()

    def get_request_count_today(self, obj):
        from django.utils import timezone
        today = timezone.now().date()
        return obj.logs.filter(created_at__date=today).count()

    def get_mock_url(self, obj):
        from django.conf import settings
        base = settings.SITE_URL if hasattr(settings, 'SITE_URL') else ''
        return f'{base}/mock/{obj.project_key}/'

    def create(self, validated_data):
        member_ids = validated_data.pop('member_ids', [])
        validated_data['owner'] = self.context['request'].user
        # 自动生成 project_key
        validated_data['project_key'] = MockProject().generate_project_key()
        project = super().create(validated_data)
        if member_ids:
            members = User.objects.filter(id__in=member_ids)
            project.members.set(members)
        return project

    def update(self, instance, validated_data):
        member_ids = validated_data.pop('member_ids', None)
        project = super().update(instance, validated_data)
        if member_ids is not None:
            members = User.objects.filter(id__in=member_ids)
            project.members.set(members)
        return project


class MockProjectListSerializer(serializers.ModelSerializer):
    """精简的项目列表序列化器"""
    owner = UserSerializer(read_only=True)
    route_count = serializers.SerializerMethodField()
    mock_url = serializers.SerializerMethodField()

    class Meta:
        model = MockProject
        fields = ['id', 'name', 'project_key', 'status', 'owner', 'route_count', 'mock_url', 'created_at', 'updated_at']

    def get_route_count(self, obj):
        return obj.routes.filter(is_active=True).count()

    def get_mock_url(self, obj):
        return f'/mock/{obj.project_key}/'


# ============================================================
# MockRoute
# ============================================================

class MockRouteSerializer(serializers.ModelSerializer):
    project_name = serializers.CharField(source='project.name', read_only=True)

    class Meta:
        model = MockRoute
        fields = [
            'id', 'project', 'project_name', 'name', 'path', 'method',
            'status_code', 'content_type', 'response_headers', 'response_body',
            'latency_ms', 'is_active', 'priority', 'description',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['created_at', 'updated_at']

    def validate_path(self, value):
        """验证路径格式"""
        value = value.strip()
        if not value:
            raise serializers.ValidationError('路径不能为空')
        if not value.startswith('/'):
            value = '/' + value
        # 验证路径参数格式
        import re
        # 检查 :param 格式
        param_pattern = re.compile(r':(\w+)')
        params = param_pattern.findall(value)
        for param in params:
            if param.lower() in ('method', 'body', 'header', 'query'):
                raise serializers.ValidationError(f'路径参数名不能使用保留字: {param}')
        return value

    def validate_status_code(self, value):
        """验证状态码"""
        if value < 100 or value > 599:
            raise serializers.ValidationError('状态码必须在 100-599 之间')
        return value

    def validate_latency_ms(self, value):
        """验证延迟"""
        if value < 0 or value > 30000:
            raise serializers.ValidationError('延迟必须在 0-30000ms 之间')
        return value


class MockRouteListSerializer(serializers.ModelSerializer):
    """精简的路由列表序列化器"""
    project_name = serializers.CharField(source='project.name', read_only=True)

    class Meta:
        model = MockRoute
        fields = [
            'id', 'project', 'project_name', 'name', 'path', 'method',
            'status_code', 'content_type', 'is_active', 'priority', 'created_at', 'updated_at'
        ]


# ============================================================
# MockLog
# ============================================================

class MockLogSerializer(serializers.ModelSerializer):
    route_name = serializers.CharField(source='route.name', read_only=True, default='')
    project_name = serializers.CharField(source='project.name', read_only=True)

    class Meta:
        model = MockLog
        fields = [
            'id', 'project', 'project_name', 'route', 'route_name',
            'request_method', 'request_path', 'request_headers', 'request_body',
            'request_query_params', 'response_status', 'response_headers',
            'response_body', 'matched', 'latency_ms', 'ip_address', 'created_at'
        ]
        read_only_fields = fields  # 日志不可修改


class MockLogListSerializer(serializers.ModelSerializer):
    """精简的日志列表序列化器"""
    route_name = serializers.CharField(source='route.name', read_only=True, default='')

    class Meta:
        model = MockLog
        fields = [
            'id', 'project', 'route', 'route_name',
            'request_method', 'request_path', 'response_status',
            'matched', 'latency_ms', 'ip_address', 'created_at'
        ]


# ============================================================
# 统计
# ============================================================

class MockStatsSerializer(serializers.Serializer):
    """Mock项目统计序列化器"""
    total_projects = serializers.IntegerField()
    active_projects = serializers.IntegerField()
    total_routes = serializers.IntegerField()
    active_routes = serializers.IntegerField()
    total_requests_today = serializers.IntegerField()
    total_requests_week = serializers.IntegerField()
