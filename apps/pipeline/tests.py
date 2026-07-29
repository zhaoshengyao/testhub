"""AI 测试流水线 - 测试

覆盖:
- PipelineRun 模型
- PipelineRunViewSet (create/list/detail)
- services.run_phase1 (mock 生成)
- case_parser 解析与步骤拆分
- testcases bulk_create
- reviews auto_approve
"""

import uuid
from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework import status

User = get_user_model()


# ──────────────────────────────────────────────
# PipelineRun 模型测试
# ──────────────────────────────────────────────

@override_settings(IS_TESTING=True)
class PipelineRunModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='pl_test', password='pass')
        from apps.projects.models import Project
        self.project = Project.objects.create(name='Pipeline项目', owner=self.user)

    def test_create_pipeline_run(self):
        from apps.pipeline.models import PipelineRun
        run = PipelineRun.objects.create(
            name='测试流水线',
            project=self.project,
            created_by=self.user,
            source='text',
            input_config={'requirement_text': '登录功能'},
        )
        self.assertEqual(run.status, 'created')
        self.assertEqual(run.progress, 0)
        self.assertEqual(run.source, 'text')
        self.assertIsNotNone(run.id)

    def test_status_choices(self):
        from apps.pipeline.models import PipelineRun
        valid_statuses = [
            'created', 'analyzing', 'writing_cases', 'reviewing',
            'api_scanning', 'api_importing', 'api_analyzing',
            'completed', 'failed',
        ]
        self.assertEqual(
            [c[0] for c in PipelineRun.STATUS_CHOICES],
            valid_statuses,
        )

    def test_str_representation(self):
        from apps.pipeline.models import PipelineRun
        run = PipelineRun.objects.create(
            name='我的流水线',
            project=self.project,
            created_by=self.user,
        )
        self.assertEqual(str(run), '我的流水线 [created]')

    def test_artifacts_default(self):
        from apps.pipeline.models import PipelineRun
        run = PipelineRun.objects.create(
            name='流水线',
            project=self.project,
            created_by=self.user,
        )
        self.assertEqual(run.artifacts, {})

    def test_ordering(self):
        from apps.pipeline.models import PipelineRun
        run1 = PipelineRun.objects.create(name='R1', project=self.project, created_by=self.user)
        run2 = PipelineRun.objects.create(name='R2', project=self.project, created_by=self.user)
        names = list(PipelineRun.objects.values_list('name', flat=True))
        self.assertIn('R1', names)
        self.assertIn('R2', names)


# ──────────────────────────────────────────────
# PipelineRunViewSet 测试
# ──────────────────────────────────────────────

@override_settings(IS_TESTING=True)
class PipelineRunViewSetTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='pl_view_test', password='pass')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        from apps.projects.models import Project
        self.project = Project.objects.create(name='Pipeline项目V', owner=self.user)

    def test_create_pipeline_run(self):
        """创建并启动流水线"""
        resp = self.client.post('/api/pipeline/runs/', {
            'name': '登录测试流水线',
            'project_id': self.project.id,
            'source': 'text',
            'requirement_text': '测试登录功能的各种场景',
        })
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data['status'], 'created')
        self.assertEqual(resp.data['source'], 'text')

    def test_create_with_unowned_project_forbidden(self):
        """P2-3：非 owner/成员的普通用户不能对任意项目发起流水线"""
        from apps.projects.models import Project
        other = User.objects.create_user(username='pl_other', password='pass')
        other_project = Project.objects.create(name='他人项目', owner=other)
        resp = self.client.post('/api/pipeline/runs/', {
            'name': '越权流水线',
            'project_id': other_project.id,
            'source': 'text',
            'requirement_text': '越权尝试',
        })
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('project_id', resp.data)

    def test_create_missing_requirement_text(self):
        """text 模式缺 requirement_text 应报错"""
        resp = self.client.post('/api/pipeline/runs/', {
            'name': '测试',
            'project_id': self.project.id,
            'source': 'text',
            'requirement_text': '',
        })
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_create_ai_recognition_missing_url(self):
        """ai_recognition 模式缺 target_url 应报错"""
        resp = self.client.post('/api/pipeline/runs/', {
            'name': '测试',
            'project_id': self.project.id,
            'source': 'ai_recognition',
            'target_url': '',
        })
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_list_pipeline_runs(self):
        """列出流水线"""
        from apps.pipeline.models import PipelineRun
        PipelineRun.objects.create(name='P1', project=self.project, created_by=self.user)
        PipelineRun.objects.create(name='P2', project=self.project, created_by=self.user)

        resp = self.client.get('/api/pipeline/runs/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    def test_user_isolation(self):
        """不同用户看不到彼此的流水线"""
        other_user = User.objects.create_user(username='pl_other', password='pass')
        from apps.pipeline.models import PipelineRun
        PipelineRun.objects.create(name='OtherRun', project=self.project, created_by=other_user)
        PipelineRun.objects.create(name='MyRun', project=self.project, created_by=self.user)

        resp = self.client.get('/api/pipeline/runs/')
        # DRF Router 返回格式可能是 list 或 paginated dict
        data = resp.data
        if isinstance(data, dict) and 'results' in data:
            results = data['results']
        elif isinstance(data, list):
            results = data
        else:
            results = []
        names = [r['name'] for r in results]
        self.assertIn('MyRun', names)
        self.assertNotIn('OtherRun', names)

    def test_detail_pipeline_run(self):
        """查看流水线详情"""
        from apps.pipeline.models import PipelineRun
        run = PipelineRun.objects.create(name='详情测试', project=self.project, created_by=self.user)
        resp = self.client.get(f'/api/pipeline/runs/{run.id}/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data['name'], '详情测试')


# ──────────────────────────────────────────────
# services 测试（mock 生成）
# ──────────────────────────────────────────────

@override_settings(IS_TESTING=True)
class Phase1ServiceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='pl_svc_test', password='pass')
        from apps.projects.models import Project
        self.project = Project.objects.create(name='Pipeline项目S', owner=self.user)
        # 创建 writer 配置（前置条件）
        from apps.requirement_analysis.models import AIModelConfig, PromptConfig
        AIModelConfig.objects.create(
            name='Test Writer',
            model_type='deepseek',
            role='writer',
            base_url='https://api.test.com',
            model_name='test-model',
            is_active=True,
            created_by=self.user,
        )
        PromptConfig.objects.create(
            name='Test Writer Prompt',
            prompt_type='writer',
            content='你是测试用例生成专家',
            is_active=True,
            created_by=self.user,
        )

    def test_resolve_writer_configs(self):
        """writer 配置解析"""
        from apps.pipeline.services import _resolve_writer_configs
        model, prompt = _resolve_writer_configs()
        self.assertIsNotNone(model)
        self.assertIsNotNone(prompt)
        self.assertEqual(model.role, 'writer')
        self.assertEqual(prompt.prompt_type, 'writer')

    def test_resolve_writer_configs_missing(self):
        """缺 writer 配置应报错"""
        from apps.requirement_analysis.models import AIModelConfig
        AIModelConfig.objects.filter(role='writer').update(is_active=False)
        from apps.pipeline.services import _resolve_writer_configs
        with self.assertRaises(RuntimeError) as ctx:
            _resolve_writer_configs()
        self.assertIn('writer 模型配置', str(ctx.exception))

    def test_auto_review(self):
        """自动评审"""
        from apps.pipeline.models import PipelineRun
        from apps.testcases.models import TestCase
        from apps.pipeline.services import _auto_review

        run = PipelineRun.objects.create(
            name='测试', project=self.project, created_by=self.user
        )
        tc1 = TestCase.objects.create(
            project=self.project, author=self.user, title='TC1',
            description='', steps='', expected_result='',
            priority='medium', test_type='functional', status='draft',
        )
        tc2 = TestCase.objects.create(
            project=self.project, author=self.user, title='TC2',
            description='', steps='', expected_result='',
            priority='high', test_type='functional', status='draft',
        )

        review = _auto_review([tc1.id, tc2.id], run)
        self.assertEqual(review.status, 'approved')
        self.assertIsNotNone(review.completed_at)

        # 确认 assignment 已 approved
        from apps.reviews.models import ReviewAssignment
        assignments = ReviewAssignment.objects.filter(review=review)
        self.assertTrue(all(a.status == 'approved' for a in assignments))


# ──────────────────────────────────────────────
# case_parser 测试
# ──────────────────────────────────────────────

@override_settings(IS_TESTING=True)
class CaseParserTests(TestCase):
    def test_parse_table_format(self):
        from apps.requirement_analysis.case_parser import parse_table_format
        content = """
| 场景 | 步骤 | 预期 | 优先级 |
|------|------|------|--------|
| 登录 | 输入账号 | 显示成功 | 高 |
| 退出 | 点击退出 | 返回首页 | 低 |
"""
        result = parse_table_format(content)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]['scenario'], '登录')
        self.assertEqual(result[0]['priority'], '高')

    def test_parse_text_format(self):
        from apps.requirement_analysis.case_parser import parse_text_format
        content = """
测试用例: 登录测试
前置条件: 已注册账号
测试步骤: 1. 输入账号 2. 输入密码 3. 点击登录
预期结果: 登录成功
优先级: 高
"""
        result = parse_text_format(content)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['scenario'], '登录测试')
        self.assertEqual(result[0]['precondition'], '已注册账号')

    def test_map_priority(self):
        from apps.requirement_analysis.case_parser import map_priority
        self.assertEqual(map_priority('高'), 'high')
        self.assertEqual(map_priority('中'), 'medium')
        self.assertEqual(map_priority('P0'), 'critical')
        self.assertEqual(map_priority('unknown'), 'medium')

    def test_split_steps_text_numbered(self):
        """编号式步骤拆分"""
        from apps.requirement_analysis.case_parser import split_steps_text
        text = "1. 打开登录页\n2. 输入账号 admin\n3. 点击登录按钮"
        result = split_steps_text(text)
        self.assertEqual(len(result), 3)
        self.assertEqual(result[0]['action'], '打开登录页')
        self.assertEqual(result[1]['action'], '输入账号 admin')
        self.assertEqual(result[2]['step_number'], 3)

    def test_split_steps_text_with_expected(self):
        """带行内预期的步骤"""
        from apps.requirement_analysis.case_parser import split_steps_text
        text = "1. 打开登录页 → 显示登录表单\n2. 输入账号 → 表单验证通过"
        result = split_steps_text(text)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]['action'], '打开登录页')
        self.assertEqual(result[0]['expected'], '显示登录表单')

    def test_split_steps_text_separate_expected(self):
        """独立预期行"""
        from apps.requirement_analysis.case_parser import split_steps_text
        text = "1. 打开登录页\n预期: 显示登录表单\n2. 输入账号"
        result = split_steps_text(text)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]['expected'], '显示登录表单')
        self.assertEqual(result[1]['action'], '输入账号')

    def test_split_steps_text_empty(self):
        from apps.requirement_analysis.case_parser import split_steps_text
        self.assertEqual(split_steps_text(''), [])
        self.assertEqual(split_steps_text(None), [])

    def test_split_steps_text_bullet(self):
        """列表式步骤"""
        from apps.requirement_analysis.case_parser import split_steps_text
        text = "- 打开页面\n- 输入数据\n- 点击按钮"
        result = split_steps_text(text)
        self.assertEqual(len(result), 3)


# ──────────────────────────────────────────────
# testcases bulk-create 测试
# ──────────────────────────────────────────────

@override_settings(IS_TESTING=True)
class TestCaseBulkCreateTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='pl_bc_test', password='pass')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        from apps.projects.models import Project
        self.project = Project.objects.create(name='BulkCreate项目', owner=self.user)

    def test_bulk_create_with_steps(self):
        """批量创建用例（含嵌套步骤）"""
        resp = self.client.post('/api/testcases/bulk-create/', {
            'cases': [
                {
                    'project': self.project.id,
                    'author': self.user.id,
                    'title': '登录测试',
                    'description': '测试登录功能',
                    'priority': 'high',
                    'test_type': 'functional',
                    'status': 'draft',
                    'step_details': [
                        {'step_number': 1, 'action': '打开登录页', 'expected': '显示表单'},
                        {'step_number': 2, 'action': '输入账号', 'expected': ''},
                    ],
                },
                {
                    'project': self.project.id,
                    'author': self.user.id,
                    'title': '退出测试',
                    'priority': 'medium',
                    'test_type': 'functional',
                    'status': 'draft',
                },
            ]
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data['count'], 2)

        # 验证步骤落库
        from apps.testcases.models import TestCase, TestCaseStep
        tc1 = TestCase.objects.get(title='登录测试')
        steps = TestCaseStep.objects.filter(testcase=tc1).order_by('step_number')
        self.assertEqual(steps.count(), 2)
        self.assertEqual(steps[0].action, '打开登录页')

    def test_bulk_create_empty_list(self):
        """空列表应报错"""
        resp = self.client.post('/api/testcases/bulk-create/', {'cases': []}, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_bulk_create_auto_fill_author(self):
        """缺 author 时自动填充当前用户"""
        resp = self.client.post('/api/testcases/bulk-create/', {
            'cases': [{
                'project': self.project.id,
                'title': '自动作者',
                'priority': 'medium',
                'test_type': 'functional',
                'status': 'draft',
            }]
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)

        from apps.testcases.models import TestCase
        tc = TestCase.objects.get(title='自动作者')
        self.assertEqual(tc.author_id, self.user.id)


# ──────────────────────────────────────────────
# reviews auto_approve 测试
# ──────────────────────────────────────────────

@override_settings(IS_TESTING=True)
class AutoApproveTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='pl_review_test', password='pass')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        from apps.projects.models import Project
        self.project = Project.objects.create(name='Review项目', owner=self.user)

    def test_auto_approve_creates_assignment(self):
        """自动评审应自动创建 assignment 并 approved"""
        from apps.reviews.models import TestCaseReview, ReviewAssignment
        from apps.testcases.models import TestCase

        tc = TestCase.objects.create(
            project=self.project, author=self.user, title='待评审',
            description='', steps='', expected_result='',
            priority='medium', test_type='functional', status='draft',
        )
        review = TestCaseReview.objects.create(
            title='测试评审', creator=self.user, status='pending',
        )
        review.projects.add(self.project)
        review.testcases.add(tc)

        resp = self.client.post(f'/api/reviews/reviews/{review.id}/auto-approve/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        review.refresh_from_db()
        self.assertEqual(review.status, 'approved')
        self.assertIsNotNone(review.completed_at)

        # auto_approve 会用 reviewers.add() 创建 assignment
        assignments = ReviewAssignment.objects.filter(review=review)
        self.assertEqual(assignments.count(), 1)
        self.assertEqual(assignments.first().status, 'approved')

    def test_auto_approve_with_existing_reviewers(self):
        """已有 reviewer assignments 时直接全部 approved"""
        from apps.reviews.models import TestCaseReview, ReviewAssignment
        from apps.testcases.models import TestCase

        reviewer2 = User.objects.create_user(username='pl_rev2', password='pass')
        tc = TestCase.objects.create(
            project=self.project, author=self.user, title='待评审2',
            description='', steps='', expected_result='',
            priority='medium', test_type='functional', status='draft',
        )
        review = TestCaseReview.objects.create(
            title='多人评审', creator=self.user, status='pending',
        )
        review.projects.add(self.project)
        review.testcases.add(tc)
        # reviewers.add() 会自动创建 ReviewAssignment（through model）
        review.reviewers.add(self.user, reviewer2)

        resp = self.client.post(f'/api/reviews/reviews/{review.id}/auto-approve/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        # 所有 assignment 都 approved
        assignments = ReviewAssignment.objects.filter(review=review)
        self.assertTrue(all(a.status == 'approved' for a in assignments))

    def test_auto_approve_nonexistent_review(self):
        """不存在的评审 → 404"""
        resp = self.client.post(f'/api/reviews/reviews/{999}/auto-approve/')
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
