# -*- coding: utf-8 -*-
from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    ApiSecurityRuleViewSet,
    FindingIgnoreViewSet,
    FindingViewSet,
    ScanRunViewSet,
    ScanTaskViewSet,
    SecurityToolViewSet,
)

router = DefaultRouter()
router.register(r'scan-tasks', ScanTaskViewSet, basename='scan-task')
router.register(r'scan-runs', ScanRunViewSet, basename='scan-run')
router.register(r'findings', FindingViewSet, basename='finding')
router.register(r'finding-ignores', FindingIgnoreViewSet, basename='finding-ignore')
router.register(r'api-security-rules', ApiSecurityRuleViewSet, basename='api-security-rule')
router.register(r'tools', SecurityToolViewSet, basename='security-tool')

urlpatterns = [
    path('', include(router.urls)),
]