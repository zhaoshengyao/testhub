from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import AssistantSessionViewSet, ChatViewSet
from .views_config import AIProviderConfigViewSet

router = DefaultRouter()
router.register(r'sessions', AssistantSessionViewSet, basename='assistant-sessions')
router.register(r'chat', ChatViewSet, basename='chat')
router.register(r'config/providers', AIProviderConfigViewSet, basename='ai-provider-config')

urlpatterns = [
    path('', include(router.urls)),
]
