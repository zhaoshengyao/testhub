# -*- coding: utf-8 -*-
from django.urls import path, include
from rest_framework.routers import DefaultRouter

from .views import (
    PerfBaselineViewSet,
    PerfMetricSampleViewSet,
    PerfScenarioViewSet,
    PerfScheduledTaskViewSet,
    PerfTestRunViewSet,
    perf_test_run_report,
)

router = DefaultRouter()
router.register(r'scenarios', PerfScenarioViewSet, basename='perf-scenario')
router.register(r'runs', PerfTestRunViewSet, basename='perf-run')
router.register(r'samples', PerfMetricSampleViewSet, basename='perf-sample')
router.register(r'scheduled-tasks', PerfScheduledTaskViewSet, basename='perf-scheduled-task')
router.register(r'baselines', PerfBaselineViewSet, basename='perf-baseline')

urlpatterns = [
    # 受签名的报告访问端点（须置于 router include 之前以优先匹配）
    path('runs/<int:pk>/report/', perf_test_run_report, name='perf-run-report'),
    path('', include(router.urls)),
]
