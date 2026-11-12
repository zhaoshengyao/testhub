from rest_framework import generics, status, permissions, filters
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from django.contrib.auth import login, logout
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
from django.conf import settings
import logging
from .models import User, UserProfile
from .serializers import UserSerializer, UserCreateSerializer, LoginSerializer, UserProfileSerializer

# JWT 相关导入
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

logger = logging.getLogger(__name__)


def _set_auth_cookies(response, access_token, refresh_token=None):
    """将 JWT 写入 httpOnly + Secure + SameSite Cookie（配合前端 withCredentials 降低 XSS 窃取风险）。

    Secure 由 settings.COOKIE_SECURE 统一控制：纯 HTTP 部署必须为 False，
    否则浏览器会丢弃该 Cookie，导致认证失效。
    """
    secure = getattr(settings, 'COOKIE_SECURE', not settings.DEBUG)
    access_max_age = int(settings.SIMPLE_JWT['ACCESS_TOKEN_LIFETIME'].total_seconds())
    response.set_cookie(
        'access_token', access_token,
        httponly=True, secure=secure, samesite='Lax', path='/',
        max_age=access_max_age,
    )
    if refresh_token:
        refresh_max_age = int(settings.SIMPLE_JWT['REFRESH_TOKEN_LIFETIME'].total_seconds())
        response.set_cookie(
            'refresh_token', refresh_token,
            httponly=True, secure=secure, samesite='Lax', path='/',
            max_age=refresh_max_age,
        )


class CookieTokenRefreshView(TokenRefreshView):
    """刷新 access token：优先从 httpOnly Cookie 读取 refresh_token，回退请求体（兼容 API 客户端）。
    成功后写回新的 access（及轮换后的 refresh）Cookie。"""

    def post(self, request, *args, **kwargs):
        data = dict(request.data) if isinstance(request.data, dict) else request.data
        if not data.get('refresh'):
            cookie_rt = request.COOKIES.get('refresh_token')
            if cookie_rt:
                data['refresh'] = cookie_rt

        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data

        response = Response(validated, status=status.HTTP_200_OK)
        if validated.get('access'):
            response.set_cookie(
                'access_token', validated['access'],
                httponly=True, secure=getattr(settings, 'COOKIE_SECURE', not settings.DEBUG), samesite='Lax', path='/',
                max_age=int(settings.SIMPLE_JWT['ACCESS_TOKEN_LIFETIME'].total_seconds()),
            )
        if validated.get('refresh'):
            response.set_cookie(
                'refresh_token', validated['refresh'],
                httponly=True, secure=getattr(settings, 'COOKIE_SECURE', not settings.DEBUG), samesite='Lax', path='/',
                max_age=int(settings.SIMPLE_JWT['REFRESH_TOKEN_LIFETIME'].total_seconds()),
            )
        return response

@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def get_current_user(request):
    serializer = UserSerializer(request.user)
    return Response(serializer.data)

@method_decorator(csrf_exempt, name='dispatch')
class RegisterView(generics.CreateAPIView):
    queryset = User.objects.all().order_by('username')
    serializer_class = UserCreateSerializer
    permission_classes = [permissions.AllowAny]
    
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()

        # 不再签发 DRF Token / 临时令牌：与全局 JWT（httpOnly Cookie）体系不一致，
        # 且前端注册后引导用户手动登录、并不消费该令牌（见前端 stores/user.js register）。
        # 返回无用/死路令牌只会泄露接口结构，故直接移除。
        return Response({
            'user': UserSerializer(user).data,
            'message': '注册成功'
        }, status=status.HTTP_201_CREATED)

@api_view(['POST'])
@permission_classes([permissions.AllowAny])
@csrf_exempt
def login_view(request):
    serializer = LoginSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    user = serializer.validated_data['user']
    login(request, user)

    # JWT Token (优先使用JWT)
    refresh = RefreshToken.for_user(user)
    access_token = str(refresh.access_token)
    refresh_token = str(refresh)

    response = Response({
        'user': UserSerializer(user).data,
        'access': access_token,       # JWT access token
        'refresh': refresh_token,     # JWT refresh token
        'message': '登录成功'
    })
    # 将 JWT 写入 httpOnly Cookie（配合前端 withCredentials），降低 XSS 窃取风险
    _set_auth_cookies(response, access_token, refresh_token)
    return response

@api_view(['POST'])
@csrf_exempt
def logout_view(request):
    """用户退出登录，将refresh token加入黑名单，并清除 httpOnly Cookie。"""
    if request.user.is_authenticated:
        try:
            # 优先从请求体读取 refresh，回退 httpOnly Cookie（前端可能已不持有明文 token）
            refresh_token = request.data.get('refresh') or request.COOKIES.get('refresh_token')
            if refresh_token:
                from rest_framework_simplejwt.tokens import RefreshToken as JWTRefreshToken
                try:
                    token = JWTRefreshToken(refresh_token)
                    token.blacklist()
                except Exception as e:
                    logger.warning('Blacklist refresh token failed: %s', e, exc_info=True)
        except Exception as e:
            logger.warning('Logout error: %s', e, exc_info=True)

        # 清除旧的auth token（向后兼容）
        try:
            request.user.auth_token.delete()
        except Exception:
            logger.warning("Failed to delete auth token (backward compatibility)", exc_info=True)

        logout(request)

    response = Response({'message': '退出成功'})
    response.delete_cookie('access_token', path='/')
    response.delete_cookie('refresh_token', path='/')
    return response

@api_view(['GET'])
def profile_view(request):
    if not request.user.is_authenticated:
        return Response({'error': '未登录'}, status=status.HTTP_401_UNAUTHORIZED)
    
    serializer = UserSerializer(request.user)
    return Response(serializer.data)

class UserListView(generics.ListCreateAPIView):
    queryset = User.objects.all().order_by('username')
    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [filters.SearchFilter]
    search_fields = ['username', 'email', 'first_name', 'last_name']

    def get_serializer_class(self):
        # 反枚举收敛（review P3-3）：普通用户列表仅回显最小展示字段，
        # 不泄露 email/phone/department 等隐私；管理员保留完整字段
        user = self.request.user
        if user.is_staff or user.is_superuser:
            return UserSerializer
        from .serializers import UserSlimSerializer
        return UserSlimSerializer

    def create(self, request, *args, **kwargs):
        # 创建用户仅管理员（注册走 /api/auth/register/）
        if not (request.user.is_staff or request.user.is_superuser):
            return Response({'error': '仅管理员可创建用户'}, status=status.HTTP_403_FORBIDDEN)
        return super().create(request, *args, **kwargs)

class UserDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        # 对象级鉴权：普通用户只能查看/修改/删除自己；管理员可操作全部用户
        user = self.request.user
        if user.is_staff or user.is_superuser:
            return User.objects.all().order_by('username')
        return User.objects.filter(id=user.id)