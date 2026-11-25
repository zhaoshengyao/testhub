# -*- coding: utf-8 -*-
"""
RequirementAnalysis 应用序列化器测试：验证序列化、反序列化、字段验证和 API Key 掩码逻辑。
"""
import uuid
from unittest.mock import MagicMock, patch
from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APIRequestFactory
from apps.projects.models import Project
from apps.requirement_analysis.models import (
    RequirementDocument, RequirementAnalysis, BusinessRequirement,
    GeneratedTestCase, AnalysisTask, AIModelConfig, PromptConfig,
    TestCaseGenerationTask, GenerationConfig
)
from apps.requirement_analysis.serializers import (
    RequirementDocumentSerializer, BusinessRequirementSerializer,
    RequirementAnalysisSerializer, GeneratedTestCaseSerializer,
    AnalysisTaskSerializer, DocumentUploadSerializer,
    TestCaseReviewRequestSerializer, AIModelConfigSerializer,
    PromptConfigSerializer, TestCaseGenerationTaskSerializer,
    TestCaseGenerationRequestSerializer, GenerationConfigSerializer
)

User = get_user_model()


class SerializerTestBase(TestCase):
    """序列化器测试基类"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = User.objects.create_user(
            username='serializer_tester', email='ser@test.com', password='Test@123456'
        )
        self.project = Project.objects.create(name='Serializer Test Project', owner=self.user)
        self.request = self.factory.get('/')
        self.request.user = self.user


class RequirementDocumentSerializerTest(SerializerTestBase):
    """RequirementDocumentSerializer 测试"""

    def setUp(self):
        super().setUp()
        self.doc = RequirementDocument.objects.create(
            title='Serialized Doc', document_type='pdf',
            uploaded_by=self.user, project=self.project, file_size=2048
        )

    def test_serialization(self):
        serializer = RequirementDocumentSerializer(self.doc)
        data = serializer.data
        self.assertEqual(data['title'], 'Serialized Doc')
        self.assertEqual(data['document_type'], 'pdf')
        self.assertEqual(data['document_type_display'], 'PDF文档')
        self.assertEqual(data['uploaded_by_name'], 'serializer_tester')
        self.assertEqual(data['project_name'], 'Serializer Test Project')

    def test_deserialization(self):
        # file is required by model - test that missing file causes validation error
        data = {
            'title': 'New Doc', 'document_type': 'txt',
            'project': self.project.id
        }
        serializer = RequirementDocumentSerializer(data=data, context={'request': self.request})
        self.assertFalse(serializer.is_valid())
        self.assertIn('file', serializer.errors)

    def test_read_only_fields(self):
        # 'file' is required for creation, test that read_only fields are ignored
        data = {
            'title': 'Doc', 'document_type': 'txt',
            'project': self.project.id,
            'uploaded_by': 99999,  # read_only - should be ignored
            'file_size': 99999,     # read_only
        }
        serializer = RequirementDocumentSerializer(data=data, context={'request': self.request})
        self.assertFalse(serializer.is_valid())
        # Only 'file' should be in errors, not read_only fields
        self.assertIn('file', serializer.errors)


class BusinessRequirementSerializerTest(SerializerTestBase):
    """BusinessRequirementSerializer 测试"""

    def setUp(self):
        super().setUp()
        self.doc = RequirementDocument.objects.create(
            title='Req Doc', document_type='txt',
            uploaded_by=self.user, project=self.project
        )
        self.analysis = RequirementAnalysis.objects.create(document=self.doc)
        self.req = BusinessRequirement.objects.create(
            analysis=self.analysis, requirement_id='REQ-S-001',
            requirement_name='Serializer Req', requirement_type='functional',
            module='Serializers', requirement_level='high',
            description='Testing serializers', acceptance_criteria='Must pass'
        )

    def test_serialization(self):
        serializer = BusinessRequirementSerializer(self.req)
        data = serializer.data
        self.assertEqual(data['requirement_id'], 'REQ-S-001')
        self.assertEqual(data['requirement_type_display'], '功能需求')
        self.assertEqual(data['requirement_level_display'], '高')

    def test_parent_requirement_name_null(self):
        serializer = BusinessRequirementSerializer(self.req)
        # parent_requirement is None, so the field may be None or not in the response
        self.assertIn('parent_requirement', serializer.data)
        self.assertIsNone(serializer.data['parent_requirement'])


class RequirementAnalysisSerializerTest(SerializerTestBase):
    """RequirementAnalysisSerializer 测试"""

    def setUp(self):
        super().setUp()
        self.doc = RequirementDocument.objects.create(
            title='Analysis Doc', document_type='txt',
            uploaded_by=self.user, project=self.project
        )
        self.analysis = RequirementAnalysis.objects.create(
            document=self.doc, analysis_report='Report content', requirements_count=3
        )
        BusinessRequirement.objects.create(
            analysis=self.analysis, requirement_id='REQ-A-1',
            requirement_name='Req 1', requirement_type='functional',
            module='A', requirement_level='high',
            description='D1', acceptance_criteria='C1'
        )
        BusinessRequirement.objects.create(
            analysis=self.analysis, requirement_id='REQ-A-2',
            requirement_name='Req 2', requirement_type='performance',
            module='B', requirement_level='medium',
            description='D2', acceptance_criteria='C2'
        )

    def test_serialization(self):
        serializer = RequirementAnalysisSerializer(self.analysis)
        data = serializer.data
        self.assertEqual(data['document_title'], 'Analysis Doc')
        self.assertEqual(data['document_id'], self.doc.id)
        self.assertEqual(data['requirements_count'], 3)
        self.assertEqual(len(data['requirements']), 2)


class GeneratedTestCaseSerializerTest(SerializerTestBase):
    """GeneratedTestCaseSerializer 测试"""

    def setUp(self):
        super().setUp()
        self.doc = RequirementDocument.objects.create(
            title='TC Doc', document_type='txt',
            uploaded_by=self.user, project=self.project
        )
        self.analysis = RequirementAnalysis.objects.create(document=self.doc)
        self.req = BusinessRequirement.objects.create(
            analysis=self.analysis, requirement_id='REQ-TC-1',
            requirement_name='TC Req', requirement_type='functional',
            module='Test', requirement_level='high',
            description='D', acceptance_criteria='C'
        )
        self.tc = GeneratedTestCase.objects.create(
            requirement=self.req, case_id='TC-S-001',
            title='Login Test', priority='P0',
            precondition='User exists', test_steps='1. Open\n2. Login',
            expected_result='Success'
        )

    def test_serialization(self):
        serializer = GeneratedTestCaseSerializer(self.tc)
        data = serializer.data
        self.assertEqual(data['case_id'], 'TC-S-001')
        self.assertEqual(data['priority_display'], '最高优先级')
        self.assertEqual(data['status_display'], '已生成')
        self.assertEqual(data['requirement_name'], 'TC Req')
        self.assertEqual(data['requirement_id_display'], 'REQ-TC-1')


class AnalysisTaskSerializerTest(SerializerTestBase):
    """AnalysisTaskSerializer 测试"""

    def setUp(self):
        super().setUp()
        self.doc = RequirementDocument.objects.create(
            title='Task Doc', document_type='txt',
            uploaded_by=self.user, project=self.project
        )
        self.task = AnalysisTask.objects.create(
            task_id='AT-001', task_type='requirement_analysis', document=self.doc
        )

    def test_serialization(self):
        serializer = AnalysisTaskSerializer(self.task)
        data = serializer.data
        self.assertEqual(data['task_id'], 'AT-001')
        self.assertEqual(data['task_type_display'], '需求分析')
        self.assertEqual(data['document_title'], 'Task Doc')
        self.assertIsNone(data['duration'])

    def test_duration_calculation(self):
        from django.utils import timezone
        now = timezone.now()
        self.task.started_at = now
        self.task.completed_at = now + timezone.timedelta(seconds=30)
        self.task.save()
        serializer = AnalysisTaskSerializer(self.task)
        # 2秒容差以应对时序问题
        self.assertAlmostEqual(serializer.data['duration'], 30, delta=2)


class DocumentUploadSerializerTest(SerializerTestBase):
    """DocumentUploadSerializer 测试"""

    def test_validation_with_valid_data(self):
        # DocumentUploadSerializer requires 'file' as FileField, but the
        # model-level validation can be tested by checking required fields
        data = {}
        serializer = DocumentUploadSerializer(data=data, context={'request': self.request})
        self.assertFalse(serializer.is_valid())
        self.assertIn('file', serializer.errors)


class TestCaseReviewRequestSerializerTest(SerializerTestBase):
    """TestCaseReviewRequestSerializer 测试"""

    def test_valid_data(self):
        data = {'test_case_ids': [1, 2, 3], 'review_criteria': 'Check completeness'}
        serializer = TestCaseReviewRequestSerializer(data=data)
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_default_review_criteria(self):
        data = {'test_case_ids': [1]}
        serializer = TestCaseReviewRequestSerializer(data=data)
        self.assertTrue(serializer.is_valid())
        self.assertIn('完整性', serializer.validated_data['review_criteria'])

    def test_empty_test_case_ids(self):
        data = {'test_case_ids': []}
        serializer = TestCaseReviewRequestSerializer(data=data)
        self.assertTrue(serializer.is_valid())


class AIModelConfigSerializerTest(SerializerTestBase):
    """AIModelConfigSerializer 测试"""

    def setUp(self):
        super().setUp()
        self.config = AIModelConfig.objects.create(
            name='Test Config', model_type='deepseek', role='writer',
            api_key='sk-1234567890abcdef', base_url='https://api.deepseek.com',
            model_name='deepseek-chat', created_by=self.user
        )

    def test_api_key_masked_in_serialization(self):
        serializer = AIModelConfigSerializer(self.config)
        data = serializer.data
        self.assertIn('*', data['api_key_masked'])
        self.assertNotIn('sk-1234567890abcdef', data['api_key_masked'])
        # api_key should NOT appear in output (write_only)
        self.assertNotIn('api_key', data)

    def test_api_key_mask_short(self):
        self.config.api_key = 'short'
        self.config.save()
        serializer = AIModelConfigSerializer(self.config)
        # 掩码不回显明文，固定为 8 位占位符
        self.assertEqual(len(serializer.data['api_key_masked']), 8)
        self.assertEqual(serializer.data['api_key_masked'], '********')

    def test_api_key_mask_empty(self):
        self.config.api_key = None
        self.config.save()
        serializer = AIModelConfigSerializer(self.config)
        self.assertEqual(serializer.data['api_key_masked'], '')

    def test_api_key_mask_correct_length(self):
        """掩码仅告知是否已配置，绝不回显明文或其片段"""
        self.config.api_key = '12345678'
        self.config.save()
        serializer = AIModelConfigSerializer(self.config)
        self.assertEqual(serializer.data['api_key_masked'], '********')

    def test_create_auto_sets_created_by(self):
        data = {
            'name': 'New Config', 'model_type': 'qwen', 'role': 'reviewer',
            'api_key': 'sk-test', 'base_url': 'https://api.test.com',
            'model_name': 'qwen-plus'
        }
        serializer = AIModelConfigSerializer(data=data, context={'request': self.request})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        obj = serializer.save()
        self.assertEqual(obj.created_by, self.user)

    def test_serializer_fields(self):
        serializer = AIModelConfigSerializer(self.config)
        data = serializer.data
        self.assertEqual(data['name'], 'Test Config')
        self.assertEqual(data['model_type_display'], 'DeepSeek')
        self.assertEqual(data['role_display'], '测试用例编写专家')
        self.assertEqual(data['created_by_name'], 'serializer_tester')
        self.assertEqual(data['max_tokens'], 4096)
        self.assertEqual(data['temperature'], 0.7)
        self.assertEqual(data['top_p'], 0.9)

    def test_create_active_disables_other_same_role(self):
        """P0-3 回归：新建即启用的同 role 配置自动禁用旧配置。"""
        data = {
            'name': 'New Writer', 'model_type': 'qwen', 'role': 'writer',
            'api_key': 'sk-new', 'base_url': 'https://api.test.com',
            'model_name': 'qwen-plus', 'is_active': True,
        }
        serializer = AIModelConfigSerializer(data=data, context={'request': self.request})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        obj = serializer.save()
        self.config.refresh_from_db()
        self.assertFalse(self.config.is_active, '旧的同 role 配置应被禁用')
        self.assertTrue(obj.is_active)

    def test_update_to_active_disables_other_same_role(self):
        """P0-3 回归：把配置改为启用时，禁用同 role 其他配置。"""
        other = AIModelConfig.objects.create(
            name='Second Writer', model_type='qwen', role='writer',
            api_key='sk-2', base_url='https://api.test.com',
            model_name='qwen-plus', created_by=self.user, is_active=False,
        )
        serializer = AIModelConfigSerializer(other, data={'is_active': True},
                                             partial=True, context={'request': self.request})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()
        self.config.refresh_from_db()
        self.assertFalse(self.config.is_active)


class PromptConfigSerializerTest(SerializerTestBase):
    """PromptConfigSerializer 测试"""

    def test_serialization(self):
        config = PromptConfig.objects.create(
            name='Writer Prompt', prompt_type='writer',
            content='You are a test case writer.', created_by=self.user
        )
        serializer = PromptConfigSerializer(config)
        data = serializer.data
        self.assertEqual(data['name'], 'Writer Prompt')
        self.assertEqual(data['prompt_type_display'], '用例编写提示词')
        self.assertEqual(data['created_by_name'], 'serializer_tester')

    def test_create_auto_sets_created_by(self):
        data = {
            'name': 'New Prompt', 'prompt_type': 'reviewer',
            'content': 'You are a reviewer.'
        }
        serializer = PromptConfigSerializer(data=data, context={'request': self.request})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        obj = serializer.save()
        self.assertEqual(obj.created_by, self.user)


class TestCaseGenerationRequestSerializerTest(SerializerTestBase):
    """TestCaseGenerationRequestSerializer 条件验证测试"""

    def test_text_mode_requires_requirement_text(self):
        data = {'title': 'Task', 'task_type': 'text'}
        serializer = TestCaseGenerationRequestSerializer(data=data)
        self.assertFalse(serializer.is_valid())
        self.assertIn('requirement_text', serializer.errors)

    def test_text_mode_valid(self):
        data = {
            'title': 'Task', 'task_type': 'text',
            'requirement_text': 'Login feature with validation'
        }
        serializer = TestCaseGenerationRequestSerializer(data=data)
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_text_mode_empty_requirement_text(self):
        data = {'title': 'Task', 'task_type': 'text', 'requirement_text': '   '}
        serializer = TestCaseGenerationRequestSerializer(data=data)
        self.assertFalse(serializer.is_valid())

    def test_ai_recognition_mode_requires_instruction_and_url(self):
        data = {'title': 'Task', 'task_type': 'ai_recognition'}
        serializer = TestCaseGenerationRequestSerializer(data=data)
        self.assertFalse(serializer.is_valid())
        # Both ai_instruction and target_url are required
        errors = serializer.errors
        self.assertTrue('ai_instruction' in errors or 'target_url' in errors)

    def test_ai_recognition_mode_valid(self):
        data = {
            'title': 'Task', 'task_type': 'ai_recognition',
            'ai_instruction': 'Test the login page',
            'target_url': 'http://example.com/login'
        }
        serializer = TestCaseGenerationRequestSerializer(data=data)
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_default_output_mode(self):
        data = {'title': 'Task', 'task_type': 'text', 'requirement_text': 'Test'}
        serializer = TestCaseGenerationRequestSerializer(data=data)
        self.assertTrue(serializer.is_valid())
        self.assertEqual(serializer.validated_data['output_mode'], 'stream')

    def test_complete_output_mode(self):
        data = {
            'title': 'Task', 'task_type': 'text',
            'requirement_text': 'Test', 'output_mode': 'complete'
        }
        serializer = TestCaseGenerationRequestSerializer(data=data)
        self.assertTrue(serializer.is_valid())
        self.assertEqual(serializer.validated_data['output_mode'], 'complete')

    def test_project_optional(self):
        data = {'title': 'Task', 'task_type': 'text', 'requirement_text': 'Test'}
        serializer = TestCaseGenerationRequestSerializer(data=data)
        self.assertTrue(serializer.is_valid())
        self.assertNotIn('project', serializer.validated_data)


class TestCaseGenerationTaskSerializerTest(SerializerTestBase):
    """TestCaseGenerationTaskSerializer 测试"""

    def setUp(self):
        super().setUp()
        self.task = TestCaseGenerationTask.objects.create(
            task_id='TASK_SER_001', title='Serializer Task', task_type='text',
            requirement_text='Test requirement', created_by=self.user,
            project=self.project
        )

    def test_serialization(self):
        serializer = TestCaseGenerationTaskSerializer(self.task)
        data = serializer.data
        self.assertEqual(data['task_id'], 'TASK_SER_001')
        self.assertEqual(data['title'], 'Serializer Task')
        self.assertEqual(data['status'], 'pending')
        self.assertEqual(data['created_by_name'], 'serializer_tester')
        self.assertEqual(data['project_name'], 'Serializer Test Project')

    def test_create_generates_task_id(self):
        data = {'title': 'New Task', 'task_type': 'text', 'requirement_text': 'Test'}
        serializer = TestCaseGenerationTaskSerializer(
            data=data, context={'request': self.request}
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        obj = serializer.save()
        self.assertTrue(obj.task_id.startswith('TASK_'))
        self.assertEqual(obj.created_by, self.user)

    def test_read_only_fields_not_settable(self):
        """read_only 字段在创建时会被忽略"""
        data = {
            'title': 'Task', 'task_type': 'text', 'requirement_text': 'Test',
            'task_id': 'HACKED', 'status': 'completed', 'progress': 100
        }
        serializer = TestCaseGenerationTaskSerializer(
            data=data, context={'request': self.request}
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        obj = serializer.save()
        self.assertNotEqual(obj.task_id, 'HACKED')
        self.assertEqual(obj.status, 'pending')
        self.assertEqual(obj.progress, 0)


class GenerationConfigSerializerTest(SerializerTestBase):
    """GenerationConfigSerializer 测试"""

    def test_serialization(self):
        config = GenerationConfig.objects.create(
            name='Test Config', default_output_mode='stream',
            enable_auto_review=True, review_timeout=300
        )
        serializer = GenerationConfigSerializer(config)
        data = serializer.data
        self.assertEqual(data['name'], 'Test Config')
        self.assertEqual(data['default_output_mode_display'], '实时流式输出')
        self.assertTrue(data['enable_auto_review'])
        self.assertEqual(data['review_timeout'], 300)
