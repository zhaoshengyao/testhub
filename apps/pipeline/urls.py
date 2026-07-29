"""AI 测试流水线 - URL 配置"""

from django.urls import path, include
from rest_framework.routers import DefaultRouter
from . import views

router = DefaultRouter()
router.register(r'runs', views.PipelineRunViewSet, basename='pipeline-run')

urlpatterns = [
    path('', include(router.urls)),
]
