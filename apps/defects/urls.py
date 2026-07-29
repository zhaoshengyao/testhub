from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import DefectViewSet, DefectCommentViewSet

router = DefaultRouter()
router.register(r'defects', DefectViewSet, basename='defect')
router.register(r'defect-comments', DefectCommentViewSet, basename='defect-comment')

urlpatterns = [
    path('', include(router.urls)),
]
