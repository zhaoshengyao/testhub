from rest_framework import viewsets, status, filters
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.response import Response
from rest_framework.permissions import BasePermission, IsAuthenticated
from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from django.db.models import Count, Q
from django.utils import timezone
from datetime import timedelta

from apps.core.pagination import StandardPagination
from apps.projects.models import Project
from .models import MockRoute, MockLog
from .serializers import (
    MockProjectSerializer, MockProjectListSerializer,
    MockRouteSerializer, MockRouteListSerializer,
    MockLogSerializer,
    MockStatsSerializer,
)
from .engine import handle_mock_request


# ============================================================
# Mock项目管理
# ============================================================

class MockProjectViewSet(viewsets.ModelViewSet):
    """Mock项目管理（方案 B：底层为主 projects.Project，category='mock'）

    统一后 Mock 项目的 CRUD 也可走 /api/projects/?category=mock，
    此处保留 /api/mock-server/projects/ 是为了承载 Mock 独有动作
    （regenerate_key / toggle_status / clear_logs / stats）与 URL 契约。
    """
    queryset = Project.objects.filter(category='mock')
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['status', 'owner']
    search_fields = ['name', 'description', 'project_key']
    ordering_fields = ['created_at', 'name', 'status']
    ordering = ['-created_at']

    def get_serializer_class(self):
        if self.action == 'list':
            return MockProjectListSerializer
        return MockProjectSerializer

    def get_queryset(self):
        user = self.request.user
        return Project.objects.filter(category='mock').filter(
            Q(owner=user) | Q(members=user)
        ).select_related('owner').prefetch_related('projectmember_set__user').distinct()

    @action(detail=True, methods=['post'])
    def regenerate_key(self, request, pk=None):
        """重新生成项目标识"""
        project = self.get_object()
        new_key = project.generate_project_key()
        project.project_key = new_key
        project.save(update_fields=['project_key', 'updated_at'])
        return Response({'project_key': new_key, 'mock_url': f'/mock/{new_key}/'})

    @action(detail=True, methods=['post'])
    def toggle_status(self, request, pk=None):
        """切换项目状态（主项目状态语义：active ↔ paused）"""
        project = self.get_object()
        project.status = 'paused' if project.status == 'active' else 'active'
        project.save(update_fields=['status', 'updated_at'])
        return Response({'status': project.status})

    @action(detail=True, methods=['delete'])
    def clear_logs(self, request, pk=None):
        """清除项目所有日志"""
        project = self.get_object()
        deleted_count, _ = MockLog.objects.filter(project=project).delete()
        return Response({'deleted_count': deleted_count})

    @action(detail=True, methods=['get'])
    def stats(self, request, pk=None):
        """项目级统计"""
        project = self.get_object()
        today = timezone.now().date()
        week_start = today - timedelta(days=7)

        routes_total = project.mock_routes.count()
        routes_active = project.mock_routes.filter(is_active=True).count()
        logs_today = project.mock_logs.filter(created_at__date=today).count()
        logs_week = project.mock_logs.filter(created_at__date__gte=week_start).count()
        matched_today = project.mock_logs.filter(created_at__date=today, matched=True).count()

        # 最近7天每日请求量
        daily_stats = []
        for i in range(7):
            day = today - timedelta(days=i)
            day_count = project.mock_logs.filter(created_at__date=day).count()
            day_matched = project.mock_logs.filter(created_at__date=day, matched=True).count()
            daily_stats.append({
                'date': day.isoformat(),
                'total': day_count,
                'matched': day_matched,
                'unmatched': day_count - day_matched,
            })

        return Response({
            'routes_total': routes_total,
            'routes_active': routes_active,
            'logs_today': logs_today,
            'logs_week': logs_week,
            'matched_rate': round(matched_today / max(logs_today, 1) * 100, 1),
            'daily_stats': daily_stats,
        })


# ============================================================
# Mock路由管理
# ============================================================

class MockRouteViewSet(viewsets.ModelViewSet):
    """Mock路由管理"""
    queryset = MockRoute.objects.all()
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['project', 'method', 'is_active']
    search_fields = ['name', 'path', 'description']
    ordering_fields = ['priority', 'created_at', 'method']
    ordering = ['-priority', '-created_at']

    def get_serializer_class(self):
        if self.action == 'list':
            return MockRouteListSerializer
        return MockRouteSerializer

    def get_queryset(self):
        user = self.request.user
        return MockRoute.objects.filter(
            Q(project__owner=user) | Q(project__members=user)
        ).select_related('project').distinct()

    @action(detail=True, methods=['post'])
    def toggle_active(self, request, pk=None):
        """切换路由启用/禁用"""
        route = self.get_object()
        route.is_active = not route.is_active
        route.save(update_fields=['is_active', 'updated_at'])
        return Response({'is_active': route.is_active})

    @action(detail=True, methods=['post'])
    def test_match(self, request, pk=None):
        """测试路由匹配"""
        route = self.get_object()
        test_path = request.data.get('path', '')
        test_method = request.data.get('method', 'GET')

        matches_method = route.method == 'ANY' or route.method == test_method
        matches_path = route.match_path(test_path.strip('/'))
        path_params = route.extract_path_params(test_path.strip('/')) if matches_path else {}

        return Response({
            'matches': matches_method and matches_path,
            'matches_method': matches_method,
            'matches_path': matches_path,
            'path_params': path_params,
        })

    @action(detail=False, methods=['get'])
    def by_project(self, request):
        """按项目分组获取路由"""
        project_id = request.query_params.get('project_id')
        if not project_id:
            return Response({'error': 'project_id is required'}, status=400)

        routes = self.get_queryset().filter(project_id=project_id)
        serializer = MockRouteListSerializer(routes, many=True)
        return Response(serializer.data)


# ============================================================
# Mock日志查看
# ============================================================

class MockLogViewSet(viewsets.ReadOnlyModelViewSet):
    """Mock日志查看（只读）"""
    queryset = MockLog.objects.all()
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['project', 'route', 'request_method', 'matched']
    search_fields = ['request_path']
    ordering_fields = ['created_at', 'response_status']
    ordering = ['-created_at']
    pagination_class = StandardPagination

    def get_serializer_class(self):
        # 日志详情（请求/响应头与体）对排错很重要，列表也直接返回完整字段，
        # 避免展开行取不到 request_headers/response_body 等字段导致详情面板空白。
        return MockLogSerializer

    def get_queryset(self):
        user = self.request.user
        return MockLog.objects.filter(
            Q(project__owner=user) | Q(project__members=user)
        ).select_related('project', 'route').distinct()


# ============================================================
# Mock请求处理（按项目 is_public 控制是否免登录）
# ============================================================

class MockAccessPermission(BasePermission):
    """Mock 端点访问控制：公开项目(is_public=True)允许匿名访问；
    非公开项目需登录。项目不存在时放行，交由 handler 返回 404。"""

    def has_permission(self, request, view):
        match = getattr(request, 'resolver_match', None)
        project_key = match.kwargs.get('project_key') if (match and match.kwargs) else None
        if not project_key:
            return False
        project = Project.objects.filter(
            project_key=project_key, category='mock'
        ).only('is_public').first()
        if project is None:
            return True  # 项目不存在，交由 handler 返回 404
        if project.is_public:
            return True
        return bool(request.user and request.user.is_authenticated)


@api_view(['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'OPTIONS', 'HEAD'])
@permission_classes([MockAccessPermission])
def mock_handler(request, project_key, sub_path=''):
    """Mock请求处理入口 - 是否免登录由项目 is_public 决定"""
    return handle_mock_request(request, project_key, sub_path)


# ============================================================
# 全局统计
# ============================================================

@api_view(['GET'])
def mock_stats(request):
    """Mock服务器全局统计"""
    user = request.user
    today = timezone.now().date()

    projects = Project.objects.filter(category='mock').filter(
        Q(owner=user) | Q(members=user)
    ).distinct()
    total_projects = projects.count()
    active_projects = projects.filter(status='active').count()

    total_routes = MockRoute.objects.filter(
        Q(project__owner=user) | Q(project__members=user)
    ).distinct().count()
    active_routes = MockRoute.objects.filter(
        Q(project__owner=user) | Q(project__members=user), is_active=True
    ).distinct().count()

    total_requests_today = MockLog.objects.filter(
        project__in=projects, created_at__date=today
    ).count()
    total_requests_week = MockLog.objects.filter(
        project__in=projects, created_at__date__gte=today - timedelta(days=7)
    ).count()

    serializer = MockStatsSerializer({
        'total_projects': total_projects,
        'active_projects': active_projects,
        'total_routes': total_routes,
        'active_routes': active_routes,
        'total_requests_today': total_requests_today,
        'total_requests_week': total_requests_week,
    })
    return Response(serializer.data)
