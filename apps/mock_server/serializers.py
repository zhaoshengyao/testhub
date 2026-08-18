from rest_framework import serializers
from django.contrib.auth import get_user_model
from apps.projects.models import Project, ProjectMember
from .models import MockRoute, MockLog

User = get_user_model()

from apps.users.serializers import UserNestedSerializer as UserSerializer


# ============================================================
# Mock 项目（方案 B：数据落在主 projects.Project，category='mock'）
# ============================================================

class MockProjectSerializer(serializers.ModelSerializer):
    """Mock 项目序列化器。

    方案 B 统一后底层模型是 projects.Project，但对外仍保留 Mock 语义字段名
    （base_url ← mock_base_url），避免前端契约破坏。
    """
    owner = UserSerializer(read_only=True)
    members = serializers.SerializerMethodField()
    member_ids = serializers.ListField(
        child=serializers.IntegerField(), write_only=True, required=False
    )
    base_url = serializers.CharField(
        source='mock_base_url', required=False, allow_blank=True, max_length=500
    )
    route_count = serializers.SerializerMethodField()
    request_count_today = serializers.SerializerMethodField()
    mock_url = serializers.SerializerMethodField()

    class Meta:
        model = Project
        fields = [
            'id', 'name', 'description', 'project_key', 'status',
            'base_url', 'cors_enabled', 'is_public', 'owner', 'members', 'member_ids',
            'route_count', 'request_count_today', 'mock_url',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['project_key', 'created_at', 'updated_at']

    def get_members(self, obj):
        return UserSerializer(
            [pm.user for pm in obj.projectmember_set.select_related('user').all()],
            many=True
        ).data

    def get_route_count(self, obj):
        return obj.mock_routes.filter(is_active=True).count()

    def get_request_count_today(self, obj):
        from django.utils import timezone
        today = timezone.now().date()
        return obj.mock_logs.filter(created_at__date=today).count()

    def get_mock_url(self, obj):
        from django.conf import settings
        base = settings.SITE_URL if hasattr(settings, 'SITE_URL') else ''
        return f'{base}/mock/{obj.project_key}'

    def _sync_members(self, project, member_ids):
        users = User.objects.filter(id__in=member_ids)
        keep_ids = set()
        for user in users:
            ProjectMember.objects.get_or_create(
                project=project, user=user, defaults={'role': 'tester'}
            )
            keep_ids.add(user.id)
        # 移除不在本次列表中的成员（owner 记录保留）
        ProjectMember.objects.filter(project=project).exclude(
            user_id__in=keep_ids
        ).exclude(user_id=project.owner_id).delete()

    def create(self, validated_data):
        member_ids = validated_data.pop('member_ids', [])
        validated_data['owner'] = self.context['request'].user
        validated_data['category'] = 'mock'
        # project_key 由 Project.save() 自动生成（category='mock' 且为空时）
        project = super().create(validated_data)
        ProjectMember.objects.get_or_create(
            project=project, user=project.owner, defaults={'role': 'owner'}
        )
        if member_ids:
            self._sync_members(project, member_ids)
        return project

    def update(self, instance, validated_data):
        member_ids = validated_data.pop('member_ids', None)
        validated_data.pop('category', None)  # 分类不可通过 Mock 接口改写
        project = super().update(instance, validated_data)
        if member_ids is not None:
            self._sync_members(project, member_ids)
        return project


class MockProjectListSerializer(serializers.ModelSerializer):
    """精简的项目列表序列化器"""
    owner = UserSerializer(read_only=True)
    route_count = serializers.SerializerMethodField()
    mock_url = serializers.SerializerMethodField()

    class Meta:
        model = Project
        fields = ['id', 'name', 'project_key', 'status', 'is_public', 'owner', 'route_count', 'mock_url', 'created_at', 'updated_at']

    def get_route_count(self, obj):
        return obj.mock_routes.filter(is_active=True).count()

    def get_mock_url(self, obj):
        return f'/mock/{obj.project_key}'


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
