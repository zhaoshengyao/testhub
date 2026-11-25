# -*- coding: utf-8 -*-
"""
RequirementAnalysis 应用模型测试：覆盖所有 9 个模型的创建、关系、约束和方法。
"""
from django.test import TestCase
from django.contrib.auth import get_user_model
from django.utils import timezone
from django.db import IntegrityError
from apps.projects.models import Project
from apps.requirement_analysis.models import (
    RequirementDocument, RequirementAnalysis, BusinessRequirement,
    GeneratedTestCase, AnalysisTask, AIModelConfig, PromptConfig,
    TestCaseGenerationTask, GenerationConfig, UiSelfHealConfig
)

User = get_user_model()


class RequirementDocumentModelTest(TestCase):
    """RequirementDocument 模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='doc_tester', email='doc@test.com', password='Test@123456'
        )
        self.project = Project.objects.create(name='Doc Test Project', owner=self.user)

    def test_create_with_minimal_fields(self):
        doc = RequirementDocument.objects.create(
            title='Test Doc', document_type='txt',
            uploaded_by=self.user, project=self.project
        )
        self.assertEqual(doc.title, 'Test Doc')
        self.assertEqual(doc.document_type, 'txt')
        self.assertEqual(doc.status, 'uploaded')
        self.assertEqual(doc.uploaded_by, self.user)
        self.assertEqual(doc.project, self.project)

    def test_str_representation(self):
        doc = RequirementDocument.objects.create(
            title='Login Module', document_type='pdf',
            uploaded_by=self.user, project=self.project
        )
        self.assertEqual(str(doc), 'Login Module - 已上传')

    def test_default_status_is_uploaded(self):
        doc = RequirementDocument.objects.create(
            title='Default Status Test', document_type='md',
            uploaded_by=self.user, project=self.project
        )
        self.assertEqual(doc.status, 'uploaded')

    def test_document_type_choices(self):
        valid_types = ['pdf', 'docx', 'txt', 'md']
        for dt in valid_types:
            doc = RequirementDocument(
                title=f'Type {dt}', document_type=dt,
                uploaded_by=self.user, project=self.project
            )
            doc.save()
            self.assertEqual(doc.document_type, dt)

    def test_status_choices(self):
        doc = RequirementDocument.objects.create(
            title='Status Test', document_type='txt',
            uploaded_by=self.user, project=self.project
        )
        for status in ['uploaded', 'analyzing', 'analyzed', 'failed']:
            doc.status = status
            doc.save(update_fields=['status'])
            doc.refresh_from_db()
            self.assertEqual(doc.status, status)

    def test_file_size_nullable(self):
        doc = RequirementDocument.objects.create(
            title='Size Test', document_type='txt',
            uploaded_by=self.user, project=self.project,
            file_size=1024
        )
        self.assertEqual(doc.file_size, 1024)

    def test_extracted_text_default_blank(self):
        doc = RequirementDocument.objects.create(
            title='Extract Test', document_type='txt',
            uploaded_by=self.user, project=self.project
        )
        self.assertEqual(doc.extracted_text, '')

    def test_ordering_by_created_at_desc(self):
        doc1 = RequirementDocument.objects.create(
            title='First', document_type='txt', uploaded_by=self.user, project=self.project
        )
        doc2 = RequirementDocument.objects.create(
            title='Second', document_type='txt', uploaded_by=self.user, project=self.project
        )
        docs = list(RequirementDocument.objects.all())
        self.assertGreaterEqual(docs[0].created_at, docs[1].created_at)


class RequirementAnalysisModelTest(TestCase):
    """RequirementAnalysis 模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='analysis_tester', email='analysis@test.com', password='Test@123456'
        )
        self.project = Project.objects.create(name='Analysis Test Project', owner=self.user)
        self.doc = RequirementDocument.objects.create(
            title='Analysis Doc', document_type='txt',
            uploaded_by=self.user, project=self.project
        )

    def test_one_to_one_with_document(self):
        analysis = RequirementAnalysis.objects.create(
            document=self.doc, analysis_report='Test report', requirements_count=5
        )
        self.assertEqual(analysis.document, self.doc)
        self.assertEqual(self.doc.analysis, analysis)
        self.assertEqual(analysis.requirements_count, 5)

    def test_default_requirements_count(self):
        analysis = RequirementAnalysis.objects.create(document=self.doc)
        self.assertEqual(analysis.requirements_count, 0)

    def test_analysis_time_nullable(self):
        analysis = RequirementAnalysis.objects.create(
            document=self.doc, analysis_time=12.5
        )
        self.assertEqual(analysis.analysis_time, 12.5)

    def test_str_representation(self):
        analysis = RequirementAnalysis.objects.create(document=self.doc)
        self.assertEqual(str(analysis), 'Analysis Doc - 分析报告')


class BusinessRequirementModelTest(TestCase):
    """BusinessRequirement 模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='req_tester', email='req@test.com', password='Test@123456'
        )
        self.project = Project.objects.create(name='Req Test Project', owner=self.user)
        self.doc = RequirementDocument.objects.create(
            title='Req Doc', document_type='txt',
            uploaded_by=self.user, project=self.project
        )
        self.analysis = RequirementAnalysis.objects.create(document=self.doc)

    def test_create_business_requirement(self):
        req = BusinessRequirement.objects.create(
            analysis=self.analysis, requirement_id='REQ-001',
            requirement_name='User Login', requirement_type='functional',
            module='Auth', requirement_level='high',
            description='Login feature', acceptance_criteria='User can login'
        )
        self.assertEqual(req.requirement_id, 'REQ-001')
        self.assertEqual(req.requirement_name, 'User Login')
        self.assertEqual(req.requirement_type, 'functional')
        self.assertEqual(req.module, 'Auth')
        self.assertEqual(req.requirement_level, 'high')
        self.assertEqual(req.reviewer, 'admin')
        self.assertEqual(req.estimated_hours, 8)

    def test_str_representation(self):
        req = BusinessRequirement.objects.create(
            analysis=self.analysis, requirement_id='REQ-002',
            requirement_name='Dashboard', requirement_type='functional',
            module='Home', requirement_level='medium',
            description='Dashboard feature', acceptance_criteria='Show charts'
        )
        self.assertEqual(str(req), 'REQ-002 - Dashboard')

    def test_all_requirement_types(self):
        for rtype in ['functional', 'performance', 'security', 'usability', 'interface', 'other']:
            req = BusinessRequirement.objects.create(
                analysis=self.analysis, requirement_id=f'REQ-{rtype}',
                requirement_name=f'{rtype} test', requirement_type=rtype,
                module='Test', requirement_level='medium',
                description='Desc', acceptance_criteria='Criteria'
            )
            self.assertEqual(req.requirement_type, rtype)

    def test_unique_together_constraint(self):
        BusinessRequirement.objects.create(
            analysis=self.analysis, requirement_id='REQ-DUP',
            requirement_name='First', requirement_type='functional',
            module='Test', requirement_level='high',
            description='Desc', acceptance_criteria='Criteria'
        )
        with self.assertRaises(IntegrityError):
            BusinessRequirement.objects.create(
                analysis=self.analysis, requirement_id='REQ-DUP',
                requirement_name='Second', requirement_type='functional',
                module='Test', requirement_level='high',
                description='Desc', acceptance_criteria='Criteria'
            )

    def test_parent_requirement_self_reference(self):
        parent = BusinessRequirement.objects.create(
            analysis=self.analysis, requirement_id='REQ-PARENT',
            requirement_name='Parent Req', requirement_type='functional',
            module='Test', requirement_level='high',
            description='Desc', acceptance_criteria='Criteria'
        )
        child = BusinessRequirement.objects.create(
            analysis=self.analysis, requirement_id='REQ-CHILD',
            requirement_name='Child Req', requirement_type='functional',
            module='Test', requirement_level='low',
            parent_requirement=parent,
            description='Desc', acceptance_criteria='Criteria'
        )
        self.assertEqual(child.parent_requirement, parent)
        self.assertEqual(child.parent_requirement.requirement_name, 'Parent Req')


class GeneratedTestCaseModelTest(TestCase):
    """GeneratedTestCase 模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='tc_tester', email='tc@test.com', password='Test@123456'
        )
        self.project = Project.objects.create(name='TC Test Project', owner=self.user)
        self.doc = RequirementDocument.objects.create(
            title='TC Doc', document_type='txt',
            uploaded_by=self.user, project=self.project
        )
        self.analysis = RequirementAnalysis.objects.create(document=self.doc)
        self.req = BusinessRequirement.objects.create(
            analysis=self.analysis, requirement_id='REQ-TC-001',
            requirement_name='Test Requirement', requirement_type='functional',
            module='Test', requirement_level='high',
            description='Desc', acceptance_criteria='Criteria'
        )

    def test_create_test_case(self):
        tc = GeneratedTestCase.objects.create(
            requirement=self.req, case_id='TC-001',
            title='Login Success Test', priority='P1',
            precondition='User exists', test_steps='1. Open login\n2. Enter creds',
            expected_result='Login success'
        )
        self.assertEqual(tc.case_id, 'TC-001')
        self.assertEqual(tc.title, 'Login Success Test')
        self.assertEqual(tc.priority, 'P1')
        self.assertEqual(tc.status, 'generated')
        self.assertEqual(tc.generated_by_ai, 'AI-A')

    def test_str_representation(self):
        tc = GeneratedTestCase.objects.create(
            requirement=self.req, case_id='TC-002',
            title='X' * 80, priority='P2',
            precondition='P', test_steps='S', expected_result='E'
        )
        self.assertEqual(len(str(tc)), 59)  # 'TC-002 - ' (9) + 50 X's

    def test_all_priorities(self):
        for p in ['P0', 'P1', 'P2', 'P3']:
            tc = GeneratedTestCase.objects.create(
                requirement=self.req, case_id=f'TC-P{p}',
                title=f'Priority {p}', priority=p,
                precondition='P', test_steps='S', expected_result='E'
            )
            self.assertEqual(tc.priority, p)

    def test_all_statuses(self):
        tc = GeneratedTestCase.objects.create(
            requirement=self.req, case_id='TC-STATUS',
            title='Status Test', priority='P1',
            precondition='P', test_steps='S', expected_result='E'
        )
        for s in ['generated', 'reviewing', 'reviewed', 'approved', 'rejected', 'adopted', 'discarded']:
            tc.status = s
            tc.save(update_fields=['status'])
            tc.refresh_from_db()
            self.assertEqual(tc.status, s)

    def test_unique_together_constraint(self):
        GeneratedTestCase.objects.create(
            requirement=self.req, case_id='TC-DUP',
            title='First', priority='P1',
            precondition='P', test_steps='S', expected_result='E'
        )
        with self.assertRaises(IntegrityError):
            GeneratedTestCase.objects.create(
                requirement=self.req, case_id='TC-DUP',
                title='Second', priority='P1',
                precondition='P', test_steps='S', expected_result='E'
            )

    def test_review_fields(self):
        tc = GeneratedTestCase.objects.create(
            requirement=self.req, case_id='TC-REVIEW',
            title='Review Test', priority='P1',
            precondition='P', test_steps='S', expected_result='E',
            reviewed_by_ai='AI-Reviewer', review_comments='Looks good'
        )
        self.assertEqual(tc.reviewed_by_ai, 'AI-Reviewer')
        self.assertEqual(tc.review_comments, 'Looks good')


class AnalysisTaskModelTest(TestCase):
    """AnalysisTask 模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='task_tester', email='task@test.com', password='Test@123456'
        )
        self.project = Project.objects.create(name='Task Test Project', owner=self.user)
        self.doc = RequirementDocument.objects.create(
            title='Task Doc', document_type='txt',
            uploaded_by=self.user, project=self.project
        )

    def test_create_task(self):
        task = AnalysisTask.objects.create(
            task_id='TASK-001', task_type='requirement_analysis',
            document=self.doc, status='pending', progress=0
        )
        self.assertEqual(task.task_id, 'TASK-001')
        self.assertEqual(task.task_type, 'requirement_analysis')
        self.assertEqual(task.status, 'pending')
        self.assertEqual(task.progress, 0)

    def test_str_representation(self):
        task = AnalysisTask.objects.create(
            task_id='TASK-002', task_type='testcase_generation',
            document=self.doc
        )
        self.assertIn('TASK-002', str(task))
        self.assertIn('测试用例生成', str(task))

    def test_all_task_types(self):
        for ttype in ['requirement_analysis', 'testcase_generation', 'testcase_review']:
            task = AnalysisTask.objects.create(
                task_id=f'TASK-{ttype}', task_type=ttype, document=self.doc
            )
            self.assertEqual(task.task_type, ttype)

    def test_all_statuses(self):
        task = AnalysisTask.objects.create(
            task_id='TASK-STATUS', task_type='requirement_analysis', document=self.doc
        )
        for s in ['pending', 'running', 'completed', 'failed']:
            task.status = s
            task.save(update_fields=['status'])
            task.refresh_from_db()
            self.assertEqual(task.status, s)

    def test_result_json_field(self):
        task = AnalysisTask.objects.create(
            task_id='TASK-JSON', task_type='requirement_analysis',
            document=self.doc, result={'key': 'value', 'count': 10}
        )
        self.assertEqual(task.result['key'], 'value')
        self.assertEqual(task.result['count'], 10)

    def test_timestamps(self):
        now = timezone.now()
        task = AnalysisTask.objects.create(
            task_id='TASK-TIME', task_type='requirement_analysis',
            document=self.doc, started_at=now
        )
        self.assertIsNotNone(task.started_at)


class AIModelConfigModelTest(TestCase):
    """AIModelConfig 模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='ai_tester', email='ai@test.com', password='Test@123456'
        )

    def test_create_config(self):
        config = AIModelConfig.objects.create(
            name='DeepSeek Writer', model_type='deepseek', role='writer',
            api_key='sk-test123', base_url='https://api.deepseek.com',
            model_name='deepseek-chat', created_by=self.user
        )
        self.assertEqual(config.name, 'DeepSeek Writer')
        self.assertEqual(config.model_type, 'deepseek')
        self.assertEqual(config.role, 'writer')
        self.assertTrue(config.is_active)

    def test_str_representation(self):
        config = AIModelConfig.objects.create(
            name='Qwen Reviewer', model_type='qwen', role='reviewer',
            api_key='sk-test', base_url='https://api.qwen.com',
            model_name='qwen-plus', created_by=self.user
        )
        self.assertEqual(str(config), '通义千问 - 测试评审专家')

    def test_get_active_config_class_method(self):
        AIModelConfig.objects.create(
            name='Active Writer', model_type='deepseek', role='writer',
            api_key='sk-active', base_url='https://api.test.com',
            model_name='test-model', created_by=self.user, is_active=True
        )
        AIModelConfig.objects.create(
            name='Inactive Writer', model_type='deepseek', role='writer',
            api_key='sk-inactive', base_url='https://api.test.com',
            model_name='test-model', created_by=self.user, is_active=False
        )
        active = AIModelConfig.get_active_config('deepseek', 'writer')
        self.assertIsNotNone(active)
        self.assertEqual(active.name, 'Active Writer')

    def test_get_active_config_returns_none_when_no_match(self):
        result = AIModelConfig.get_active_config('zhipu', 'writer')
        self.assertIsNone(result)

    def test_all_model_types(self):
        for mtype in ['deepseek', 'qwen', 'siliconflow', 'zhipu', 'other']:
            # 同一 role 只允许一条 is_active=True（部分唯一索引），本测试只校验 model_type
            # 字段可写入，故建为非启用态，避免与唯一约束冲突。
            config = AIModelConfig.objects.create(
                name=f'{mtype} config', model_type=mtype, role='writer',
                base_url='https://api.test.com', model_name='test',
                created_by=self.user, is_active=False
            )
            self.assertEqual(config.model_type, mtype)

    def test_all_roles(self):
        for role in ['writer', 'reviewer', 'browser_use_text']:
            config = AIModelConfig.objects.create(
                name=f'{role} config', model_type='deepseek', role=role,
                base_url='https://api.test.com', model_name='test',
                created_by=self.user
            )
            self.assertEqual(config.role, role)

    def test_default_params(self):
        config = AIModelConfig.objects.create(
            name='Default Config', model_type='deepseek', role='writer',
            base_url='https://api.test.com', model_name='test',
            created_by=self.user
        )
        self.assertEqual(config.max_tokens, 4096)
        self.assertEqual(config.temperature, 0.7)
        self.assertEqual(config.top_p, 0.9)


class PromptConfigModelTest(TestCase):
    """PromptConfig 模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='prompt_tester', email='prompt@test.com', password='Test@123456'
        )

    def test_create_config(self):
        config = PromptConfig.objects.create(
            name='Default Writer Prompt', prompt_type='writer',
            content='You are a test case writer...', created_by=self.user
        )
        self.assertEqual(config.name, 'Default Writer Prompt')
        self.assertEqual(config.prompt_type, 'writer')
        self.assertTrue(config.is_active)

    def test_str_representation(self):
        config = PromptConfig.objects.create(
            name='Reviewer Prompt', prompt_type='reviewer',
            content='You are a reviewer...', created_by=self.user
        )
        self.assertIn('用例评审提示词', str(config))
        self.assertIn('Reviewer Prompt', str(config))

    def test_get_active_config_class_method(self):
        PromptConfig.objects.create(
            name='Active Prompt', prompt_type='writer',
            content='Active content', created_by=self.user, is_active=True
        )
        PromptConfig.objects.create(
            name='Inactive Prompt', prompt_type='writer',
            content='Inactive content', created_by=self.user, is_active=False
        )
        active = PromptConfig.get_active_config('writer')
        self.assertIsNotNone(active)
        self.assertEqual(active.name, 'Active Prompt')

    def test_get_active_config_returns_none(self):
        result = PromptConfig.get_active_config('reviewer')
        self.assertIsNone(result)


class GenerationConfigModelTest(TestCase):
    """GenerationConfig 模型测试"""

    def test_default_values(self):
        config = GenerationConfig.objects.create(name='Default Config')
        self.assertEqual(config.name, 'Default Config')
        self.assertEqual(config.default_output_mode, 'stream')
        self.assertTrue(config.enable_auto_review)
        self.assertEqual(config.review_timeout, 120)
        self.assertTrue(config.is_active)

    def test_str_representation(self):
        config = GenerationConfig.objects.create(name='My Config')
        self.assertEqual(str(config), 'My Config')

    def test_get_active_config_class_method(self):
        GenerationConfig.objects.create(
            name='Active GC', is_active=True
        )
        GenerationConfig.objects.create(
            name='Inactive GC', is_active=False
        )
        active = GenerationConfig.get_active_config()
        self.assertIsNotNone(active)
        self.assertEqual(active.name, 'Active GC')

    def test_output_mode_choices(self):
        config = GenerationConfig.objects.create(
            name='Stream Config', default_output_mode='stream'
        )
        self.assertEqual(config.default_output_mode, 'stream')
        config.default_output_mode = 'complete'
        config.save()
        config.refresh_from_db()
        self.assertEqual(config.default_output_mode, 'complete')

    def test_disable_auto_review(self):
        config = GenerationConfig.objects.create(
            name='No Review', enable_auto_review=False
        )
        self.assertFalse(config.enable_auto_review)


class UiSelfHealConfigModelTest(TestCase):
    """UiSelfHealConfig 模型测试（配置中心「UI 自愈定位配置」单例策略）"""

    def test_default_values(self):
        cfg = UiSelfHealConfig.objects.create(name='默认自愈配置')
        self.assertEqual(cfg.name, '默认自愈配置')
        self.assertTrue(cfg.enable_self_heal)
        self.assertEqual(cfg.max_self_heal_per_case, 3)
        self.assertEqual(cfg.llm_timeout, 120)
        self.assertEqual(cfg.llm_max_retries, 2)
        self.assertEqual(cfg.llm_backoff_base, 1)
        self.assertTrue(cfg.is_active)

    def test_str_representation(self):
        cfg = UiSelfHealConfig.objects.create(name='我的自愈配置')
        self.assertEqual(str(cfg), '我的自愈配置')

    def test_get_active_config_class_method(self):
        UiSelfHealConfig.objects.create(name='Active SH', is_active=True)
        UiSelfHealConfig.objects.create(name='Inactive SH', is_active=False)
        active = UiSelfHealConfig.get_active_config()
        self.assertIsNotNone(active)
        self.assertEqual(active.name, 'Active SH')

    def test_get_effective_returns_active_row(self):
        UiSelfHealConfig.objects.create(
            name='Active SH', is_active=True,
            enable_self_heal=False, max_self_heal_per_case=5,
            llm_timeout=60, llm_max_retries=1, llm_backoff_base=2,
        )
        eff = UiSelfHealConfig.get_effective()
        self.assertIsNotNone(eff)
        self.assertEqual(eff.name, 'Active SH')
        self.assertFalse(eff.enable_self_heal)
        self.assertEqual(eff.max_self_heal_per_case, 5)
        self.assertEqual(eff.llm_timeout, 60)
        self.assertEqual(eff.llm_max_retries, 1)
        self.assertEqual(eff.llm_backoff_base, 2)

    def test_get_effective_returns_in_memory_default_when_no_rows(self):
        # 清空后无配置行 → 返回内存默认（不落库、字段含合理默认值）
        UiSelfHealConfig.objects.all().delete()
        eff = UiSelfHealConfig.get_effective()
        self.assertIsNotNone(eff)
        self.assertIsNone(eff.id)  # 内存对象，未写入 DB
        self.assertTrue(eff.enable_self_heal)
        self.assertEqual(eff.max_self_heal_per_case, 3)
        self.assertEqual(eff.llm_timeout, 120)
        self.assertEqual(eff.llm_max_retries, 2)
        self.assertEqual(eff.llm_backoff_base, 1)
        # 断言未产生副作用：数据库仍无行
        self.assertEqual(UiSelfHealConfig.objects.count(), 0)


class TestCaseGenerationTaskModelTest(TestCase):
    """TestCaseGenerationTask 模型测试"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='gen_tester', email='gen@test.com', password='Test@123456'
        )
        self.project = Project.objects.create(name='Gen Test Project', owner=self.user)

    def test_create_task(self):
        task = TestCaseGenerationTask.objects.create(
            task_id='TASK_GEN_001', title='Generate Login Tests',
            task_type='text', requirement_text='Login feature',
            created_by=self.user, project=self.project
        )
        self.assertEqual(task.task_id, 'TASK_GEN_001')
        self.assertEqual(task.title, 'Generate Login Tests')
        self.assertEqual(task.task_type, 'text')
        self.assertEqual(task.status, 'pending')
        self.assertEqual(task.progress, 0)
        self.assertEqual(task.output_mode, 'stream')

    def test_str_representation(self):
        task = TestCaseGenerationTask.objects.create(
            task_id='TASK_GEN_002', title='API Tests',
            task_type='text', requirement_text='API feature',
            created_by=self.user, project=self.project
        )
        self.assertIn('API Tests', str(task))

    def test_all_statuses(self):
        task = TestCaseGenerationTask.objects.create(
            task_id='TASK_STAT', title='Status Test', task_type='text',
            requirement_text='Test', created_by=self.user
        )
        for s in ['pending', 'generating', 'reviewing', 'revising', 'completed', 'failed', 'cancelled']:
            task.status = s
            task.save(update_fields=['status'])
            task.refresh_from_db()
            self.assertEqual(task.status, s)

    def test_task_type_choices(self):
        for ttype in ['text', 'ai_recognition']:
            task = TestCaseGenerationTask.objects.create(
                task_id=f'TASK_{ttype}', title=f'{ttype} task',
                task_type=ttype, requirement_text='Test',
                created_by=self.user
            )
            self.assertEqual(task.task_type, ttype)

    def test_output_mode_choices(self):
        for mode in ['stream', 'complete']:
            task = TestCaseGenerationTask.objects.create(
                task_id=f'TASK_{mode}', title=f'{mode} task',
                task_type='text', requirement_text='Test',
                created_by=self.user, output_mode=mode
            )
            self.assertEqual(task.output_mode, mode)

    def test_ai_model_config_relations(self):
        writer = AIModelConfig.objects.create(
            name='Writer Model', model_type='deepseek', role='writer',
            base_url='https://api.test.com', model_name='test', created_by=self.user
        )
        reviewer = AIModelConfig.objects.create(
            name='Reviewer Model', model_type='qwen', role='reviewer',
            base_url='https://api.test.com', model_name='test', created_by=self.user
        )
        task = TestCaseGenerationTask.objects.create(
            task_id='TASK_REL', title='Relation Test', task_type='text',
            requirement_text='Test', created_by=self.user,
            writer_model_config=writer, reviewer_model_config=reviewer
        )
        self.assertEqual(task.writer_model_config, writer)
        self.assertEqual(task.reviewer_model_config, reviewer)

    def test_prompt_config_relations(self):
        writer_p = PromptConfig.objects.create(
            name='Writer Prompt', prompt_type='writer',
            content='Write test cases', created_by=self.user
        )
        reviewer_p = PromptConfig.objects.create(
            name='Reviewer Prompt', prompt_type='reviewer',
            content='Review test cases', created_by=self.user
        )
        task = TestCaseGenerationTask.objects.create(
            task_id='TASK_PROMPT', title='Prompt Test', task_type='text',
            requirement_text='Test', created_by=self.user,
            writer_prompt_config=writer_p, reviewer_prompt_config=reviewer_p
        )
        self.assertEqual(task.writer_prompt_config, writer_p)
        self.assertEqual(task.reviewer_prompt_config, reviewer_p)

    def test_generated_test_cases_field(self):
        task = TestCaseGenerationTask.objects.create(
            task_id='TASK_CONTENT', title='Content Test', task_type='text',
            requirement_text='Test', created_by=self.user,
            generated_test_cases='TC-001: Login test\nTC-002: Logout test'
        )
        self.assertIn('TC-001', task.generated_test_cases)

    def test_review_feedback_field(self):
        task = TestCaseGenerationTask.objects.create(
            task_id='TASK_FEED', title='Feedback Test', task_type='text',
            requirement_text='Test', created_by=self.user,
            review_feedback='Good quality, need more edge cases'
        )
        self.assertIn('Good quality', task.review_feedback)

    def test_is_saved_default(self):
        task = TestCaseGenerationTask.objects.create(
            task_id='TASK_SAVED', title='Saved Test', task_type='text',
            requirement_text='Test', created_by=self.user
        )
        self.assertFalse(task.is_saved_to_records)
