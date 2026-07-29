from django.conf import settings
from django.urls import path
from . import views, debug_views
from rest_framework_simplejwt.views import TokenRefreshView

# 认证相关端点
auth_urlpatterns = [
    path('me/', views.get_current_user, name='get_current_user'),
    path('register/', views.RegisterView.as_view(), name='register'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('token/refresh/', views.CookieTokenRefreshView.as_view(), name='token_refresh'),
]

# test-register 仅在 DEBUG 模式下启用，防止生产环境暴露未授权注册
if settings.DEBUG:
    auth_urlpatterns.append(
        path('test-register/', debug_views.test_register, name='test-register')
    )

# 用户管理端点
user_urlpatterns = [
    path('', views.UserListView.as_view(), name='user-list'),
    path('<int:pk>/', views.UserDetailView.as_view(), name='user-detail'),
    path('me/', views.get_current_user, name='me'),
    path('profile/', views.profile_view, name='profile'),
]

# 保持向后兼容：auth 包含全部端点（逐步迁移到拆分后的模式）
urlpatterns = auth_urlpatterns + [
    path('users/', views.UserListView.as_view(), name='user-list'),
    path('users/<int:pk>/', views.UserDetailView.as_view(), name='user-detail'),
    path('profile/', views.profile_view, name='profile'),
]