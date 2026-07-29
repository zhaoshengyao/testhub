# -*- coding: utf-8 -*-
"""
Users 应用测试：认证、注册、用户管理
"""
from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

User = get_user_model()


class UserModelTest(TestCase):
    """用户模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='testuser',
            email='test@example.com',
            password='TestPass123!',
            phone='13800138000',
            department='QA',
            position='Engineer'
        )

    def test_create_user(self):
        self.assertEqual(self.user.username, 'testuser')
        self.assertEqual(self.user.email, 'test@example.com')
        self.assertTrue(self.user.check_password('TestPass123!'))
        self.assertTrue(self.user.is_active)

    def test_user_str_representation(self):
        self.assertEqual(str(self.user), 'testuser')

    def test_user_default_fields(self):
        self.assertEqual(self.user.department, 'QA')
        self.assertEqual(self.user.position, 'Engineer')
        self.assertIsNotNone(self.user.created_at)


class AuthenticationTest(TestCase):
    """认证流程测试"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='loginuser',
            email='login@example.com',
            password='TestPass123!'
        )

    def test_login_success(self):
        """测试登录成功返回 JWT token"""
        response = self.client.post('/api/auth/login/', {
            'username': 'loginuser',
            'password': 'TestPass123!'
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('access', response.data)
        self.assertIn('refresh', response.data)
        self.assertIn('user', response.data)
        self.assertEqual(response.data['user']['username'], 'loginuser')

    def test_login_wrong_password(self):
        """测试密码错误"""
        response = self.client.post('/api/auth/login/', {
            'username': 'loginuser',
            'password': 'WrongPass!'
        }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_login_empty_fields(self):
        """测试空字段"""
        response = self.client.post('/api/auth/login/', {}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_login_inactive_user(self):
        """测试被禁用用户无法登录"""
        self.user.is_active = False
        self.user.save()
        response = self.client.post('/api/auth/login/', {
            'username': 'loginuser',
            'password': 'TestPass123!'
        }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_get_current_user_with_token(self):
        """测试带 JWT token 获取当前用户信息"""
        refresh = RefreshToken.for_user(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')
        response = self.client.get('/api/auth/me/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['username'], 'loginuser')

    def test_get_current_user_without_token(self):
        """测试无 token 访问被拒绝"""
        response = self.client.get('/api/auth/me/')
        self.assertEqual(response.status_code, 401)

    def test_token_refresh(self):
        """测试 JWT token 刷新"""
        refresh = RefreshToken.for_user(self.user)
        response = self.client.post('/api/auth/token/refresh/', {
            'refresh': str(refresh)
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('access', response.data)


class RegistrationTest(TestCase):
    """注册流程测试"""

    def setUp(self):
        self.client = APIClient()

    def test_register_success(self):
        """测试注册成功"""
        response = self.client.post('/api/auth/register/', {
            'username': 'newuser',
            'email': 'new@example.com',
            'password': 'NewPass123!',
            'password_confirm': 'NewPass123!'
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertIn('user', response.data)
        # 注册成功仅返回 user + message，不再签发无用/死路令牌（前端引导手动登录）
        self.assertIn('message', response.data)
        self.assertNotIn('token', response.data)
        self.assertTrue(User.objects.filter(username='newuser').exists())

    def test_register_password_mismatch(self):
        """测试密码不一致"""
        response = self.client.post('/api/auth/register/', {
            'username': 'newuser',
            'email': 'new@example.com',
            'password': 'NewPass123!',
            'password_confirm': 'DifferentPass!'
        }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_register_short_password(self):
        """测试密码过短"""
        response = self.client.post('/api/auth/register/', {
            'username': 'newuser',
            'email': 'new@example.com',
            'password': '123',
            'password_confirm': '123'
        }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_register_duplicate_username(self):
        """测试重复用户名"""
        User.objects.create_user(username='existing', email='e@e.com', password='Pass123!')
        response = self.client.post('/api/auth/register/', {
            'username': 'existing',
            'email': 'new@example.com',
            'password': 'Pass123!',
            'password_confirm': 'Pass123!'
        }, format='json')
        self.assertEqual(response.status_code, 400)


class UserManagementTest(TestCase):
    """用户管理 CRUD 测试"""

    def setUp(self):
        self.client = APIClient()
        self.admin = User.objects.create_user(
            username='admin',
            email='admin@example.com',
            password='AdminPass123!',
            is_staff=True
        )
        self.user1 = User.objects.create_user(
            username='user1',
            email='user1@example.com',
            password='User1Pass123!'
        )
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')

    def test_list_users(self):
        """测试用户列表"""
        response = self.client.get('/api/users/')
        self.assertEqual(response.status_code, 200)

    def test_list_users_search(self):
        """测试用户搜索"""
        response = self.client.get('/api/users/?search=admin')
        self.assertEqual(response.status_code, 200)

    def test_retrieve_user(self):
        """测试获取单个用户"""
        response = self.client.get(f'/api/users/{self.user1.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['username'], 'user1')

    def test_update_user(self):
        """测试更新用户信息"""
        response = self.client.patch(f'/api/users/{self.user1.id}/', {
            'department': 'Dev',
            'position': 'Senior Engineer'
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.user1.refresh_from_db()
        self.assertEqual(self.user1.department, 'Dev')

    def test_delete_user(self):
        """测试删除用户"""
        response = self.client.delete(f'/api/users/{self.user1.id}/')
        self.assertEqual(response.status_code, 204)
        self.assertFalse(User.objects.filter(id=self.user1.id).exists())

    def test_unauthenticated_access_denied(self):
        """测试未认证访问被拒绝"""
        self.client.credentials()  # 清除 token
        response = self.client.get('/api/users/')
        self.assertEqual(response.status_code, 401)


class LogoutTest(TestCase):
    """登出测试"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='logoutuser',
            email='logout@example.com',
            password='TestPass123!'
        )
        self.refresh = RefreshToken.for_user(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {self.refresh.access_token}')

    def test_logout_success(self):
        """测试登出成功"""
        response = self.client.post('/api/auth/logout/', {
            'refresh': str(self.refresh)
        }, format='json')
        self.assertEqual(response.status_code, 200)

    def test_logout_without_auth(self):
        """测试未认证登出返回 401"""
        self.client.credentials()
        response = self.client.post('/api/auth/logout/', {}, format='json')
        self.assertEqual(response.status_code, 401)
