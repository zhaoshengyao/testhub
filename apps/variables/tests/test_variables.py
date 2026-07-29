"""全局变量管理模块测试"""
import time
from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from apps.projects.models import Project
from apps.api_testing.crypto import VariableCrypto
from ..models import VariableGroup, Variable

User = get_user_model()


class VariableGroupModelTest(TestCase):
    """变量组模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='testpass123')
        self.project = Project.objects.create(name='TestProject', owner=self.user)

    def test_create_global_group(self):
        """测试创建全局变量组"""
        group = VariableGroup.objects.create(
            name='全局配置', scope='GLOBAL', created_by=self.user
        )
        self.assertEqual(group.scope, 'GLOBAL')
        self.assertIsNone(group.project)
        self.assertEqual(str(group), '全局配置 (全局)')

    def test_create_project_group(self):
        """测试创建项目级变量组"""
        group = VariableGroup.objects.create(
            name='测试环境', project=self.project, scope='ENVIRONMENT', created_by=self.user
        )
        self.assertEqual(group.project, self.project)
        self.assertEqual(group.scope, 'ENVIRONMENT')

    def test_group_ordering(self):
        """测试组排序"""
        g1 = VariableGroup.objects.create(name='Group1', scope='GLOBAL', created_by=self.user)
        time.sleep(0.01)  # Ensure distinct created_at timestamps
        g2 = VariableGroup.objects.create(name='Group2', scope='GLOBAL', created_by=self.user)
        groups = list(VariableGroup.objects.all())
        # ordering = ['-created_at'], so g2 first
        self.assertEqual(groups[0], g2)


class VariableModelTest(TestCase):
    """变量模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser2', password='testpass123')
        self.group = VariableGroup.objects.create(name='默认配置', scope='GLOBAL', created_by=self.user)

    def test_create_string_variable(self):
        """测试创建字符串变量"""
        var = Variable.objects.create(
            group=self.group, key='base_url', value='https://api.example.com',
            type='string', created_by=self.user
        )
        self.assertEqual(var.key, 'base_url')
        self.assertEqual(var.value, 'https://api.example.com')
        self.assertEqual(var.type, 'string')

    def test_create_secret_variable(self):
        """测试创建密钥变量（加密存储）"""
        crypto = VariableCrypto()
        original_value = 'my_secret_password'
        encrypted = crypto.encrypt(original_value)
        var = Variable.objects.create(
            group=self.group, key='api_key', value=encrypted,
            type='secret', created_by=self.user
        )
        # Verify encryption
        decrypted = crypto.decrypt(var.value)
        self.assertEqual(decrypted, original_value)
        # Raw value should NOT equal original
        self.assertNotEqual(var.value, original_value)

    def test_create_number_variable(self):
        """测试创建数字变量"""
        var = Variable.objects.create(
            group=self.group, key='timeout', value='30',
            type='number', created_by=self.user
        )
        self.assertEqual(var.type, 'number')

    def test_create_boolean_variable(self):
        """测试创建布尔变量"""
        var = Variable.objects.create(
            group=self.group, key='debug_mode', value='true',
            type='boolean', created_by=self.user
        )
        self.assertEqual(var.type, 'boolean')

    def test_unique_key_per_group(self):
        """测试同一组内 key 不可重复"""
        Variable.objects.create(
            group=self.group, key='same_key', value='val1',
            type='string', created_by=self.user
        )
        with self.assertRaises(Exception):
            Variable.objects.create(
                group=self.group, key='same_key', value='val2',
                type='string', created_by=self.user
            )

    def test_toggle_active(self):
        """测试启用/禁用"""
        var = Variable.objects.create(
            group=self.group, key='toggle_var', value='val',
            type='string', created_by=self.user, is_active=True
        )
        self.assertTrue(var.is_active)
        var.is_active = False
        var.save()
        self.assertFalse(var.is_active)


class VariableGroupAPITest(TestCase):
    """变量组 API 测试"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='apiuser', password='testpass123')
        self.project = Project.objects.create(name='APIProject', owner=self.user)
        self.client.force_authenticate(self.user)

    def test_create_global_group(self):
        """测试通过 API 创建全局变量组"""
        resp = self.client.post('/api/variables/variable-groups/', {
            'name': '全局配置', 'scope': 'GLOBAL', 'description': '平台级配置'
        })
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['scope'], 'GLOBAL')
        self.assertEqual(resp.data['created_by_name'], 'apiuser')

    def test_create_project_group(self):
        """测试通过 API 创建项目变量组"""
        resp = self.client.post('/api/variables/variable-groups/', {
            'name': '项目配置', 'scope': 'PROJECT', 'project': self.project.id
        })
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['project'], self.project.id)

    def test_list_groups(self):
        """测试列出变量组"""
        VariableGroup.objects.create(name='G1', scope='GLOBAL', created_by=self.user)
        VariableGroup.objects.create(name='G2', project=self.project, scope='PROJECT', created_by=self.user)
        resp = self.client.get('/api/variables/variable-groups/')
        self.assertEqual(resp.status_code, 200)
        self.assertGreaterEqual(len(resp.data), 2)

    def test_filter_by_scope(self):
        """测试按作用范围过滤"""
        VariableGroup.objects.create(name='GlobalG', scope='GLOBAL', created_by=self.user)
        VariableGroup.objects.create(name='ProjG', project=self.project, scope='PROJECT', created_by=self.user)
        resp = self.client.get('/api/variables/variable-groups/?scope=GLOBAL')
        self.assertEqual(resp.status_code, 200)
        for item in resp.data['results']:
            self.assertEqual(item['scope'], 'GLOBAL')


class VariableAPITest(TestCase):
    """变量 API 测试"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='varuser', password='testpass123')
        self.group = VariableGroup.objects.create(name='TestGroup', scope='GLOBAL', created_by=self.user)
        self.client.force_authenticate(self.user)

    def test_create_string_variable(self):
        """测试通过 API 创建字符串变量"""
        resp = self.client.post('/api/variables/variables/', {
            'group': self.group.id, 'key': 'host', 'value': 'localhost',
            'type': 'string', 'description': '服务地址'
        })
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['key'], 'host')
        self.assertEqual(resp.data['value'], 'localhost')

    def test_create_secret_variable_masked(self):
        """测试密钥变量返回时脱敏"""
        resp = self.client.post('/api/variables/variables/', {
            'group': self.group.id, 'key': 'secret_key', 'value': 'my_password',
            'type': 'secret'
        })
        self.assertEqual(resp.status_code, 201)
        # Response should mask the value
        self.assertEqual(resp.data['value'], '********')

    def test_update_secret_keep_original(self):
        """测试更新密钥变量时保持原始值（提交 ********）"""
        # Create
        create_resp = self.client.post('/api/variables/variables/', {
            'group': self.group.id, 'key': 'api_token', 'value': 'original_token',
            'type': 'secret'
        })
        var_id = create_resp.data['id']
        # Update with masked value — should keep original
        update_resp = self.client.patch(f'/api/variables/variables/{var_id}/', {
            'value': '********', 'description': 'updated desc'
        })
        self.assertEqual(update_resp.status_code, 200)
        self.assertEqual(update_resp.data['value'], '********')
        # Verify original is still stored
        var_obj = Variable.objects.get(id=var_id)
        crypto = VariableCrypto()
        self.assertEqual(crypto.decrypt(var_obj.value), 'original_token')

    def test_resolve_variables(self):
        """测试变量解析接口"""
        Variable.objects.create(group=self.group, key='base_url', value='http://localhost:8000', type='string', created_by=self.user)
        Variable.objects.create(group=self.group, key='timeout', value='30', type='number', created_by=self.user)
        Variable.objects.create(group=self.group, key='debug', value='true', type='boolean', created_by=self.user)

        resp = self.client.get('/api/variables/variables/resolve/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['base_url'], 'http://localhost:8000')
        self.assertEqual(resp.data['timeout'], 30)
        self.assertEqual(resp.data['debug'], True)

    def test_resolve_with_secret_decryption(self):
        """测试解析时密钥自动解密"""
        crypto = VariableCrypto()
        Variable.objects.create(
            group=self.group, key='db_password',
            value=crypto.encrypt('my_db_pass'), type='secret',
            created_by=self.user
        )
        resp = self.client.get('/api/variables/variables/resolve/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['db_password'], 'my_db_pass')

    def test_toggle_active(self):
        """测试启用/禁用切换"""
        var = Variable.objects.create(
            group=self.group, key='toggle', value='val', type='string', created_by=self.user, is_active=True
        )
        resp = self.client.post(f'/api/variables/variables/{var.id}/toggle-active/')
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.data['is_active'])
        # Toggle again
        resp = self.client.post(f'/api/variables/variables/{var.id}/toggle-active/')
        self.assertTrue(resp.data['is_active'])

    def test_inactive_not_in_resolve(self):
        """测试禁用变量不在解析结果中"""
        Variable.objects.create(group=self.group, key='active_var', value='yes', type='string', created_by=self.user, is_active=True)
        Variable.objects.create(group=self.group, key='inactive_var', value='no', type='string', created_by=self.user, is_active=False)
        resp = self.client.get('/api/variables/variables/resolve/')
        self.assertIn('active_var', resp.data)
        self.assertNotIn('inactive_var', resp.data)

    def test_bulk_update(self):
        """测试批量更新"""
        v1 = Variable.objects.create(group=self.group, key='k1', value='old1', type='string', created_by=self.user)
        v2 = Variable.objects.create(group=self.group, key='k2', value='old2', type='string', created_by=self.user)
        resp = self.client.post('/api/variables/variables/bulk-update/', {
            'variables': [
                {'key': 'k1', 'group_id': self.group.id, 'value': 'new1', 'type': 'string'},
                {'key': 'k2', 'group_id': self.group.id, 'value': 'new2', 'type': 'string'},
            ]
        }, format='json')
        self.assertEqual(resp.status_code, 200)
        v1.refresh_from_db()
        v2.refresh_from_db()
        self.assertEqual(v1.value, 'new1')
        self.assertEqual(v2.value, 'new2')

    def test_bulk_update_cross_user_forbidden(self):
        """安全回归：不得越权覆写其他用户的变量组（含 secret）"""
        other = User.objects.create_user(username='otheruser', password='testpass123')
        other_group = VariableGroup.objects.create(
            name='OtherGroup', scope='GLOBAL', created_by=other
        )
        secret_var = Variable.objects.create(
            group=other_group, key='db_password', value='original_secret',
            type='secret', created_by=other
        )
        # 当前用户尝试覆写他人的 secret 变量
        resp = self.client.post('/api/variables/variables/bulk-update/', {
            'variables': [
                {'key': 'db_password', 'group_id': other_group.id,
                 'value': 'hijacked', 'type': 'secret'},
            ]
        }, format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['results'][0]['status'], 'forbidden')
        secret_var.refresh_from_db()
        self.assertEqual(secret_var.value, 'original_secret')  # 未被篡改
