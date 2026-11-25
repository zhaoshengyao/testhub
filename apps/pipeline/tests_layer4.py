"""AI 测试流水线 - 第四层（详情页自包含）测试

覆盖:
- 位点 A：流式 LLM 调用 (call_openai_compatible_api_stream) 采集 usage 到 holder
- 位点 B：非流式 LLM 调用 (analyze_api_requests) 采集 usage 到 holder
- 序列化器自包含字段：artifact_preview / requirement_analysis / writer_model /
  resolved_config / token_usage
"""

import asyncio
from unittest.mock import patch, MagicMock

from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model

User = get_user_model()


# ────────────── httpx 流式 mock 辅助 ──────────────
class _FakeLines:
    def __init__(self, lines):
        self._lines = lines

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for line in self._lines:
            yield line


class _FakeResp:
    status_code = 200

    def __init__(self, lines):
        self._lines = lines

    async def aread(self):
        return b''

    def aiter_lines(self):
        return _FakeLines(self._lines)


class _FakeStreamCM:
    def __init__(self, lines):
        self._lines = lines

    async def __aenter__(self):
        return _FakeResp(self._lines)

    async def __aexit__(self, *a):
        return False


class _FakeClient:
    def __init__(self, lines, captured):
        self._lines = lines
        self._captured = captured

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def stream(self, method, url, **kwargs):
        self._captured['json'] = kwargs.get('json')
        self._captured['headers'] = kwargs.get('headers')
        return _FakeStreamCM(self._lines)


@override_settings(IS_TESTING=True)
class Layer4UsageCollectionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='l4_user', password='pass')
        from apps.requirement_analysis.models import AIModelConfig
        self.writer_cfg = AIModelConfig.objects.create(
            name='W', model_type='deepseek', role='writer',
            base_url='https://api.example.com/v1', model_name='writer-model',
            api_key='k', is_active=True, created_by=self.user,
        )

    @patch('apps.core.security.validate_ssrf_url')
    @patch('apps.requirement_analysis.models.httpx.AsyncClient')
    def test_stream_usage_collection(self, mock_client, mock_ssrf):
        """位点 A：流式调用应带 stream_options=include_usage，并把末段 usage 累加进 holder。"""
        mock_ssrf.return_value = None
        captured = {}
        sse_lines = [
            'data: {"choices":[{"delta":{"content":"hello"}}]}',
            'data: {"choices":[{"delta":{"content":" world"}}]}',
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
            '"usage":{"prompt_tokens":10,"completion_tokens":5,"total_tokens":15}}',
            'data: [DONE]',
        ]
        mock_client.side_effect = lambda *a, **k: _FakeClient(sse_lines, captured)

        from apps.requirement_analysis.models import AIModelService
        holder = {'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0}

        async def _run():
            out = ''
            gen = AIModelService.call_openai_compatible_api_stream(
                self.writer_cfg,
                [{'role': 'user', 'content': 'x'}],
                usage_holder=holder,
            )
            async for chunk in gen:
                out += chunk
            return out

        content = asyncio.run(_run())
        self.assertEqual(content, 'hello world')
        self.assertEqual(holder['prompt_tokens'], 10)
        self.assertEqual(holder['completion_tokens'], 5)
        self.assertEqual(holder['total_tokens'], 15)
        # 请求体必须携带 include_usage，否则拿不到 usage
        self.assertEqual(captured['json']['stream_options'], {'include_usage': True})

    @patch('apps.api_testing.services.requests.post')
    def test_analyze_api_requests_usage(self, mock_post):
        """位点 B：非流式调用应从 resp.json().usage 采集 token 用量到 holder。"""
        from apps.api_testing.models import AIServiceConfig, ApiRequest
        from apps.api_testing.services import analyze_api_requests
        from apps.projects.models import Project

        AIServiceConfig.objects.create(
            role='description', is_active=True, name='D',
            base_url='https://api.example.com/v1', model_name='desc-model',
            api_key='k', max_tokens=100, temperature=0.2, created_by=self.user,
        )
        req = ApiRequest.objects.create(
            name='登录', method='POST',
            url='https://x/api/login', created_by=self.user,
        )
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            'choices': [{'message': {
                'content': '[{"id": %d, "patch": {"name":"用户登录","description":"登录 [需登录态]"}}]' % req.id,
            }}],
            'usage': {'prompt_tokens': 7, 'completion_tokens': 3, 'total_tokens': 10},
        }
        mock_post.return_value = resp

        holder = {'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0}
        result = analyze_api_requests([req.id], '', usage_holder=holder)

        self.assertEqual(result['analyzed'], 1)
        self.assertEqual(result['usage']['total_tokens'], 10)
        self.assertEqual(holder['prompt_tokens'], 7)
        self.assertEqual(holder['completion_tokens'], 3)
        self.assertEqual(holder['total_tokens'], 10)
        # 配置优先级已改为 AIModelConfig(writer) 优先于 AIServiceConfig(description)
        # （2026-11-19 修复），故 usage.model 记录的是 writer 侧模型名。
        self.assertEqual(holder['model'], 'writer-model')
        req.refresh_from_db()
        self.assertEqual(req.name, '用户登录')

    def _api_project(self):
        from apps.projects.models import Project
        if getattr(self, '_api_proj', None):
            return self._api_proj
        self._api_proj = Project.objects.create(
            name='目标接口项目', category='api', project_type='HTTP',
            status='active', owner=self.user,
        )
        return self._api_proj


@override_settings(IS_TESTING=True)
class Layer4SerializerTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='l4_ser', password='pass')
        from apps.projects.models import Project
        self.project = Project.objects.create(name='主项目', owner=self.user)
        self.ui_project = Project.objects.create(name='UI项目', category='ui', owner=self.user)
        self.api_project = Project.objects.create(
            name='接口项目', category='api', project_type='HTTP', status='active', owner=self.user,
        )
        from apps.requirement_analysis.models import AIModelConfig, PromptConfig
        self.writer_cfg = AIModelConfig.objects.create(
            name='W', model_type='deepseek', role='writer',
            base_url='https://api.example.com/v1', model_name='writer-model',
            api_key='k', is_active=True, created_by=self.user,
        )
        PromptConfig.objects.create(name='WP', prompt_type='writer', content='p',
                                    is_active=True, created_by=self.user)

        from apps.testcases.models import TestCase
        self.tc1 = TestCase.objects.create(
            project=self.project, author=self.user, title='TC1功能用例',
            steps='1. 打开首页\n2. 点击登录', expected_result='进入登录页',
            priority='high', test_type='functional', status='draft',
        )
        self.tc2 = TestCase.objects.create(
            project=self.project, author=self.user, title='TC2功能用例',
            steps='1. 输入账号', expected_result='成功',
            priority='medium', test_type='functional', status='draft',
        )
        from apps.ui_automation.models import TestCase as UiTestCase
        self.utc = UiTestCase.objects.create(
            project=self.ui_project, name='UI-登录用例', created_by=self.user,
        )
        from apps.api_testing.models import ApiCollection, ApiRequest
        self.coll = ApiCollection.objects.create(project=self.api_project, name='集合C')
        ApiRequest.objects.create(
            collection=self.coll, name='登录接口',
            method='POST', url='https://x/api/login', created_by=self.user,
        )
        ApiRequest.objects.create(
            collection=self.coll, name='用户列表',
            method='GET', url='https://x/api/users', created_by=self.user,
        )

        from apps.requirement_analysis.models import TestCaseGenerationTask
        self.gen_task = TestCaseGenerationTask.objects.create(
            task_id='task-l4-1', title='生成任务', task_type='text',
            requirement_text='需求文本', generated_test_cases='# 需求分析结果\n这里是 AI 原始产出',
            writer_model_config=self.writer_cfg, status='completed',
            created_by=self.user,
        )

        from apps.pipeline.models import PipelineRun
        self.run = PipelineRun.objects.create(
            name='L4运行', project=self.project, created_by=self.user, source='text',
            input_config={
                'source': 'text',
                'requirement_text': '这是一段需求文本用于验证运行输入摘要卡片是否正确渲染了完整需求文本而非截断',
                'target_url': 'https://proto.example.com/page',
                'ai_instruction': '重点关注登录流程与权限校验',
                'ui_automation': {'enabled': True, 'ui_project_id': self.ui_project.id},
                'api_scan': {'enabled': True, 'api_project_id': self.api_project.id, 'strategy': 'manual'},
            },
            options={'auto_review': True}, status='completed', progress=100,
            artifacts={
                'requirement_task_id': self.gen_task.task_id,
                'testcase_ids': [self.tc1.id, self.tc2.id],
                'ui_case_ids': [self.utc.id],
                'api_collection_id': self.coll.id,
                'api_request_count': 2,
                'token_usage': {
                    'segments': [
                        {'stage': 'requirement_generation', 'label': '需求生成 (writer)', 'model': 'writer-model',
                         'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15},
                        {'stage': 'api_analysis', 'label': '接口分析 (description)', 'model': 'desc-model',
                         'prompt_tokens': 7, 'completion_tokens': 3, 'total_tokens': 10},
                    ],
                    'totals': {'prompt_tokens': 17, 'completion_tokens': 8, 'total_tokens': 25},
                },
            },
        )

    def test_artifact_preview_full_titles(self):
        from apps.pipeline.serializers import PipelineRunSerializer
        data = PipelineRunSerializer(self.run).data
        preview = data['artifact_preview']
        self.assertEqual(preview['counts'], {'functional': 2, 'ui': 1, 'api': 2, 'page_snapshots': 0})
        # 功能用例含 steps（供行展开）
        self.assertEqual(len(preview['functional']), 2)
        titles = {f['title'] for f in preview['functional']}
        self.assertIn('TC1功能用例', titles)
        self.assertIn('TC2功能用例', titles)
        self.assertIn('steps', preview['functional'][0])
        # UI 用例标题取 name
        self.assertEqual(preview['ui'][0]['title'], 'UI-登录用例')
        # 接口含 method/url
        self.assertEqual(preview['api'][0]['method'], 'POST')
        self.assertIn('/api/login', preview['api'][0]['url'])

    def test_requirement_analysis_and_writer_model(self):
        from apps.pipeline.serializers import PipelineRunSerializer
        data = PipelineRunSerializer(self.run).data
        self.assertEqual(data['requirement_analysis'], '# 需求分析结果\n这里是 AI 原始产出')
        self.assertEqual(data['writer_model']['model_name'], 'writer-model')
        self.assertEqual(data['writer_model']['base_url_domain'], 'api.example.com')

    def test_resolved_config_parsing(self):
        from apps.pipeline.serializers import PipelineRunSerializer
        data = PipelineRunSerializer(self.run).data
        rc = data['resolved_config']
        self.assertEqual(rc['source'], 'text')
        # 需求文本应为完整文本（不再截断前 200 字符 + 省略号）
        self.assertEqual(rc['requirement_text'], '这是一段需求文本用于验证运行输入摘要卡片是否正确渲染了完整需求文本而非截断')
        # 合并自原输入配置卡 / 运行选项卡的字段
        self.assertEqual(rc['target_url'], 'https://proto.example.com/page')
        self.assertEqual(rc['ai_instruction'], '重点关注登录流程与权限校验')
        self.assertTrue(rc['auto_review'])
        self.assertTrue(rc['ui_automation']['enabled'])
        self.assertEqual(rc['ui_automation']['project_name'], 'UI项目')
        self.assertTrue(rc['api_scan']['enabled'])
        self.assertEqual(rc['api_scan']['strategy'], 'manual')
        self.assertEqual(rc['api_scan']['project_name'], '接口项目')

    def test_token_usage_aggregation(self):
        from apps.pipeline.serializers import PipelineRunSerializer
        data = PipelineRunSerializer(self.run).data
        tu = data['token_usage']
        self.assertEqual(len(tu['segments']), 2)
        self.assertEqual(tu['totals']['total_tokens'], 25)
        self.assertEqual(tu['totals']['prompt_tokens'], 17)
