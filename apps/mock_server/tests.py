"""Mock服务器测试"""
from django.test import TestCase, RequestFactory
from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase
from apps.projects.models import Project
from .models import MockRoute, MockLog
from .engine import handle_mock_request

User = get_user_model()


# ============================================================
# Model 测试
# ============================================================

class MockProjectModelTest(TestCase):
    """Mock项目模型测试（方案 B：底层为 projects.Project, category='mock'）"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='testpass123')

    def test_create_project(self):
        project = Project.objects.create(category='mock',
            name='测试项目', owner=self.user, project_key='test123'
        )
        self.assertEqual(project.name, '测试项目')
        self.assertEqual(project.project_key, 'test123')
        self.assertEqual(project.status, 'active')
        self.assertTrue(project.cors_enabled)
        self.assertEqual(str(project), '测试项目')

    def test_project_key_auto_generated(self):
        """category='mock' 且未显式给 key 时，save() 自动生成 12 位唯一标识"""
        project = Project.objects.create(category='mock', name='自动Key', owner=self.user)
        self.assertEqual(len(project.project_key), 12)
        self.assertTrue(project.project_key.isalnum())

    def test_generate_project_key(self):
        project = Project(category='mock', owner=self.user, name='temp')
        key = project.generate_project_key()
        self.assertEqual(len(key), 12)
        self.assertTrue(key.isalnum())

    def test_generate_project_key_non_mock(self):
        """非 mock 分类不产生 project_key"""
        project = Project(category='core', owner=self.user, name='core-proj')
        self.assertIsNone(project.generate_project_key())

    def test_project_key_unique(self):
        Project.objects.create(category='mock', name='P1', owner=self.user, project_key='unique1')
        project = Project(category='mock', owner=self.user, name='P2')
        key = project.generate_project_key()
        self.assertNotEqual(key, 'unique1')


class MockRouteModelTest(TestCase):
    """Mock路由模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='testpass123')
        self.project = Project.objects.create(category='mock', 
            name='测试项目', owner=self.user, project_key='test123'
        )

    def test_create_route(self):
        route = MockRoute.objects.create(
            project=self.project, name='获取用户', path='/users', method='GET',
            status_code=200, response_body='{"id": 1}'
        )
        self.assertEqual(route.name, '获取用户')
        self.assertEqual(route.path, '/users')
        self.assertEqual(route.method, 'GET')
        self.assertEqual(route.status_code, 200)
        self.assertTrue(route.is_active)
        self.assertEqual(str(route), 'GET /users → 200')

    def test_match_simple_path(self):
        route = MockRoute.objects.create(
            project=self.project, name='测试', path='/users', method='GET'
        )
        self.assertTrue(route.match_path('users'))
        self.assertFalse(route.match_path('orders'))

    def test_match_path_params(self):
        route = MockRoute.objects.create(
            project=self.project, name='用户详情', path='/users/:id', method='GET'
        )
        self.assertTrue(route.match_path('users/123'))
        self.assertFalse(route.match_path('users'))

    def test_extract_path_params(self):
        route = MockRoute.objects.create(
            project=self.project, name='用户详情', path='/users/:id', method='GET'
        )
        params = route.extract_path_params('users/42')
        self.assertEqual(params, {'id': '42'})

    def test_extract_path_params_empty(self):
        route = MockRoute.objects.create(
            project=self.project, name='简单路径', path='/users', method='GET'
        )
        params = route.extract_path_params('users')
        self.assertEqual(params, {})

    def test_render_response_with_path_params(self):
        route = MockRoute.objects.create(
            project=self.project, name='用户详情', path='/users/:id', method='GET',
            response_body='{"id": {{request.param.id}}, "name": "Test"}'
        )
        result = route.render_response(request_path_params={'id': '42'})
        self.assertIn('42', result)

    def test_render_response_with_query_params(self):
        route = MockRoute.objects.create(
            project=self.project, name='搜索', path='/search', method='GET',
            response_body='{"keyword": "{{request.query.q}}"}'
        )
        result = route.render_response(request_query={'q': ['hello']})
        self.assertIn('hello', result)

    def test_render_response_no_template(self):
        route = MockRoute.objects.create(
            project=self.project, name='静态', path='/static', method='GET',
            response_body='{"status": "ok"}'
        )
        result = route.render_response()
        self.assertEqual(result, '{"status": "ok"}')


class MockLogModelTest(TestCase):
    """Mock日志模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='testpass123')
        self.project = Project.objects.create(category='mock', 
            name='测试项目', owner=self.user, project_key='test123'
        )

    def test_create_log(self):
        log = MockLog.objects.create(
            project=self.project, request_method='GET', request_path='users',
            response_status=200, matched=True, ip_address='127.0.0.1'
        )
        self.assertEqual(log.request_method, 'GET')
        self.assertEqual(log.response_status, 200)
        self.assertTrue(log.matched)

    def test_create_log_without_ip(self):
        log = MockLog.objects.create(
            project=self.project, request_method='GET', request_path='test',
            response_status=404, matched=False, ip_address=None
        )
        self.assertIsNone(log.ip_address)


# ============================================================
# Engine 测试（使用 APIClient 通过真实 HTTP 请求）
# ============================================================

class MockEngineTest(APITestCase):
    """Mock引擎测试 - 使用 APIClient 通过真实 HTTP 请求"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='testpass123')
        self.client.force_authenticate(user=self.user)
        self.project = Project.objects.create(category='mock', 
            name='测试项目', owner=self.user, project_key='testkey'
        )

    def test_handle_nonexistent_project(self):
        response = self.client.get('/mock/nonexistent/users')
        self.assertEqual(response.status_code, 404)

    def test_handle_inactive_project(self):
        project = Project.objects.create(category='mock',
            name='停用项目', owner=self.user, project_key='inactive1', status='paused'
        )
        response = self.client.get('/mock/inactive1/users')
        self.assertEqual(response.status_code, 403)

    def test_handle_matched_route(self):
        MockRoute.objects.create(
            project=self.project, name='获取用户', path='/users', method='GET',
            status_code=200, content_type='application/json',
            response_body='{"users": []}'
        )
        response = self.client.get('/mock/testkey/users')
        self.assertEqual(response.status_code, 200)

        # 验证日志记录
        log = MockLog.objects.filter(project=self.project).first()
        self.assertIsNotNone(log)
        self.assertTrue(log.matched)

    def test_handle_unmatched_route(self):
        response = self.client.get('/mock/testkey/nonexistent')
        self.assertEqual(response.status_code, 404)

        log = MockLog.objects.filter(project=self.project).first()
        self.assertIsNotNone(log)
        self.assertFalse(log.matched)

    def test_handle_route_with_params(self):
        MockRoute.objects.create(
            project=self.project, name='用户详情', path='/users/:id', method='GET',
            status_code=200, response_body='{"id": {{request.param.id}}}'
        )
        response = self.client.get('/mock/testkey/users/42')
        self.assertEqual(response.status_code, 200)

    def test_handle_any_method(self):
        MockRoute.objects.create(
            project=self.project, name='任意方法', path='/any', method='ANY',
            status_code=200, response_body='{"ok": true}'
        )
        # GET
        response = self.client.get('/mock/testkey/any')
        self.assertEqual(response.status_code, 200)

        # POST
        response = self.client.post('/mock/testkey/any', data={'key': 'val'}, format='json')
        self.assertEqual(response.status_code, 200)

    def test_handle_post_route(self):
        MockRoute.objects.create(
            project=self.project, name='创建用户', path='/users', method='POST',
            status_code=201, response_body='{"id": 1, "created": true}'
        )
        response = self.client.post('/mock/testkey/users', data={'name': 'John'}, format='json')
        self.assertEqual(response.status_code, 201)

    def test_priority_matching(self):
        """优先级高的路由优先匹配"""
        MockRoute.objects.create(
            project=self.project, name='低优先级', path='/users', method='GET',
            status_code=200, response_body='{"low": true}', priority=0
        )
        MockRoute.objects.create(
            project=self.project, name='高优先级', path='/users', method='GET',
            status_code=200, response_body='{"high": true}', priority=10
        )
        response = self.client.get('/mock/testkey/users')
        self.assertEqual(response.status_code, 200)

        log = MockLog.objects.filter(project=self.project, matched=True).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.route.name, '高优先级')

    def test_cors_headers(self):
        """验证CORS响应头"""
        response = self.client.get('/mock/testkey/something')
        self.assertEqual(response.status_code, 404)
        # 项目默认启用CORS
        self.assertIn('Access-Control-Allow-Origin', response.headers)


# ============================================================
# API 测试
# ============================================================

class MockProjectAPITest(APITestCase):
    """Mock项目API测试"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='testpass123')
        self.client.force_authenticate(user=self.user)

    def test_create_project(self):
        data = {'name': '新项目', 'description': '测试描述'}
        response = self.client.post('/api/mock-server/projects/', data)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['name'], '新项目')
        self.assertIn('project_key', response.data)
        self.assertEqual(len(response.data['project_key']), 12)
        # 方案 B：写入主项目表且分类固定为 mock
        created = Project.objects.get(id=response.data['id'])
        self.assertEqual(created.category, 'mock')
        self.assertEqual(created.owner, self.user)

    def test_list_projects(self):
        Project.objects.create(category='mock', name='P1', owner=self.user, project_key='key1')
        Project.objects.create(category='mock', name='P2', owner=self.user, project_key='key2')
        response = self.client.get('/api/mock-server/projects/')
        self.assertEqual(response.status_code, 200)
        # 分页格式
        data = response.data.get('results', response.data) if isinstance(response.data, dict) else response.data
        self.assertEqual(len(data), 2)

    def test_list_excludes_non_mock_projects(self):
        """非 mock 分类的主项目不应出现在 Mock 项目列表中"""
        Project.objects.create(category='mock', name='M1', owner=self.user, project_key='mk1')
        Project.objects.create(category='core', name='C1', owner=self.user)
        Project.objects.create(category='api', name='A1', owner=self.user)
        response = self.client.get('/api/mock-server/projects/')
        data = response.data.get('results', response.data) if isinstance(response.data, dict) else response.data
        self.assertEqual([p['name'] for p in data], ['M1'])

    def test_update_project(self):
        project = Project.objects.create(category='mock', name='原名称', owner=self.user, project_key='key1')
        response = self.client.patch(f'/api/mock-server/projects/{project.id}/', {'name': '新名称'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['name'], '新名称')

    def test_regenerate_key(self):
        project = Project.objects.create(category='mock', name='P1', owner=self.user, project_key='oldkey')
        response = self.client.post(f'/api/mock-server/projects/{project.id}/regenerate_key/')
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(response.data['project_key'], 'oldkey')

    def test_toggle_status(self):
        project = Project.objects.create(category='mock', name='P1', owner=self.user, project_key='key1')
        response = self.client.post(f'/api/mock-server/projects/{project.id}/toggle_status/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['status'], 'paused')

    def test_project_stats(self):
        project = Project.objects.create(category='mock', name='P1', owner=self.user, project_key='key1')
        response = self.client.get(f'/api/mock-server/projects/{project.id}/stats/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('routes_total', response.data)
        self.assertIn('daily_stats', response.data)


class MockRouteAPITest(APITestCase):
    """Mock路由API测试"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='testpass123')
        self.client.force_authenticate(user=self.user)
        self.project = Project.objects.create(category='mock', name='P1', owner=self.user, project_key='key1')

    def test_create_route(self):
        data = {
            'project': self.project.id,
            'name': '获取用户',
            'path': '/users',
            'method': 'GET',
            'status_code': 200,
            'response_body': '{"users": []}'
        }
        response = self.client.post('/api/mock-server/routes/', data)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['name'], '获取用户')

    def test_validate_path_empty(self):
        data = {
            'project': self.project.id,
            'name': '测试',
            'path': '',
            'method': 'GET',
        }
        response = self.client.post('/api/mock-server/routes/', data)
        self.assertEqual(response.status_code, 400)

    def test_validate_status_code(self):
        data = {
            'project': self.project.id,
            'name': '测试',
            'path': '/test',
            'method': 'GET',
            'status_code': 999,
        }
        response = self.client.post('/api/mock-server/routes/', data)
        self.assertEqual(response.status_code, 400)

    def test_toggle_active(self):
        route = MockRoute.objects.create(
            project=self.project, name='测试', path='/test', method='GET'
        )
        response = self.client.post(f'/api/mock-server/routes/{route.id}/toggle_active/')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['is_active'])

    def test_test_match(self):
        route = MockRoute.objects.create(
            project=self.project, name='用户', path='/users/:id', method='GET'
        )
        response = self.client.post(
            f'/api/mock-server/routes/{route.id}/test_match/',
            {'path': '/users/42', 'method': 'GET'}
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['matches'])


class MockLogAPITest(APITestCase):
    """Mock日志API测试"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='testpass123')
        self.client.force_authenticate(user=self.user)
        self.project = Project.objects.create(category='mock', name='P1', owner=self.user, project_key='key1')

    def test_list_logs(self):
        MockLog.objects.create(
            project=self.project, request_method='GET', request_path='users',
            response_status=200, matched=True
        )
        response = self.client.get('/api/mock-server/logs/')
        self.assertEqual(response.status_code, 200)

    def test_logs_readonly(self):
        log = MockLog.objects.create(
            project=self.project, request_method='GET', request_path='test',
            response_status=200, matched=True
        )
        # PUT 应该不允许
        response = self.client.put(
            f'/api/mock-server/logs/{log.id}/',
            {'request_method': 'POST'}
        )
        self.assertEqual(response.status_code, 405)

    def test_clear_logs(self):
        MockLog.objects.create(
            project=self.project, request_method='GET', request_path='test',
            response_status=200, matched=True
        )
        response = self.client.delete(f'/api/mock-server/projects/{self.project.id}/clear_logs/')
        self.assertEqual(response.status_code, 200)
