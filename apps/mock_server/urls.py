from django.urls import path, include, re_path
from rest_framework.routers import DefaultRouter
from .views import (
    MockProjectViewSet, MockRouteViewSet, MockLogViewSet,
    mock_handler, mock_stats,
)

router = DefaultRouter()
# basename 显式指定：底层 queryset 已是主 projects.Project，避免与 projects 应用的
# 'project-*' 反向名冲突（方案 B 统一后）
router.register(r'projects', MockProjectViewSet, basename='mock-project')
router.register(r'routes', MockRouteViewSet)
router.register(r'logs', MockLogViewSet)

urlpatterns = [
    # 管理 API
    path('', include(router.urls)),
    path('stats/', mock_stats, name='mock-stats'),

    # Mock请求处理 - 捕获所有 /mock/<project_key>/... 的请求
    # 注意：这个需要放在 backend/urls.py 中，因为需要匹配 /mock/ 前缀
    # 此处仅注册管理API，mock_handler 在 backend/urls.py 中单独注册
]
