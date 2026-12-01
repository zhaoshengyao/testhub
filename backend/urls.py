from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from django.views.decorators.csrf import csrf_exempt
from django.views.static import serve
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)
from apps.users.urls import auth_urlpatterns, user_urlpatterns
from apps.mock_server.views import mock_handler as mock_handler_view

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/schema/', SpectacularAPIView.as_view(), name='schema'),
    path('api/docs/', SpectacularSwaggerView.as_view(url_name='schema'), name='swagger-ui'),
    path('api/redoc/', SpectacularRedocView.as_view(url_name='schema'), name='redoc'),
    
    # 认证端点: login/register/logout/token/me
    path('api/auth/', include((auth_urlpatterns, 'auth'))),
    # 用户管理端点: 列表/详情/profile
    path('api/users/', include((user_urlpatterns, 'users'))),
    path('api/projects/', include('apps.projects.urls')),
    path('api/testcases/', include('apps.testcases.urls')),

    path('api/executions/', include('apps.executions.urls')),
    path('api/reports/', include('apps.reports.urls')),
    path('api/reviews/', include('apps.reviews.urls')),
    path('api/versions/', include('apps.versions.urls')),
    path('api/assistant/', include('apps.assistant.urls')),
    path('api/requirement-analysis/', include('apps.requirement_analysis.urls')),
    path('api/automation-flow/', include('apps.automation_flow.urls')),
    path('api/ui-automation/', include('apps.ui_automation.urls')),
    path('api/app-automation/', include('apps.app_automation.urls')),  # APP自动化测试
    path('api/perf-testing/', include('apps.perf_testing.urls')),  # 性能测试
    path('api/security-testing/', include('apps.security_testing.urls')),  # 安全扫描
    path('api/', include('apps.api_testing.urls')),
    path('api/core/', include('apps.core.urls')),
    path('api/data-factory/', include('apps.data_factory.urls')),
    path('api/defects/', include('apps.defects.urls')),
    path('api/variables/', include('apps.variables.urls')),
    # Mock服务器管理API
    path('api/mock-server/', include('apps.mock_server.urls')),
    # AI测试流水线
    path('api/pipeline/', include('apps.pipeline.urls')),
    # Mock服务器请求处理（无需认证）
    path('mock/<str:project_key>/<path:sub_path>', csrf_exempt(
        mock_handler_view
    ), name='mock-handler'),
    path('mock/<str:project_key>', csrf_exempt(
        mock_handler_view
    ), kwargs={'sub_path': ''}, name='mock-handler-root'),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static(settings.STATIC_FILES_URL, document_root=settings.STATIC_FILES_ROOT)

# APP自动化 Template 目录静态访问
import os
urlpatterns += [
    path('app-automation-templates/<path:path>', 
         serve, 
         {'document_root': os.path.join(settings.BASE_DIR, 'apps', 'app_automation', 'Template')}),
]

# APP自动化 Allure 报告访问
urlpatterns += [
    path('app-automation-reports/<path:path>', 
         serve, 
         {'document_root': os.path.join(settings.MEDIA_ROOT, 'app-automation', 'allure-reports')}),
]