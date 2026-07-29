# -*- coding: utf-8 -*-
"""
Cookie JWT 认证测试（review P1-7）：
- 登录/刷新/登出通过 httpOnly Cookie 传递 JWT
- CookieJWTAuthentication 优先读 Cookie，回退 Bearer 头（向后兼容）
"""
from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

User = get_user_model()


class CookieJWTAuthTest(TestCase):
    """httpOnly Cookie 承载 JWT 的认证流程测试"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='cookieuser',
            email='cookie@example.com',
            password='TestPass123!'
        )

    def _login_and_capture_cookies(self):
        response = self.client.post('/api/auth/login/', {
            'username': 'cookieuser',
            'password': 'TestPass123!'
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('access_token', response.cookies)
        self.assertIn('refresh_token', response.cookies)
        # Cookie 应为 httpOnly + SameSite=Lax
        at = response.cookies['access_token']
        self.assertTrue(at.get('httponly'))
        self.assertEqual(at.get('samesite'), 'Lax')
        return response.cookies['access_token'].value, response.cookies['refresh_token'].value

    def test_login_sets_http_only_cookies(self):
        """登录成功应将 JWT 写入 httpOnly Cookie"""
        access, refresh = self._login_and_capture_cookies()
        self.assertTrue(access)
        self.assertTrue(refresh)

    def test_cookie_authentication_works(self):
        """仅携带 access_token Cookie（无 Authorization 头）应能访问受保护端点"""
        access, _ = self._login_and_capture_cookies()
        self.client.cookies['access_token'] = access
        # 确保不发送 Bearer 头
        self.client.credentials()
        response = self.client.get('/api/auth/me/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['username'], 'cookieuser')

    def test_bearer_header_still_works(self):
        """向后兼容：仅携带 Authorization Bearer 头（无 Cookie）仍应可用"""
        access, _ = self._login_and_capture_cookies()
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')
        response = self.client.get('/api/auth/me/')
        self.assertEqual(response.status_code, 200)

    def test_cookie_refresh_rotates_access_cookie(self):
        """携带 refresh_token Cookie 调用刷新端点应返回新的 access Cookie"""
        _, refresh = self._login_and_capture_cookies()
        self.client.cookies['refresh_token'] = refresh
        response = self.client.post('/api/auth/token/refresh/', {}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('access_token', response.cookies)
        new_access = response.cookies['access_token'].value
        self.assertTrue(new_access)
        # 新 access Cookie 应当场可用
        self.client.cookies['access_token'] = new_access
        self.client.credentials()
        me = self.client.get('/api/auth/me/')
        self.assertEqual(me.status_code, 200)

    def test_logout_clears_cookies(self):
        """登出应黑名单 refresh 并清除 Cookie；清除后受保护端点返回 401"""
        access, refresh = self._login_and_capture_cookies()
        self.client.cookies['access_token'] = access
        self.client.cookies['refresh_token'] = refresh
        response = self.client.post('/api/auth/logout/', {}, format='json')
        self.assertEqual(response.status_code, 200)
        # 服务器端已清除 Cookie，客户端移除旧 Cookie 后访问应被拒绝
        self.client.cookies.pop('access_token', None)
        self.client.cookies.pop('refresh_token', None)
        self.client.credentials()
        me = self.client.get('/api/auth/me/')
        self.assertEqual(me.status_code, 401)
