# -*- coding: utf-8 -*-
"""
Projects 应用测试：项目 CRUD、成员管理、环境管理
"""
from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.projects.models import Project, ProjectMember, ProjectEnvironment

User = get_user_model()


class ProjectCRUDTest(TestCase):
    """项目 CRUD 测试"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='projectowner',
            email='owner@example.com',
            password='OwnerPass123!'
        )
        refresh = RefreshToken.for_user(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')

    def test_create_project(self):
        """测试创建项目"""
        response = self.client.post('/api/projects/', {
            'name': 'Test Project',
            'description': 'A test project',
            'status': 'active'
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['name'], 'Test Project')

    def test_list_projects(self):
        """测试项目列表只显示用户参与的项目"""
        Project.objects.create(name='My Project', owner=self.user)
        other_user = User.objects.create_user(username='other', email='o@e.com', password='P123!')
        Project.objects.create(name='Other Project', owner=other_user)

        response = self.client.get('/api/projects/')
        self.assertEqual(response.status_code, 200)
        # 只能看到自己的项目
        project_names = [p['name'] for p in response.data.get('results', response.data)]
        self.assertIn('My Project', project_names)
        self.assertNotIn('Other Project', project_names)

    def test_retrieve_project(self):
        """测试获取项目详情"""
        project = Project.objects.create(name='Detail Project', owner=self.user)
        response = self.client.get(f'/api/projects/{project.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['name'], 'Detail Project')

    def test_update_project(self):
        """测试更新项目"""
        project = Project.objects.create(name='Old Name', owner=self.user)
        response = self.client.patch(f'/api/projects/{project.id}/', {
            'name': 'New Name',
            'status': 'paused'
        }, format='json')
        self.assertEqual(response.status_code, 200)
        project.refresh_from_db()
        self.assertEqual(project.name, 'New Name')
        self.assertEqual(project.status, 'paused')

    def test_delete_project(self):
        """测试删除项目"""
        project = Project.objects.create(name='To Delete', owner=self.user)
        response = self.client.delete(f'/api/projects/{project.id}/')
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Project.objects.filter(id=project.id).exists())

    def test_filter_projects_by_status(self):
        """测试按状态筛选项目"""
        Project.objects.create(name='Active', owner=self.user, status='active')
        Project.objects.create(name='Paused', owner=self.user, status='paused')
        response = self.client.get('/api/projects/?status=active')
        self.assertEqual(response.status_code, 200)

    def test_search_projects(self):
        """测试项目搜索"""
        Project.objects.create(name='API Testing', owner=self.user)
        Project.objects.create(name='UI Automation', owner=self.user)
        response = self.client.get('/api/projects/?search=API')
        self.assertEqual(response.status_code, 200)

    def test_get_all_projects(self):
        """测试获取所有项目（下拉选择）"""
        Project.objects.create(name='P1', owner=self.user)
        response = self.client.get('/api/projects/all/')
        self.assertEqual(response.status_code, 200)

    def test_unauthenticated_create_denied(self):
        """测试未认证创建被拒绝"""
        self.client.credentials()
        response = self.client.post('/api/projects/', {'name': 'Test'}, format='json')
        self.assertEqual(response.status_code, 401)


class ProjectMemberTest(TestCase):
    """项目成员管理测试"""

    def setUp(self):
        self.client = APIClient()
        self.owner = User.objects.create_user(
            username='owner',
            email='owner@example.com',
            password='OwnerPass123!'
        )
        self.member = User.objects.create_user(
            username='member1',
            email='member@example.com',
            password='MemberPass123!'
        )
        self.project = Project.objects.create(name='Member Test', owner=self.owner)
        refresh = RefreshToken.for_user(self.owner)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')

    def test_add_member(self):
        """测试添加成员"""
        response = self.client.post(f'/api/projects/{self.project.id}/members/add/', {
            'user_id': self.member.id,
            'role': 'tester'
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertTrue(
            ProjectMember.objects.filter(project=self.project, user=self.member).exists()
        )

    def test_get_members(self):
        """测试获取成员列表"""
        ProjectMember.objects.create(project=self.project, user=self.member, role='developer')
        response = self.client.get(f'/api/projects/{self.project.id}/members/')
        self.assertEqual(response.status_code, 200)

    def test_add_member_non_owner_forbidden(self):
        """测试非 owner 添加成员被拒绝"""
        refresh = RefreshToken.for_user(self.member)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')
        response = self.client.post(f'/api/projects/{self.project.id}/members/add/', {
            'user_id': self.member.id,
            'role': 'tester'
        }, format='json')
        self.assertEqual(response.status_code, 403)

    def test_add_member_nonexistent_project(self):
        """测试向不存在的项目添加成员"""
        response = self.client.post('/api/projects/99999/members/add/', {
            'user_id': self.member.id,
            'role': 'tester'
        }, format='json')
        self.assertEqual(response.status_code, 404)


class ProjectEnvironmentTest(TestCase):
    """项目环境管理测试"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username='envuser',
            email='env@example.com',
            password='EnvPass123!'
        )
        self.project = Project.objects.create(name='Env Test', owner=self.user)
        refresh = RefreshToken.for_user(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')

    def test_create_environment(self):
        """测试创建环境"""
        response = self.client.post(f'/api/projects/{self.project.id}/environments/', {
            'name': 'Production',
            'base_url': 'https://api.example.com',
            'description': 'Prod env',
            'variables': {'API_KEY': 'xxx'},
            'is_default': True,
            'project': self.project.id
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['name'], 'Production')

    def test_list_environments(self):
        """测试环境列表"""
        ProjectEnvironment.objects.create(
            project=self.project,
            name='Staging',
            base_url='https://staging.example.com'
        )
        response = self.client.get(f'/api/projects/{self.project.id}/environments/')
        self.assertEqual(response.status_code, 200)
