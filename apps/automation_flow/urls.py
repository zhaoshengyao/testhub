# -*- coding: utf-8 -*-
from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import AutomationFlowScheduleViewSet, AutomationFlowViewSet

router = DefaultRouter()
router.register(r'flows', AutomationFlowViewSet, basename='automation-flow')
router.register(r'schedules', AutomationFlowScheduleViewSet, basename='automation-flow-schedule')

urlpatterns = [
    path('', include(router.urls)),
]
