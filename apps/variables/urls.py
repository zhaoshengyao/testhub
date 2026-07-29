from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import VariableGroupViewSet, VariableViewSet

router = DefaultRouter()
router.register(r'variable-groups', VariableGroupViewSet, basename='variable-group')
router.register(r'variables', VariableViewSet, basename='variable')

urlpatterns = [
    path('', include(router.urls)),
]
