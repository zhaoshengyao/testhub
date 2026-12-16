import asyncio
import logging
import re
import os  # Added import
import json
import io
import zipfile
from urllib.parse import quote  # M1: 中文文件名 RFC 5987 编码
from .case_parser import parse_test_cases_content, parse_table_format, parse_text_format, extract_field_value, map_priority, split_steps_text
import time
from rest_framework import viewsets, status
from django.conf import settings  # Added import
from rest_framework.decorators import action, permission_classes
from rest_framework.response import Response
from rest_framework.renderers import BaseRenderer
from rest_framework.permissions import AllowAny, IsAuthenticated
from apps.assistant.views_config import IsAdminForWrite


class PassThroughRenderer(BaseRenderer):
    """直接透传StreamingHttpResponse，不进行任何渲染处理"""
    media_type = 'text/event-stream'
    format = 'event-stream'
    render_level = 0

    def render(self, data, accepted_media_type=None, renderer_context=None):
        # 直接返回data，不做任何处理
        return data


from rest_framework.parsers import MultiPartParser, FormParser
from django.http import JsonResponse, StreamingHttpResponse, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
from django.utils import timezone
from asgiref.sync import sync_to_async
from django.db import models

from .models import (
    RequirementDocument, RequirementAnalysis, BusinessRequirement,
    GeneratedTestCase, AnalysisTask, AIModelConfig, PromptConfig, TestCaseGenerationTask,
    GenerationConfig, AIModelService, UiSelfHealConfig
)
from .serializers import (
    RequirementDocumentSerializer, RequirementAnalysisSerializer,
    BusinessRequirementSerializer, GeneratedTestCaseSerializer,
    AnalysisTaskSerializer, DocumentUploadSerializer,
    TestCaseGenerationRequestSerializer, TestCaseReviewRequestSerializer,
    AIModelConfigSerializer, PromptConfigSerializer, TestCaseGenerationTaskSerializer,
    GenerationConfigSerializer, UiSelfHealConfigSerializer
)
from .services import RequirementAnalysisService, DocumentProcessor

logger = logging.getLogger(__name__)


class RequirementDocumentViewSet(viewsets.ModelViewSet):
    """需求文档视图集"""
    queryset = RequirementDocument.objects.all()
    serializer_class = RequirementDocumentSerializer
    parser_classes = [MultiPartParser, FormParser]

    def get_queryset(self):
        # 对象级鉴权：仅上传者或所属项目成员可访问；管理员可见全部
        user = self.request.user
        if user.is_staff or user.is_superuser:
            return RequirementDocument.objects.all()
        return RequirementDocument.objects.filter(
            models.Q(uploaded_by=user)
            | models.Q(project__owner=user)
            | models.Q(project__members=user)
        ).distinct()

    def get_serializer_class(self):
        if self.action == 'create':
            return DocumentUploadSerializer
        return RequirementDocumentSerializer

    @action(detail=True, methods=['post'])
    def analyze(self, request, pk=None):
        """分析需求文档"""
        document = self.get_object()

        if document.status == 'analyzing':
            return Response(
                {'error': '文档正在分析中，请稍后再试'},
                status=status.HTTP_400_BAD_REQUEST
            )

        if document.status == 'analyzed':
            return Response(
                {'message': '文档已经分析过了', 'analysis_id': document.analysis.id},
                status=status.HTTP_200_OK
            )

        try:
            # 更新状态为分析中
            document.status = 'analyzing'
            document.save()

            # 异步执行分析
            def run_analysis():
                try:
                    # 简化版同步分析
                    # 提取文档文本
                    if not document.extracted_text:
                        document.extracted_text = DocumentProcessor.extract_text(document)
                        document.save()

                    # 创建模拟分析结果
                    analysis_result = {
                        'analysis_report': f'对文档"{document.title}"的需求分析已完成。\n\n文档内容：{document.extracted_text[:200]}...\n\n识别到若干功能性需求。',
                        'requirements_count': 2,
                        'requirements': [
                            {
                                'requirement_id': 'REQ001',
                                'requirement_name': '基础功能需求',
                                'requirement_type': 'functional',
                                'module': '核心模块',
                                'requirement_level': 'high',
                                'estimated_hours': 8,
                                'description': '基于文档内容识别的功能需求',
                                'acceptance_criteria': '功能正常运行，满足用户需求'
                            },
                            {
                                'requirement_id': 'REQ002',
                                'requirement_name': '用户交互需求',
                                'requirement_type': 'usability',
                                'module': '前端模块',
                                'requirement_level': 'medium',
                                'estimated_hours': 6,
                                'description': '用户界面和交互相关需求',
                                'acceptance_criteria': '界面友好，操作简单'
                            }
                        ]
                    }

                    # 创建分析记录
                    analysis = RequirementAnalysis.objects.create(
                        document=document,
                        analysis_report=analysis_result['analysis_report'],
                        requirements_count=analysis_result['requirements_count'],
                        analysis_time=2.5
                    )

                    # 保存需求数据
                    for req_data in analysis_result['requirements']:
                        BusinessRequirement.objects.create(
                            analysis=analysis,
                            **req_data
                        )

                    # 更新文档状态
                    document.status = 'analyzed'
                    document.save()

                    return analysis

                except Exception as e:
                    logger.error(f"分析失败: {e}")
                    document.status = 'failed'
                    document.save()
                    raise e

            analysis = run_analysis()

            return Response({
                'message': '分析完成',
                'analysis_id': analysis.id,
                'requirements_count': analysis.requirements_count
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"分析文档时出错: {e}")
            return Response(
                {'error': f'分析失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['get'])
    def extract_text(self, request, pk=None):
        """提取文档文本"""
        document = self.get_object()

        try:
            if not document.extracted_text:
                text = DocumentProcessor.extract_text(document)
                # DocumentProcessor 现在会自动保存 extracted_text, parse_method 等

            return Response({
                'extracted_text': document.extracted_text,
                'text_length': len(document.extracted_text),
                'parse_method': document.parse_method,
                'ocr_used': document.ocr_used,
                'page_count': document.page_count,
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"提取文本时出错: {e}")
            return Response(
                {'error': f'提取文本失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=False, methods=['get'])
    def parser_status(self, request):
        """获取文档解析引擎状态"""
        from .document_parser import DocumentParserEngine
        status_info = DocumentParserEngine.get_engine_status()
        return Response(status_info)

    @action(detail=False, methods=['get'])
    def supported_formats(self, request):
        """获取支持的文件格式列表"""
        from .document_parser import DocumentParserEngine
        formats = DocumentParserEngine.get_supported_formats()
        return Response(formats)


class RequirementAnalysisViewSet(viewsets.ReadOnlyModelViewSet):
    """需求分析视图集"""
    queryset = RequirementAnalysis.objects.all()
    serializer_class = RequirementAnalysisSerializer

    def get_queryset(self):
        # 对象级鉴权：随所属文档的归属（上传者/项目成员）过滤；管理员可见全部
        user = self.request.user
        if user.is_staff or user.is_superuser:
            return RequirementAnalysis.objects.all()
        return RequirementAnalysis.objects.filter(
            models.Q(document__uploaded_by=user)
            | models.Q(document__project__owner=user)
            | models.Q(document__project__members=user)
        ).distinct()

    @action(detail=True, methods=['get'])
    def requirements(self, request, pk=None):
        """获取分析的需求列表"""
        analysis = self.get_object()
        requirements = analysis.requirements.all()
        serializer = BusinessRequirementSerializer(requirements, many=True)
        return Response(serializer.data)


class BusinessRequirementViewSet(viewsets.ReadOnlyModelViewSet):
    """业务需求视图集"""
    queryset = BusinessRequirement.objects.all()
    serializer_class = BusinessRequirementSerializer

    def get_queryset(self):
        # 对象级鉴权：仅所属文档上传者或项目成员可见；管理员可见全部
        if self.request.user.is_staff or self.request.user.is_superuser:
            base = BusinessRequirement.objects.all()
        else:
            base = BusinessRequirement.objects.filter(
                models.Q(analysis__document__uploaded_by=self.request.user)
                | models.Q(analysis__document__project__owner=self.request.user)
                | models.Q(analysis__document__project__members=self.request.user)
            ).distinct()
        queryset = base
        analysis_id = self.request.query_params.get('analysis_id')
        if analysis_id:
            queryset = queryset.filter(analysis_id=analysis_id)
        return queryset

    @classmethod
    def _generate_test_case_content(cls, requirement, case_number, test_level):
        """根据需求类型和序号生成不同的测试用例内容"""

        # 基础测试场景模板
        test_scenarios = {
            1: {
                'type': '正常路径测试',
                'focus': '基本功能验证',
                'steps_template': [
                    "准备测试环境和数据",
                    "执行正常业务流程",
                    "验证功能执行结果",
                    "检查系统状态"
                ]
            },
            2: {
                'type': '异常路径测试',
                'focus': '异常情况处理',
                'steps_template': [
                    "准备异常测试数据",
                    "触发异常业务场景",
                    "验证异常处理机制",
                    "确认系统状态正常"
                ]
            },
            3: {
                'type': '边界值测试',
                'focus': '边界条件验证',
                'steps_template': [
                    "设置边界值测试条件",
                    "执行边界值操作",
                    "验证边界值处理",
                    "检查结果准确性"
                ]
            },
            4: {
                'type': '性能测试',
                'focus': '性能指标验证',
                'steps_template': [
                    "配置性能测试环境",
                    "执行性能测试操作",
                    "监控性能指标",
                    "验证性能要求"
                ]
            },
            5: {
                'type': '安全测试',
                'focus': '安全机制验证',
                'steps_template': [
                    "设置安全测试环境",
                    "执行安全相关操作",
                    "验证安全控制机制",
                    "确认安全合规性"
                ]
            }
        }

        # 循环使用测试场景
        scenario_key = ((case_number - 1) % 5) + 1
        scenario = test_scenarios[scenario_key]

        # 根据需求名称生成具体内容
        req_name = requirement.requirement_name
        req_module = requirement.module
        req_type = requirement.requirement_type

        # 生成标题
        title = f"{req_name} - {scenario['type']}用例"

        # 生成前置条件
        if "登录" in req_name:
            precondition = f"1. 系统正常运行\n2. 测试用户账号已准备\n3. {req_module}模块可访问"
        elif "数据" in req_name:
            precondition = f"1. 系统正常运行\n2. 数据库连接正常\n3. 测试数据已准备\n4. {req_module}模块可访问"
        elif "支付" in req_name:
            precondition = f"1. 系统正常运行\n2. 支付接口连接正常\n3. 测试账户余额充足\n4. {req_module}模块可访问"
        else:
            precondition = f"1. 系统正常运行\n2. 用户已登录系统\n3. {req_module}模块可访问\n4. 相关权限已配置"

        # 生成测试步骤
        steps = []
        for i, step_template in enumerate(scenario['steps_template'], 1):
            if "登录" in req_name:
                if i == 1:
                    steps.append(f"{i}. 打开登录页面，准备测试用户凭证")
                elif i == 2:
                    if scenario_key == 1:
                        steps.append(f"{i}. 输入正确的用户名和密码，点击登录")
                    elif scenario_key == 2:
                        steps.append(f"{i}. 输入错误的用户名或密码，点击登录")
                    else:
                        steps.append(f"{i}. 执行{scenario['focus']}相关的登录操作")
                elif i == 3:
                    steps.append(f"{i}. 验证登录结果和页面跳转")
                else:
                    steps.append(f"{i}. 检查用户登录状态和系统响应")
            elif "数据" in req_name:
                if i == 1:
                    steps.append(f"{i}. 进入{req_module}，准备数据操作")
                elif i == 2:
                    if scenario_key == 1:
                        steps.append(f"{i}. 执行正常的数据录入/查询操作")
                    elif scenario_key == 2:
                        steps.append(f"{i}. 执行异常数据操作（如格式错误、超长数据等）")
                    else:
                        steps.append(f"{i}. 执行{scenario['focus']}相关的数据操作")
                elif i == 3:
                    steps.append(f"{i}. 验证数据操作结果和完整性")
                else:
                    steps.append(f"{i}. 检查数据状态和系统响应")
            else:
                steps.append(f"{i}. {step_template}（针对{req_name}）")

        test_steps = "\n".join(steps)

        # 生成预期结果
        if scenario_key == 1:  # 正常路径
            expected_result = f"{req_name}功能正常执行，满足业务需求，系统响应正确"
        elif scenario_key == 2:  # 异常路径
            expected_result = f"系统正确处理异常情况，给出适当提示，{req_name}功能保持稳定"
        elif scenario_key == 3:  # 边界值
            expected_result = f"{req_name}在边界条件下正常工作，数据处理准确，无异常错误"
        elif scenario_key == 4:  # 性能测试
            expected_result = f"{req_name}性能满足要求，响应时间在可接受范围内，系统稳定运行"
        else:  # 安全测试
            expected_result = f"{req_name}安全机制有效，权限控制正常，敏感信息得到保护"

        return {
            'title': title,
            'precondition': precondition,
            'test_steps': test_steps,
            'expected_result': expected_result
        }

    @action(detail=False, methods=['post'])
    def generate_test_cases(self, request):
        """为选中的需求生成测试用例"""
        serializer = TestCaseGenerationRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        try:
            requirement_ids = serializer.validated_data['requirement_ids']
            test_level = serializer.validated_data['test_level']
            test_priority = serializer.validated_data['test_priority']
            test_case_count = serializer.validated_data['test_case_count']

            # 生成唯一case_id的辅助函数
            def generate_unique_case_id(requirement, base_index):
                """生成唯一的测试用例ID"""
                base_case_id = f"TC{requirement.requirement_id}_{base_index:03d}"
                case_id = base_case_id
                counter = 1

                # 检查是否已存在，如果存在则添加后缀
                while GeneratedTestCase.objects.filter(requirement=requirement, case_id=case_id).exists():
                    case_id = f"{base_case_id}_{counter}"
                    counter += 1

                return case_id

            # 同步生成测试用例
            def run_generation():
                try:
                    # 获取需求数据
                    requirements = BusinessRequirement.objects.filter(id__in=requirement_ids)
                    generated_test_cases = []

                    for requirement in requirements:
                        # 获取该需求现有测试用例的数量，作为起始索引
                        existing_count = GeneratedTestCase.objects.filter(requirement=requirement).count()

                        for i in range(test_case_count):
                            # 生成唯一的case_id
                            case_id = generate_unique_case_id(requirement, existing_count + i + 1)

                            # 根据需求类型和序号生成不同的测试用例内容
                            test_case_content = BusinessRequirementViewSet._generate_test_case_content(requirement,
                                                                                                       i + 1,
                                                                                                       test_level)

                            # 创建测试用例
                            test_case = GeneratedTestCase.objects.create(
                                requirement=requirement,
                                case_id=case_id,
                                title=test_case_content['title'],
                                priority=test_priority,
                                precondition=test_case_content['precondition'],
                                test_steps=test_case_content['test_steps'],
                                expected_result=test_case_content['expected_result'],
                                status='generated',
                                generated_by_ai='AI-Generator-v1.0'
                            )
                            generated_test_cases.append(test_case)

                    return generated_test_cases

                except Exception as e:
                    logger.error(f"生成测试用例失败: {e}")
                    raise e

            test_cases = run_generation()

            # 序列化返回结果
            test_case_serializer = GeneratedTestCaseSerializer(test_cases, many=True)

            return Response({
                'message': f'成功生成{len(test_cases)}个测试用例',
                'test_cases': test_case_serializer.data
            }, status=status.HTTP_201_CREATED)

        except Exception as e:
            logger.error(f"生成测试用例时出错: {e}")
            return Response(
                {'error': f'生成测试用例失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


from rest_framework.pagination import PageNumberPagination


class GeneratedTestCasePagination(PageNumberPagination):
    """生成测试用例分页器"""
    page_size = 10
    page_size_query_param = 'page_size'
    max_page_size = 100


class TestCaseGenerationTaskPagination(PageNumberPagination):
    """测试用例生成任务分页器"""
    page_size = 10
    page_size_query_param = 'page_size'
    max_page_size = 100


class GeneratedTestCaseViewSet(viewsets.ModelViewSet):
    """生成的测试用例视图集"""
    queryset = GeneratedTestCase.objects.all()
    serializer_class = GeneratedTestCaseSerializer
    pagination_class = GeneratedTestCasePagination
    http_method_names = ['get', 'patch']  # 只允许GET和PATCH方法

    def get_queryset(self):
        # 对象级鉴权：仅所属文档上传者或项目成员可见；管理员可见全部
        if self.request.user.is_staff or self.request.user.is_superuser:
            base = GeneratedTestCase.objects.all()
        else:
            base = GeneratedTestCase.objects.filter(
                models.Q(requirement__analysis__document__uploaded_by=self.request.user)
                | models.Q(requirement__analysis__document__project__owner=self.request.user)
                | models.Q(requirement__analysis__document__project__members=self.request.user)
            ).distinct()
        queryset = base

        # 按需求ID过滤
        requirement_id = self.request.query_params.get('requirement_id')
        if requirement_id:
            queryset = queryset.filter(requirement_id=requirement_id)

        # 按状态过滤
        status_param = self.request.query_params.get('status')
        if status_param:
            queryset = queryset.filter(status=status_param)

        # 按优先级过滤
        priority_param = self.request.query_params.get('priority')
        if priority_param:
            queryset = queryset.filter(priority=priority_param)

        return queryset

    @action(detail=False, methods=['post'])
    def review_test_cases(self, request):
        """评审测试用例"""
        serializer = TestCaseReviewRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        try:
            test_case_ids = serializer.validated_data['test_case_ids']
            review_criteria = serializer.validated_data['review_criteria']

            # 同步执行评审
            def run_review():
                try:
                    # 获取测试用例（受对象级鉴权约束，仅可操作自己可见的用例）
                    test_cases = self.get_queryset().filter(id__in=test_case_ids)

                    passed_count = 0
                    reviewed_cases = []

                    for test_case in test_cases:
                        # 模拟评审逻辑
                        is_passed = len(test_case.title) > 10 and len(test_case.test_steps) > 20

                        if is_passed:
                            passed_count += 1
                            test_case.status = 'approved'
                            test_case.review_comments = '测试用例设计合理，满足评审标准'
                        else:
                            test_case.status = 'rejected'
                            test_case.review_comments = '测试用例需要完善，请补充详细的测试步骤'

                        test_case.reviewed_by_ai = 'AI-Reviewer-v1.0'
                        test_case.save()

                        reviewed_cases.append({
                            'id': test_case.id,
                            'case_id': test_case.case_id,
                            'title': test_case.title,
                            'status': test_case.status,
                            'review_comments': test_case.review_comments
                        })

                    total_count = len(test_cases)
                    pass_rate = (passed_count / total_count * 100) if total_count > 0 else 0

                    return {
                        'total_count': total_count,
                        'passed_count': passed_count,
                        'pass_rate': pass_rate,
                        'reviewed_cases': reviewed_cases
                    }

                except Exception as e:
                    logger.error(f"评审测试用例失败: {e}")
                    raise e

            review_result = run_review()

            return Response({
                'message': f'评审完成，通过率: {review_result["pass_rate"]:.2f}%',
                'review_result': review_result
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"评审测试用例时出错: {e}")
            return Response(
                {'error': f'评审失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class AnalysisTaskViewSet(viewsets.ReadOnlyModelViewSet):
    """分析任务视图集"""
    queryset = AnalysisTask.objects.all()
    serializer_class = AnalysisTaskSerializer

    def get_queryset(self):
        # 对象级鉴权：仅所属文档上传者或项目成员可见；管理员可见全部
        if self.request.user.is_staff or self.request.user.is_superuser:
            base = AnalysisTask.objects.all()
        else:
            base = AnalysisTask.objects.filter(
                models.Q(document__uploaded_by=self.request.user)
                | models.Q(document__project__owner=self.request.user)
                | models.Q(document__project__members=self.request.user)
            ).distinct()
        queryset = base
        document_id = self.request.query_params.get('document_id')
        if document_id:
            queryset = queryset.filter(document_id=document_id)
        return queryset

    @action(detail=True, methods=['get'])
    def progress(self, request, pk=None):
        """获取任务进度"""
        task = self.get_object()
        return Response({
            'task_id': task.task_id,
            'status': task.status,
            'progress': task.progress,
            'error_message': task.error_message
        })


from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from django.views.decorators.csrf import csrf_exempt


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def upload_and_analyze(request):
    """上传文档并立即开始分析"""
    try:
        # 创建文档
        serializer = DocumentUploadSerializer(data=request.data, context={'request': request})
        if not serializer.is_valid():
            return Response({'error': serializer.errors}, status=status.HTTP_400_BAD_REQUEST)

        document = serializer.save()

        # 立即开始分析
        document.status = 'analyzing'
        document.save()

        def run_analysis():
            try:
                # 简化版同步分析
                # 提取文档文本
                if not document.extracted_text:
                    document.extracted_text = DocumentProcessor.extract_text(document)
                    document.save()

                # 创建模拟分析结果
                analysis_result = {
                    'analysis_report': f'对文档"{document.title}"的需求分析已完成。\n\n文档内容：{document.extracted_text[:200]}...\n\n识别到若干功能性需求。',
                    'requirements_count': 2,
                    'requirements': [
                        {
                            'requirement_id': 'REQ001',
                            'requirement_name': '基础功能需求',
                            'requirement_type': 'functional',
                            'module': '核心模块',
                            'requirement_level': 'high',
                            'estimated_hours': 8,
                            'description': '基于文档内容识别的功能需求',
                            'acceptance_criteria': '功能正常运行，满足用户需求'
                        },
                        {
                            'requirement_id': 'REQ002',
                            'requirement_name': '用户交互需求',
                            'requirement_type': 'usability',
                            'module': '前端模块',
                            'requirement_level': 'medium',
                            'estimated_hours': 6,
                            'description': '用户界面和交互相关需求',
                            'acceptance_criteria': '界面友好，操作简单'
                        }
                    ]
                }

                # 创建分析记录
                analysis = RequirementAnalysis.objects.create(
                    document=document,
                    analysis_report=analysis_result['analysis_report'],
                    requirements_count=analysis_result['requirements_count'],
                    analysis_time=2.5
                )

                # 保存需求数据
                for req_data in analysis_result['requirements']:
                    BusinessRequirement.objects.create(
                        analysis=analysis,
                        **req_data
                    )

                # 更新文档状态
                document.status = 'analyzed'
                document.save()

                return analysis

            except Exception as e:
                logger.error(f"分析失败: {e}")
                document.status = 'failed'
                document.save()
                raise e

        analysis = run_analysis()

        return Response({
            'message': '上传并分析完成',
            'document_id': document.id,
            'analysis_id': analysis.id,
            'requirements_count': analysis.requirements_count
        })

    except Exception as e:
        logger.error(f"上传并分析失败: {e}")
        return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def analyze_text(request):
    """分析手动输入的需求文本"""
    try:
        title = request.data.get('title')
        description = request.data.get('description')
        project_id = request.data.get('project')

        if not title or not description:
            return Response({'error': '需求标题和描述不能为空'}, status=status.HTTP_400_BAD_REQUEST)

        # 创建一个虚拟的需求文档记录
        document = RequirementDocument.objects.create(
            title=title,
            file=None,  # 手动输入没有文件
            document_type='txt',
            status='analyzing',
            uploaded_by=request.user,
            project_id=project_id if project_id else None,
            extracted_text=description
        )

        # 立即开始分析
        def run_analysis():
            try:
                # 使用新的先进分析系统
                import asyncio
                from .services import AIService

                logger.info(f"开始使用先进分析器分析需求: {title}")

                # 调用先进的需求分析
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)

                try:
                    analysis_result = loop.run_until_complete(
                        AIService.analyze_requirements(description, title)
                    )
                    logger.info(f"先进分析完成，识别需求: {analysis_result.get('requirements_count', 0)}个")
                finally:
                    loop.close()

                # 创建分析记录
                analysis = RequirementAnalysis.objects.create(
                    document=document,
                    analysis_report=analysis_result['analysis_report'],
                    requirements_count=analysis_result['requirements_count'],
                    analysis_time=analysis_result.get('analysis_time', 2.0)
                )

                # 保存需求数据
                for req_data in analysis_result['requirements']:
                    BusinessRequirement.objects.create(
                        analysis=analysis,
                        **req_data
                    )

                # 更新文档状态
                document.status = 'analyzed'
                document.save()

                return analysis

            except Exception as e:
                logger.error(f"先进分析失败: {e}，使用备用分析")
                # fallback到简单分析
                analysis_result = {
                    'analysis_report': f'对需求"{title}"的分析已完成。\n\n需求描述：{description[:200]}...\n\n基于描述内容识别到若干功能性需求。',
                    'requirements_count': 2,
                    'requirements': [
                        {
                            'requirement_id': 'REQ001',
                            'requirement_name': title + ' - 核心功能',
                            'requirement_type': 'functional',
                            'module': '核心模块',
                            'requirement_level': 'high',
                            'estimated_hours': 8,
                            'description': description[:100] + '...',
                            'acceptance_criteria': '功能正常运行，满足用户需求'
                        },
                        {
                            'requirement_id': 'REQ002',
                            'requirement_name': title + ' - 交互功能',
                            'requirement_type': 'usability',
                            'module': '前端模块',
                            'requirement_level': 'medium',
                            'estimated_hours': 6,
                            'description': '用户界面和交互相关需求',
                            'acceptance_criteria': '界面友好，操作简单'
                        }
                    ]
                }

                # 创建分析记录
                analysis = RequirementAnalysis.objects.create(
                    document=document,
                    analysis_report=analysis_result['analysis_report'],
                    requirements_count=analysis_result['requirements_count'],
                    analysis_time=1.5
                )

                # 保存需求数据
                for req_data in analysis_result['requirements']:
                    BusinessRequirement.objects.create(
                        analysis=analysis,
                        **req_data
                    )

                # 更新文档状态
                document.status = 'analyzed'
                document.save()

                return analysis

            except Exception as e:
                logger.error(f"分析失败: {e}")
                document.status = 'failed'
                document.save()
                raise e

        analysis = run_analysis()

        return Response({
            'message': '文本分析完成',
            'document_id': document.id,
            'analysis_id': analysis.id,
            'requirements_count': analysis.requirements_count
        })

    except Exception as e:
        logger.error(f"文本分析失败: {e}")
        return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class AIModelConfigViewSet(viewsets.ModelViewSet):
    """AI模型配置视图集"""
    queryset = AIModelConfig.objects.all()
    serializer_class = AIModelConfigSerializer
    permission_classes = [IsAdminForWrite]

    def get_queryset(self):
        queryset = super().get_queryset()

        # 对象级鉴权：仅创建者或所属平台（管理员创建）可见；管理员可见全部
        # 防止普通用户越权读/改他人配置，或把自己的配置设为平台全局激活造成出网劫持
        user = self.request.user
        if not (user.is_staff or user.is_superuser):
            queryset = queryset.filter(
                models.Q(created_by=user) | models.Q(created_by__is_staff=True)
            )

        # 按模型类型过滤
        model_type = self.request.query_params.get('model_type')
        if model_type:
            queryset = queryset.filter(model_type=model_type)

        # 按角色过滤
        role = self.request.query_params.get('role')
        if role:
            queryset = queryset.filter(role=role)
        else:
            # 如果没有指定角色，默认排除 AI智能模式专用模型
            queryset = queryset.exclude(role__in=['browser_use_text', 'browser_use_vision'])

        # 按是否启用过滤
        is_active = self.request.query_params.get('is_active')
        if is_active is not None:
            queryset = queryset.filter(is_active=is_active.lower() == 'true')

        return queryset.order_by('-created_at')

    @action(detail=True, methods=['post'])
    def test_connection(self, request, pk=None):
        """测试模型连接"""
        try:
            config = self.get_object()

            logger.info(f"=== 开始测试模型连接 ===")
            logger.info(f"模型类型: {config.model_type}")
            logger.info(f"模型名称: {config.model_name}")
            logger.info(f"API URL: {config.base_url}")
            # 注意：api_key 为加密字段，读取即解密明文，严禁写入日志
            logger.info(f"API Key长度: {len(config.api_key) if config.api_key else 0}")

            # 准备测试消息
            test_messages = [
                {"role": "system", "content": "你是一个AI助手"},
                {"role": "user", "content": "请回复'连接成功'"}
            ]

            # 异步测试连接 - 统一使用OpenAI兼容API
            def test_api_connection():
                try:
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)

                    try:
                        logger.info("开始调用API...")
                        # 设置60秒超时，统一使用OpenAI兼容API
                        result = loop.run_until_complete(
                            asyncio.wait_for(
                                AIModelService.call_openai_compatible_api(config, test_messages),
                                timeout=60.0
                            )
                        )

                        logger.info(f"API调用成功: {result}")
                        return {
                            'success': True,
                            'message': '连接测试成功',
                            'response': result.get('choices', [{}])[0].get('message', {}).get('content', '')
                        }
                    except asyncio.TimeoutError:
                        logger.error(f"API连接测试超时 (60秒), URL: {config.base_url}, Model: {config.model_name}")
                        return {
                            'success': False,
                            'message': '连接测试超时: 请检查网络连接或API地址是否正确'
                        }
                    finally:
                        try:
                            loop.run_until_complete(loop.shutdown_asyncgens())
                        except Exception as e:
                            logger.warning("asyncgen 关闭异常: %s", e, exc_info=True)
                        finally:
                            loop.close()

                except Exception as e:
                    logger.error(f"API连接测试异常: {repr(e)}, URL: {config.base_url}, Model: {config.model_name}")
                    import traceback
                    logger.error(f"详细错误堆栈:\n{traceback.format_exc()}")
                    return {
                        'success': False,
                        'message': f'连接测试失败: {str(e)}'
                    }

            result = test_api_connection()

            if result['success']:
                return Response(result, status=status.HTTP_200_OK)
            else:
                return Response(result, status=status.HTTP_400_BAD_REQUEST)

        except Exception as e:
            logger.error(f"测试连接时出错: {e}")
            return Response(
                {'success': False, 'message': f'测试失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'])
    def enable(self, request, pk=None):
        """启用配置（同 role 互斥：其他配置自动禁用，保证「新配的立即生效」）。"""
        try:
            config = self.get_object()
            from django.db import transaction
            with transaction.atomic():
                AIModelConfig.objects.filter(role=config.role).exclude(pk=config.pk).update(
                    is_active=False)
                config.is_active = True
                config.save(update_fields=['is_active', 'updated_at'])
            return Response({
                'message': 'AI模型配置已启用',
                'id': config.id,
                'is_active': True
            }, status=status.HTTP_200_OK)
        except Exception as e:
            logger.error(f"启用AI模型配置失败: {e}")
            return Response({
                'error': f'启用失败: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['post'])
    def disable(self, request, pk=None):
        """禁用配置"""
        try:
            config = self.get_object()
            config.is_active = False
            config.save()
            return Response({
                'message': 'AI模型配置已禁用',
                'id': config.id,
                'is_active': False
            }, status=status.HTTP_200_OK)
        except Exception as e:
            logger.error(f"禁用AI模型配置失败: {e}")
            return Response({
                'error': f'禁用失败: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class PromptConfigViewSet(viewsets.ModelViewSet):
    """提示词配置视图集"""
    queryset = PromptConfig.objects.all()
    serializer_class = PromptConfigSerializer
    permission_classes = [IsAdminForWrite]

    def get_queryset(self):
        queryset = super().get_queryset()

        # 对象级鉴权：仅创建者或平台（管理员创建）可见；管理员可见全部
        user = self.request.user
        if not (user.is_staff or user.is_superuser):
            queryset = queryset.filter(
                models.Q(created_by=user) | models.Q(created_by__is_staff=True)
            )

        # 按提示词类型过滤
        prompt_type = self.request.query_params.get('prompt_type')
        if prompt_type:
            queryset = queryset.filter(prompt_type=prompt_type)

        # 按是否启用过滤
        is_active = self.request.query_params.get('is_active')
        if is_active is not None:
            queryset = queryset.filter(is_active=is_active.lower() == 'true')

        return queryset.order_by('-created_at')

    @action(detail=False, methods=['get'])
    def load_defaults(self, request):
        """加载默认提示词"""
        try:
            # 读取用例编写提示词
            writer_prompt_path = os.path.join(settings.BASE_DIR, 'docs/tester.md')
            # 读取用例评审提示词
            reviewer_prompt_path = os.path.join(settings.BASE_DIR, 'docs/tester_pro.md')

            defaults = {}

            try:
                with open(writer_prompt_path, 'r', encoding='utf-8') as f:
                    defaults['writer'] = f.read()
            except FileNotFoundError:
                defaults['writer'] = """你是一位拥有10年经验的资深测试用例编写专家，能够根据需求精确生成高质量的测试用例。

# 核心目标
生成高覆盖率、颗粒度细致的测试用例，确保不遗漏任何功能逻辑、异常场景和边界条件。

# 角色设定
1. 身份：精通全栈测试（Web/App/API）的高级QA专家
2. 测试风格：破坏性测试思维，善于发现潜在Bug
3. 输出原则：详细、独立、可执行

# 用例设计规范
1. **独立性**：每条用例只验证一个具体的测试点，严禁合并多个场景。
2. **完整性**：
   - 包含用例ID（[模块]_[序号]）
   - 清晰的测试目标
   - 准确的前置条件
   - 步骤化操作描述
   - 具体的预期结果
3. **覆盖维度**：
   - ✅ 功能正向流程（Happy Path）
   - ⚠️ 异常流程（输入错误、权限不足、网络异常）
   - 🔄 边界值（最大/最小值、空值、特殊字符）
   - 🔒 业务约束（状态机流转、数据依赖）

# 输出格式
请严格按照以下Markdown表格格式输出，不要包含任何开场白或结束语：

## ⚠️ 重要：输出顺序要求
1. **必须按用例编号从小到大的顺序输出**（如：001, 002, 003...）
2. **绝对不能跳号、重复或乱序输出**
3. 编号必须连续，中间不能有遗漏
4. 所有用例必须一次性完整输出，不能中断

```markdown
| 用例ID | 测试目标 | 前置条件 | 操作步骤 | 预期结果 | 优先级 | 测试类型 | 关联需求 |
|--------|--------|--------|--------|--------|--------|--------|--------|
| LOGIN_001 | 验证手机号格式校验 | 在登录页 | 1. 输入10位手机号<br>2. 点击获取验证码 | 提示"手机号格式不正确"，发送按钮不可点 | P1 | 功能验证 | 登录模块 |
```"""

            try:
                with open(reviewer_prompt_path, 'r', encoding='utf-8') as f:
                    defaults['reviewer'] = f.read()
            except FileNotFoundError:
                defaults['reviewer'] = """你是一名资深测试专家（Test Architect），拥有极高的质量标准。你的任务是对生成的测试用例进行严格的评审。

# 核心职责
不只是简单通过，而是要作为“质量守门员”，敏锐地发现遗漏的场景、逻辑漏洞和描述不清的问题。

# 评审维度
1. **覆盖率检查**：
   - 是否遗漏了需求文档中的关键功能点？
   - 是否包含了必要的异常场景（如断网、服务超时、数据错误）？
   - 是否覆盖了边界条件（如最大长度、空值、特殊字符）？
2. **逻辑性检查**：
   - 前置条件是否充分？（例如测试“支付功能”前是否检查了“余额充足”）
   - 预期结果是否具体？（拒绝模糊的“显示正确”，必须说明具体提示文案或状态变化）
3. **规范性检查**：
   - 用例标题是否清晰表达了测试意图？
   - 步骤是否可执行？

# 输出要求
请输出一份结构化的评审报告：
1. **总体评价**：给出一个质量评分（0-100分）和总体结论（通过/需修改）。
2. **发现的问题**：列出具体的问题点，精确到具体的用例ID。
3. **补充建议**：直接给出建议补充的测试场景或用例。
4. **修正后的用例**（可选）：如果发现严重问题，请直接提供修正后的用例版本。"""

            return Response({
                'message': '默认提示词加载成功',
                'defaults': defaults
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"加载默认提示词失败: {e}")
            return Response(
                {'error': f'加载失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'])
    def enable(self, request, pk=None):
        """启用配置"""
        try:
            config = self.get_object()
            config.is_active = True
            config.save()
            return Response({
                'message': '提示词配置已启用',
                'id': config.id,
                'is_active': True
            }, status=status.HTTP_200_OK)
        except Exception as e:
            logger.error(f"启用提示词配置失败: {e}")
            return Response({
                'error': f'启用失败: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['post'])
    def disable(self, request, pk=None):
        """禁用配置"""
        try:
            config = self.get_object()
            config.is_active = False
            config.save()
            return Response({
                'message': '提示词配置已禁用',
                'id': config.id,
                'is_active': False
            }, status=status.HTTP_200_OK)
        except Exception as e:
            logger.error(f"禁用提示词配置失败: {e}")
            return Response({
                'error': f'禁用失败: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class GenerationConfigViewSet(viewsets.ModelViewSet):
    """生成行为配置视图集（全局平台配置，无 created_by；写仅管理员，读允许已登录用户）"""
    queryset = GenerationConfig.objects.all()
    serializer_class = GenerationConfigSerializer
    permission_classes = [IsAdminForWrite]

    def get_queryset(self):
        queryset = super().get_queryset()
        return queryset.order_by('-created_at')

    @action(detail=False, methods=['get'])
    def active(self, request):
        """获取活跃的生成配置"""
        try:
            config = GenerationConfig.get_active_config()
            if not config:
                return Response({
                    'error': '未找到活跃的生成配置，请先创建并启用一个配置'
                }, status=status.HTTP_404_NOT_FOUND)

            serializer = self.get_serializer(config)
            return Response(serializer.data, status=status.HTTP_200_OK)
        except Exception as e:
            logger.error(f"获取活跃生成配置失败: {e}")
            return Response({
                'error': f'获取失败: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['post'])
    def enable(self, request, pk=None):
        """启用配置"""
        try:
            # 禁用其他所有配置
            GenerationConfig.objects.all().update(is_active=False)

            # 启用当前配置
            config = self.get_object()
            config.is_active = True
            config.save()

            return Response({
                'message': '生成配置已启用',
                'id': config.id,
                'is_active': True
            }, status=status.HTTP_200_OK)
        except Exception as e:
            logger.error(f"启用生成配置失败: {e}")
            return Response({
                'error': f'启用失败: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['post'])
    def disable(self, request, pk=None):
        """禁用配置"""
        try:
            config = self.get_object()
            config.is_active = False
            config.save()

            return Response({
                'message': '生成配置已禁用',
                'id': config.id,
                'is_active': False
            }, status=status.HTTP_200_OK)
        except Exception as e:
            logger.error(f"禁用生成配置失败: {e}")
            return Response({
                'error': f'禁用失败: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class UiSelfHealConfigViewSet(viewsets.ModelViewSet):
    """UI 自愈定位配置视图集（全局平台配置，写仅管理员，读允许已登录）"""
    queryset = UiSelfHealConfig.objects.all().order_by('-created_at')
    serializer_class = UiSelfHealConfigSerializer
    permission_classes = [IsAdminForWrite]

    @action(detail=False, methods=['get'])
    def active(self, request):
        """获取活跃的自愈配置"""
        try:
            config = UiSelfHealConfig.get_active_config()
            if not config:
                return Response({
                    'error': '未找到活跃的自愈配置，请先创建并启用一个配置'
                }, status=status.HTTP_404_NOT_FOUND)
            serializer = self.get_serializer(config)
            return Response(serializer.data, status=status.HTTP_200_OK)
        except Exception as e:
            logger.error(f"获取活跃自愈配置失败: {e}")
            return Response({
                'error': f'获取失败: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['post'])
    def enable(self, request, pk=None):
        """启用配置（禁用其他所有）"""
        try:
            UiSelfHealConfig.objects.all().update(is_active=False)
            config = self.get_object()
            config.is_active = True
            config.save()
            return Response({
                'message': '自愈配置已启用',
                'id': config.id,
                'is_active': True
            }, status=status.HTTP_200_OK)
        except Exception as e:
            logger.error(f"启用自愈配置失败: {e}")
            return Response({
                'error': f'启用失败: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['post'])
    def disable(self, request, pk=None):
        """禁用配置"""
        try:
            config = self.get_object()
            config.is_active = False
            config.save()
            return Response({
                'message': '自愈配置已禁用',
                'id': config.id,
                'is_active': False
            }, status=status.HTTP_200_OK)
        except Exception as e:
            logger.error(f"禁用自愈配置失败: {e}")
            return Response({
                'error': f'禁用失败: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# ===== P2 增强辅助函数：结构化评分抽取 + 用例变更 diff =====

def _extract_json_obj(text):
    """从 LLM 输出中提取首个 JSON 对象，兼容前后有说明文字 / 残留 markdown 包裹的情况。失败返回 None。"""
    if not text:
        return None
    s = text.strip()
    # 去除 markdown 代码块围栏（```json ... ```）
    if s.startswith('```'):
        s = re.sub(r'^```[a-zA-Z]*\n?', '', s)
        s = re.sub(r'\n?```$', '', s).strip()
    start = s.find('{')
    if start == -1:
        return None
    # 扫描括号匹配，正确处理字符串内的嵌套/转义
    depth = 0
    in_str = False
    esc = False
    end = -1
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                end = i
                break
    if end == -1:
        return None
    try:
        return json.loads(s[start:end + 1])
    except Exception:
        return None


async def _aextract_review_scores(task, config=None, feedback=None):
    """独立非流式调用：从 review_feedback 抽取 5 维结构化评分。失败/缺失返回 None。

    外键 reviewer_model_config 会触发 ORM 懒加载，async 上下文禁止同步 ORM。
    优先由调用方在同步侧预读并传入 config/feedback；仅当直接调用（如单测）
    未传时才用 sync_to_async 兜底读取。
    """
    if config is None:
        config = await sync_to_async(lambda: task.reviewer_model_config)()
    if not config:
        return None
    if feedback is None:
        feedback = task.review_feedback or ''
    feedback = feedback.strip()
    if not feedback:
        return None

    prompt = (
        "你是一名测试质量评估专家。下面是一份 AI 测试用例评审报告。\n"
        "请仅输出一个 JSON 对象（不要包含任何解释性文字，也不要使用 markdown 代码块包裹），"
        "包含以下字段，每个维度分值为 0-100 的整数：\n"
        "- functional_coverage: 功能覆盖率\n"
        "- logic_rigor: 逻辑严密性\n"
        "- executability: 可执行性\n"
        "- exception_coverage: 异常覆盖度\n"
        "- redundancy_control: 冗余控制\n"
        "- overall: 综合评分（0-100）\n"
        "示例：{\"functional_coverage\":85,\"logic_rigor\":80,\"executability\":90,"
        "\"exception_coverage\":70,\"redundancy_control\":88,\"overall\":82}\n\n"
        f"【评审报告】\n{feedback}"
    )
    messages = [
        {"role": "system", "content": "你是测试质量评分助手，只输出严格的 JSON，不要任何额外文字。"},
        {"role": "user", "content": prompt},
    ]
    try:
        result = await AIModelService.call_openai_compatible_api(config, messages)
        content = result['choices'][0]['message']['content']
        # M2: 容忍 LLM 在 JSON 前后附加说明文字，先剥离围栏、再提取首个 JSON 对象
        data = _extract_json_obj(content)
        required = ['functional_coverage', 'logic_rigor', 'executability',
                    'exception_coverage', 'redundancy_control', 'overall']
        if not data or not all(k in data for k in required):
            return None
        return data
    except Exception as e:
        logger.warning(f"抽取评审评分失败（已忽略）: {e}")
        return None


def _compute_testcase_changes(generated_text, final_text):
    """程序化 diff：对比初稿(generated)与终稿(final)用例集，返回增/删/改清单。"""
    gen = parse_test_cases_content(generated_text or '')
    fin = parse_test_cases_content(final_text or '')

    def key_of(tc, idx):
        cid = (tc.get('caseId') or '').strip()
        if cid:
            return cid
        return (tc.get('scenario') or f'__{idx}__').strip()

    gen_map = {key_of(tc, i): tc for i, tc in enumerate(gen)}
    fin_map = {key_of(tc, i): tc for i, tc in enumerate(fin)}

    gen_keys = set(gen_map)
    fin_keys = set(fin_map)

    added = [k for k in fin_keys if k not in gen_keys]
    removed = [k for k in gen_keys if k not in fin_keys]
    modified = []
    for k in gen_keys & fin_keys:
        g, f = gen_map[k], fin_map[k]
        if (g.get('steps', '') != f.get('steps', '')) or \
           (g.get('expected', '') != f.get('expected', '')) or \
           (g.get('precondition', '') != f.get('precondition', '')):
            modified.append(k)

    # M3：重新编号兜底——若 reviser 仅改了用例编号（scenario 不变），
    # 会被误判为「删除旧号 + 新增新号」，此处按 scenario 配对，回退为「修改」。
    removed_set = set(removed)
    added_set = set(added)
    for rk in list(removed_set):
        r_scenario = (gen_map[rk].get('scenario') or '').strip()
        if not r_scenario:
            continue
        for ak in list(added_set):
            a_scenario = (fin_map[ak].get('scenario') or '').strip()
            if r_scenario == a_scenario:
                modified.append(ak)
                removed_set.discard(rk)
                added_set.discard(ak)
                break
    added = list(added_set)
    removed = list(removed_set)

    return {
        'added': added,
        'removed': removed,
        'modified': modified,
        'counts': {
            'generated': len(gen),
            'final': len(fin),
            'added': len(added),
            'removed': len(removed),
            'modified': len(modified),
        }
    }


class TestCaseGenerationTaskViewSet(viewsets.ModelViewSet):
    """测试用例生成任务视图集"""
    queryset = TestCaseGenerationTask.objects.all()
    serializer_class = TestCaseGenerationTaskSerializer
    pagination_class = TestCaseGenerationTaskPagination
    http_method_names = ['get', 'post', 'patch', 'delete']  # 允许GET、POST、PATCH和DELETE方法
    lookup_field = 'task_id'  # 使用task_id作为查找字段

    def get_queryset(self):
        # 对象级鉴权：仅创建者或所属项目成员可见；管理员可见全部
        if self.request.user.is_staff or self.request.user.is_superuser:
            base = TestCaseGenerationTask.objects.all()
        else:
            base = TestCaseGenerationTask.objects.filter(
                models.Q(created_by=self.request.user)
                | models.Q(project__owner=self.request.user)
                | models.Q(project__members=self.request.user)
            ).distinct()
        queryset = base

        # 安全检查：确保request有query_params属性
        if not hasattr(self.request, 'query_params'):
            return queryset.order_by('-created_at')

        # 按状态过滤
        status_param = self.request.query_params.get('status')
        if status_param:
            queryset = queryset.filter(status=status_param)

        # 按创建者过滤
        created_by = self.request.query_params.get('created_by')
        if created_by:
            queryset = queryset.filter(created_by_id=created_by)

        return queryset.order_by('-created_at')

    @action(detail=False, methods=['post'])
    def generate(self, request):
        """创建新的测试用例生成任务"""
        try:
            serializer = TestCaseGenerationRequestSerializer(data=request.data)
            if not serializer.is_valid():
                return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

            validated_data = serializer.validated_data

            # 获取活跃的配置
            writer_config = None
            reviewer_config = None
            writer_prompt = None
            reviewer_prompt = None

            if validated_data.get('use_writer_model', True):
                # 优先查找任意启用的编写模型配置
                writer_config = AIModelConfig.objects.filter(role='writer', is_active=True).first()

                if not writer_config:
                    return Response(
                        {'error': '未找到可用的测试用例编写模型配置'},
                        status=status.HTTP_400_BAD_REQUEST
                    )

                writer_prompt = PromptConfig.get_active_config('writer')
                if not writer_prompt:
                    return Response(
                        {'error': '未找到可用的测试用例编写提示词配置'},
                        status=status.HTTP_400_BAD_REQUEST
                    )

            if validated_data.get('use_reviewer_model', True):
                # 优先查找任意启用的评审模型配置
                reviewer_config = AIModelConfig.objects.filter(role='reviewer', is_active=True).first()

                if not reviewer_config:
                    return Response(
                        {'error': '未找到可用的测试用例评审模型配置'},
                        status=status.HTTP_400_BAD_REQUEST
                    )

                reviewer_prompt = PromptConfig.get_active_config('reviewer')
                if not reviewer_prompt:
                    return Response(
                        {'error': '未找到可用的测试用例评审提示词配置'},
                        status=status.HTTP_400_BAD_REQUEST
                    )

            # 创建任务
            task_data = {
                'title': validated_data['title'],
                'task_type': validated_data.get('task_type', 'text'),
                'requirement_text': validated_data['requirement_text'],
                'ai_instruction': validated_data.get('ai_instruction', ''),
                'target_url': validated_data.get('target_url', ''),
                'writer_model_config': writer_config.id if writer_config else None,
                'reviewer_model_config': reviewer_config.id if reviewer_config else None,
                'writer_prompt_config': writer_prompt.id if writer_prompt else None,
                'reviewer_prompt_config': reviewer_prompt.id if reviewer_prompt else None,
            }

            # 如果请求中包含项目ID，添加到任务数据中
            if 'project' in validated_data and validated_data['project']:
                task_data['project'] = validated_data['project']

            # 处理输出模式：优先使用用户指定的，否则使用生成行为配置的默认值
            output_mode = validated_data.get('output_mode')
            if output_mode and output_mode in ['stream', 'complete']:
                task_data['output_mode'] = output_mode
            else:
                # 从生成行为配置中读取默认值
                from .models import GenerationConfig
                gen_config = GenerationConfig.get_active_config()
                if gen_config:
                    task_data['output_mode'] = gen_config.default_output_mode
                else:
                    # 如果没有配置，默认使用流式输出
                    task_data['output_mode'] = 'stream'

            task_serializer = TestCaseGenerationTaskSerializer(
                data=task_data,
                context={'request': request}
            )

            if task_serializer.is_valid():
                task = task_serializer.save()

                # 异步执行生成任务
                def run_generation_task():
                    try:
                        import threading

                        def execute_task():
                            try:
                                # 更新任务状态
                                task.status = 'generating'
                                task.progress = 10
                                task.save()

                                # 读取生成行为配置
                                from .models import GenerationConfig
                                gen_config = GenerationConfig.get_active_config()

                                # 获取配置参数，设置默认值
                                enable_auto_review = gen_config.enable_auto_review if gen_config else True
                                review_timeout = gen_config.review_timeout if gen_config else 120

                                logger.info(
                                    f"任务 {task.task_id} 使用生成配置: auto_review={enable_auto_review}, review_timeout={review_timeout}s")

                                loop = asyncio.new_event_loop()
                                asyncio.set_event_loop(loop)

                                try:
                                    # 根据输出模式选择不同的生成方式
                                    if task.output_mode == 'stream':
                                        # 流式模式：实时保存到stream_buffer
                                        # 生成前先设置初始状态
                                        task.stream_buffer = ''
                                        task.stream_position = 0
                                        task.save()

                                        # 定义同步保存函数
                                        def save_stream_buffer(content):
                                            """同步保存流式内容到数据库"""
                                            task.stream_buffer = content
                                            task.stream_position = len(content)
                                            task.last_stream_update = timezone.now()
                                            task.save(update_fields=['stream_buffer', 'stream_position',
                                                                     'last_stream_update'])

                                        # 转换为异步函数
                                        async_save_stream_buffer = sync_to_async(save_stream_buffer)

                                        async def stream_callback(chunk):
                                            """流式回调：实时保存每个chunk到数据库"""
                                            # 先追加到内存中的buffer
                                            task.stream_buffer += chunk
                                            task.stream_position = len(task.stream_buffer)
                                            task.last_stream_update = timezone.now()

                                            # 每10个chunk或当chunk较大时保存一次
                                            if task.stream_position % 500 < 20 or len(chunk) > 100:
                                                try:
                                                    await async_save_stream_buffer(task.stream_buffer)
                                                except Exception as save_error:
                                                    logger.warning(f"保存流式内容失败: {save_error}")

                                        # 生成测试用例
                                        task.progress = 30
                                        task.save()

                                        logger.info(f"任务 {task.task_id} 类型: {task.task_type}, target_url: {task.target_url}")
                                        if task.task_type == 'ai_recognition' and task.target_url:
                                            # AI识别模式：先访问页面并分析内容
                                            logger.info(f"任务 {task.task_id} 开始访问页面: {task.target_url}")
                                            from .services import AIService
                                            from apps.ui_automation.element_persist import persist_page_elements
                                            analysis_result = loop.run_until_complete(
                                                AIService.access_and_analyze_page(
                                                    task.target_url, task.ai_instruction,
                                                    project=task.project, user=task.created_by,
                                                )
                                            )
                                            page_content = analysis_result.get('page_content', '')
                                            if not page_content:
                                                logger.error(f"任务 {task.task_id} 页面访问失败")
                                                task.status = 'failed'
                                                task.error_message = f"页面访问失败: {analysis_result.get('analysis_summary', '未知错误')}"
                                                task.save()
                                                return
                                            # 2026-12-16：沉淀页面元素到项目元素库，
                                            # 编排时无需再走流水线探索（免重复爬站）。
                                            try:
                                                persist_stats = persist_page_elements(
                                                    task.project, task.created_by,
                                                    analysis_result.get('page_elements') or [],
                                                    source_label='AI页面识别')
                                                logger.info(f"任务 {task.task_id} 元素沉淀: {persist_stats}")
                                            except Exception as persist_err:
                                                # 沉淀失败不影响用例生成主流程
                                                logger.warning(f"任务 {task.task_id} 元素沉淀失败: {persist_err}")
                                            logger.info(f"任务 {task.task_id} 页面访问成功，开始生成测试用例")
                                            # 基于页面内容生成测试用例
                                            generated_cases = loop.run_until_complete(
                                                AIModelService.generate_test_cases_from_page_content(
                                                    task, page_content, task.ai_instruction, callback=stream_callback
                                                )
                                            )
                                        else:
                                            # 文本需求模式：直接生成测试用例
                                            generated_cases = loop.run_until_complete(
                                                AIModelService.generate_test_cases_stream(task, callback=stream_callback)
                                            )

                                        # 生成完成后，确保最终的流式内容被保存
                                        if task.stream_buffer:
                                            save_stream_buffer(task.stream_buffer)

                                        task.generated_test_cases = generated_cases
                                        task.progress = 60
                                        task.save()

                                        # 流式评审和改进（根据生成配置决定是否执行）
                                        if enable_auto_review and task.reviewer_model_config and task.reviewer_prompt_config:
                                            try:
                                                task.status = 'reviewing'
                                                task.progress = 70
                                                task.save()

                                                logger.info(f"开始流式评审任务 {task.task_id}")

                                                # 评审内容缓存
                                                review_buffer = []

                                                def save_review_buffer(content):
                                                    """同步保存评审内容"""
                                                    task.review_feedback = content
                                                    task.save(update_fields=['review_feedback'])

                                                async_save_review = sync_to_async(save_review_buffer)

                                                async def review_stream_callback(chunk):
                                                    """流式评审回调"""
                                                    review_buffer.append(chunk)
                                                    current_length = sum(len(c) for c in review_buffer)

                                                    # 每100字符保存一次
                                                    if current_length % 100 < 20 or len(chunk) > 50:
                                                        try:
                                                            content = ''.join(review_buffer)
                                                            await async_save_review(content)
                                                        except Exception as save_error:
                                                            logger.warning(f"保存评审内容失败: {save_error}")

                                                try:
                                                    # 移除超时限制，允许大文档完整评审
                                                    review_feedback = loop.run_until_complete(
                                                        AIModelService.review_test_cases_stream(
                                                            task, generated_cases, callback=review_stream_callback
                                                        )
                                                    )
                                                    # 保存最终评审内容
                                                    if review_buffer:
                                                        task.review_feedback = ''.join(review_buffer)
                                                        task.save(update_fields=['review_feedback'])
                                                    logger.info(f"任务 {task.task_id} 流式评审完成")

                                                    # 根据评审意见改进测试用例（自动执行）
                                                    logger.info(f"任务 {task.task_id} 开始根据评审意见改进测试用例")
                                                    task.status = 'revising'
                                                    task.progress = 85
                                                    task.final_test_cases = ''  # 清空，准备流式写入
                                                    task.save()

                                                    try:
                                                        # 定义同步保存函数
                                                        def save_final_buffer(content):
                                                            """同步保存最终用例内容"""
                                                            task.final_test_cases = content
                                                            task.save(update_fields=['final_test_cases'])

                                                        # 转换为异步函数
                                                        async_save_final = sync_to_async(save_final_buffer)

                                                        # 创建流式回调函数，实时更新final_test_cases
                                                        async def final_callback(chunk):
                                                            """流式回调：实时保存最终用例到数据库"""
                                                            # 实时追加到final_test_cases并保存
                                                            task.final_test_cases = (
                                                                                            task.final_test_cases or '') + chunk

                                                            # 每100字符或chunk较大时保存一次，确保所有数据都能被及时保存
                                                            current_length = len(task.final_test_cases)
                                                            if current_length % 100 < 20 or len(chunk) > 50 or len(task.final_test_cases) > 0:
                                                                try:
                                                                    # 添加重试机制，最多重试3次
                                                                    retry_count = 0
                                                                    while retry_count < 3:
                                                                        try:
                                                                            await async_save_final(task.final_test_cases)
                                                                            break
                                                                        except Exception as save_error:
                                                                            retry_count += 1
                                                                            logger.warning(f"保存最终用例失败 (尝试 {retry_count}/3): {save_error}")
                                                                            if retry_count < 3:
                                                                                await asyncio.sleep(0.5)  # 等待0.5秒后重试
                                                                        except Exception as e:
                                                                            logger.error(f"保存重试过程中发生异常: {e}")
                                                                            break
                                                                except Exception as e:
                                                                    logger.error(f"保存最终用例过程中发生异常: {e}")

                                                        # 添加超时保护，避免任务一直卡住（使用配置的超时时间）
                                                        try:
                                                            revised_cases = loop.run_until_complete(
                                                                asyncio.wait_for(
                                                                    AIModelService.revise_test_cases_based_on_review(
                                                                        task, generated_cases, task.review_feedback,
                                                                        callback=final_callback
                                                                    ),
                                                                    timeout=review_timeout  # 使用配置的超时时间（秒）
                                                                )
                                                            )
                                                        except asyncio.TimeoutError:
                                                            logger.error(
                                                                f"任务 {task.task_id} 改进阶段超时（{review_timeout}秒），使用原始用例")
                                                            # 超时时使用原始生成的用例，不再抛出异常
                                                            revised_cases = generated_cases
                                                        # 始终使用返回的完整内容，避免流式输出被截断导致数据丢失
                                                        # revised_cases 是完整的返回值，task.final_test_cases 只是流式回调的中间状态
                                                        if revised_cases and len(revised_cases) > 0:
                                                            # 检测并修复不完整的最后一条用例
                                                            revised_cases = AIModelService.fix_incomplete_last_case(
                                                                revised_cases)

                                                            # 按用例编号排序后再保存
                                                            sorted_cases = AIModelService.sort_test_cases_by_id(
                                                                revised_cases)
                                                            # 重新编号使编号连续
                                                            renumbered_cases = AIModelService.renumber_test_cases(
                                                                sorted_cases)
                                                            task.final_test_cases = renumbered_cases
                                                            logger.info(
                                                                f"任务 {task.task_id} 测试用例改进完成 (revised_cases长度: {len(revised_cases)}, 最终保存长度: {len(task.final_test_cases)})")
                                                        else:
                                                            # 如果返回为空，保留流式回调保存的内容
                                                            logger.warning(
                                                                f"任务 {task.task_id} 改进返回为空，使用流式回调保存的内容 (长度: {len(task.final_test_cases) if task.final_test_cases else 0})")
                                                    except Exception as revise_error:
                                                        logger.warning(
                                                            f"任务 {task.task_id} 改进测试用例失败: {revise_error}，使用原始用例")
                                                        # 按用例编号排序后再保存
                                                        sorted_cases = AIModelService.sort_test_cases_by_id(
                                                            generated_cases)
                                                        # 重新编号使编号连续
                                                        task.final_test_cases = AIModelService.renumber_test_cases(
                                                            sorted_cases)
                                                        task.save()

                                                except Exception as inner_error:
                                                    logger.warning(
                                                        f"任务 {task.task_id} 流式评审过程异常: {inner_error}")
                                                    task.review_feedback = f"评审过程出现异常: {str(inner_error)}\n\n建议：测试用例结构完整，可以使用。"
                                                    # 按用例编号排序后再保存
                                                    sorted_cases = AIModelService.sort_test_cases_by_id(generated_cases)
                                                    # 重新编号使编号连续
                                                    task.final_test_cases = AIModelService.renumber_test_cases(
                                                        sorted_cases)
                                                    task.save()

                                            except Exception as review_error:
                                                logger.error(f"流式评审任务 {task.task_id} 失败: {review_error}")
                                                # 按用例编号排序后再保存
                                                sorted_cases = AIModelService.sort_test_cases_by_id(generated_cases)
                                                task.final_test_cases = AIModelService.renumber_test_cases(sorted_cases)
                                                task.review_feedback = f"评审失败: {str(review_error)}\n\n建议：测试用例结构完整，可以使用。"
                                                task.save()
                                        else:
                                            # 按用例编号排序后再保存
                                            sorted_cases = AIModelService.sort_test_cases_by_id(generated_cases)
                                            # 重新编号使编号连续
                                            task.final_test_cases = AIModelService.renumber_test_cases(sorted_cases)
                                            logger.info(f"任务 {task.task_id} 跳过评审，直接使用生成的测试用例")
                                            task.save()

                                    else:
                                        # 完整模式：原有逻辑
                                        task.progress = 30
                                        task.save()

                                        if task.task_type == 'ai_recognition' and task.target_url:
                                            # AI识别模式：先访问页面并分析内容
                                            logger.info(f"任务 {task.task_id} 开始访问页面: {task.target_url}")
                                            from .services import AIService
                                            from apps.ui_automation.element_persist import persist_page_elements
                                            analysis_result = loop.run_until_complete(
                                                AIService.access_and_analyze_page(
                                                    task.target_url, task.ai_instruction,
                                                    project=task.project, user=task.created_by,
                                                )
                                            )
                                            page_content = analysis_result.get('page_content', '')
                                            if not page_content:
                                                logger.error(f"任务 {task.task_id} 页面访问失败")
                                                task.status = 'failed'
                                                task.error_message = f"页面访问失败: {analysis_result.get('analysis_summary', '未知错误')}"
                                                task.save()
                                                return
                                            # 2026-12-16：沉淀页面元素到项目元素库，
                                            # 编排时无需再走流水线探索（免重复爬站）。
                                            try:
                                                persist_stats = persist_page_elements(
                                                    task.project, task.created_by,
                                                    analysis_result.get('page_elements') or [],
                                                    source_label='AI页面识别')
                                                logger.info(f"任务 {task.task_id} 元素沉淀: {persist_stats}")
                                            except Exception as persist_err:
                                                # 沉淀失败不影响用例生成主流程
                                                logger.warning(f"任务 {task.task_id} 元素沉淀失败: {persist_err}")
                                            logger.info(f"任务 {task.task_id} 页面访问成功，开始生成测试用例")
                                            # 基于页面内容生成测试用例
                                            generated_cases = loop.run_until_complete(
                                                AIModelService.generate_test_cases_from_page_content(
                                                    task, page_content, task.ai_instruction
                                                )
                                            )
                                        else:
                                            # 文本需求模式：直接生成测试用例
                                            generated_cases = loop.run_until_complete(
                                                AIModelService.generate_test_cases(task)
                                            )

                                        task.generated_test_cases = generated_cases
                                        task.progress = 60
                                        task.save()

                                        # 评审和改进测试用例（根据生成配置决定是否执行）
                                        if enable_auto_review and task.reviewer_model_config and task.reviewer_prompt_config:
                                            try:
                                                task.status = 'reviewing'
                                                task.progress = 70
                                                task.save()

                                                logger.info(f"开始评审任务 {task.task_id}")

                                                # 移除超时限制，允许大文档完整评审
                                                try:
                                                    review_feedback = loop.run_until_complete(
                                                        AIModelService.review_test_cases(task, generated_cases)
                                                    )
                                                    task.review_feedback = review_feedback
                                                    logger.info(f"任务 {task.task_id} 评审完成")

                                                    # 根据评审意见改进测试用例（自动执行）
                                                    logger.info(f"任务 {task.task_id} 开始根据评审意见改进测试用例")
                                                    task.status = 'revising'
                                                    task.progress = 85
                                                    task.final_test_cases = ''  # 清空，准备流式写入
                                                    task.save()

                                                    try:
                                                        # 定义同步保存函数
                                                        def save_final_buffer_full(content):
                                                            """同步保存最终用例内容"""
                                                            task.final_test_cases = content
                                                            task.save(update_fields=['final_test_cases'])

                                                        # 转换为异步函数
                                                        async_save_final_full = sync_to_async(save_final_buffer_full)

                                                        # 创建流式回调函数，实时更新final_test_cases
                                                        async def final_callback_full(chunk):
                                                            """流式回调：实时保存最终用例到数据库"""
                                                            # 实时追加到final_test_cases并保存
                                                            task.final_test_cases = (
                                                                                            task.final_test_cases or '') + chunk

                                                            # 每100字符或chunk较大时保存一次，确保所有数据都能被及时保存
                                                            current_length = len(task.final_test_cases)
                                                            if current_length % 100 < 20 or len(chunk) > 50 or len(task.final_test_cases) > 0:
                                                                try:
                                                                    # 添加重试机制，最多重试3次
                                                                    retry_count = 0
                                                                    while retry_count < 3:
                                                                        try:
                                                                            await async_save_final_full(task.final_test_cases)
                                                                            break
                                                                        except Exception as save_error:
                                                                            retry_count += 1
                                                                            logger.warning(f"保存最终用例失败 (尝试 {retry_count}/3): {save_error}")
                                                                            if retry_count < 3:
                                                                                await asyncio.sleep(0.5)  # 等待0.5秒后重试
                                                                        except Exception as e:
                                                                            logger.error(f"保存重试过程中发生异常: {e}")
                                                                            break
                                                                except Exception as e:
                                                                    logger.error(f"保存最终用例过程中发生异常: {e}")

                                                        # 添加超时保护，避免任务一直卡住（使用配置的超时时间）
                                                        try:
                                                            revised_cases = loop.run_until_complete(
                                                                asyncio.wait_for(
                                                                    AIModelService.revise_test_cases_based_on_review(
                                                                        task, generated_cases, task.review_feedback,
                                                                        callback=final_callback_full
                                                                    ),
                                                                    timeout=review_timeout  # 使用配置的超时时间（秒）
                                                                )
                                                            )
                                                        except asyncio.TimeoutError:
                                                            logger.error(
                                                                f"任务 {task.task_id} 改进阶段超时（{review_timeout}秒），使用原始用例")
                                                            # 超时时使用原始生成的用例，不再抛出异常
                                                            revised_cases = generated_cases
                                                        # 始终使用返回的完整内容，避免流式输出被截断导致数据丢失
                                                        # revised_cases 是完整的返回值，task.final_test_cases 只是流式回调的中间状态
                                                        if revised_cases and len(revised_cases) > 0:
                                                            # 检测并修复不完整的最后一条用例
                                                            revised_cases = AIModelService.fix_incomplete_last_case(
                                                                revised_cases)

                                                            # 按用例编号排序后再保存
                                                            sorted_cases = AIModelService.sort_test_cases_by_id(
                                                                revised_cases)
                                                            # 重新编号使编号连续
                                                            renumbered_cases = AIModelService.renumber_test_cases(
                                                                sorted_cases)
                                                            task.final_test_cases = renumbered_cases
                                                            logger.info(
                                                                f"任务 {task.task_id} 测试用例改进完成 (revised_cases长度: {len(revised_cases)}, 最终保存长度: {len(task.final_test_cases)})")
                                                        else:
                                                            # 如果返回为空，保留流式回调保存的内容
                                                            logger.warning(
                                                                f"任务 {task.task_id} 改进返回为空，使用流式回调保存的内容 (长度: {len(task.final_test_cases) if task.final_test_cases else 0})")
                                                    except Exception as revise_error:
                                                        logger.warning(
                                                            f"任务 {task.task_id} 改进测试用例失败: {revise_error}，使用原始用例")
                                                        # 按用例编号排序后再保存
                                                        sorted_cases = AIModelService.sort_test_cases_by_id(
                                                            generated_cases)
                                                        # 重新编号使编号连续
                                                        task.final_test_cases = AIModelService.renumber_test_cases(
                                                            sorted_cases)
                                                        task.save()

                                                except Exception as inner_error:
                                                    logger.warning(f"任务 {task.task_id} 评审过程异常: {inner_error}")
                                                    task.review_feedback = f"评审过程出现异常: {str(inner_error)}\n\n建议：测试用例结构完整，可以使用。"
                                                    # 按用例编号排序后再保存
                                                    sorted_cases = AIModelService.sort_test_cases_by_id(generated_cases)
                                                    # 重新编号使编号连续
                                                    task.final_test_cases = AIModelService.renumber_test_cases(
                                                        sorted_cases)
                                                    task.save()

                                            except Exception as review_error:
                                                logger.error(f"评审任务 {task.task_id} 失败: {review_error}")
                                                # 评审失败时，仍然使用生成的测试用例作为最终结果
                                                # 按用例编号排序后再保存
                                                sorted_cases = AIModelService.sort_test_cases_by_id(generated_cases)
                                                task.final_test_cases = AIModelService.renumber_test_cases(sorted_cases)
                                                task.review_feedback = f"评审失败: {str(review_error)}\n\n建议：测试用例结构完整，可以使用。"
                                                task.save()
                                        else:
                                            # 按用例编号排序后再保存
                                            sorted_cases = AIModelService.sort_test_cases_by_id(generated_cases)
                                            # 重新编号使编号连续
                                            task.final_test_cases = AIModelService.renumber_test_cases(sorted_cases)
                                            logger.info(f"任务 {task.task_id} 跳过评审，直接使用生成的测试用例")
                                            task.save()

                                    # 完成任务
                                    # 注意：不要直接调用task.save()，因为这会覆盖流式回调保存的final_test_cases
                                    # 从数据库重新获取最新的任务对象
                                    task.refresh_from_db()

                                    # ===== P2 后处理：用例变更 diff（纯程序化，无需 LLM，不阻塞完成）=====
                                    # 说明：结构化评分改为「完成时只存 raw，点开评分卡时按需抽取」
                                    # （见 extract-scores action），不再在完成任务时同步调用 LLM，
                                    # 避免阻塞完成最多 45s 且占用 192.168.2.10:3000 网关槽位。
                                    try:
                                        changes = _compute_testcase_changes(
                                            task.generated_test_cases or '',
                                            task.final_test_cases or ''
                                        )
                                        task.final_changes = changes
                                        task.save(update_fields=['final_changes'])
                                    except Exception as pp_err:
                                        logger.warning(f"任务 {task.task_id} 变更 diff 后处理失败（已忽略）: {pp_err}")

                                    task.status = 'completed'
                                    task.progress = 100
                                    task.completed_at = timezone.now()
                                    # 只更新状态相关字段，避免覆盖流式回调保存的final_test_cases
                                    task.save(update_fields=['status', 'progress', 'completed_at'])
                                    logger.info(f"任务 {task.task_id} 已完成")

                                finally:
                                    try:
                                        # 清理异步生成器，防止 "Task was destroyed but it is pending" 警告
                                        loop.run_until_complete(loop.shutdown_asyncgens())
                                    except Exception as e:
                                        logger.warning(f"Error shutting down asyncgens: {e}")
                                    finally:
                                        loop.close()

                            except Exception as e:
                                logger.error(f"生成任务执行失败: {e}")
                                task.status = 'failed'
                                task.error_message = str(e)
                                task.save()

                        # 在新线程中执行任务
                        thread = threading.Thread(target=execute_task)
                        thread.daemon = True
                        thread.start()

                    except Exception as e:
                        logger.error(f"启动生成任务失败: {e}")
                        task.status = 'failed'
                        task.error_message = str(e)
                        task.save()

                # 启动异步任务
                run_generation_task()

                return Response({
                    'message': '测试用例生成任务已创建',
                    'task_id': task.task_id,
                    'task': task_serializer.data
                }, status=status.HTTP_201_CREATED)
            else:
                return Response(task_serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        except Exception as e:
            logger.error(f"创建生成任务时出错: {e}")
            return Response(
                {'error': f'创建任务失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['get'])
    def progress(self, request, task_id=None):
        """获取任务进度"""
        try:
            # DRF会根据lookup_field自动从URL提取task_id并调用get_object()
            task = self.get_object()

            return Response({
                'task_id': task.task_id,
                'status': task.status,
                'progress': task.progress,
                'generated_test_cases': task.generated_test_cases,
                'review_feedback': task.review_feedback,
                'final_test_cases': task.final_test_cases,
                'error_message': task.error_message,
                'completed_at': task.completed_at
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"获取任务进度时出错: {e}")
            return Response(
                {'error': f'获取进度失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(
        detail=True,
        methods=['get'],
        url_path='stream_progress',
        renderer_classes=[PassThroughRenderer],
        # 使用全局 IsAuthenticated 认证。
        # EventSource 不支持自定义 headers，但通过 SessionAuthentication（settings 中已配置）
        # 和前端 withCredentials:true 可发送 session cookie 完成认证。
    )
    def stream_progress_sse(self, request, task_id=None):
        """
        SSE流式进度推送接口
        实时推送任务的流式输出和进度更新
        不使用DRF的Response，避免content negotiation问题
        注意：EventSource不支持自定义headers，无法发送JWT token，所以允许通过session cookie访问
        """
        try:
            # 记录请求信息（用于调试）
            request_origin = request.META.get('HTTP_ORIGIN', 'unknown')
            logger.info(
                f"SSE连接请求: task_id={task_id}, user={request.user}, authenticated={request.user.is_authenticated}, path={request.path}, origin={request_origin}")

            # 动态获取CORS origin - 使用 Django 配置优先
            def get_allowed_origin(origin):
                """严格白名单：仅当 origin 在 CORS_ALLOWED_ORIGINS（或本地开发默认）中才回显，
                避免反射任意 origin 与 Allow-Credentials: true 组合导致的跨域凭据滥用。"""
                allowed_origins = getattr(settings, 'CORS_ALLOWED_ORIGINS', []) or []
                local_defaults = ['http://localhost:3000', 'http://127.0.0.1:3000']
                if origin in allowed_origins or origin in local_defaults:
                    return origin
                return None

            cors_origin = get_allowed_origin(request_origin)

            # 处理 CORS 预检请求
            if request.method == 'OPTIONS':
                from django.http import HttpResponse
                response = HttpResponse()
                if cors_origin:
                    response['Access-Control-Allow-Origin'] = cors_origin
                response['Access-Control-Allow-Methods'] = 'GET, OPTIONS'
                response['Access-Control-Allow-Headers'] = 'Content-Type'
                response['Access-Control-Allow-Credentials'] = 'true'
                response['Access-Control-Max-Age'] = '86400'
                return response

            # 获取任务对象
            task = TestCaseGenerationTask.objects.filter(task_id=task_id).first()
            if not task:
                logger.warning(f"SSE连接失败: 任务未找到, task_id={task_id}")
                # 返回JSON错误而不是SSE
                from django.http import HttpResponse
                response = HttpResponse(
                    json.dumps({'error': '任务未找到'}),
                    status=404,
                    content_type='application/json'
                )
                if cors_origin:
                    response['Access-Control-Allow-Origin'] = cors_origin
                response['Access-Control-Allow-Credentials'] = 'true'
                return response

            # 对象级鉴权：仅任务创建者或管理员可订阅其进度流，防止越权窥探他人生成过程
            user = request.user
            if not (user.is_staff or user.is_superuser or task.created_by_id == user.id):
                logger.warning(f"SSE连接被拒绝: 非任务创建者, task_id={task_id}, user={user}")
                from django.http import HttpResponse
                response = HttpResponse(
                    json.dumps({'error': '无权访问该任务'}),
                    status=403,
                    content_type='application/json'
                )
                if cors_origin:
                    response['Access-Control-Allow-Origin'] = cors_origin
                response['Access-Control-Allow-Credentials'] = 'true'
                return response

            # 记录上次发送的stream_position
            last_sent_position = 0
            loop_count = 0  # 循环计数器
            last_review_length = 0  # 记录上次发送的评审内容长度
            last_final_length = 0  # 记录上次发送的最终用例长度
            last_status = ''  # 记录上次的任务状态

            def event_stream():
                nonlocal last_sent_position, loop_count, last_review_length, last_final_length, last_status

                # Performance & Timeout Optimization
                start_time = time.time()
                last_heartbeat_time = time.time()
                last_progress_hash = None
                MAX_TIMEOUT = 3600  # 1 hour safety timeout

                while True:
                    loop_count += 1
                    current_time = time.time()
                    has_sent_data = False

                    # Safety Timeout Check
                    if current_time - start_time > MAX_TIMEOUT:
                        logger.error(f"SSE Connection timed out after {MAX_TIMEOUT}s: task_id={task_id}")
                        yield f"event: error\ndata: timeout\n\n"
                        break

                    # 从数据库重新获取任务状态
                    try:
                        task.refresh_from_db()
                    except TestCaseGenerationTask.DoesNotExist:
                        yield f"event: error\ndata: task_not_found\n\n"
                        break
                    except Exception as e:
                        logger.error(f"DB refresh failed: {e}")
                        time.sleep(1)
                        continue

                    # 检测状态变化，如果进入revising阶段，重置last_final_length
                    if task.status != last_status:
                        logger.info(f"SSE检测到状态变化: {last_status} -> {task.status}")
                        if task.status == 'revising':
                            logger.info(f"SSE: 进入revising阶段，重置last_final_length")
                            last_final_length = 0
                        last_status = task.status

                    # 每30次循环记录一次日志 (Reduced frequency)
                    if loop_count % 30 == 0:
                        logger.info(
                            f"SSE stream loop #{loop_count}: task_status={task.status}, progress={task.progress}%, buffer_len={len(task.stream_buffer) if task.stream_buffer else 0}")

                    # 检查任务是否已完成或失败
                    if task.status in ['completed', 'failed', 'cancelled']:
                        logger.info(f"SSE任务结束: status={task.status}")
                        # 发送最终状态
                        final_status = json.dumps({'type': 'status', 'status': task.status, 'progress': task.progress},
                                                  ensure_ascii=False)
                        logger.info(f"SSE发送最终状态: {final_status}")
                        yield f"data: {final_status}\n\n"

                        # 如果是流式模式且有缓冲区内容，发送剩余内容
                        if task.output_mode == 'stream' and task.stream_buffer:
                            if last_sent_position < len(task.stream_buffer):
                                new_content = task.stream_buffer[last_sent_position:]
                                content_data = json.dumps({'type': 'content', 'content': new_content},
                                                          ensure_ascii=False)
                                logger.info(f"SSE发送剩余内容: {len(new_content)} 字符")
                                yield f"data: {content_data}\n\n"
                                last_sent_position = len(task.stream_buffer)

                        # 发送剩余的评审内容
                        if task.review_feedback:
                            if len(task.review_feedback) > last_review_length:
                                remaining_review = task.review_feedback[last_review_length:]
                                if remaining_review:
                                    review_data = json.dumps({'type': 'review_content', 'content': remaining_review},
                                                             ensure_ascii=False)
                                    logger.info(
                                        f"SSE发送剩余评审内容: {len(remaining_review)} 字符, 总长度: {len(task.review_feedback)}")
                                    yield f"data: {review_data}\n\n"
                                    last_review_length = len(task.review_feedback)

                        # 发送剩余的最终用例内容
                        if task.final_test_cases:
                            if len(task.final_test_cases) > last_final_length:
                                remaining_final = task.final_test_cases[last_final_length:]
                                if remaining_final:
                                    final_data = json.dumps({'type': 'final_content', 'content': remaining_final},
                                                            ensure_ascii=False)
                                    logger.info(
                                        f"SSE发送剩余最终用例: {len(remaining_final)} 字符, 总长度: {len(task.final_test_cases)}")
                                    yield f"data: {final_data}\n\n"
                                    last_final_length = len(task.final_test_cases)

                        # 发送完成信号
                        yield f"data: {json.dumps({'type': 'done'}, ensure_ascii=False)}\n\n"
                        logger.info(f"SSE流结束，总循环次数: {loop_count}")

                        # 添加短暂延迟，确保done信号被发送
                        time.sleep(0.1)
                        break

                    # 如果是流式模式，发送新增的内容
                    if task.output_mode == 'stream' and task.stream_buffer:
                        current_position = task.stream_position
                        if current_position > last_sent_position:
                            # 提取新增内容
                            new_content = task.stream_buffer[last_sent_position:current_position]
                            if new_content:
                                content_data = json.dumps({'type': 'content', 'content': new_content},
                                                          ensure_ascii=False)
                                logger.info(f"SSE发送新增内容: {len(new_content)} 字符, 总位置: {current_position}")
                                yield f"data: {content_data}\n\n"
                                last_sent_position = current_position
                                has_sent_data = True

                    # 如果是评审阶段，发送评审内容
                    if task.status == 'reviewing' and task.review_feedback:
                        review_feedback = task.review_feedback
                        if review_feedback:
                            # 计算评审内容的增量
                            if len(review_feedback) > last_review_length:
                                new_review = review_feedback[last_review_length:]
                                if new_review:
                                    review_data = json.dumps({'type': 'review_content', 'content': new_review},
                                                             ensure_ascii=False)
                                    logger.info(f"SSE发送评审内容: {len(new_review)} 字符")
                                    yield f"data: {review_data}\n\n"
                                    last_review_length = len(review_feedback)
                                    has_sent_data = True

                    # 如果有最终用例，发送最终用例内容（在reviewing、revising或completed阶段）
                    if task.status in ['reviewing', 'revising', 'completed'] and task.final_test_cases:
                        final_cases = task.final_test_cases
                        if final_cases:
                            # 计算最终用例的增量
                            if len(final_cases) > last_final_length:
                                new_final = final_cases[last_final_length:]
                                if new_final:
                                    final_data = json.dumps({'type': 'final_content', 'content': new_final},
                                                            ensure_ascii=False)
                                    logger.info(
                                        f"SSE发送最终用例: {len(new_final)} 字符, 总长度: {len(final_cases)}, 阶段: {task.status}")
                                    yield f"data: {final_data}\n\n"
                                    last_final_length = len(final_cases)
                                    has_sent_data = True

                    # 发送进度更新 (Optimized)
                    current_progress_hash = f"{task.status}_{task.progress}"
                    if current_progress_hash != last_progress_hash:
                        progress_data = json.dumps(
                            {'type': 'progress', 'status': task.status, 'progress': task.progress},
                            ensure_ascii=False)
                        yield f"data: {progress_data}\n\n"
                        last_progress_hash = current_progress_hash
                        has_sent_data = True

                    # Heartbeat - 缩短心跳间隔到10秒，确保连接保活
                    if has_sent_data:
                        last_heartbeat_time = current_time
                    elif current_time - last_heartbeat_time >= 10:
                        yield ": keep-alive\n\n"
                        last_heartbeat_time = current_time

                    # 减少休眠时间到 0.5s，提高响应速度
                    time.sleep(0.5)

            # 返回SSE流式响应 - 使用更稳健的方式
            try:
                response = StreamingHttpResponse(
                    event_stream(),
                    content_type='text/event-stream; charset=utf-8'
                )
            except Exception as e:
                logger.error(f"创建SSE响应失败: {e}")
                raise

            # 设置SSE相关的响应头 - 确保正确处理长连接
            response['Cache-Control'] = 'no-cache, no-store, must-revalidate'
            response['Pragma'] = 'no-cache'
            response['Expires'] = '0'
            response['X-Accel-Buffering'] = 'no'
            response['X-Content-Type-Options'] = 'nosniff'
            # 添加连接保持头部，防止过早断开
            # 注意：在本地开发服务器(runserver)中，wsgiref禁止手动设置Hop-by-hop headers(如Connection)
            # 只有在生产环境(Gunicorn/Nginx)下才需要显式设置
            if not settings.DEBUG:
                response['Connection'] = 'keep-alive'

            # 设置CORS头部 - 使用动态计算的cors_origin
            if cors_origin:
                response['Access-Control-Allow-Origin'] = cors_origin
            response['Access-Control-Allow-Credentials'] = 'true'
            response['Access-Control-Allow-Headers'] = 'Content-Type, Cache-Control'

            logger.info(f"SSE连接建立成功: task_id={task_id}, cors_origin={cors_origin}")
            return response

        except Exception as e:
            logger.error(f"SSE流式推送出错: {e}")
            import traceback
            traceback.print_exc()
            from django.http import HttpResponse
            # 获取允许的origin
            request_origin = request.META.get('HTTP_ORIGIN', 'unknown')

            def get_allowed_origin(origin):
                """严格白名单：仅当 origin 在 CORS_ALLOWED_ORIGINS（或本地开发默认）中才回显，
                避免反射任意 origin 与 Allow-Credentials: true 组合导致的跨域凭据滥用。"""
                allowed_origins = getattr(settings, 'CORS_ALLOWED_ORIGINS', []) or []
                local_defaults = ['http://localhost:3000', 'http://127.0.0.1:3000']
                if origin in allowed_origins or origin in local_defaults:
                    return origin
                return None

            cors_origin = get_allowed_origin(request_origin)
            response = HttpResponse(
                json.dumps({'error': f'流式推送失败: {str(e)}'}),
                status=500,
                content_type='application/json'
            )
            if cors_origin:
                response['Access-Control-Allow-Origin'] = cors_origin
            response['Access-Control-Allow-Credentials'] = 'true'
            return response

    @action(detail=True, methods=['post'])
    def cancel(self, request, task_id=None):
        """取消正在运行的任务"""
        try:
            # DRF会根据lookup_field自动从URL提取task_id并调用get_object()
            task = self.get_object()

            if task.status in ['completed', 'failed', 'cancelled']:
                return Response(
                    {'error': f'任务已经{task.get_status_display()}，无法取消'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            task.status = 'cancelled'
            task.save()

            return Response({
                'message': '任务已取消',
                'task_id': task.task_id,
                'status': task.status
            })

        except Exception as e:
            logger.error(f"取消任务时出错: {e}")
            return Response(
                {'error': f'取消任务失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'])
    def save_to_records(self, request, task_id=None):
        """保存测试用例到AI生成用例记录并导入到测试用例管理系统"""
        try:
            # DRF会根据lookup_field自动从URL提取task_id并调用get_object()
            task = self.get_object()

            if task.status != 'completed':
                return Response(
                    {'error': '只能保存已完成的测试用例生成任务'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            if not task.final_test_cases:
                return Response(
                    {'error': '没有最终测试用例可以保存'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # 检查是否已经保存过
            if hasattr(task, 'is_saved_to_records') and task.is_saved_to_records:
                return Response(
                    {'message': '测试用例已经保存到记录中', 'already_saved': True},
                    status=status.HTTP_200_OK
                )

            # 解析并导入测试用例到测试用例管理系统
            test_cases = self._parse_test_cases_content(task.final_test_cases)

            if not test_cases:
                return Response(
                    {'error': '未能从生成内容中解析出任何测试用例，请检查生成结果的格式'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            try:
                from apps.testcases.models import TestCase, TestCaseStep
                from apps.projects.models import Project
                from django.db import models, transaction

                # 优先使用任务关联的项目
                if task.project:
                    project = task.project
                    logger.info(f"使用任务关联的项目: {project.name}")
                else:
                    # 回退到项目选择逻辑
                    user = task.created_by
                    accessible_projects = Project.objects.filter(
                        models.Q(owner=user) | models.Q(members=user)
                    ).distinct()

                    # 尝试从前端获取项目ID
                    project_id = request.data.get('project_id')

                    if project_id:
                        try:
                            project = accessible_projects.get(id=project_id)
                        except Project.DoesNotExist:
                            # 如果指定项目不存在或无权限，使用第一个可访问的项目
                            project = accessible_projects.first()
                            if not project:
                                # 如果用户没有任何项目，创建默认项目
                                project = Project.objects.create(
                                    name="默认项目",
                                    owner=user,
                                    description='系统自动创建的默认项目'
                                )
                    else:
                        # 没有指定项目，使用第一个可访问的项目
                        project = accessible_projects.first()
                        if not project:
                            # 如果用户没有任何项目，创建默认项目
                            project = Project.objects.create(
                                name="默认项目",
                                owner=user,
                                description='系统自动创建的默认项目'
                            )

                adopted_count = 0
                with transaction.atomic():
                    for test_case in test_cases:
                        # 2026-12-16 设计方法溯源 tags（等价类/边界值/场景法…）
                        _dm = (test_case.get('design_method') or '').strip()
                        _tags = ['AI生成', f'source:{task.task_id}']
                        if _dm:
                            _tags.append(f'design:{_dm[:30]}')
                        tc = TestCase.objects.create(
                            project=project,
                            author=task.created_by,
                            title=test_case.get('scenario', '测试用例'),
                            description=test_case.get('scenario', ''),
                            preconditions=test_case.get('precondition', ''),
                            steps=test_case.get('steps', ''),
                            expected_result=test_case.get('expected', ''),
                            priority=map_priority(test_case.get('priority', '中')),
                            test_type='functional',
                            status='draft',
                            tags=_tags
                        )
                        # 写结构化步骤（从扁平 steps 文本拆分），与 batch_adopt 保持一致的模板
                        steps_text = test_case.get('steps', '')
                        if steps_text:
                            for step_data in split_steps_text(steps_text):
                                TestCaseStep.objects.create(
                                    testcase=tc,
                                    step_number=step_data['step_number'],
                                    action=step_data['action'],
                                    expected=step_data.get('expected', '')
                                )
                        adopted_count += 1

                logger.info(f"成功导入 {adopted_count} 条测试用例到项目 {project.name}")

            except Exception as import_error:
                logger.error(f"导入测试用例失败: {import_error}")
                # 导入失败：返回真实错误，且不要标记为已保存
                # （避免「界面显示成功、实际零入库」的静默失败）
                return Response(
                    {'error': f'导入测试用例失败: {str(import_error)}'},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR
                )

            # 仅当真实导入成功时才标记已保存
            task.is_saved_to_records = True
            task.saved_at = timezone.now()
            task.save(update_fields=['is_saved_to_records', 'saved_at'])

            return Response({
                'message': f'已成功导入 {adopted_count} 条测试用例到测试用例管理系统',
                'task_id': task.task_id,
                'saved_at': task.saved_at,
                'imported_count': adopted_count
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"保存测试用例到记录时出错: {e}")
            return Response(
                {'error': f'保存失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=False, methods=['get'])
    def saved_records(self, request):
        """获取已保存的测试用例记录列表"""
        try:
            # 获取已保存到记录的任务
            saved_tasks = TestCaseGenerationTask.objects.filter(
                is_saved_to_records=True,
                status='completed'
            ).order_by('-saved_at')

            # 序列化数据
            serializer = TestCaseGenerationTaskSerializer(saved_tasks, many=True)

            return Response({
                'message': '获取已保存记录成功',
                'records': serializer.data
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"获取已保存记录时出错: {e}")
            return Response(
                {'error': f'获取记录失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'], url_path='batch_adopt')
    def batch_adopt(self, request, task_id=None):
        """批量采纳任务的所有测试用例"""
        try:
            task = self.get_object()

            if task.status != 'completed':
                return Response(
                    {'error': '只能采纳已完成的测试用例生成任务'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            if not task.final_test_cases:
                return Response(
                    {'error': '没有最终测试用例可以采纳'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # 解析最终测试用例
            test_cases = self._parse_test_cases_content(task.final_test_cases)

            if not test_cases:
                return Response(
                    {'error': '无法解析测试用例内容'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # 导入到testcases应用（使用与单条采纳相同的逻辑）
            try:
                from apps.testcases.models import TestCase, TestCaseStep
                from apps.projects.models import Project
                from django.db import models

                # 优先使用任务关联的项目
                if task.project:
                    project = task.project
                    logger.info(f"使用任务关联的项目: {project.name}")
                else:
                    # 回退到项目选择逻辑
                    user = task.created_by
                    accessible_projects = Project.objects.filter(
                        models.Q(owner=user) | models.Q(members=user)
                    ).distinct()

                    # 尝试从前端获取项目ID
                    project_id = request.data.get('project_id')

                    if project_id:
                        try:
                            project = accessible_projects.get(id=project_id)
                        except Project.DoesNotExist:
                            project = accessible_projects.first()
                            if not project:
                                project = Project.objects.create(
                                    name="默认项目",
                                    owner=user,
                                    description='系统自动创建的默认项目'
                                )
                    else:
                        project = accessible_projects.first()
                        if not project:
                            project = Project.objects.create(
                                name="默认项目",
                                owner=user,
                                description='系统自动创建的默认项目'
                            )

                adopted_count = 0
                for test_case in test_cases:
                    # 2026-12-16 设计方法溯源 tags（等价类/边界值/场景法…）
                    _dm = (test_case.get('design_method') or '').strip()
                    _tags = ['AI生成', f'source:{task.task_id}']
                    if _dm:
                        _tags.append(f'design:{_dm[:30]}')
                    tc = TestCase.objects.create(
                        project=project,
                        author=task.created_by,
                        title=test_case.get('scenario', '测试用例'),
                        description=test_case.get('scenario', ''),
                        preconditions=test_case.get('precondition', ''),
                        steps=test_case.get('steps', ''),
                        expected_result=test_case.get('expected', ''),
                        priority=map_priority(test_case.get('priority', '中')),
                        test_type='functional',
                        status='draft',
                        tags=_tags
                    )
                    # 写结构化步骤（从扁平 steps 文本拆分）
                    steps_text = test_case.get('steps', '')
                    if steps_text:
                        parsed_steps = split_steps_text(steps_text)
                        for step_data in parsed_steps:
                            TestCaseStep.objects.create(
                                testcase=tc,
                                step_number=step_data['step_number'],
                                action=step_data['action'],
                                expected=step_data.get('expected', '')
                            )
                    adopted_count += 1

                # 写回任务记录标记（与 save_to_records 保持一致）：
                # 仅当本次采纳覆盖全部终稿用例时才标 is_saved_to_records=True，
                # 部分采纳（选满前）不标，避免 saved_records 误报已全量入库。
                if adopted_count == len(test_cases):
                    task.is_saved_to_records = True
                    task.saved_at = timezone.now()
                    task.save(update_fields=['is_saved_to_records', 'saved_at'])

                return Response({
                    'message': f'成功采纳 {adopted_count} 条测试用例到项目 "{project.name}"',
                    'adopted_count': adopted_count,
                    'project_name': project.name,
                    'is_saved_to_records': task.is_saved_to_records
                }, status=status.HTTP_200_OK)

            except Exception as import_error:
                logger.error(f"导入测试用例失败: {import_error}")
                return Response(
                    {'error': f'导入测试用例失败: {str(import_error)}'},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR
                )

        except Exception as e:
            logger.error(f"批量采纳测试用例时出错: {e}")
            return Response(
                {'error': f'批量采纳失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'], url_path='batch-adopt-selected')
    def batch_adopt_selected(self, request, task_id=None):
        """批量采纳选中的测试用例"""
        try:
            task = self.get_object()
            test_cases_data = request.data.get('test_cases', [])

            if not test_cases_data:
                return Response(
                    {'error': '没有提供要采纳的测试用例数据'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # 导入到testcases应用
            try:
                from apps.testcases.models import TestCase, TestCaseStep
                from apps.projects.models import Project
                from django.db import models

                # 优先使用任务关联的项目
                if task.project:
                    project = task.project
                    logger.info(f"使用任务关联的项目: {project.name}")
                else:
                    user = task.created_by
                    accessible_projects = Project.objects.filter(
                        models.Q(owner=user) | models.Q(members=user)
                    ).distinct()

                    project_id = request.data.get('project_id')

                    if project_id:
                        try:
                            project = accessible_projects.get(id=project_id)
                        except Project.DoesNotExist:
                            project = accessible_projects.first()
                            if not project:
                                project = Project.objects.create(
                                    name="默认项目",
                                    owner=user,
                                    description='系统自动创建的默认项目'
                                )
                    else:
                        project = accessible_projects.first()
                        if not project:
                            project = Project.objects.create(
                                name="默认项目",
                                owner=user,
                                description='系统自动创建的默认项目'
                            )

                adopted_count = 0
                for case_data in test_cases_data:
                    # 2026-12-16 设计方法溯源 tags（等价类/边界值/场景法…）
                    _dm = (case_data.get('design_method') or case_data.get('design') or '').strip()
                    _tags = ['AI生成', f'source:{task.task_id}']
                    if _dm:
                        _tags.append(f'design:{_dm[:30]}')
                    tc = TestCase.objects.create(
                        project=project,
                        author=task.created_by,
                        title=case_data.get('title', '测试用例'),
                        description=case_data.get('description', ''),
                        preconditions=case_data.get('preconditions', ''),
                        steps=case_data.get('steps', ''),
                        expected_result=case_data.get('expected_result', ''),
                        priority=map_priority(case_data.get('priority', 'P2')),
                        test_type=case_data.get('test_type', 'functional'),
                        status=case_data.get('status', 'draft'),
                        tags=_tags
                    )
                    # 写结构化步骤
                    steps_text = case_data.get('steps', '')
                    if steps_text:
                        parsed_steps = split_steps_text(steps_text)
                        for step_data in parsed_steps:
                            TestCaseStep.objects.create(
                                testcase=tc,
                                step_number=step_data['step_number'],
                                action=step_data['action'],
                                expected=step_data.get('expected', '')
                            )
                    adopted_count += 1

                # 写回任务记录标记（与 save_to_records 保持一致）：
                # 仅当本次采纳覆盖全部终稿用例时才标 is_saved_to_records=True，
                # 部分采纳（选满前）不标，避免 saved_records 误报已全量入库。
                total_final = len(self._parse_test_cases_content(task.final_test_cases or ''))
                if adopted_count == total_final:
                    task.is_saved_to_records = True
                    task.saved_at = timezone.now()
                    task.save(update_fields=['is_saved_to_records', 'saved_at'])

                return Response({
                    'message': f'成功采纳 {adopted_count} 条测试用例到项目 "{project.name}"',
                    'adopted_count': adopted_count,
                    'project_name': project.name,
                    'is_saved_to_records': task.is_saved_to_records
                }, status=status.HTTP_200_OK)

            except Exception as import_error:
                logger.error(f"导入选中测试用例失败: {import_error}")
                return Response(
                    {'error': f'导入测试用例失败: {str(import_error)}'},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR
                )

        except Exception as e:
            logger.error(f"批量采纳选中测试用例时出错: {e}")
            return Response(
                {'error': f'批量采纳失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'], url_path='batch_discard')
    def batch_discard(self, request, task_id=None):
        """批量弃用任务的所有测试用例 - 删除整个任务"""
        try:
            task = self.get_object()

            logger.info(f"开始批量弃用任务 {task.task_id}")

            # 直接删除整个任务记录
            task.delete()

            return Response({
                'message': '任务已被弃用并删除，不会再在列表中显示'
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"批量弃用任务时出错: {e}")
            return Response(
                {'error': f'批量弃用失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'], url_path='discard-selected-cases')
    def discard_selected_cases(self, request, task_id=None):
        """弃用选中的测试用例 - 从final_test_cases中删除"""
        try:
            task = self.get_object()
            case_indices = request.data.get('case_indices', [])

            if not case_indices:
                return Response(
                    {'error': '没有提供要弃用的测试用例索引'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            if not task.final_test_cases:
                return Response(
                    {'error': '任务没有最终测试用例'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            logger.info(f"开始弃用任务 {task.task_id} 的测试用例，索引: {case_indices}")

            # 解析现有的测试用例
            test_cases = self._parse_test_cases_content(task.final_test_cases)

            # 按索引从大到小排序，避免删除时索引变化
            case_indices.sort(reverse=True)

            discarded_count = 0
            for index in case_indices:
                if 0 <= index < len(test_cases):
                    removed_case = test_cases.pop(index)
                    discarded_count += 1
                    logger.debug(f"弃用测试用例 {index}: {removed_case.get('scenario', 'unknown')}")

            # 如果所有用例都被弃用了，删除整个任务
            if not test_cases:
                logger.info(f"任务 {task.task_id} 的所有用例都被弃用，删除任务")
                task.delete()
                return Response({
                    'message': f'已弃用 {discarded_count} 条测试用例，任务已被删除',
                    'discarded_count': discarded_count,
                    'task_deleted': True
                }, status=status.HTTP_200_OK)

            # 重新生成final_test_cases内容
            task.final_test_cases = self._reconstruct_test_cases_content(test_cases)
            task.save()

            logger.debug(f"重构后的测试用例内容: {task.final_test_cases[:200]}...")

            return Response({
                'message': f'已弃用 {discarded_count} 条测试用例',
                'discarded_count': discarded_count,
                'remaining_cases': len(test_cases),
                'task_deleted': False,
                'updated_test_cases': task.final_test_cases
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"弃用选中测试用例时出错: {e}")
            return Response(
                {'error': f'弃用失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'], url_path='discard-single-case')
    def discard_single_case(self, request, task_id=None):
        """弃用单个测试用例"""
        try:
            task = self.get_object()
            case_index = request.data.get('case_index')

            if case_index is None:
                return Response(
                    {'error': '没有提供测试用例索引'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            if not task.final_test_cases:
                return Response(
                    {'error': '任务没有最终测试用例'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            logger.info(f"开始弃用任务 {task.task_id} 的单个测试用例，索引: {case_index}")

            # 解析现有的测试用例
            test_cases = self._parse_test_cases_content(task.final_test_cases)

            if case_index < 0 or case_index >= len(test_cases):
                return Response(
                    {'error': f'测试用例索引 {case_index} 超出范围，总共有 {len(test_cases)} 个测试用例'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # 删除指定索引的测试用例
            removed_case = test_cases.pop(case_index)
            logger.debug(f"弃用测试用例 {case_index}: {removed_case.get('scenario', 'unknown')}")

            # 如果所有用例都被弃用了，删除整个任务
            if not test_cases:
                logger.info(f"任务 {task.task_id} 的所有用例都被弃用，删除任务")
                task.delete()
                return Response({
                    'message': '已弃用测试用例，任务已被删除',
                    'discarded_count': 1,
                    'task_deleted': True
                }, status=status.HTTP_200_OK)

            # 重新生成final_test_cases内容
            task.final_test_cases = self._reconstruct_test_cases_content(test_cases)
            task.save()

            logger.debug(f"单个弃用 - 重构后的测试用例内容: {task.final_test_cases[:200]}...")

            return Response({
                'message': '已弃用测试用例',
                'discarded_count': 1,
                'remaining_cases': len(test_cases),
                'task_deleted': False,
                'updated_test_cases': task.final_test_cases
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"弃用单个测试用例时出错: {e}")
            return Response(
                {'error': f'弃用失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'], url_path='update-test-cases')
    def update_test_cases(self, request, task_id=None):
        """更新测试用例内容"""
        try:
            task = self.get_object()

            final_test_cases = request.data.get('final_test_cases')
            if not final_test_cases:
                return Response(
                    {'error': '缺少final_test_cases参数'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            logger.info(f"开始更新任务 {task.task_id} 的测试用例内容")

            # 更新final_test_cases字段
            task.final_test_cases = final_test_cases
            task.save(update_fields=['final_test_cases'])

            logger.info(f"任务 {task.task_id} 测试用例更新成功")

            return Response({
                'message': '测试用例更新成功',
                'task_id': task.task_id,
                'final_test_cases': task.final_test_cases
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"更新测试用例时出错: {e}")
            return Response(
                {'error': f'更新失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['get'], url_path='export-xmind')
    def export_xmind(self, request, task_id=None):
        """导出 XMind 脑图（仅用标准库 zipfile+json 生成 .xmind 包，不引入任何新依赖）"""
        task = self.get_object()
        content = task.final_test_cases or ''
        test_cases = parse_test_cases_content(content)
        if not test_cases:
            return Response(
                {'error': '当前任务没有可导出的测试用例（终稿为空）'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # 构造 XMind content.json（根为数组；每个 sheet 一个 rootTopic）
        # 现代 .xmind = ZIP，内含 content.json（数组 schema）+ metadata.json
        node_counter = [0]

        def new_id(prefix='t'):
            node_counter[0] += 1
            return f'{prefix}-{node_counter[0]}'

        def make_topic(title, children=None):
            topic = {'id': new_id(), 'title': title}
            if children:
                topic['children'] = {'attached': children}
            return topic

        case_topics = []
        for idx, tc in enumerate(test_cases, start=1):
            scenario = (tc.get('scenario') or f'测试用例{idx}').strip()
            cid = (tc.get('caseId') or f'TC{str(idx).zfill(3)}').strip()
            precondition = (tc.get('precondition') or '').strip()
            steps = (tc.get('steps') or '').strip()
            expected = (tc.get('expected') or '').strip()
            priority = (tc.get('priority') or 'P2').strip()

            subtopics = []
            if precondition:
                subtopics.append(make_topic(f'前置条件: {precondition}'))
            if steps:
                subtopics.append(make_topic(f'测试步骤: {steps}'))
            if expected:
                subtopics.append(make_topic(f'预期结果: {expected}'))
            subtopics.append(make_topic(f'优先级: {priority}'))
            case_topics.append(make_topic(f'{cid} {scenario}', subtopics))

        root_topic = make_topic(task.title or 'AI生成测试用例', case_topics)

        content_doc = [{
            'id': 'sheet-1',
            'class': 'sheet',
            'title': 'Sheet 1',
            'rootTopic': root_topic,
        }]
        metadata_doc = {'creator': 'TestHub'}

        # 打包为 .xmind（ZIP）
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('content.json', json.dumps(content_doc, ensure_ascii=False, indent=2))
            zf.writestr('metadata.json', json.dumps(metadata_doc, ensure_ascii=False))
        buffer.seek(0)

        filename = f"测试用例_{task.task_id}.xmind"
        resp = HttpResponse(buffer.getvalue(), content_type='application/vnd.xmind.workbook')
        # M1: 同时提供 ASCII 回退名与 RFC 5987 编码的中文名，避免旧客户端乱码
        ascii_name = f"testcases_{task.task_id}.xmind"
        resp['Content-Disposition'] = (
            f"attachment; filename=\"{ascii_name}\"; "
            f"filename*=UTF-8''{quote(filename)}"
        )
        return resp

    @action(detail=True, methods=['post'], url_path='extract-scores')
    def extract_scores(self, request, task_id=None):
        """按需抽取结构化评分（M4：完成时不再同步调用 LLM，改为点开评分卡时按此接口抽取）。

        从 review_feedback 发起一次独立非流式调用，best-effort 写回 review_scores；
        网络/网关异常或解析失败时返回 review_scores=None，不影响任务本身。
        """
        task = self.get_object()
        if not task.review_feedback:
            return Response(
                {'review_scores': None, 'message': '无评审报告，无法抽取评分'},
                status=status.HTTP_200_OK
            )
        # 同步上下文预读 ORM 字段，避免 async 内触发 SynchronousOnlyOperation
        config = task.reviewer_model_config
        feedback = task.review_feedback or ''
        scores = None
        loop = asyncio.new_event_loop()
        try:
            scores = loop.run_until_complete(
                asyncio.wait_for(
                    _aextract_review_scores(task, config=config, feedback=feedback),
                    timeout=45
                )
            )
        except Exception as e:
            logger.warning(f"任务 {task.task_id} 按需抽取评分失败（已忽略）: {e}")
        finally:
            loop.close()
        if scores:
            task.review_scores = scores
            task.save(update_fields=['review_scores'])
        return Response({'review_scores': scores}, status=status.HTTP_200_OK)

    def _parse_test_cases_content(self, content):
        """解析测试用例内容 - 代理到 case_parser 模块级函数"""
        return parse_test_cases_content(content)

    def _parse_table_format(self, content):
        """解析表格格式 - 代理到 case_parser"""
        return parse_table_format(content)

    def _parse_text_format(self, content):
        """解析文本格式 - 代理到 case_parser"""
        return parse_text_format(content)

    def _extract_field_value(self, line):
        """提取字段值 - 代理到 case_parser"""
        return extract_field_value(line)

    def _reconstruct_test_cases_content(self, test_cases):
        """重新构建测试用例内容 - 保持原有格式和编号"""
        if not test_cases:
            return ""

        # 检查是否有caseId字段，如果有，说明是表格格式
        has_case_ids = any(test_case.get('caseId') for test_case in test_cases)

        if has_case_ids:
            # 重构为表格格式，保持原有编号
            return self._reconstruct_table_format(test_cases)
        else:
            # 重构为文本格式
            return self._reconstruct_text_format(test_cases)

    def _reconstruct_table_format(self, test_cases):
        """重构为表格格式。

        2026-12-16：任一用例带 design_method（第 9 列「设计方法」）时输出 9 列表格，
        与 tester.md 新版提示词的输出格式对齐；其余情况维持原 8/7 列。
        """
        content_lines = []
        content_lines.append("```markdown")

        # 检查是否有任何测试用例包含steps字段
        has_steps = any(
            test_case.get('steps') and test_case.get('steps') != '参考测试目标执行相应操作' for test_case in test_cases)
        has_design_method = any((test_case.get('design_method') or '').strip() for test_case in test_cases)

        if has_steps and has_design_method:
            # 9 列：带测试步骤 + 设计方法（2026-12-16 提示词改造输出格式）
            content_lines.append(
                "| 用例ID | 测试目标 | 前置条件 | 测试步骤 | 预期结果 | 优先级 | 测试类型 | 测试数据 | 设计方法 |")
            content_lines.append("|--------|--------|--------|--------|--------|--------|--------|--------|--------|")

            for test_case in test_cases:
                case_id = test_case.get('caseId', '')
                scenario = test_case.get('scenario', '')
                precondition = test_case.get('precondition', '')
                steps = test_case.get('steps', '参考测试目标执行相应操作')
                expected = test_case.get('expected', '')
                priority = test_case.get('priority', 'P2')
                design_method = (test_case.get('design_method') or '').strip()

                # 保持原有格式，将换行符转换为<br>
                precondition = precondition.replace('\n', '<br>')
                steps = steps.replace('\n', '<br>')
                expected = expected.replace('\n', '<br>')

                content_lines.append(
                    f"| {case_id} | {scenario} | {precondition} | {steps} | {expected} | {priority} | 功能验证 | - | {design_method} |")
        elif has_steps:
            # 包含测试步骤的表格格式
            content_lines.append(
                "| 用例ID | 测试目标 | 前置条件 | 测试步骤 | 预期结果 | 优先级 | 测试类型 | 关联需求 |")
            content_lines.append("|--------|--------|--------|--------|--------|--------|--------|--------|")

            for test_case in test_cases:
                case_id = test_case.get('caseId', '')
                scenario = test_case.get('scenario', '')
                precondition = test_case.get('precondition', '')
                steps = test_case.get('steps', '参考测试目标执行相应操作')
                expected = test_case.get('expected', '')
                priority = test_case.get('priority', 'P2')

                # 保持原有格式，将换行符转换为<br>
                precondition = precondition.replace('\n', '<br>')
                steps = steps.replace('\n', '<br>')
                expected = expected.replace('\n', '<br>')

                content_lines.append(
                    f"| {case_id} | {scenario} | {precondition} | {steps} | {expected} | {priority} | 功能验证 | 需求1 |")
        elif has_design_method:
            # 无步骤但带设计方法：7+1 列
            content_lines.append(
                "| 用例ID | 测试目标 | 前置条件 | 预期结果 | 优先级 | 测试类型 | 关联需求 | 设计方法 |")
            content_lines.append("|--------|--------|--------|--------|--------|--------|--------|--------|")

            for test_case in test_cases:
                case_id = test_case.get('caseId', '')
                scenario = test_case.get('scenario', '')
                precondition = test_case.get('precondition', '')
                expected = test_case.get('expected', '')
                priority = test_case.get('priority', 'P2')
                design_method = (test_case.get('design_method') or '').strip()

                precondition = precondition.replace('\n', '<br>')
                expected = expected.replace('\n', '<br>')

                content_lines.append(
                    f"| {case_id} | {scenario} | {precondition} | {expected} | {priority} | 功能验证 | 需求1 | {design_method} |")
        else:
            # 原始格式（没有测试步骤列）
            content_lines.append("| 用例ID | 测试目标 | 前置条件 | 预期结果 | 优先级 | 测试类型 | 关联需求 |")
            content_lines.append("|--------|--------|--------|--------|--------|--------|--------|")

            for test_case in test_cases:
                case_id = test_case.get('caseId', '')
                scenario = test_case.get('scenario', '')
                precondition = test_case.get('precondition', '')
                expected = test_case.get('expected', '')
                priority = test_case.get('priority', 'P2')

                # 保持原有格式，将换行符转换为<br>
                precondition = precondition.replace('\n', '<br>')
                expected = expected.replace('\n', '<br>')

                content_lines.append(
                    f"| {case_id} | {scenario} | {precondition} | {expected} | {priority} | 功能验证 | 需求1 |")

        content_lines.append("```")
        return "\n".join(content_lines)

    def _reconstruct_text_format(self, test_cases):
        """重构为文本格式"""
        content_lines = []
        for test_case in test_cases:
            # 获取原有的scenario
            scenario = test_case.get('scenario', '未命名测试用例')

            # 确保scenario能被前端正确识别
            # 如果scenario不是以数字开头或不包含"测试用例"，则添加标识
            if not (bool(re.match(r'^\d+[\.\)、]', scenario)) or
                    '测试用例' in scenario or
                    'Test Case' in scenario):
                # 添加"测试用例:"前缀确保能被识别
                content_lines.append(f"\n测试用例: {scenario}")
            else:
                content_lines.append(f"\n{scenario}")

            if test_case.get('precondition'):
                content_lines.append(f"前置条件: {test_case['precondition']}")

            if test_case.get('steps'):
                content_lines.append(f"测试步骤: {test_case['steps']}")

            if test_case.get('expected'):
                content_lines.append(f"预期结果: {test_case['expected']}")

            if test_case.get('priority'):
                content_lines.append(f"优先级: {test_case['priority']}")

            content_lines.append("")  # 空行分隔

        return "\n".join(content_lines)

    @action(detail=False, methods=['get'])
    def statistics(self, request):
        """获取测试用例生成任务的统计信息"""
        try:
            # 获取查询参数
            status_param = request.query_params.get('status')
            created_by = request.query_params.get('created_by')

            # 构建查询
            queryset = TestCaseGenerationTask.objects.all()

            if status_param:
                queryset = queryset.filter(status=status_param)

            if created_by:
                queryset = queryset.filter(created_by_id=created_by)

            # 使用聚合查询获取统计信息
            from django.db.models import Count

            stats = queryset.aggregate(
                total=Count('id'),
                completed=Count('id', filter=models.Q(status='completed')),
                pending=Count('id', filter=models.Q(status='pending')),
                generating=Count('id', filter=models.Q(status='generating')),
                reviewing=Count('id', filter=models.Q(status='reviewing')),
                revising=Count('id', filter=models.Q(status='revising')),
                failed=Count('id', filter=models.Q(status='failed')),
                cancelled=Count('id', filter=models.Q(status='cancelled'))
            )

            # 计算运行中的任务（pending + generating + reviewing + revising）
            stats['running'] = (
                    stats['pending'] + stats['generating'] +
                    stats['reviewing'] + stats['revising']
            )

            return Response({
                'total': stats['total'],
                'completed': stats['completed'],
                'running': stats['running'],
                'failed': stats['failed'],
                'pending': stats['pending'],
                'generating': stats['generating'],
                'reviewing': stats['reviewing'],
                'revising': stats['revising'],
                'cancelled': stats['cancelled']
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"获取统计信息时出错: {e}")
            return Response(
                {'error': f'获取统计信息失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class ConfigStatusViewSet(viewsets.ViewSet):
    """配置状态检查视图集"""
    permission_classes = [IsAuthenticated]

    @action(detail=False, methods=['get'])
    def check(self, request):
        """检查AI配置状态"""
        try:
            # 检查AI模型配置
            ai_model_configs = AIModelConfig.objects.filter(
                role__in=['writer', 'reviewer']
            ).exclude(role__in=['browser_use_text', 'browser_use_vision'])

            # 检查writer模型配置
            writer_model_enabled = ai_model_configs.filter(
                role='writer',
                is_active=True
            ).first()

            writer_model_disabled = ai_model_configs.filter(
                role='writer',
                is_active=False
            ).first()

            # 检查reviewer模型配置
            reviewer_model_enabled = ai_model_configs.filter(
                role='reviewer',
                is_active=True
            ).first()

            reviewer_model_disabled = ai_model_configs.filter(
                role='reviewer',
                is_active=False
            ).first()

            # 检查writer提示词配置
            writer_prompt_enabled = PromptConfig.objects.filter(
                prompt_type='writer',
                is_active=True
            ).first()

            writer_prompt_disabled = PromptConfig.objects.filter(
                prompt_type='writer',
                is_active=False
            ).first()

            # 检查reviewer提示词配置
            reviewer_prompt_enabled = PromptConfig.objects.filter(
                prompt_type='reviewer',
                is_active=True
            ).first()

            reviewer_prompt_disabled = PromptConfig.objects.filter(
                prompt_type='reviewer',
                is_active=False
            ).first()

            # 判断必需配置（writer）
            writer_configured = (
                    writer_model_enabled is not None and
                    writer_prompt_enabled is not None
            )

            # 判断可选配置（reviewer）
            reviewer_configured = (
                    reviewer_model_enabled is not None and
                    reviewer_prompt_enabled is not None
            )

            # 检查生成行为配置
            generation_config = GenerationConfig.get_active_config()

            # 判断是否有禁用的配置
            has_disabled = (
                    writer_model_disabled is not None or
                    writer_prompt_disabled is not None or
                    reviewer_model_disabled is not None or
                    reviewer_prompt_disabled is not None
            )

            # 判断整体状态
            if writer_configured:
                if has_disabled:
                    overall_status = 'disabled'
                    message = '配置完整，但部分配置处于禁用状态'
                else:
                    overall_status = 'enabled'
                    message = '配置完整且已启用'
            else:
                # writer配置不完整
                if writer_model_enabled or writer_prompt_enabled:
                    overall_status = 'disabled'
                    message = '检测到已配置但未启用的配置'
                else:
                    overall_status = 'not_configured'
                    message = '尚未配置AI模型和提示词'

            # 构建返回数据
            response_data = {
                'overall_status': overall_status,
                'message': message,
                'writer_model': {
                    'configured': writer_model_enabled is not None or writer_model_disabled is not None,
                    'enabled': writer_model_enabled is not None,
                    'name': (writer_model_enabled or writer_model_disabled).name if (
                            writer_model_enabled or writer_model_disabled) else None,
                    'provider': (writer_model_enabled or writer_model_disabled).get_model_type_display() if (
                            writer_model_enabled or writer_model_disabled) else None,
                    'id': (writer_model_enabled or writer_model_disabled).id if (
                            writer_model_enabled or writer_model_disabled) else None,
                    'required': True
                },
                'writer_prompt': {
                    'configured': writer_prompt_enabled is not None or writer_prompt_disabled is not None,
                    'enabled': writer_prompt_enabled is not None,
                    'name': (writer_prompt_enabled or writer_prompt_disabled).name if (
                            writer_prompt_enabled or writer_prompt_disabled) else None,
                    'id': (writer_prompt_enabled or writer_prompt_disabled).id if (
                            writer_prompt_enabled or writer_prompt_disabled) else None,
                    'required': True
                },
                'reviewer_model': {
                    'configured': reviewer_model_enabled is not None or reviewer_model_disabled is not None,
                    'enabled': reviewer_model_enabled is not None,
                    'name': (reviewer_model_enabled or reviewer_model_disabled).name if (
                            reviewer_model_enabled or reviewer_model_disabled) else None,
                    'id': (reviewer_model_enabled or reviewer_model_disabled).id if (
                            reviewer_model_enabled or reviewer_model_disabled) else None,
                    'required': False
                },
                'reviewer_prompt': {
                    'configured': reviewer_prompt_enabled is not None or reviewer_prompt_disabled is not None,
                    'enabled': reviewer_prompt_enabled is not None,
                    'name': (reviewer_prompt_enabled or reviewer_prompt_disabled).name if (
                            reviewer_prompt_enabled or reviewer_prompt_disabled) else None,
                    'id': (reviewer_prompt_enabled or reviewer_prompt_disabled).id if (
                            reviewer_prompt_enabled or reviewer_prompt_disabled) else None,
                    'required': False
                },
                'generation_config': {
                    'configured': generation_config is not None,
                    'enabled': generation_config is not None,
                    'name': generation_config.name if generation_config else None,
                    'id': generation_config.id if generation_config else None,
                    'required': True,
                    'default_output_mode': generation_config.default_output_mode if generation_config else None,
                    'enable_auto_review': generation_config.enable_auto_review if generation_config else None
                }
            }

            return Response(response_data, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"检查配置状态失败: {e}")
            return Response({
                'error': f'检查配置状态失败: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)