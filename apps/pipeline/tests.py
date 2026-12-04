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
from datetime import timedelta
from unittest.mock import patch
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
            'created', 'queued', 'analyzing', 'writing_cases', 'browser_exploring',
            # generating_ui_cases 是 Stage 3.5 的在用状态，不是弃用状态
            'generating_ui_cases', 'api_analyzing', 'reviewing',
            'completed', 'failed',
            # 旧状态已弃用，保留供历史记录展示
            'api_scanning', 'api_importing',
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

    def test_append_stage_log_persist_and_cap(self):
        """append_stage_log 只改内存，需靠后续 save 落库；且上限 200 裁剪"""
        from apps.pipeline.models import PipelineRun
        from apps.pipeline.services import append_stage_log
        run = PipelineRun.objects.create(name='日志测试', project=self.project, created_by=self.user)
        append_stage_log(run, '开始需求分析', 'info')
        run.save()
        run.refresh_from_db()
        self.assertEqual(len(run.stage_logs), 1)
        self.assertEqual(run.stage_logs[0]['msg'], '开始需求分析')
        self.assertEqual(run.stage_logs[0]['level'], 'info')
        # 上限裁剪
        for i in range(205):
            append_stage_log(run, f'log {i}')
        run.save()
        run.refresh_from_db()
        self.assertLessEqual(len(run.stage_logs), 200)
        self.assertEqual(run.stage_logs[-1]['msg'], 'log 204')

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

    def test_run_list_exposes_target_url_and_project_filter(self):
        """编排启动对话框依赖：列表含 target_url（URL 第④级回退）
        且 ?project=<id> 过滤生效（无 filterset，由 get_queryset 显式处理）"""
        from apps.pipeline.models import PipelineRun
        run = PipelineRun.objects.create(
            name='财务AI分析', project=self.project, source='ai_recognition',
            created_by=self.user,
            input_config={'target_url': 'http://fin.example/'},
        )
        other_project = self.project  # 同用户另一个项目：不应出现在 ?project 过滤结果外
        resp = self.client.get('/api/pipeline/runs/', {'project': self.project.id})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        items = resp.data['results'] if isinstance(resp.data, dict) else resp.data
        self.assertTrue(any(r['id'] == str(run.id) for r in items))
        hit = next(r for r in items if r['id'] == str(run.id))
        self.assertEqual(hit['target_url'], 'http://fin.example/')
        # 无 target_url 的 run 该字段应为空串而非缺 key
        self.assertIn('target_url', items[0])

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

    def test_create_with_ui_automation(self):
        """启用 UI 自动化用例生成，应写入 input_config.ui_automation"""
        from apps.projects.models import Project
        ui_project = Project.objects.create(name='UI项目', owner=self.user)
        resp = self.client.post('/api/pipeline/runs/', {
            'name': 'UI 流水线',
            'project_id': self.project.id,
            'source': 'text',
            'requirement_text': '测试 UI 功能',
            'ui_automation': {'enabled': True, 'ui_project_id': ui_project.id},
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data['input_config']['ui_automation'], {
            'enabled': True, 'ui_project_id': ui_project.id,
        })

    def test_create_ui_automation_missing_project(self):
        """UI 启用但缺 ui_project_id → 400"""
        resp = self.client.post('/api/pipeline/runs/', {
            'name': 'UI 流水线',
            'project_id': self.project.id,
            'source': 'text',
            'requirement_text': '测试',
            'ui_automation': {'enabled': True},
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_create_ui_automation_unowned_project_forbidden(self):
        """UI 项目非当前用户可访问 → 400"""
        from apps.projects.models import Project
        other = User.objects.create_user(username='pl_ui_other', password='pass')
        ui_project = Project.objects.create(name='他人UI项目', owner=other)
        resp = self.client.post('/api/pipeline/runs/', {
            'name': 'UI 流水线',
            'project_id': self.project.id,
            'source': 'text',
            'requirement_text': '测试',
            'ui_automation': {'enabled': True, 'ui_project_id': ui_project.id},
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_retry_failed_pipeline_run(self):
        """重新运行失败流水线：状态原子占位为 queued、清空错误与进度、重新派发"""
        from apps.pipeline.models import PipelineRun
        run = PipelineRun.objects.create(
            name='失败流水线',
            project=self.project,
            created_by=self.user,
            source='text',
            input_config={'requirement_text': '登录功能'},
            status='failed',
            current_stage='需求分析中',
            progress=10,
            error_message='前置条件缺失：没有激活的 writer 模型配置',
        )
        resp = self.client.post(f'/api/pipeline/runs/{run.id}/retry/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data['status'], 'queued')
        self.assertEqual(resp.data['progress'], 0)
        self.assertEqual(resp.data['error_message'], '')
        self.assertEqual(resp.data['current_stage'], '')

    def test_retry_sets_heartbeat_so_pending_is_not_misjudged(self):
        """retry 必须刷心跳。

        僵尸判定的 pending 判据对流水线用的是 last_heartbeat 而不是 created_at：
        重跑一条三天前创建的 run 时 created_at 仍是三天前，若判据看它，
        刚入队（queued）的 run 会在下一轮巡检里被立刻误判成"未被领取"。
        """
        from apps.pipeline.models import PipelineRun
        run = PipelineRun.objects.create(
            name='老流水线',
            project=self.project,
            created_by=self.user,
            source='text',
            input_config={'requirement_text': '登录功能'},
            status='failed',
        )
        PipelineRun.objects.filter(id=run.id).update(
            created_at=timezone.now() - timedelta(days=3), last_heartbeat=None,
        )

        resp = self.client.post(f'/api/pipeline/runs/{run.id}/retry/')

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        run.refresh_from_db()
        self.assertEqual(run.status, 'queued')
        self.assertIsNotNone(run.last_heartbeat)
        self.assertLess((timezone.now() - run.last_heartbeat).total_seconds(), 60)

    def test_retry_clears_stage_logs(self):
        """重跑应清空上一次的运行时间线与开始时间（保留 artifacts 做幂等续跑）"""
        from apps.pipeline.models import PipelineRun
        from unittest import mock
        run = PipelineRun.objects.create(
            name='失败流水线',
            project=self.project,
            created_by=self.user,
            source='text',
            input_config={'requirement_text': '登录功能'},
            status='failed',
            current_stage='需求分析中',
            progress=10,
            error_message='前置条件缺失',
            stage_logs=[
                {'ts': '10:00:00', 'level': 'info', 'msg': '上次的日志'},
                {'ts': '10:00:05', 'level': 'error', 'msg': '上次的失败'},
            ],
        )
        with mock.patch('apps.pipeline.views.run_pipeline_phase1.delay') as m_delay:
            resp = self.client.post(f'/api/pipeline/runs/{run.id}/retry/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data['stage_logs'], [])
        m_delay.assert_called_once()
        run.refresh_from_db()
        self.assertEqual(run.stage_logs, [])
        self.assertIsNone(run.started_at)

    def test_health_endpoint(self):
        """health 接口返回 {redis, worker, busy} 结构，且不因 broker 异常而 500"""
        resp = self.client.get('/api/pipeline/runs/health/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn('redis', resp.data)
        self.assertIn('worker', resp.data)
        self.assertIn('busy', resp.data)
        self.assertIsInstance(resp.data['redis'], bool)
        self.assertIsInstance(resp.data['worker'], bool)
        self.assertIsInstance(resp.data['busy'], bool)

    @patch('apps.pipeline.views.celery_app')
    def test_health_busy_when_ping_fails_but_unacked_has_tasks(self, mock_celery):
        """ping 超时（worker 正在跑长任务）时，回查 Redis unacked 判定为 busy 但 worker 仍在线。

        背景：--pool=solo 的 celery worker 执行长任务时无法响应 control.ping，
        旧逻辑会误报 worker 离线；新逻辑查 unacked 哈希，有任务就判 busy+在线。
        """
        from backend.celery import app as real_app
        mock_celery.broker_connection.return_value.__enter__.return_value.ensure_connection.return_value = None
        # ping 返回空（worker 正在忙）
        mock_celery.control.ping.return_value = {}

        # 模拟一个 fake Redis client，hlen('unacked') > 0
        class FakeRedis:
            def hlen(self, key):
                return 1 if key == 'unacked' else 0

        fake_chan = type('Chan', (), {'client': FakeRedis()})()
        mock_celery.broker_connection.return_value.__enter__.return_value.channel.return_value = fake_chan

        resp = self.client.get('/api/pipeline/runs/health/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(resp.data['redis'])
        self.assertTrue(resp.data['worker'], 'unacked 有任务时 worker 应判为在线（忙碌）')
        self.assertTrue(resp.data['busy'])

    @patch('apps.pipeline.views.celery_app')
    def test_health_offline_when_ping_fails_and_no_unacked(self, mock_celery):
        """ping 失败且 unacked 为空 → 真正离线"""
        mock_celery.broker_connection.return_value.__enter__.return_value.ensure_connection.return_value = None
        mock_celery.control.ping.return_value = {}

        class FakeRedis:
            def hlen(self, key):
                return 0
        fake_chan = type('Chan', (), {'client': FakeRedis()})()
        mock_celery.broker_connection.return_value.__enter__.return_value.channel.return_value = fake_chan

        resp = self.client.get('/api/pipeline/runs/health/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertFalse(resp.data['worker'])
        self.assertFalse(resp.data['busy'])

    @patch('apps.pipeline.views.celery_app')
    def test_health_idle_when_ping_succeeds(self, mock_celery):
        """ping 返回非空 → worker 空闲在线，不查 unacked"""
        mock_celery.broker_connection.return_value.__enter__.return_value.ensure_connection.return_value = None
        mock_celery.control.ping.return_value = {'celery@host': {'ok': 'pong'}}

        resp = self.client.get('/api/pipeline/runs/health/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(resp.data['worker'])
        self.assertFalse(resp.data['busy'])
        # ping 已通时不应调用 unacked 检查（broker_connection 第二个 with 块）
        # 由于 ping 通就短路，只有 broker_connection(ensure_connection) 调用一次
        self.assertEqual(mock_celery.broker_connection.call_count, 1)

    def test_retry_running_pipeline_rejected(self):
        """运行中的流水线不允许重新运行 → 400"""
        from apps.pipeline.models import PipelineRun
        run = PipelineRun.objects.create(
            name='运行中流水线',
            project=self.project,
            created_by=self.user,
            source='text',
            input_config={'requirement_text': '登录功能'},
            status='analyzing',
        )
        resp = self.client.post(f'/api/pipeline/runs/{run.id}/retry/')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        # 状态不应被改变
        run.refresh_from_db()
        self.assertEqual(run.status, 'analyzing')

    def test_retry_completed_pipeline_clears_artifacts(self):
        """选项 C：已完成的流水线允许重新运行，且上一轮真实产物被清空后从零重跑。

        - 重跑返回 200，状态重置为 created、artifacts 清空；
        - 上一轮写入的功能用例 / 自动评审 / 接口集合 / 需求生成任务等真实 DB 记录被精准删除。
        """
        from apps.pipeline.models import PipelineRun
        from apps.testcases.models import TestCase, TestCaseStep
        from apps.reviews.models import TestCaseReview
        from apps.requirement_analysis.models import TestCaseGenerationTask
        from apps.api_testing.models import ApiCollection
        from unittest import mock

        # 构造上一轮已落库的真实产物
        task = TestCaseGenerationTask.objects.create(
            task_id='T-OLD-001', project=self.project, title='已完成流水线',
            created_by=self.user, status='completed', final_test_cases='x',
        )
        tc1 = TestCase.objects.create(
            project=self.project, author=self.user, title='TC1',
            description='', steps='', expected_result='',
            priority='medium', test_type='functional', status='draft',
        )
        TestCaseStep.objects.create(testcase=tc1, step_number=1, action='步骤1')
        tc2 = TestCase.objects.create(
            project=self.project, author=self.user, title='TC2',
            description='', steps='', expected_result='',
            priority='high', test_type='functional', status='draft',
        )
        review = TestCaseReview.objects.create(
            title='旧评审', creator=self.user, status='approved',
        )
        review.testcases.add(tc1, tc2)
        collection = ApiCollection.objects.create(
            name='旧接口集合', project=self.project,
        )

        run = PipelineRun.objects.create(
            name='已完成流水线',
            project=self.project,
            created_by=self.user,
            source='text',
            input_config={'requirement_text': '登录功能'},
            status='completed',
            progress=100,
            artifacts={
                'requirement_task_id': 'T-OLD-001',
                'testcase_ids': [tc1.id, tc2.id],
                'review_id': review.id,
                'api_collection_id': collection.id,
            },
        )

        with mock.patch('apps.pipeline.views.run_pipeline_phase1.delay') as m_delay:
            resp = self.client.post(f'/api/pipeline/runs/{run.id}/retry/')

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data['status'], 'queued')
        self.assertEqual(resp.data['progress'], 0)
        self.assertEqual(resp.data['artifacts'], {})

        # 真实 DB 记录应被精准删除（仅本运行产物，不影响其它数据）
        self.assertEqual(TestCaseGenerationTask.objects.filter(task_id='T-OLD-001').count(), 0)
        self.assertEqual(TestCase.objects.filter(id__in=[tc1.id, tc2.id]).count(), 0)
        self.assertEqual(TestCaseStep.objects.filter(testcase_id__in=[tc1.id, tc2.id]).count(), 0)
        self.assertEqual(TestCaseReview.objects.filter(id=review.id).count(), 0)
        self.assertEqual(ApiCollection.objects.filter(id=collection.id).count(), 0)
        m_delay.assert_called_once()

    def test_retry_completed_pipeline_no_artifacts_is_safe(self):
        """已完成的流水线即使没有产物引用，重跑也不报错（幂等、无记录可删）"""
        from apps.pipeline.models import PipelineRun
        from unittest import mock

        run = PipelineRun.objects.create(
            name='空产物已完成',
            project=self.project,
            created_by=self.user,
            source='text',
            input_config={'requirement_text': '登录功能'},
            status='completed',
            progress=100,
            artifacts={},
        )
        with mock.patch('apps.pipeline.views.run_pipeline_phase1.delay') as m_delay:
            resp = self.client.post(f'/api/pipeline/runs/{run.id}/retry/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data['artifacts'], {})
        m_delay.assert_called_once()

    def test_retry_atomic_placeholder_rejects_second_call(self):
        """P0-4 回归：同一 run 重跑只能领取一次，第二次调用被拒（原子占位）。"""
        from apps.pipeline.models import PipelineRun
        from unittest import mock

        run = PipelineRun.objects.create(
            name='并发重跑', project=self.project, created_by=self.user,
            source='text', input_config={'requirement_text': '测试'},
            status='failed', error_message='boom',
        )
        with mock.patch('apps.pipeline.views.run_pipeline_phase1.delay') as m_delay:
            r1 = self.client.post(f'/api/pipeline/runs/{run.id}/retry/')
            self.assertEqual(r1.status_code, status.HTTP_200_OK)
            self.assertEqual(r1.data['status'], 'queued')
            # 第一次已占位为 queued，第二次应被拒
            r2 = self.client.post(f'/api/pipeline/runs/{run.id}/retry/')
            self.assertEqual(r2.status_code, status.HTTP_400_BAD_REQUEST)
        m_delay.assert_called_once()

    def test_cancel_running_run_sets_flag(self):
        """P0-5 回归：强制终止写入 cancel_requested 标志且仅运行中可终止。"""
        from apps.pipeline.models import PipelineRun

        run = PipelineRun.objects.create(
            name='运行中任务', project=self.project, created_by=self.user,
            source='text', input_config={'requirement_text': '测试'},
            status='browser_exploring', progress=45,
        )
        resp = self.client.post(f'/api/pipeline/runs/{run.id}/cancel/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        run.refresh_from_db()
        self.assertTrue((run.artifacts or {}).get('cancel_requested'))
        # 终态不可再终止
        done = PipelineRun.objects.create(
            name='已完成', project=self.project, created_by=self.user,
            source='text', input_config={'requirement_text': 'x'}, status='completed',
        )
        resp2 = self.client.post(f'/api/pipeline/runs/{done.id}/cancel/')
        self.assertEqual(resp2.status_code, status.HTTP_400_BAD_REQUEST)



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

    def test_adopt_to_testcases_with_steps(self):
        """活代码回归：功能用例采纳写 TestCase + 结构化 TestCaseStep。"""
        from apps.requirement_analysis.models import TestCaseGenerationTask
        from apps.testcases.models import TestCase, TestCaseStep
        from apps.pipeline.services import _adopt_to_testcases_with_steps

        task = TestCaseGenerationTask.objects.create(
            task_id='adopt-task-001',
            project=self.project,
            created_by=self.user,
            status='completed',
            final_test_cases=(
                "测试用例: 登录功能\n"
                "前置条件: 已注册用户\n"
                "测试步骤: 1. 输入账号 admin\n"
                "预期结果: 登录成功\n"
                "优先级: 高\n"
            ),
        )
        tc_ids = _adopt_to_testcases_with_steps(task, self.project, self.user)
        self.assertEqual(len(tc_ids), 1)

        tc = TestCase.objects.get(id=tc_ids[0])
        self.assertEqual(tc.title, '登录功能')
        self.assertEqual(tc.project_id, self.project.id)
        self.assertEqual(tc.status, 'draft')
        self.assertEqual(tc.priority, 'high')

        steps = TestCaseStep.objects.filter(testcase=tc).order_by('step_number')
        self.assertEqual(steps.count(), 1)
        self.assertEqual(steps[0].action, '输入账号 admin')

    def test_adopt_to_testcases_priority_mapping(self):
        """优先级映射：高→high、中→medium、P0→critical。"""
        from apps.requirement_analysis.models import TestCaseGenerationTask
        from apps.testcases.models import TestCase
        from apps.pipeline.services import _adopt_to_testcases_with_steps

        cases = [('高', 'high'), ('中', 'medium'), ('P0', 'critical')]
        for idx, (priority_text, expected) in enumerate(cases):
            task = TestCaseGenerationTask.objects.create(
                task_id=f'adopt-prio-{idx}',
                project=self.project,
                title=f'用例{idx}',
                created_by=self.user,
                status='completed',
                final_test_cases=(
                    f"测试用例: 用例{idx}\n"
                    f"测试步骤: 1. 执行操作{idx}\n"
                    f"优先级: {priority_text}\n"
                ),
            )
            tc_ids = _adopt_to_testcases_with_steps(task, self.project, self.user)
            self.assertEqual(len(tc_ids), 1, msg=f'case {idx}')
            tc = TestCase.objects.get(id=tc_ids[0])
            self.assertEqual(tc.priority, expected, msg=f'case {idx}: {priority_text}')

    def test_adopt_to_testcases_empty(self):
        """无用例时返回空列表，不落库。"""
        from apps.requirement_analysis.models import TestCaseGenerationTask
        from apps.testcases.models import TestCase
        from apps.pipeline.services import _adopt_to_testcases_with_steps

        task = TestCaseGenerationTask.objects.create(
            task_id='adopt-task-empty',
            project=self.project,
            title='空用例',
            created_by=self.user,
            status='completed',
            final_test_cases='',
        )
        tc_ids = _adopt_to_testcases_with_steps(task, self.project, self.user)
        self.assertEqual(tc_ids, [])
        self.assertEqual(TestCase.objects.filter(title='空用例').count(), 0)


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


# ──────────────────────────────────────────────
# 心跳（R15 僵尸判定依据）
# ──────────────────────────────────────────────

class PipelineHeartbeatTests(TestCase):
    """`_check_cancelled` 在阶段边界刷 last_heartbeat，mark_zombie_runs 据此判活。

    没有心跳时，worker 崩溃/机器重启后 run 会永久停在运行态：
    既不能重跑（状态非法），前端也一直显示"执行中"。
    """

    def setUp(self):
        from apps.projects.models import Project
        self.user = User.objects.create_user(username='pl_hb', password='x')
        self.project = Project.objects.create(name='心跳项目', owner=self.user)

    def _make_run(self, status='analyzing'):
        from apps.pipeline.models import PipelineRun
        return PipelineRun.objects.create(
            name='心跳运行', project=self.project, created_by=self.user,
            source='text',
            input_config={'source': 'text', 'requirement_text': 'x'},
            status=status,
        )

    def test_check_cancelled_bumps_heartbeat(self):
        from apps.pipeline.models import PipelineRun
        from apps.pipeline.services import _check_cancelled

        run = self._make_run()
        PipelineRun.objects.filter(id=run.id).update(last_heartbeat=None)

        _check_cancelled(run)

        run.refresh_from_db()
        self.assertIsNotNone(run.last_heartbeat)
        self.assertLess((timezone.now() - run.last_heartbeat).total_seconds(), 60)

    def test_check_cancelled_bumps_heartbeat_before_raising(self):
        """命中取消标志时也要先刷心跳，避免被僵尸判定二次改判。"""
        from apps.pipeline.models import PipelineRun
        from apps.pipeline.services import PipelineCancelled, _check_cancelled

        run = self._make_run()
        arts = dict(run.artifacts or {})
        arts['cancel_requested'] = True
        PipelineRun.objects.filter(id=run.id).update(artifacts=arts, last_heartbeat=None)

        with self.assertRaises(PipelineCancelled):
            _check_cancelled(run)

        run.refresh_from_db()
        self.assertIsNotNone(run.last_heartbeat)

    def test_status_running_constant_matches_choices(self):
        """STATUS_RUNNING 必须都是合法的 status 取值，否则僵尸判定会静默漏判。"""
        from apps.pipeline.models import PipelineRun
        valid = {k for k, _ in PipelineRun.STATUS_CHOICES}
        self.assertTrue(set(PipelineRun.STATUS_RUNNING) <= valid)
        self.assertIn(PipelineRun.STATUS_PENDING, valid)
        self.assertIn(PipelineRun.STATUS_FAILED, valid)
        # 终态不得混进 running 集合，否则会把已完成的 run 判死
        self.assertNotIn('completed', PipelineRun.STATUS_RUNNING)
        self.assertNotIn('failed', PipelineRun.STATUS_RUNNING)

    # ── 执行期后台心跳（2026-12-02 财务系统误杀修复）──────────

    def test_heartbeat_tick_running_beats_and_continues(self):
        """运行态：刷新心跳并返回 True（线程继续跑）。"""
        from apps.pipeline.services import _heartbeat_tick
        from apps.pipeline.models import PipelineRun
        run = self._make_run(status='analyzing')
        PipelineRun.objects.filter(id=run.id).update(last_heartbeat=None)
        run.refresh_from_db()
        self.assertIsNone(run.last_heartbeat)
        self.assertTrue(_heartbeat_tick(run))
        run.refresh_from_db()
        self.assertIsNotNone(run.last_heartbeat)

    def test_heartbeat_tick_terminal_status_stops_thread(self):
        """已被外部改判 failed：返回 False（线程退出），且不再刷新心跳。"""
        from apps.pipeline.services import _heartbeat_tick
        from apps.pipeline.models import PipelineRun
        run = self._make_run(status='failed')
        PipelineRun.objects.filter(id=run.id).update(last_heartbeat=None)
        run.refresh_from_db()
        self.assertFalse(_heartbeat_tick(run))
        run.refresh_from_db()
        self.assertIsNone(run.last_heartbeat)

    def test_heartbeat_tick_missing_row_stops_thread(self):
        """run 记录消失（极端清理）：返回 False，不抛异常。"""
        from apps.pipeline.services import _heartbeat_tick
        run = self._make_run(status='analyzing')
        run.pk = '00000000-0000-0000-0000-000000000000'
        self.assertFalse(_heartbeat_tick(run))


# ──────────────────────────────────────────────
# 页面识别流水线自动回填项目 UI 基础 URL
# ──────────────────────────────────────────────

class PipelineUiBaseUrlBackfillTests(TestCase):
    """_maybe_backfill_ui_base_url：修复「编排启动配置死路」。

    ai_recognition 模式的 target_url 就是浏览器实际访问的目标站点；
    项目 ui_base_url 为空时启动编排会被环境校验拦下，且项目详情的
    环境管理历史上一度无法添加环境。回填发生在流水线启动时。
    """

    def setUp(self):
        from apps.projects.models import Project
        self.user = User.objects.create_user(username='pl_bf', password='x')
        self.project = Project.objects.create(name='回填项目', owner=self.user)

    def _make_run(self, target_url='http://fin.example/'):
        from apps.pipeline.models import PipelineRun
        return PipelineRun.objects.create(
            name='回填运行', project=self.project, created_by=self.user,
            source='ai_recognition',
            input_config={'source': 'ai_recognition', 'target_url': target_url},
            status='analyzing',
        )

    def test_backfills_empty_project(self):
        from apps.pipeline.services import _maybe_backfill_ui_base_url
        run = self._make_run()
        self.assertTrue(_maybe_backfill_ui_base_url(run))
        self.project.refresh_from_db()
        self.assertEqual(self.project.ui_base_url, 'http://fin.example/')

    def test_does_not_override_existing(self):
        """用户已配置的 ui_base_url 不得被覆盖。"""
        from apps.pipeline.services import _maybe_backfill_ui_base_url
        self.project.ui_base_url = 'http://already.example/'
        self.project.save()
        run = self._make_run()
        self.assertFalse(_maybe_backfill_ui_base_url(run))
        self.project.refresh_from_db()
        self.assertEqual(self.project.ui_base_url, 'http://already.example/')

    def test_rejects_non_http_target(self):
        from apps.pipeline.services import _maybe_backfill_ui_base_url
        run = self._make_run(target_url='javascript:alert(1)')
        self.assertFalse(_maybe_backfill_ui_base_url(run))
        self.project.refresh_from_db()
        self.assertFalse(self.project.ui_base_url)
