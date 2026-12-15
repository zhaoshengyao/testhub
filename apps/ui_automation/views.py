from rest_framework import viewsets, status
from rest_framework.decorators import action, api_view
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django.contrib.auth import get_user_model
from django.shortcuts import get_object_or_404
from django.http import HttpResponse, FileResponse, HttpResponseNotFound
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters
from django.db import models
from django.conf import settings
from django.utils import timezone
import logging
import json
import re
import random
import time
import os
import mimetypes
import traceback
import threading
import io
import base64
from datetime import datetime

from apps.projects.models import Project
from .models import (
    LocatorStrategy, Element, TestScript, TestSuite,
    TestSuiteScript, TestExecution, Screenshot,
    ElementGroup, PageObject, PageObjectElement, ScriptStep, ScriptElementUsage,
    TestCase, TestCaseStep, TestCaseExecution, OperationRecord,
    UiScheduledTask, UiNotificationLog, UiTaskNotificationSetting,
    AICase, AIExecutionRecord,
    RecordingSession, RecordingEvent
)
from .serializers import (
    LocatorStrategySerializer,
    ElementSerializer, ElementEnhancedSerializer,
    TestScriptSerializer, TestScriptCreateSerializer, TestScriptUpdateSerializer,
    TestSuiteSerializer, TestSuiteCreateSerializer, TestSuiteUpdateSerializer, TestSuiteWithScriptsSerializer,
    TestSuiteScriptSerializer, TestSuiteTestCaseSerializer,
    TestExecutionSerializer, TestExecutionCreateSerializer,
    ScreenshotSerializer,
    ElementGroupSerializer, ElementGroupCreateSerializer,
    PageObjectSerializer, PageObjectCreateSerializer, PageObjectElementSerializer,
    ScriptStepSerializer, ScriptElementUsageSerializer,
    ScriptAnalysisSerializer, ElementValidationSerializer, CodeGenerationSerializer,
    TestCaseSerializer, TestCaseStepSerializer, TestCaseExecutionSerializer, TestCaseRunSerializer,
    OperationRecordSerializer,
    UiScheduledTaskSerializer, UiNotificationLogSerializer, UiTaskNotificationSettingSerializer,
    AICaseSerializer, AIExecutionRecordSerializer
)
from .operation_logger import log_operation
from .execution_orchestrator import (
    prepare_steps_data,
    build_step_start_logs, build_steps_header_logs, build_cleanup_logs,
    build_browser_closed_log, build_completion_log, build_no_steps_warning,
    record_step_result, record_step_failure, record_step_failure_simple,
    record_step_exception,
    add_failure_screenshot, add_manual_screenshot, add_exception_screenshot,
    resolve_playwright_browser, save_execution_result,
)
from apps.core.notification_service import NotificationService
from apps.core.message_templates import MessageTemplates

logger = logging.getLogger(__name__)
User = get_user_model()


def extract_step_info(s, step_index):
    """
    提取 AgentHistory 步骤的可读描述。

    2026-11-16 修复：browser-use 0.10.1 的步骤字段是 `model_output.action`，
    旧实现只认 `s.action`，落库后 action 是 pydantic 对象的 str()；更糟的是
    收尾代码查 `history.steps`（实际是 `.history`），导致 steps_completed 恒为空。
    现在统一走 ai_execution_helpers.format_agent_action，与执行日志同一口径。
    """
    from .ai_execution_helpers import format_agent_action

    step_info = {'step': step_index, 'step_number': step_index}

    output = getattr(s, 'model_output', None)
    actions = getattr(output, 'action', None) if output is not None else None
    if actions is None:
        actions = getattr(s, 'action', None)

    if isinstance(actions, str):
        step_info['action'] = actions
    elif isinstance(actions, dict):
        step_info['action'] = format_agent_action(actions)
    elif isinstance(actions, (list, tuple)):
        step_info['action'] = ' | '.join(format_agent_action(a) for a in actions) or '（本步无动作）'
    elif actions is not None:
        step_info['action'] = format_agent_action(actions)
    elif hasattr(s, '__dict__'):
        step_info['action'] = str(s.__dict__)[:1000]
    else:
        step_info['action'] = f"<Action: {getattr(s, '__name__', 'unknown action')}>" if callable(s) else str(s)

    if output is not None:
        thinking = getattr(output, 'thinking', None) or getattr(output, 'next_goal', None)
        if thinking:
            step_info['thinking'] = str(thinking)[:1000]

    results = getattr(s, 'result', None)
    if isinstance(results, (list, tuple)):
        messages = []
        has_error = False
        for result in results:
            if getattr(result, 'error', None):
                has_error = True
                messages.append(str(result.error))
            elif getattr(result, 'extracted_content', None):
                messages.append(str(result.extracted_content))
        if messages:
            step_info['result'] = ' | '.join(messages)[:1000]
        if has_error:
            step_info['status'] = 'failed'

    state = getattr(s, 'state', None)
    for key in ('url', 'title', 'screenshot_path'):
        value = getattr(state, key, None)
        if value:
            step_info[key] = str(value)

    return step_info


from apps.core.pagination import StandardPagination


class LocatorStrategyViewSet(viewsets.ModelViewSet):
    queryset = LocatorStrategy.objects.all()
    permission_classes = [IsAuthenticated]
    serializer_class = LocatorStrategySerializer
    ordering = ['id']


class ElementViewSet(viewsets.ModelViewSet):
    queryset = Element.objects.all()
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ['project', 'locator_strategy', 'element_type', 'validation_status', 'group']
    search_fields = ['name', 'description', 'page', 'component_name']

    def get_serializer_class(self):
        if self.action in ['list', 'retrieve']:
            return ElementEnhancedSerializer
        return ElementSerializer

    def get_queryset(self):
        # 只显示用户有权限访问的项目的元素
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return Element.objects.filter(project__in=accessible_projects).select_related(
            'project', 'group', 'locator_strategy', 'created_by', 'parent_element'
        ).prefetch_related('script_usages__script').order_by('page', 'name')

    def filter_queryset(self, queryset):
        # 先应用默认的过滤器
        queryset = super().filter_queryset(queryset)

        # 处理页面筛选（使用page_name参数避免与分页page冲突）
        page_name = self.request.query_params.get('page_name', None)
        if page_name:
            queryset = queryset.filter(page=page_name)

        return queryset

    def perform_create(self, serializer):
        # 创建元素时自动设置创建人
        instance = serializer.save(created_by=self.request.user)
        # 记录操作
        log_operation('create', 'element', instance.id, instance.name, self.request.user)

    def perform_update(self, serializer):
        instance = serializer.save()
        # 记录操作
        log_operation('edit', 'element', instance.id, instance.name, self.request.user)

    def perform_destroy(self, instance):
        # 记录操作（在删除前记录）
        log_operation('delete', 'element', instance.id, instance.name, self.request.user)
        instance.delete()

    @action(detail=True, methods=['post'])
    def validate_locator(self, request, pk=None):
        """验证元素定位器有效性"""
        element = self.get_object()

        # 这里可以集成实际的浏览器验证逻辑
        # 现在只是模拟验证
        validation_result = self._perform_element_validation(element)

        element.validation_status = 'VALID' if validation_result['is_valid'] else 'INVALID'
        element.validation_message = validation_result['validation_message']
        element.last_validated = timezone.now()
        element.save()

        serializer = ElementValidationSerializer(validation_result)
        return Response(serializer.data)

    @action(detail=True, methods=['get'])
    def usages(self, request, pk=None):
        """获取元素在脚本中的使用情况"""
        element = self.get_object()
        usages = ScriptElementUsage.objects.filter(element=element).select_related('script')
        serializer = ScriptElementUsageSerializer(usages, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def tree(self, request):
        """获取元素树形结构"""
        project_id = request.query_params.get('project')
        if not project_id:
            return Response({'error': '需要指定项目ID'}, status=status.HTTP_400_BAD_REQUEST)

        elements = self.get_queryset().filter(project_id=project_id)
        tree_data = self._build_element_tree(elements)
        return Response(tree_data)

    @action(detail=True, methods=['post'])
    def add_backup_locator(self, request, pk=None):
        """添加备用定位器"""
        element = self.get_object()
        strategy = request.data.get('strategy')
        value = request.data.get('value')

        if not strategy or not value:
            return Response({'error': '策略和值都是必需的'}, status=status.HTTP_400_BAD_REQUEST)

        backup_locators = element.backup_locators or []
        backup_locators.append({'strategy': strategy, 'value': value})
        element.backup_locators = backup_locators
        element.save()

        return Response({'message': '备用定位器添加成功'})

    @action(detail=True, methods=['post'])
    def generate_suggestions(self, request, pk=None):
        """生成元素使用建议"""
        element = self.get_object()
        suggestions = self._generate_element_suggestions(element)
        return Response({'suggestions': suggestions})

    @action(detail=False, methods=['get'])
    def duplicates(self, request):
        """检测同项目内定位表达式完全相同的重复元素（WP5 元素去重）。"""
        from django.db.models import Count
        from .models import ScriptStep, TestCaseStep

        project_id = request.query_params.get('project')
        if not project_id:
            return Response({'error': '需要指定项目ID'}, status=status.HTTP_400_BAD_REQUEST)

        dup_keys = (Element.objects.filter(project_id=project_id)
                    .values('locator_strategy', 'locator_value')
                    .annotate(cnt=Count('id')).filter(cnt__gt=1))
        groups = []
        for key in dup_keys:
            members = list(Element.objects.filter(
                project_id=project_id,
                locator_strategy_id=key['locator_strategy'],
                locator_value=key['locator_value']).select_related('locator_strategy'))
            members_data = [{
                'id': el.id,
                'name': el.name,
                'page': el.page,
                'usage_count': el.usage_count,
                # TestCaseStep 的元素外键字段名为 element；ScriptStep 为 target_element
                'step_count': (TestCaseStep.objects.filter(element=el).count()
                               + ScriptStep.objects.filter(target_element=el).count()),
            } for el in members]
            groups.append({
                'locator_strategy': members[0].locator_strategy.name if members else '',
                'locator_value': key['locator_value'],
                'members': members_data,
                'total_steps': sum(m['step_count'] for m in members_data),
            })
        groups.sort(key=lambda g: (-g['total_steps'], g['locator_value']))
        return Response({'groups': groups, 'total_groups': len(groups)})

    @action(detail=False, methods=['post'], url_path='merge')
    def merge_duplicates(self, request):
        """合并重复元素：保留 primary，重复元素的步骤引用迁移后删除（WP5 元素去重）。"""
        from django.db import transaction
        from .models import ScriptStep, TestCaseStep

        primary_id = request.data.get('primary_id')
        duplicate_ids = request.data.get('duplicate_ids') or []
        if not primary_id or not duplicate_ids:
            return Response({'error': 'primary_id 和 duplicate_ids 都是必需的'},
                            status=status.HTTP_400_BAD_REQUEST)
        if primary_id in duplicate_ids:
            return Response({'error': '保留元素不能出现在待合并列表中'},
                            status=status.HTTP_400_BAD_REQUEST)
        primary = Element.objects.filter(id=primary_id).first()
        if not primary:
            return Response({'error': '保留元素不存在'}, status=status.HTTP_400_BAD_REQUEST)
        duplicates = list(Element.objects.filter(
            id__in=duplicate_ids, project=primary.project))
        if len(duplicates) != len(set(duplicate_ids)):
            return Response({'error': '部分待合并元素不存在或与保留元素不在同一项目'},
                            status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            moved_steps = 0
            for dup in duplicates:
                moved_steps += TestCaseStep.objects.filter(
                    element=dup).update(element=primary)
                moved_steps += ScriptStep.objects.filter(
                    target_element=dup).update(target_element=primary)
                primary.usage_count += dup.usage_count
                log_operation('merge', 'element', dup.id, dup.name, request.user)
                dup.delete()
            primary.is_unique = True
            primary.save(update_fields=['usage_count', 'is_unique'])
        log_operation('merge', 'element', primary.id, primary.name, request.user)
        return Response({
            'message': f'合并完成：{len(duplicates)} 个重复元素已并入「{primary.name}」，'
                       f'迁移 {moved_steps} 个步骤引用',
            'merged_count': len(duplicates),
            'moved_steps': moved_steps,
            'primary_id': primary.id,
        })

    def _perform_element_validation(self, element):
        """执行元素验证（模拟实现）"""
        try:
            # 这里可以集成实际的浏览器自动化工具进行验证
            # 现在只是简单的语法检查
            is_valid = True
            message = "定位器验证通过"
            suggestions = []

            # 简单的语法检查
            if element.locator_strategy.name == 'css':
                if not element.locator_value.strip():
                    is_valid = False
                    message = "CSS选择器不能为空"
            elif element.locator_strategy.name == 'xpath':
                if not element.locator_value.strip():
                    is_valid = False
                    message = "XPath表达式不能为空"

            return {
                'is_valid': is_valid,
                'validation_message': message,
                'suggestions': suggestions
            }
        except Exception as e:
            return {
                'is_valid': False,
                'validation_message': f'验证过程中出现错误: {str(e)}',
                'suggestions': []
            }

    def _build_element_tree(self, elements):
        """构建元素树形结构 - 返回元素列表而不是页面分组，因为前端会自己处理页面关联"""
        element_data_list = []
        for element in elements:
            element_data = {
                'id': element.id,
                'name': element.name,
                'type': 'element',
                'element_type': element.element_type,
                'locator_strategy': element.locator_strategy.name if element.locator_strategy else None,
                'locator_value': element.locator_value,
                'validation_status': element.validation_status,
                'usage_count': element.usage_count,
                'group_id': element.group_id,  # 用于前端关联到页面
                'page': element.page,  # 保留向后兼容
                'children': []
            }
            element_data_list.append(element_data)

        return element_data_list

    def _generate_element_suggestions(self, element):
        """生成元素使用建议"""
        suggestions = []

        # 基于元素类型生成建议
        if element.element_type == 'INPUT':
            suggestions.append("建议为输入框元素添加清空和输入验证操作")
        elif element.element_type == 'BUTTON':
            suggestions.append("建议验证按钮点击后的页面跳转或状态变化")
        elif element.element_type == 'DROPDOWN':
            suggestions.append("建议测试下拉框的所有选项")

        # 基于使用频率生成建议
        if element.usage_count == 0:
            suggestions.append("此元素尚未在任何脚本中使用，考虑是否需要删除")
        elif element.usage_count > 10:
            suggestions.append("此元素使用频率较高，建议添加到页面对象中以提高复用性")

        return suggestions


class ElementGroupViewSet(viewsets.ModelViewSet):
    queryset = ElementGroup.objects.all()
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ['project', 'parent_group']
    search_fields = ['name', 'description']

    def get_serializer_class(self):
        if self.action == 'create':
            return ElementGroupCreateSerializer
        return ElementGroupSerializer

    def get_queryset(self):
        # 只显示用户有权限访问的项目的元素分组
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return ElementGroup.objects.filter(project__in=accessible_projects).select_related('project',
                                                                                           'parent_group').order_by(
            'order', 'name')

    @action(detail=False, methods=['get'])
    def tree(self, request):
        """获取分组树形结构"""
        project_id = request.query_params.get('project')
        if not project_id:
            return Response({'error': '需要指定项目ID'}, status=status.HTTP_400_BAD_REQUEST)

        groups = self.get_queryset().filter(project_id=project_id, parent_group__isnull=True)
        serializer = ElementGroupSerializer(groups, many=True)
        return Response(serializer.data)


class PageObjectViewSet(viewsets.ModelViewSet):
    queryset = PageObject.objects.all()
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ['project']
    search_fields = ['name', 'class_name', 'description']

    def get_serializer_class(self):
        if self.action == 'create':
            return PageObjectCreateSerializer
        return PageObjectSerializer

    def get_queryset(self):
        # 只显示用户有权限访问的项目的页面对象
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return PageObject.objects.filter(project__in=accessible_projects).select_related(
            'project', 'created_by'
        ).prefetch_related('page_object_elements__element').order_by('-created_at')

    @action(detail=True, methods=['post'])
    def generate_code(self, request, pk=None):
        """生成页面对象代码"""
        page_object = self.get_object()
        serializer = CodeGenerationSerializer(data=request.data)

        if serializer.is_valid():
            language = serializer.validated_data['language']
            framework = serializer.validated_data['framework']
            include_comments = serializer.validated_data['include_comments']

            try:
                generated_code = page_object.generate_code(language)

                # 保存生成的代码模板
                page_object.template_code = generated_code
                page_object.save()

                return Response({
                    'code': generated_code,
                    'language': language,
                    'framework': framework
                })
            except Exception as e:
                return Response({
                    'error': f'代码生成失败: {str(e)}'
                }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'])
    def add_element(self, request, pk=None):
        """向页面对象添加元素"""
        page_object = self.get_object()
        serializer = PageObjectElementSerializer(data=request.data)

        if serializer.is_valid():
            serializer.save(page_object=page_object)
            return Response(serializer.data, status=status.HTTP_201_CREATED)

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['get'])
    def elements(self, request, pk=None):
        """获取页面对象的所有元素"""
        page_object = self.get_object()
        po_elements = page_object.page_object_elements.select_related('element').all()
        serializer = PageObjectElementSerializer(po_elements, many=True)
        return Response(serializer.data)


class PageObjectElementViewSet(viewsets.ModelViewSet):
    queryset = PageObjectElement.objects.all()
    permission_classes = [IsAuthenticated]
    serializer_class = PageObjectElementSerializer

    def get_queryset(self):
        # 只显示用户有权限访问的页面对象元素
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return PageObjectElement.objects.filter(
            page_object__project__in=accessible_projects
        ).select_related('page_object', 'element').order_by('id')


class ScriptStepViewSet(viewsets.ModelViewSet):
    queryset = ScriptStep.objects.all()
    permission_classes = [IsAuthenticated]
    serializer_class = ScriptStepSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['script', 'action_type', 'target_element', 'page_object']

    def get_queryset(self):
        # 只显示用户有权限访问的脚本步骤
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return ScriptStep.objects.filter(
            script__project__in=accessible_projects
        ).select_related('script', 'target_element', 'page_object').order_by('step_order')

    @action(detail=False, methods=['post'])
    def batch_create(self, request):
        """批量创建脚本步骤"""
        steps_data = request.data.get('steps', [])
        created_steps = []

        for step_data in steps_data:
            serializer = ScriptStepSerializer(data=step_data)
            if serializer.is_valid():
                step = serializer.save()
                created_steps.append(step)
            else:
                return Response({
                    'error': f'步骤创建失败: {serializer.errors}'
                }, status=status.HTTP_400_BAD_REQUEST)

        response_serializer = ScriptStepSerializer(created_steps, many=True)
        return Response(response_serializer.data, status=status.HTTP_201_CREATED)


class ScriptElementUsageViewSet(viewsets.ModelViewSet):
    queryset = ScriptElementUsage.objects.all()
    permission_classes = [IsAuthenticated]
    serializer_class = ScriptElementUsageSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['script', 'element', 'usage_type']

    def get_queryset(self):
        # 只显示用户有权限访问的脚本元素使用记录
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return ScriptElementUsage.objects.filter(
            script__project__in=accessible_projects
        ).select_related('script', 'element').order_by('script', 'line_number')

    @action(detail=False, methods=['post'])
    def analyze_script(self, request):
        """分析脚本中的元素使用情况"""
        script_id = request.data.get('script_id')
        if not script_id:
            return Response({'error': '需要指定脚本ID'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            script = TestScript.objects.get(id=script_id)
            analysis_result = self._analyze_script_elements(script)

            serializer = ScriptAnalysisSerializer(analysis_result)
            return Response(serializer.data)
        except TestScript.DoesNotExist:
            return Response({'error': '脚本不存在'}, status=status.HTTP_404_NOT_FOUND)

    def _analyze_script_elements(self, script):
        """分析脚本中的元素使用"""
        # 解析脚本内容，查找元素使用情况
        content = script.content
        usages = []
        missing_elements = []
        recommendations = []

        # 简单的元素使用分析（实际实现会更复杂）
        if script.script_type == 'CODE':
            # 分析代码中的定位器使用
            locator_patterns = [
                r'locator\(["\']([^"\']+)["\']\)',
                r'findElement\(["\']([^"\']+)["\']\)',
                r'css\(["\']([^"\']+)["\']\)',
                r'xpath\(["\']([^"\']+)["\']\)'
            ]

            for pattern in locator_patterns:
                matches = re.findall(pattern, content, re.IGNORECASE)
                for match in matches:
                    # 查找对应的元素
                    try:
                        element = Element.objects.get(
                            project=script.project,
                            locator_value=match
                        )
                        usage, created = ScriptElementUsage.objects.get_or_create(
                            script=script,
                            element=element,
                            defaults={
                                'usage_type': 'CLICK',  # 默认类型
                                'line_number': 1,  # 需要实际解析
                                'frequency': 1
                            }
                        )
                        if not created:
                            usage.frequency += 1
                            usage.save()

                        element.increment_usage_count()
                        usages.append(usage)
                    except Element.DoesNotExist:
                        missing_elements.append(match)

        # 生成建议
        if missing_elements:
            recommendations.append(f"发现 {len(missing_elements)} 个未定义的元素定位器")

        if len(usages) > 20:
            recommendations.append("脚本复杂度较高，建议拆分为多个小脚本")

        complexity_score = min(100, len(usages) * 5)

        return {
            'element_usages': usages,
            'missing_elements': missing_elements,
            'recommendations': recommendations,
            'complexity_score': complexity_score
        }


class TestScriptViewSet(viewsets.ModelViewSet):
    queryset = TestScript.objects.all()
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ['project', 'script_type']
    search_fields = ['name', 'description']
    ordering = ['-created_at']

    def get_serializer_class(self):
        if self.action == 'create':
            return TestScriptCreateSerializer
        elif self.action in ['update', 'partial_update']:
            return TestScriptUpdateSerializer
        return TestScriptSerializer

    def get_queryset(self):
        # 只显示用户有权限访问的项目的测试脚本
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return TestScript.objects.filter(project__in=accessible_projects)


class TestSuiteViewSet(viewsets.ModelViewSet):
    queryset = TestSuite.objects.all()
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ['project']
    search_fields = ['name', 'description']
    ordering = ['-created_at']

    def get_serializer_class(self):
        if self.action == 'create':
            return TestSuiteCreateSerializer
        elif self.action in ['update', 'partial_update']:
            return TestSuiteUpdateSerializer
        elif self.action == 'retrieve':
            return TestSuiteWithScriptsSerializer
        return TestSuiteSerializer

    def get_queryset(self):
        # 只显示用户有权限访问的项目的测试套件
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return TestSuite.objects.filter(project__in=accessible_projects)

    def perform_create(self, serializer):
        instance = serializer.save()
        # 记录操作
        log_operation('create', 'suite', instance.id, instance.name, self.request.user)

    def perform_update(self, serializer):
        instance = serializer.save()
        # 记录操作
        log_operation('edit', 'suite', instance.id, instance.name, self.request.user)

    def perform_destroy(self, instance):
        # 记录操作（在删除前记录）
        log_operation('delete', 'suite', instance.id, instance.name, self.request.user)
        instance.delete()

    @action(detail=True, methods=['get'])
    def scripts(self, request, pk=None):
        """获取测试套件中的所有脚本"""
        test_suite = self.get_object()
        scripts = test_suite.suite_scripts.all()
        serializer = TestSuiteScriptSerializer(scripts, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def add_script(self, request, pk=None):
        """向测试套件添加脚本"""
        test_suite = self.get_object()
        data = request.data
        data['test_suite'] = pk
        serializer = TestSuiteScriptSerializer(data=data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['delete'])
    def remove_script(self, request, pk=None, script_id=None):
        """从测试套件移除脚本"""
        test_suite = self.get_object()
        try:
            suite_script = TestSuiteScript.objects.get(test_suite=test_suite, id=script_id)
            suite_script.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        except TestSuiteScript.DoesNotExist:
            return Response({'error': '脚本不存在于该测试套件中'}, status=status.HTTP_404_NOT_FOUND)

    @action(detail=True, methods=['get'])
    def test_cases(self, request, pk=None):
        """获取测试套件中的所有测试用例"""
        test_suite = self.get_object()
        test_cases = test_suite.suite_test_cases.all()
        serializer = TestSuiteTestCaseSerializer(test_cases, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def add_test_case(self, request, pk=None):
        """向测试套件添加测试用例"""
        test_suite = self.get_object()
        test_case_id = request.data.get('test_case_id')
        order = request.data.get('order', 0)

        try:
            from .models import TestSuiteTestCase
            suite_test_case = TestSuiteTestCase.objects.create(
                test_suite=test_suite,
                test_case_id=test_case_id,
                order=order
            )
            serializer = TestSuiteTestCaseSerializer(suite_test_case)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['delete'])
    def remove_test_case(self, request, pk=None):
        """从测试套件移除测试用例"""
        test_suite = self.get_object()
        test_case_id = request.data.get('test_case_id')

        try:
            from .models import TestSuiteTestCase
            suite_test_case = TestSuiteTestCase.objects.get(
                test_suite=test_suite,
                test_case_id=test_case_id
            )
            suite_test_case.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        except TestSuiteTestCase.DoesNotExist:
            return Response({'error': '测试用例不存在于该测试套件中'}, status=status.HTTP_404_NOT_FOUND)

    @action(detail=True, methods=['post'])
    def update_test_case_order(self, request, pk=None):
        """更新测试套件中测试用例的顺序"""
        test_suite = self.get_object()
        test_case_orders = request.data.get('test_case_orders', [])

        try:
            from .models import TestSuiteTestCase
            for item in test_case_orders:
                TestSuiteTestCase.objects.filter(
                    test_suite=test_suite,
                    test_case_id=item['test_case_id']
                ).update(order=item['order'])

            return Response({'message': '顺序更新成功'}, status=status.HTTP_200_OK)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'])
    def run_suite(self, request, pk=None):
        """执行测试套件"""
        test_suite = self.get_object()

        # 传统模式执行（Playwright/Selenium）
        # 检查是否包含测试用例
        test_case_count = test_suite.suite_test_cases.count()
        if test_case_count == 0:
            return Response({
                'error': '该测试套件未包含任何测试用例，无法执行'
            }, status=status.HTTP_400_BAD_REQUEST)

        engine = request.data.get('engine', 'playwright')
        browser = request.data.get('browser', 'chrome')
        headless = request.data.get('headless', False)
        # 动态自愈定位（P0）：默认从配置中心「UI 自愈定位配置」读取；前端运行弹窗可覆盖
        from apps.requirement_analysis.models import UiSelfHealConfig
        _global_sh = UiSelfHealConfig.get_effective()
        enable_self_heal = request.data.get('enable_self_heal', _global_sh.enable_self_heal)
        max_self_heal = int(request.data.get('max_self_heal', _global_sh.max_self_heal_per_case) or _global_sh.max_self_heal_per_case)

        # 更新套件执行状态为运行中
        test_suite.execution_status = 'running'
        test_suite.save()

        # 记录运行操作
        log_operation('run', 'suite', test_suite.id, test_suite.name, request.user)

        # 在后台线程中执行测试
        from .test_executor import TestExecutor

        def run_test():
            try:
                logger.info("[测试套件] 开始执行: %s (ID: %s)", test_suite.name, test_suite.id)
                logger.info("[测试套件] 配置: engine=%s, browser=%s, headless=%s", engine, browser, headless)

                executor = TestExecutor(
                    test_suite=test_suite,
                    engine=engine,
                    browser=browser,
                    headless=headless,
                    executed_by=request.user,
                    enable_self_heal=enable_self_heal,
                    max_self_heal=max_self_heal,
                )
                executor.run()

                logger.info("[测试套件] 执行完成: %s", test_suite.name)
            except Exception as e:
                logger.error("[测试套件] 执行异常: %s，错误: %s", test_suite.name, e, exc_info=True)

                # 更新套件状态为失败
                try:
                    test_suite.execution_status = 'failed'
                    test_suite.save()
                    logger.info("[测试套件] 已更新状态为失败")
                except Exception as save_error:
                    logger.error("[测试套件] 更新状态失败: %s", save_error)

        # 启动后台线程执行测试
        thread = threading.Thread(target=run_test, daemon=False)
        thread.start()

        return Response({
            'message': '测试套件开始执行',
            'suite_id': test_suite.id,
            'test_case_count': test_case_count,
            'engine': engine,
            'browser': browser,
            'headless': headless
        }, status=status.HTTP_200_OK)


def _ui_report_inject_token(html, token):
    """在 Allure 报告 HTML 中注入签名 token，使相对静态资源可经鉴权端点加载。

    - 在 <head> 注入 ``window.__REPORT_TOKEN__``，供 app.js 的 fetch 补丁使用；
    - 把 ``<script src="x">`` / ``<link href="x">`` 等相对引用改写为带 ``?token=`` 的形式，
      浏览器请求这些资源时会带上 token，从而通过鉴权端点。
    """
    if token:
        import json as _json
        html = html.replace('<head>', f'<head>\n<script>window.__REPORT_TOKEN__={_json.dumps(token)};</script>', 1)

    def _add(m):
        attr, q, url = m.group(1), m.group(2), m.group(3)
        if url.startswith(('http://', 'https://', '//', 'data:', 'blob:')):
            return m.group(0)
        sep = '&' if '?' in url else '?'
        return f'{attr}={q}{url}{sep}token={token}{q}'

    return re.sub(r'(src|href)=(["\'])([^"\']+)\2', _add, html)


def _ui_report_fetch_patch(token):
    """返回一段 JS，monkey-patch ``window.fetch`` 给相对 URL 自动追加 token。

    Allure 报告由 app.js 在运行时动态 ``fetch('data/*.json')``，浏览器不会为这些
    相对请求携带 query token，故在 app.js 内容前注入补丁，使 data/* 等也能通过鉴权。
    """
    import json as _json
    return (
        "(function(){"
        "var tk=" + _json.dumps(token) + ";"
        "var _f=window.fetch?window.fetch.bind(window):null;"
        "window.fetch=function(u,o){"
        " if(typeof u==='string'&&!/^(https?:|data:|blob:|\\/\\/)/.test(u)){"
        "  u+=(u.indexOf('?')>=0?'&':'?')+'token='+tk;"
        " }"
        " return _f?_f(u,o):Promise.reject(new Error('no fetch'));"
        "};"
        "})();"
    )


def ui_allure_report(request, pk, file_path=''):
    """（鉴权）访问 UI 自动化 Allure 报告。

    鉴权方式：有效签名 token（``?token=``，由 TestExecutionSerializer 生成，1 小时有效）。
    报告文件存放于 settings.REPORTS_ROOT，不挂静态路由，避免被公开访问。
    支持子资源（app.js / styles.css / data/* 等）：``file_path`` 经 normpath + 绝对路径
    前缀校验防目录穿越；``index.html`` 注入 token，``app.js`` 注入 fetch 补丁。
    token 由对执行记录有访问权限的用户在拉取详情时生成，等价于成员级鉴权，且可限时分享。
    """
    from apps.core.security import verify_report_token

    execution = get_object_or_404(TestExecution, pk=pk)

    raw_token = request.GET.get('token')
    if not (raw_token and verify_report_token(raw_token, pk, scope='ui')):
        return HttpResponse('报告访问被拒绝：缺少或无效 token', status=403)

    base = getattr(settings, 'REPORTS_ROOT', settings.MEDIA_ROOT)
    report_dir = os.path.join(base, 'ui-automation', 'allure-reports', f'execution_{pk}', 'report')
    report_dir_abs = os.path.abspath(report_dir)

    if file_path:
        rel = os.path.normpath(file_path).replace('\\', '/')
        if rel.startswith('/') or rel.startswith('..') or os.path.isabs(rel):
            return HttpResponseNotFound('报告文件不存在')
        target = os.path.abspath(os.path.join(report_dir, rel))
        if target != report_dir_abs and not target.startswith(report_dir_abs + os.sep):
            return HttpResponseNotFound('报告文件不存在')
    else:
        target = os.path.join(report_dir, 'index.html')

    if not os.path.isfile(target):
        return HttpResponseNotFound('报告文件不存在')

    # index.html：注入 token 到相对引用，使后续子资源请求也带 token
    if target.endswith('index.html') and not file_path:
        with open(target, 'rb') as fh:
            content = fh.read().decode('utf-8')
        content = _ui_report_inject_token(content, raw_token)
        return HttpResponse(content, content_type='text/html; charset=utf-8')

    # app.js：前置 fetch 补丁，使运行时动态 fetch 的 data/* 也带 token
    if target.endswith('app.js') or (file_path and file_path.endswith('app.js')):
        with open(target, 'rb') as fh:
            js = fh.read().decode('utf-8')
        patched = _ui_report_fetch_patch(raw_token) + '\n' + js
        return HttpResponse(patched, content_type='application/javascript; charset=utf-8')

    ctype, _ = mimetypes.guess_type(target)
    file_handle = open(target, 'rb')
    # Django 的 FileResponse 在响应发送完毕后会自动调用 close() 关闭底层文件句柄
    return FileResponse(file_handle, content_type=ctype or 'application/octet-stream')


class TestExecutionViewSet(viewsets.ModelViewSet):
    queryset = TestExecution.objects.all()
    permission_classes = [IsAuthenticated]

    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ['project', 'test_suite', 'test_script', 'status', 'environment', 'executed_by']
    search_fields = ['error_message']
    ordering = ['-created_at']
    pagination_class = StandardPagination

    def get_queryset(self):
        # 只显示用户有权限访问的项目的测试执行记录
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return TestExecution.objects.filter(
            project__in=accessible_projects
        ).select_related('project', 'test_suite', 'test_script', 'executed_by')

    def get_serializer_class(self):
        if self.action == 'create':
            return TestExecutionCreateSerializer
        return TestExecutionSerializer

    @action(detail=True, methods=['post'], url_path='generate-allure-report')
    def generate_allure_report(self, request, pk=None):
        """为指定执行记录生成/重新生成 Allure 报告"""
        execution = self.get_object()

        # 需要 result_data 中有 test_cases 数据
        result_data = execution.result_data or {}
        test_cases = result_data.get("test_cases", [])

        if not test_cases:
            return Response({
                "success": False,
                "message": "该执行记录没有测试用例结果数据，无法生成报告",
            }, status=status.HTTP_400_BAD_REQUEST)

        try:
            from .allure_report import UIAllureReportGenerator

            generator = UIAllureReportGenerator(execution_id=execution.id)

            for case_result in test_cases:
                case_name = case_result.get("test_case_name", "未知用例")
                case_status = case_result.get("status", "skipped")
                steps = case_result.get("steps", [])

                # 转换步骤
                allure_steps = []
                for step in steps:
                    allure_steps.append({
                        "name": step.get("description", step.get("action_type", "步骤")),
                        "status": step.get("status", "passed"),
                        "start": 0,
                        "stop": 0,
                    })

                # 截图附件
                attachments = []
                screenshots = case_result.get("screenshots", [])
                for screenshot in screenshots:
                    if isinstance(screenshot, str):
                        dest = generator.copy_attachment(screenshot)
                        if dest:
                            attachments.append(
                                generator.build_attachment_entry(dest, "截图")
                            )

                generator.write_case_result(
                    case_name=case_name,
                    status=case_status,
                    steps=allure_steps,
                    attachments=attachments,
                )

            # 生成 HTML
            html_path = generator.generate_html()
            # 落库逻辑标识（无害，不暴露路径）
            report_id = generator.get_report_url()
            if report_id:
                execution.report_url = report_id
                execution.save(update_fields=["report_url"])

            # report_url 经签名 token 生成（报告文件存于 REPORTS_ROOT，不挂静态路由）
            report_url = self.get_serializer(execution).data.get('report_url')

            return Response({
                "success": True,
                "report_url": report_url,
                "message": "报告生成成功",
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.exception("UI Allure 报告生成失败: %s", e)
            return Response({
                "success": False,
                "message": f"报告生成失败: {str(e)}",
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def perform_destroy(self, instance):
        # 记录操作（删除测试报告）
        suite_name = instance.test_suite.name if instance.test_suite else f"执行记录#{instance.id}"
        log_operation('delete', 'report', instance.id, suite_name, self.request.user)
        instance.delete()


class ScreenshotViewSet(viewsets.ModelViewSet):
    queryset = Screenshot.objects.all()
    permission_classes = [IsAuthenticated]
    serializer_class = ScreenshotSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['execution']

    def get_queryset(self):
        # 只显示用户有权限访问的项目的截图
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        executions = TestExecution.objects.filter(project__in=accessible_projects)
        return Screenshot.objects.filter(execution__in=executions)


class TestCaseViewSet(viewsets.ModelViewSet):
    """测试用例视图集"""
    queryset = TestCase.objects.all()
    serializer_class = TestCaseSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['name', 'description']
    ordering_fields = ['created_at', 'updated_at', 'name', 'priority', 'status']
    ordering = ['-created_at']
    filterset_fields = ['project', 'status', 'priority', 'created_by']

    def get_queryset(self):
        # 只显示用户有权限访问的项目的测试用例
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()

    def get_queryset(self):
        # 只显示用户有权限访问的项目的测试用例
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return TestCase.objects.filter(project__in=accessible_projects).select_related('project', 'created_by')

    def perform_create(self, serializer):
        # 创建测试用例
        instance = serializer.save(created_by=self.request.user)

        # 记录操作
        log_operation('create', 'test_case', instance.id, instance.name, self.request.user)

        # 处理步骤数据
        steps_data = self.request.data.get('steps', [])
        logger.info(f"创建测试用例 {instance.id} 的步骤数据: {len(steps_data)} 个步骤")

        if steps_data:
            # 创建新步骤
            created_count = 0
            for i, step_data in enumerate(steps_data):
                # 确保步骤数据结构正确
                step_data = dict(step_data)  # 创建副本避免修改原数据
                step_data['test_case'] = instance.id  # 使用测试用例ID
                step_data['step_number'] = i + 1  # 确保步骤序号正确

                # 处理元素ID
                if 'element_id' in step_data:
                    step_data['element'] = step_data.pop('element_id')

                # 移除只读字段
                step_data.pop('id', None)
                step_data.pop('element_name', None)
                step_data.pop('element_locator', None)
                step_data.pop('created_at', None)
                step_data.pop('expanded', None)  # 前端UI状态字段

                # 使用模型直接创建，避免序列化器的复杂性
                try:
                    TestCaseStep.objects.create(
                        test_case=instance,
                        step_number=step_data.get('step_number', i + 1),
                        action_type=step_data.get('action_type', 'click'),
                        element_id=step_data.get('element') if step_data.get('element') else None,
                        input_value=step_data.get('input_value', ''),
                        key_value=(step_data.get('key_value') or '')[:50],
                        wait_time=step_data.get('wait_time', 1000),
                        assert_type=step_data.get('assert_type', ''),
                        assert_value=step_data.get('assert_value', ''),
                        description=step_data.get('description', '')
                    )
                    created_count += 1
                except Exception as e:
                    logger.error(f"创建步骤 {i + 1} 失败: {str(e)}")
                    logger.error(f"步骤数据: {step_data}")

            logger.info(f"成功创建了 {created_count} 个新步骤")

    @action(detail=True, methods=['post'])
    def copy_case(self, request, pk=None):
        """复制测试用例"""
        test_case = self.get_object()

        try:
            # 1. 复制测试用例基本信息
            new_case = TestCase.objects.create(
                project=test_case.project,
                name=f"{test_case.name}_copy",
                description=test_case.description,
                priority=test_case.priority,
                status=test_case.status,
                created_by=request.user
            )

            # 2. 复制测试步骤
            steps = test_case.steps.all().order_by('step_number')
            new_steps = []
            for step in steps:
                new_steps.append(TestCaseStep(
                    test_case=new_case,
                    step_number=step.step_number,
                    action_type=step.action_type,
                    element=step.element,
                    input_value=step.input_value,
                    wait_time=step.wait_time,
                    assert_type=step.assert_type,
                    assert_value=step.assert_value,
                    description=step.description
                ))

            if new_steps:
                TestCaseStep.objects.bulk_create(new_steps)

            # 记录操作
            log_operation('create', 'test_case', new_case.id, new_case.name, request.user)

            serializer = self.get_serializer(new_case)
            return Response(serializer.data, status=status.HTTP_201_CREATED)

        except Exception as e:
            logger.error(f"复制测试用例失败: {str(e)}")
            return Response({'error': f"复制失败: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def perform_update(self, serializer):
        # 更新测试用例步骤
        instance = serializer.save()

        # 记录操作
        log_operation('edit', 'test_case', instance.id, instance.name, self.request.user)

        # 处理步骤数据
        steps_data = self.request.data.get('steps', [])
        logger.info(f"更新测试用例 {instance.id} 的步骤数据: {len(steps_data)} 个步骤")

        if steps_data:
            # 删除现有步骤
            existing_steps_count = instance.steps.count()
            instance.steps.all().delete()
            logger.info(f"删除了 {existing_steps_count} 个现有步骤")

            # 创建新步骤
            created_count = 0
            for i, step_data in enumerate(steps_data):
                # 确保步骤数据结构正确
                step_data = dict(step_data)  # 创建副本避免修改原数据
                step_data['test_case'] = instance.id  # 使用测试用例ID
                step_data['step_number'] = i + 1  # 确保步骤序号正确

                # 处理元素ID
                if 'element_id' in step_data:
                    step_data['element'] = step_data.pop('element_id')

                # 移除只读字段
                step_data.pop('id', None)
                step_data.pop('element_name', None)
                step_data.pop('element_locator', None)
                step_data.pop('created_at', None)
                step_data.pop('expanded', None)  # 前端UI状态字段

                # 使用模型直接创建，避免序列化器的复杂性
                try:
                    TestCaseStep.objects.create(
                        test_case=instance,
                        step_number=step_data.get('step_number', i + 1),
                        action_type=step_data.get('action_type', 'click'),
                        element_id=step_data.get('element') if step_data.get('element') else None,
                        input_value=step_data.get('input_value', ''),
                        key_value=(step_data.get('key_value') or '')[:50],
                        wait_time=step_data.get('wait_time', 1000),
                        assert_type=step_data.get('assert_type', ''),
                        assert_value=step_data.get('assert_value', ''),
                        description=step_data.get('description', '')
                    )
                    created_count += 1
                except Exception as e:
                    logger.error(f"创建步骤 {i + 1} 失败: {str(e)}")
                    logger.error(f"步骤数据: {step_data}")

            logger.info(f"成功创建了 {created_count} 个新步骤")

    def _generate_step_log(self, step, step_result='success'):
        """根据测试步骤生成执行日志"""

        # 模拟执行时间（0.1秒到2秒之间）
        execution_time = round(random.uniform(0.1, 2.0), 2)

        # 构建基础日志
        log_parts = []

        # 步骤信息
        if step.element:
            element_name = step.element.name
            locator_info = f"{step.element.locator_strategy.name}={step.element.locator_value}"
        else:
            element_name = "页面"
            locator_info = "无"

        # 根据操作类型生成具体日志
        if step.action_type == 'click':
            log_parts.append(f"点击元素 '{element_name}'")
            log_parts.append(f"- 使用定位器: {locator_info}")
            if step_result == 'success':
                log_parts.append(f"- 元素点击成功 - 耗时 {execution_time}s")
            else:
                log_parts.append("- 元素点击失败 - 元素未找到或不可点击")

        elif step.action_type == 'fill':
            log_parts.append(f"在元素 '{element_name}' 中输入文本")
            log_parts.append(f"- 使用定位器: {locator_info}")
            log_parts.append(f"- 输入值: '{step.input_value}'")
            if step_result == 'success':
                log_parts.append(f"- 文本输入成功 - 耗时 {execution_time}s")
            else:
                log_parts.append("- 文本输入失败 - 元素未找到或不可编辑")

        elif step.action_type == 'keyPress':
            log_parts.append(f"在元素 '{element_name}' 上按键")
            log_parts.append(f"- 使用定位器: {locator_info}")
            log_parts.append(f"- 按键: {step.key_value or 'Enter'}")
            if step_result == 'success':
                log_parts.append(f"- 按键操作成功 - 耗时 {execution_time}s")
            else:
                log_parts.append("- 按键操作失败 - 元素未找到或不可聚焦")

        elif step.action_type == 'getText':
            log_parts.append(f"获取元素 '{element_name}' 的文本内容")
            log_parts.append(f"- 使用定位器: {locator_info}")
            if step_result == 'success':
                # 模拟获取到的文本
                mock_text = f"示例文本内容_{step.id}" if step.id else "示例文本内容"
                log_parts.append(f"- 获取到文本: '{mock_text}' - 耗时 {execution_time}s")
            else:
                log_parts.append("- 获取文本失败 - 元素未找到")

        elif step.action_type == 'waitFor':
            log_parts.append(f"等待元素 '{element_name}' 出现")
            log_parts.append(f"- 使用定位器: {locator_info}")
            log_parts.append(f"- 超时时间: {step.wait_time / 1000}秒")
            if step_result == 'success':
                log_parts.append(f"- 元素在 {execution_time}s 后出现")
            else:
                log_parts.append("- 等待超时 - 元素未在指定时间内出现")

        elif step.action_type == 'hover':
            log_parts.append(f"在元素 '{element_name}' 上悬停")
            log_parts.append(f"- 使用定位器: {locator_info}")
            if step_result == 'success':
                log_parts.append(f"- 悬停操作成功 - 耗时 {execution_time}s")
            else:
                log_parts.append("- 悬停操作失败 - 元素未找到")

        elif step.action_type == 'scroll':
            log_parts.append(f"滚动到元素 '{element_name}'")
            log_parts.append(f"- 使用定位器: {locator_info}")
            if step_result == 'success':
                log_parts.append(f"- 滚动操作成功 - 耗时 {execution_time}s")
            else:
                log_parts.append("- 滚动操作失败 - 元素未找到")

        elif step.action_type == 'screenshot':
            log_parts.append("执行截图操作")
            if step.element:
                log_parts.append(f"- 截图范围: 元素 '{element_name}'")
            else:
                log_parts.append("- 截图范围: 整个页面")
            if step_result == 'success':
                screenshot_name = f"screenshot_{int(time.time())}.png"
                log_parts.append(f"- 截图保存成功: {screenshot_name} - 耗时 {execution_time}s")
            else:
                log_parts.append("- 截图保存失败")

        elif step.action_type == 'assert':
            log_parts.append("执行断言验证")
            log_parts.append(f"- 断言类型: {step.assert_type}")
            if step.assert_value:
                log_parts.append(f"- 期望值: '{step.assert_value}'")
            if step_result == 'success':
                log_parts.append(f"- 断言通过 - 耗时 {execution_time}s")
            else:
                log_parts.append("- 断言失败 - 实际值与期望值不匹配")

        elif step.action_type == 'wait':
            log_parts.append("固定等待")
            log_parts.append(f"- 等待时间: {step.wait_time / 1000}秒")
            log_parts.append("- 等待完成")

        else:
            # 默认处理其他操作类型
            log_parts.append(f"执行操作: {step.action_type}")
            if step.element:
                log_parts.append(f"- 目标元素: {element_name}")
            if step.input_value:
                log_parts.append(f"- 输入值: {step.input_value}")
            log_parts.append(f"- 操作{'成功' if step_result == 'success' else '失败'} - 耗时 {execution_time}s")

        # 如果步骤有描述，添加到日志中
        if step.description:
            log_parts.insert(0, f"说明: {step.description}")

        return '\n'.join(log_parts)

    def _generate_failure_screenshot(self, step_number, step_description):
        """生成失败截图的模拟数据（base64格式）"""
        try:
            from PIL import Image, ImageDraw, ImageFont

            # 创建一个模拟的失败截图
            # 实际应用中，这里应该是通过Playwright/Selenium捕获真实的页面截图
            width, height = 1280, 720
            img = Image.new('RGB', (width, height), color=(240, 240, 245))
            draw = ImageDraw.Draw(img)

            # 绘制标题区域
            draw.rectangle([0, 0, width, 80], fill=(220, 53, 69))

            # 添加文本信息（使用默认字体）
            try:
                # 尝试使用系统字体
                font_title = ImageFont.truetype("/System/Library/Fonts/PingFang.ttc", 40)
                font_text = ImageFont.truetype("/System/Library/Fonts/PingFang.ttc", 24)
            except Exception:
                # 如果系统字体不可用，使用默认字体
                logger.debug("System font not available, falling back to default font", exc_info=True)
                font_title = ImageFont.load_default()
                font_text = ImageFont.load_default()

            # 标题
            draw.text((40, 20), "测试步骤执行失败", fill=(255, 255, 255), font=font_title)

            # 失败信息
            info_y = 120
            draw.text((40, info_y), f"失败步骤: 步骤 {step_number}", fill=(50, 50, 50), font=font_text)
            draw.text((40, info_y + 40), f"步骤说明: {step_description}", fill=(50, 50, 50), font=font_text)
            draw.text((40, info_y + 80), f"失败时间: {timezone.now().strftime('%Y-%m-%d %H:%M:%S')}",
                      fill=(50, 50, 50), font=font_text)

            # 绘制一个模拟的浏览器窗口
            browser_y = info_y + 140
            draw.rectangle([40, browser_y, width - 40, height - 40], outline=(200, 200, 200), width=2)
            draw.rectangle([40, browser_y, width - 40, browser_y + 40], fill=(200, 200, 200))
            draw.text((60, browser_y + 10), "模拟浏览器页面 - 失败截图", fill=(80, 80, 80), font=font_text)

            # 在浏览器窗口中绘制错误提示
            error_y = browser_y + 80
            draw.text((60, error_y), "× 元素定位失败或操作执行异常", fill=(220, 53, 69), font=font_text)
            draw.text((60, error_y + 40), "× 请检查元素定位器是否正确", fill=(220, 53, 69), font=font_text)
            draw.text((60, error_y + 80), "× 或页面加载是否完成", fill=(220, 53, 69), font=font_text)

            # 转换为base64
            buffer = io.BytesIO()
            img.save(buffer, format='PNG')
            img_base64 = base64.b64encode(buffer.getvalue()).decode()

            return f"data:image/png;base64,{img_base64}"

        except Exception as e:
            logger.error(f"生成失败截图时出错: {str(e)}")
            # 返回一个简单的错误占位符
            return None

    @action(detail=True, methods=['post'])
    def run(self, request, pk=None):
        """运行单个测试用例 - 支持选择Playwright或Selenium执行引擎"""
        test_case = self.get_object()

        try:
            # 获取执行引擎选择，默认使用playwright
            engine_type = request.data.get('engine', 'playwright')

            # 创建执行记录
            execution = TestCaseExecution.objects.create(
                test_case=test_case,
                project=test_case.project,
                execution_source='manual',
                status='running',
                engine=engine_type,
                browser=request.data.get('browser', 'chrome'),
                headless=request.data.get('headless', False),
                created_by=request.user,
                started_at=timezone.now()
            )

            # 根据引擎类型导入对应的执行引擎
            if engine_type == 'selenium':
                from .selenium_engine import SeleniumTestEngine

                # Selenium 引擎需要预先检查浏览器是否可用
                browser_type = request.data.get('browser', 'chrome')
                is_available, error_msg = SeleniumTestEngine.check_browser_available(browser_type)
                if not is_available:
                    # 浏览器不可用，立即返回错误
                    logger.error(f"Selenium 浏览器检查失败: {error_msg}")
                    execution.status = 'failed'
                    execution.error_message = error_msg
                    execution.execution_logs = f"浏览器检查失败\n\n{error_msg}\n\n建议：\n1. 请确认已安装 {browser_type.capitalize()} 浏览器\n2. 或者尝试使用其他浏览器（Chrome、Firefox、Edge）\n3. 或者使用 Playwright 引擎（支持自动下载浏览器）"
                    execution.finished_at = timezone.now()
                    execution.save()

                    return Response({
                        'success': False,
                        'logs': execution.execution_logs,
                        'screenshots': [],
                        'execution_time': 0,
                        'errors': [{
                            'message': f'{browser_type.capitalize()} 浏览器不可用',
                            'details': error_msg,
                            'step_number': None,
                            'action_type': '浏览器检查',
                            'element': '',
                            'description': '执行前浏览器环境检查'
                        }]
                    }, status=status.HTTP_400_BAD_REQUEST)
            else:
                import asyncio
                from .playwright_engine import PlaywrightTestEngine

            start_time = time.time()

            # 预先获取所有步骤的数据,避免在异步上下文中访问ORM
            steps_data = prepare_steps_data(test_case)

            # 存储步骤执行结果（用于JSON格式的execution_logs）
            step_results = []

            # 生成执行日志（保留文本格式用于调试）
            execution_logs = []
            execution_logs.append(f"测试用例 '{test_case.name}' 开始执行")
            execution_logs.append(f"执行时间: {timezone.now().strftime('%Y-%m-%d %H:%M:%S')}")
            execution_logs.append(f"执行引擎: {engine_type.upper()}")
            execution_logs.append(f"浏览器: {request.data.get('browser', 'chrome').capitalize()}")
            headless_mode = request.data.get('headless', False)
            mode_text = "无头模式" if headless_mode else "有头模式"
            execution_logs.append(f"执行模式: {mode_text}")
            execution_logs.append(f"执行用户: {request.user.username}")
            execution_logs.append(f"项目基础URL: {test_case.project.ui_base_url}")
            execution_logs.append("")

            # 截图列表
            screenshots = []
            # 详细错误信息列表
            detailed_errors = []
            execution_result = {'status': 'passed', 'error_message': None}

            # 根据引擎类型选择执行方式
            if engine_type == 'selenium':
                # Selenium同步执行
                def run_test_selenium():
                    """使用Selenium执行测试"""
                    browser_type = request.data.get('browser', 'chrome')
                    headless = request.data.get('headless', False)

                    # 创建Selenium引擎实例
                    engine = SeleniumTestEngine(browser_type=browser_type, headless=headless)

                    try:
                        # 启动浏览器
                        execution_logs.append("========== 初始化浏览器 ==========")
                        try:
                            engine.start()
                            mode_text = "无头模式" if headless else "有头模式"
                            execution_logs.append(
                                f"✓ {browser_type.capitalize()} 浏览器启动成功 (Selenium, {mode_text})")
                            execution_logs.append("")
                        except Exception as browser_error:
                            # 浏览器启动失败
                            execution_logs.append(f"✗ {browser_type.capitalize()} 浏览器启动失败")
                            execution_logs.append(f"  错误: {str(browser_error)}")
                            execution_logs.append("")
                            execution_result['status'] = 'failed'
                            execution_result[
                                'error_message'] = f"{browser_type.capitalize()} 浏览器启动失败: {str(browser_error)}"

                            # 添加详细错误信息
                            detailed_errors.append({
                                'step_number': None,
                                'action_type': '浏览器启动',
                                'element': '',
                                'message': f"{browser_type.capitalize()} 浏览器启动失败",
                                'details': str(browser_error),
                                'description': '执行前浏览器启动检查'
                            })

                            return False

                        # 导航到项目基础URL
                        if test_case.project.ui_base_url:
                            execution_logs.append("========== 导航到测试页面 ==========")
                            success, nav_log = engine.navigate(test_case.project.ui_base_url)
                            execution_logs.append(nav_log)
                            execution_logs.append("")

                            if not success:
                                execution_result['status'] = 'failed'
                                execution_result['error_message'] = "导航到测试页面失败"
                                return False

                        if steps_data:
                            step_count = len(steps_data)
                            execution_logs.extend(build_steps_header_logs(step_count))

                            for i, step_info in enumerate(steps_data, 1):
                                step = step_info['step']
                                action_type = step_info['action_type']
                                description = step_info['description']
                                element_data = step_info['element_data']

                                action_choices_dict = dict(TestCaseStep.ACTION_TYPE_CHOICES)
                                action_type_text = action_choices_dict.get(action_type, action_type)
                                execution_logs.extend(
                                    build_step_start_logs(i, step_count, step_info, action_choices_dict))

                                try:
                                    success, step_log, screenshot_base64 = engine.execute_step(step, element_data or {})
                                    execution_logs.append(f"  {step_log}")
                                    execution_logs.append("")

                                    record_step_result(step_results, i, action_type,
                                                      description, success, step_log)

                                    if not success:
                                        logger.info(f"[调试-Selenium] 步骤 {i} 执行失败，设置状态为 failed")
                                        record_step_failure(
                                            execution_result, detailed_errors, i, step_count,
                                            action_type_text, element_data, description, step_log)
                                        logger.info(f"[调试-Selenium] execution_result = {execution_result}")

                                        if not screenshot_base64:
                                            screenshot_base64 = engine.capture_screenshot()
                                        add_failure_screenshot(screenshots, screenshot_base64, i,
                                                              description, action_type_text)
                                        if screenshot_base64:
                                            execution_logs.append("  📸 失败截图已捕获")

                                        return False

                                    add_manual_screenshot(screenshots, screenshot_base64, i, description)

                                except Exception as e:
                                    execution_logs.append(f"  ✗ 步骤执行异常: {str(e)}")
                                    tb_str = traceback.format_exc()
                                    execution_logs.append(f"  [调试] 异常堆栈:\n{tb_str}")
                                    record_step_exception(
                                        step_results, execution_result, detailed_errors, i, step_count,
                                        action_type_text, element_data, description, e)
                                    try:
                                        screenshot_base64 = engine.capture_screenshot()
                                        add_exception_screenshot(screenshots, screenshot_base64, i, e)
                                    except Exception as se:
                                        logger.warning(f"Failed to capture selenium error screenshot: {se}")

                                    return False

                            execution_logs.append(build_completion_log(step_count))
                            return True
                        else:
                            execution_logs.append(build_no_steps_warning())
                            return True

                    finally:
                        execution_logs.extend(build_cleanup_logs())
                        engine.stop()
                        execution_logs.append(build_browser_closed_log())

                # 在独立线程中运行Selenium测试
                test_thread = threading.Thread(target=run_test_selenium)
                test_thread.start()
                test_thread.join()

            else:
                # Playwright异步执行
                def run_test_in_thread():
                    """在独立线程中运行异步测试"""

                    async def run_test():
                        """异步执行测试"""
                        # 根据浏览器类型选择
                        browser_type = resolve_playwright_browser(request.data.get('browser', 'chrome'))
                        headless = request.data.get('headless', False)

                        # 创建Playwright引擎实例
                        engine = PlaywrightTestEngine(browser_type=browser_type, headless=headless)

                        try:
                            # 启动浏览器
                            execution_logs.append("========== 初始化浏览器 ==========")
                            await engine.start()
                            mode_text = "无头模式" if headless else "有头模式"
                            execution_logs.append(
                                f"✓ {browser_type.capitalize()} 浏览器启动成功 (Playwright, {mode_text})")
                            execution_logs.append("")

                            # 导航到项目基础URL
                            if test_case.project.ui_base_url:
                                execution_logs.append("========== 导航到测试页面 ==========")
                                success, nav_log = await engine.navigate(test_case.project.ui_base_url)
                                execution_logs.append(nav_log)
                                execution_logs.append("")

                                if not success:
                                    execution_result['status'] = 'failed'
                                    execution_result['error_message'] = "导航到测试页面失败"
                                    return False

                            if steps_data:
                                step_count = len(steps_data)
                                execution_logs.extend(build_steps_header_logs(step_count))

                                for i, step_info in enumerate(steps_data, 1):
                                    step = step_info['step']
                                    action_type = step_info['action_type']
                                    description = step_info['description']
                                    element_data = step_info['element_data']

                                    action_choices_dict = dict(TestCaseStep.ACTION_TYPE_CHOICES)
                                    action_type_text = action_choices_dict.get(action_type, action_type)
                                    execution_logs.extend(
                                        build_step_start_logs(i, step_count, step_info, action_choices_dict))

                                    try:
                                        execution_logs.append("  [调试] 准备执行步骤...")
                                        success, step_log, screenshot_base64 = await engine.execute_step(step,
                                                                                                         element_data or {})
                                        execution_logs.append(f"  [调试] 步骤执行完成, success={success}")
                                        execution_logs.append(f"  {step_log}")
                                        execution_logs.append("")

                                        record_step_result(step_results, i, action_type,
                                                          description, success, step_log)

                                        if not success:
                                            execution_logs.append("  [调试] 检测到步骤失败,准备处理...")
                                            record_step_failure(
                                                execution_result, detailed_errors, i, step_count,
                                                action_type_text, element_data, description, step_log)

                                            if not screenshot_base64:
                                                screenshot_base64 = await engine.capture_screenshot()
                                            add_failure_screenshot(screenshots, screenshot_base64, i,
                                                                  description, action_type_text)
                                            if screenshot_base64:
                                                execution_logs.append("  📸 失败截图已捕获")
                                            execution_logs.append("  [调试] 步骤失败,准备退出执行...")
                                            return False

                                        add_manual_screenshot(screenshots, screenshot_base64, i, description)
                                        execution_logs.append(f"  [调试] 步骤 {i} 成功完成,准备执行下一步...")

                                    except Exception as e:
                                        execution_logs.append(f"  ✗ 步骤执行异常: {str(e)}")
                                        execution_logs.append(f"  [调试] 异常详情: {repr(e)}")
                                        tb_str = traceback.format_exc()
                                        execution_logs.append(f"  [调试] 异常堆栈:\n{tb_str}")
                                        record_step_exception(
                                            step_results, execution_result, detailed_errors, i, step_count,
                                            action_type_text, element_data, description, e)
                                        try:
                                            screenshot_base64 = await engine.capture_screenshot()
                                            add_exception_screenshot(screenshots, screenshot_base64, i, e)
                                        except Exception as pe:
                                            logger.warning(f"Failed to capture playwright error screenshot: {pe}")
                                        execution_logs.append("  [调试] 发生异常,准备退出执行...")
                                        return False

                                execution_logs.append(build_completion_log(step_count))
                                return True

                            else:
                                execution_logs.append(build_no_steps_warning())
                                return True

                        finally:
                            execution_logs.extend(build_cleanup_logs())
                            await engine.stop()
                            execution_logs.append(build_browser_closed_log())

                    # 在新的事件循环中运行测试
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
                    try:
                        loop.run_until_complete(run_test())
                    finally:
                        loop.close()

                # 在独立线程中运行Playwright测试
                test_thread = threading.Thread(target=run_test_in_thread)
                test_thread.start()
                test_thread.join()  # 等待测试完成

            # 计算总执行时间
            total_time = round(time.time() - start_time, 2)
            execution_logs.append("")
            execution_logs.append("执行环境信息:")
            execution_logs.append(f"- 执行引擎: {engine_type.upper()}")
            execution_logs.append(f"- 浏览器: {request.data.get('browser', 'chrome').capitalize()}")
            execution_logs.append("- 屏幕分辨率: 1920x1080")
            execution_logs.append(f"- 总执行时间: {total_time}秒")

            if screenshots:
                execution_logs.append(f"- 截图数量: {len(screenshots)} 张")

            # 保存执行日志和截图
            logger.info(f"[调试] 准备保存执行结果: execution_result['status'] = {execution_result['status']}")

            # D3 观测：把自愈触发/成功统计追加进执行日志（持久化为 execution_logs）
            try:
                _sh = getattr(engine, 'get_self_heal_stats', lambda: None)()
                if _sh:
                    step_results.append({
                        'step_number': len(step_results) + 1,
                        'action_type': '自愈统计',
                        'description': '动态自愈定位统计（D3 观测）',
                        'success': True,
                        'self_heal': _sh,
                    })
                    execution_logs.append(
                        f"- 自愈定位：触发 {_sh['attempts']} 次 / 成功 {_sh['successes']} 次 "
                        f"(成功率 {_sh['success_rate']}%)")
            except Exception as _e:
                logger.warning(f"⚠️ 自愈统计汇总失败(不影响执行): {_e}")

            save_execution_result(execution, execution_result, step_results, total_time, screenshots)
            logger.info(f"[调试] 执行结果已保存: execution.status = {execution.status}")

            serializer = TestCaseExecutionSerializer(execution)
            # 格式化错误信息为统一的对象格式
            errors = []
            if detailed_errors:
                # 使用详细的错误信息
                for error in detailed_errors:
                    errors.append({
                        'message': error['message'],
                        'details': error['details'],
                        'step_number': error['step_number'],
                        'action_type': error['action_type'],
                        'element': error['element'],
                        'description': error['description']
                    })
            elif execution.error_message:
                # 如果没有详细错误信息，使用简单格式
                errors.append({
                    'message': execution.error_message,
                    'details': ''
                })

            # 记录运行操作
            log_operation('run', 'test_case', test_case.id, test_case.name, request.user)

            return Response({
                'success': execution.status == 'passed',
                'logs': execution.execution_logs,
                'screenshots': screenshots,
                'execution_time': execution.execution_time,
                'errors': errors
            })

        except Exception as e:
            logger.error(f"执行测试用例失败: {str(e)}")
            traceback.print_exc()
            return Response({
                'success': False,
                'logs': f"执行失败: {str(e)}\n\n{traceback.format_exc()}",
                'screenshots': [],
                'execution_time': 0,
                'errors': [{'message': str(e), 'stack': traceback.format_exc()}]
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'])
    def batch_run(self, request):
        """批量运行测试用例"""
        test_case_ids = request.data.get('test_case_ids', [])
        project_id = request.data.get('project_id')

        if not test_case_ids:
            return Response({'error': '请选择要运行的测试用例'}, status=status.HTTP_400_BAD_REQUEST)

        results = []
        for test_case_id in test_case_ids:
            try:
                test_case = TestCase.objects.get(id=test_case_id)
                # 这里调用单个运行逻辑
                # 简化处理，实际应该异步执行
                results.append({
                    'test_case_id': test_case_id,
                    'test_case_name': test_case.name,
                    'status': 'passed'
                })
            except TestCase.DoesNotExist:
                results.append({
                    'test_case_id': test_case_id,
                    'test_case_name': '未知',
                    'status': 'error',
                    'error': '测试用例不存在'
                })

        return Response({'results': results})

    def perform_destroy(self, instance):
        # 记录操作（在删除前记录）
        log_operation('delete', 'test_case', instance.id, instance.name, self.request.user)
        instance.delete()


class TestCaseStepViewSet(viewsets.ModelViewSet):
    """测试用例步骤视图集"""
    queryset = TestCaseStep.objects.all()
    serializer_class = TestCaseStepSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    ordering_fields = ['step_number']
    ordering = ['step_number']
    filterset_fields = ['test_case', 'action_type']

    def get_queryset(self):
        # 只显示用户有权限访问的测试用例的步骤
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        accessible_test_cases = TestCase.objects.filter(project__in=accessible_projects)
        return TestCaseStep.objects.filter(test_case__in=accessible_projects)


class TestCaseExecutionViewSet(viewsets.ModelViewSet):
    """测试用例执行记录视图集"""
    queryset = TestCaseExecution.objects.all().select_related(
        'test_case', 'project', 'test_suite', 'executed_by'
    )
    serializer_class = TestCaseExecutionSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['test_case__name', 'error_message']
    ordering_fields = ['created_at', 'started_at', 'finished_at', 'status']
    ordering = ['-created_at']
    filterset_fields = ['project', 'test_suite', 'test_case', 'status', 'execution_source']
    pagination_class = StandardPagination

    def get_queryset(self):
        # 只显示用户有权限访问的项目的执行记录
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return TestCaseExecution.objects.filter(
            project__in=accessible_projects
        ).select_related(
            'test_case', 'project', 'test_suite', 'created_by'
        )

    def perform_destroy(self, instance):
        # 记录操作
        name = instance.test_case.name if instance.test_case else f"执行记录#{instance.id}"
        log_operation('delete', 'report', instance.id, name, self.request.user)
        instance.delete()

    @action(detail=False, methods=['post'], url_path='batch-delete')
    def batch_delete(self, request):
        """批量删除执行记录"""
        try:
            ids = request.data.get('ids', [])

            # 验证ids参数
            if not ids:
                return Response({'error': '未提供要删除的记录ID'}, status=status.HTTP_400_BAD_REQUEST)

            # 确保ids是列表
            if not isinstance(ids, list):
                return Response({'error': 'ids参数格式错误，应为数组'}, status=status.HTTP_400_BAD_REQUEST)

            # 确保只能删除有权限的记录
            queryset = self.get_queryset()
            records_to_delete = queryset.filter(id__in=ids)

            # 检查是否有记录可删除
            if not records_to_delete.exists():
                return Response({'error': '未找到可删除的记录或没有权限删除'}, status=status.HTTP_404_NOT_FOUND)

            # 获取可删除记录的ID列表，避免对带select_related的queryset调用delete()可能出现的问题
            deletable_ids = list(records_to_delete.values_list('id', flat=True))

            # 使用ID列表直接删除
            deleted_count = TestCaseExecution.objects.filter(id__in=deletable_ids).delete()[0]

            return Response({'message': f'成功删除 {deleted_count} 条记录', 'deleted_count': deleted_count})
        except Exception as e:
            logger.error(f"批量删除测试用例执行记录失败: {str(e)}", exc_info=True)
            return Response({'error': f'批量删除失败: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class OperationRecordViewSet(viewsets.ReadOnlyModelViewSet):
    """操作记录视图集（只读）"""
    queryset = OperationRecord.objects.all()
    serializer_class = OperationRecordSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['operation_type', 'resource_type', 'user']

    def get_queryset(self):
        # 返回最近的操作记录，按创建时间倒序
        # 过滤掉AI智能模式相关的操作记录
        queryset = OperationRecord.objects.exclude(
            resource_type__in=['ai_case', 'ai_execution']
        ).order_by('-created_at')

        # 支持通过查询参数限制返回数量
        limit = self.request.query_params.get('limit', None)
        if limit:
            try:
                limit = int(limit)
                queryset = queryset[:limit]
            except ValueError:
                pass

        return queryset


# ==================== 定时任务和通知相关视图 ====================

class UiScheduledTaskViewSet(viewsets.ModelViewSet):
    """UI定时任务视图集"""
    queryset = UiScheduledTask.objects.all()
    serializer_class = UiScheduledTaskSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['task_type', 'status', 'trigger_type', 'project']
    search_fields = ['name', 'description']
    ordering_fields = ['created_at', 'next_run_time', 'last_run_time']
    ordering = ['-created_at']

    def get_queryset(self):
        """只显示用户有权限访问的项目的定时任务"""
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return UiScheduledTask.objects.filter(project__in=accessible_projects)

    def perform_create(self, serializer):
        """创建定时任务"""
        instance = serializer.save(created_by=self.request.user)
        log_operation('create', 'scheduled_task', instance.id, instance.name, self.request.user)

    def perform_update(self, serializer):
        """更新定时任务"""
        instance = serializer.save()
        log_operation('edit', 'scheduled_task', instance.id, instance.name, self.request.user)

    def perform_destroy(self, instance):
        """删除定时任务"""
        log_operation('delete', 'scheduled_task', instance.id, instance.name, self.request.user)
        instance.delete()

    @action(detail=True, methods=['post'])
    def pause(self, request, pk=None):
        """暂停定时任务"""
        task = self.get_object()
        task.status = 'PAUSED'
        task.save()
        return Response({'message': '任务已暂停', 'status': task.status})

    @action(detail=True, methods=['post'])
    def resume(self, request, pk=None):
        """恢复定时任务"""
        task = self.get_object()
        task.status = 'ACTIVE'
        task.next_run_time = task.calculate_next_run()
        task.save()
        return Response({'message': '任务已恢复', 'status': task.status})

    @action(detail=True, methods=['post'])
    def run_now(self, request, pk=None):
        """立即运行任务"""
        task = self.get_object()

        try:
            # 更新任务执行时间和次数
            task.last_run_time = timezone.now()
            task.total_runs += 1
            # 重新计算下次运行时间
            task.next_run_time = task.calculate_next_run()
            task.save()

            # 根据任务类型执行不同的逻辑
            if task.task_type == 'TEST_SUITE':
                # 执行测试套件
                if not task.test_suite:
                    return Response({
                        'error': '该任务未配置测试套件'
                    }, status=status.HTTP_400_BAD_REQUEST)

                test_suite = task.test_suite
                test_case_count = test_suite.suite_test_cases.count()

                if test_case_count == 0:
                    return Response({
                        'error': '该测试套件未包含任何测试用例，无法执行'
                    }, status=status.HTTP_400_BAD_REQUEST)

                # 更新套件执行状态
                test_suite.execution_status = 'running'
                test_suite.save()

                # 在后台线程中执行测试
                from .test_executor import TestExecutor

                def run_test():
                    try:
                        executor = TestExecutor(
                            test_suite=test_suite,
                            engine=task.engine,
                            browser=task.browser,
                            headless=task.headless,
                            executed_by=task.created_by
                        )
                        executor.run()

                        # 重新加载测试套件，获取最新的执行结果
                        from .models import TestSuite, TestExecution
                        latest_test_suite = TestSuite.objects.get(id=test_suite.id)
                        
                        # 获取最新的执行记录，获取执行时长
                        latest_execution = TestExecution.objects.filter(
                            test_suite=latest_test_suite
                        ).order_by('-finished_at').first()
                        
                        duration = latest_execution.duration if latest_execution else 0
                        
                        # 更新任务执行结果
                        task.successful_runs += 1
                        task.last_result = {
                            'status': 'success',
                            'test_case_count': test_case_count,
                            'success_count': latest_test_suite.passed_count,
                            'failed_count': latest_test_suite.failed_count,
                            'duration': duration
                        }
                        task.error_message = ''
                        task.save()

                        # 发送成功通知
                        self._send_task_notification(task, success=True)

                    except Exception as e:
                        task.failed_runs += 1
                        task.last_result = {'status': 'failed', 'message': str(e)}
                        task.error_message = str(e)
                        test_suite.execution_status = 'failed'
                        test_suite.save()
                        task.save()

                        # 发送失败通知
                        self._send_task_notification(task, success=False)

                # 启动后台线程执行测试
                thread = threading.Thread(target=run_test)
                thread.daemon = True
                thread.start()

                log_operation('run', 'scheduled_task', task.id, task.name, request.user)

                return Response({
                    'message': '测试套件开始执行',
                    'task_id': task.id,
                    'task_name': task.name,
                    'test_suite': test_suite.name,
                    'test_case_count': test_case_count,
                    'engine': task.engine,
                    'browser': task.browser,
                    'headless': task.headless
                }, status=status.HTTP_200_OK)

            elif task.task_type == 'TEST_CASE':
                # 执行测试用例
                if not task.test_cases or len(task.test_cases) == 0:
                    return Response({
                        'error': '该任务未配置测试用例'
                    }, status=status.HTTP_400_BAD_REQUEST)

                test_case_ids = task.test_cases
                test_cases = TestCase.objects.filter(id__in=test_case_ids)
                test_case_count = test_cases.count()

                if test_case_count == 0:
                    return Response({
                        'error': '找不到配置的测试用例'
                    }, status=status.HTTP_400_BAD_REQUEST)

                # 在后台线程中执行测试用例

                def run_test_cases():
                    """在后台线程中执行测试用例"""
                    success_count = 0
                    failed_count = 0

                    try:
                        for test_case in test_cases:
                            # 创建执行记录
                            execution = TestCaseExecution.objects.create(
                                test_case=test_case,
                                project=task.project,
                                execution_source='scheduled',
                                status='running',
                                engine=task.engine,
                                browser=task.browser,
                                headless=task.headless,
                                created_by=task.created_by,
                                started_at=timezone.now()
                            )

                            # 实际执行测试用例
                            try:
                                logger.info(f"开始执行定时任务的测试用例: {test_case.name} (ID: {test_case.id})")

                                start_time = time.time()

                                # 预先获取所有步骤的数据
                                steps_data = prepare_steps_data(test_case)

                                # 存储步骤执行结果和截图
                                step_results = []
                                screenshots = []
                                execution_logs = []
                                execution_result = {'status': 'passed', 'error_message': None}

                                # 根据引擎类型执行
                                if task.engine == 'selenium':
                                    from .selenium_engine import SeleniumTestEngine

                                    # 检查浏览器是否可用
                                    is_available, error_msg = SeleniumTestEngine.check_browser_available(task.browser)
                                    if not is_available:
                                        execution.status = 'failed'
                                        execution.error_message = error_msg
                                        execution.execution_logs = json.dumps([{
                                            'step_number': 0,
                                            'action_type': '浏览器检查',
                                            'description': '执行前浏览器环境检查',
                                            'success': False,
                                            'error': error_msg
                                        }], ensure_ascii=False)
                                        execution.finished_at = timezone.now()
                                        execution.save()
                                        failed_count += 1
                                        continue

                                    # 创建Selenium引擎实例并执行
                                    engine = SeleniumTestEngine(browser_type=task.browser, headless=task.headless)

                                    try:
                                        # 启动浏览器
                                        engine.start()
                                        execution_logs.append("✓ 浏览器启动成功")

                                        # 导航到项目基础URL
                                        if test_case.project.ui_base_url:
                                            success, nav_log = engine.navigate(test_case.project.ui_base_url)
                                            execution_logs.append(nav_log)
                                            if not success:
                                                execution_result['status'] = 'failed'
                                                execution_result['error_message'] = "导航到测试页面失败"
                                                raise Exception("导航到测试页面失败")

                                        # 执行测试步骤
                                        for i, step_info in enumerate(steps_data, 1):
                                            step = step_info['step']
                                            action_type = step_info['action_type']
                                            element_data = step_info['element_data']

                                            success, step_log, screenshot_base64 = engine.execute_step(step,
                                                                                                       element_data or {})

                                            record_step_result(step_results, i, action_type,
                                                              step_info['description'], success, step_log)

                                            if not success:
                                                record_step_failure_simple(execution_result, step_log)

                                                if not screenshot_base64:
                                                    screenshot_base64 = engine.capture_screenshot()

                                                add_failure_screenshot(screenshots, screenshot_base64, i,
                                                                      step_info['description'])

                                                break

                                            add_manual_screenshot(screenshots, screenshot_base64, i,
                                                                 step_info['description'])

                                    finally:
                                        engine.stop()

                                else:  # Playwright
                                    import asyncio
                                    from asgiref.sync import sync_to_async
                                    from .playwright_engine import PlaywrightTestEngine

                                    async def run_playwright_test():
                                        browser_type = resolve_playwright_browser(task.browser)

                                        engine = PlaywrightTestEngine(browser_type=browser_type, headless=task.headless)

                                        try:
                                            # 启动浏览器
                                            await engine.start()
                                            execution_logs.append("✓ 浏览器启动成功")

                                            # 获取项目基础URL（同步操作）
                                            base_url = await sync_to_async(lambda: test_case.project.ui_base_url)()

                                            # 导航到项目基础URL
                                            if base_url:
                                                success, nav_log = await engine.navigate(base_url)
                                                execution_logs.append(nav_log)
                                                if not success:
                                                    execution_result['status'] = 'failed'
                                                    execution_result['error_message'] = "导航到测试页面失败"
                                                    return False

                                            # 执行测试步骤
                                            for i, step_info in enumerate(steps_data, 1):
                                                step = step_info['step']
                                                action_type = step_info['action_type']
                                                element_data = step_info['element_data']

                                                success, step_log, screenshot_base64 = await engine.execute_step(step,
                                                                                                                 element_data or {})

                                                record_step_result(step_results, i, action_type,
                                                                  step_info['description'], success, step_log)

                                                if not success:
                                                    record_step_failure_simple(execution_result, step_log)

                                                    if not screenshot_base64:
                                                        screenshot_base64 = await engine.capture_screenshot()

                                                    add_failure_screenshot(screenshots, screenshot_base64, i,
                                                                          step_info['description'])

                                                    return False

                                                add_manual_screenshot(screenshots, screenshot_base64, i,
                                                                     step_info['description'])

                                            return True

                                        finally:
                                            await engine.stop()

                                    # 在新的事件循环中运行Playwright测试
                                    loop = asyncio.new_event_loop()
                                    asyncio.set_event_loop(loop)
                                    try:
                                        loop.run_until_complete(run_playwright_test())
                                    finally:
                                        loop.close()

                                # 计算执行时间
                                total_time = round(time.time() - start_time, 2)

                                # 保存执行结果

                                # D3 观测：把自愈触发/成功统计追加进执行日志（持久化为 execution_logs）
                                try:
                                    _sh = getattr(engine, 'get_self_heal_stats', lambda: None)()
                                    if _sh:
                                        step_results.append({
                                            'step_number': len(step_results) + 1,
                                            'action_type': '自愈统计',
                                            'description': '动态自愈定位统计（D3 观测）',
                                            'success': True,
                                            'self_heal': _sh,
                                        })
                                        execution_logs.append(
                                            f"- 自愈定位：触发 {_sh['attempts']} 次 / 成功 {_sh['successes']} 次 "
                                            f"(成功率 {_sh['success_rate']}%)")
                                except Exception as _e:
                                    logger.warning(f"⚠️ 自愈统计汇总失败(不影响执行): {_e}")

                                save_execution_result(execution, execution_result, step_results, total_time, screenshots)

                                if execution.status == 'passed':
                                    success_count += 1
                                    logger.info(f"测试用例 {test_case.name} 执行成功")
                                else:
                                    failed_count += 1
                                    logger.warning(f"测试用例 {test_case.name} 执行失败: {execution.error_message}")

                            except Exception as e:
                                logger.error(f"执行测试用例 {test_case.name} 时发生异常: {str(e)}")
                                execution.status = 'failed'
                                execution.error_message = str(e)
                                execution.finished_at = timezone.now()
                                execution.save()
                                failed_count += 1

                        # 更新任务执行结果
                        if failed_count == 0:
                            task.successful_runs += 1
                            task.last_result = {
                                'status': 'success',
                                'message': f'执行完成: {success_count}个成功',
                                'success_count': success_count,
                                'failed_count': failed_count
                            }
                            task.error_message = ''
                            task.save()

                            # 发送成功通知
                            self._send_task_notification(task, success=True)
                        else:
                            task.failed_runs += 1
                            task.last_result = {
                                'status': 'partial',
                                'message': f'执行完成: {success_count}个成功, {failed_count}个失败',
                                'success_count': success_count,
                                'failed_count': failed_count
                            }
                            task.error_message = f'{failed_count}个测试用例执行失败'
                            task.save()

                            # 发送失败通知
                            self._send_task_notification(task, success=False)

                    except Exception as e:
                        logger.error(f"执行定时任务测试用例时发生异常: {str(e)}")
                        task.failed_runs += 1
                        task.last_result = {'status': 'failed', 'message': str(e)}
                        task.error_message = str(e)
                        task.save()

                        # 发送失败通知
                        self._send_task_notification(task, success=False)

                # 启动后台线程执行测试
                thread = threading.Thread(target=run_test_cases)
                thread.daemon = True
                thread.start()

                log_operation('run', 'scheduled_task', task.id, task.name, request.user)

                return Response({
                    'message': '测试用例开始执行',
                    'task_id': task.id,
                    'task_name': task.name,
                    'test_case_count': test_case_count,
                    'engine': task.engine,
                    'browser': task.browser,
                    'headless': task.headless
                }, status=status.HTTP_200_OK)

            else:
                return Response({
                    'error': '不支持的任务类型'
                }, status=status.HTTP_400_BAD_REQUEST)

        except Exception as e:
            logger.error(f'执行定时任务失败: {str(e)}')
            return Response({
                'error': f'执行失败: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def _send_task_notification(self, task, success):
        """发送任务执行通知"""
        try:
            logger.info(f"准备发送任务 {task.id} 的通知，执行结果: {'成功' if success else '失败'}")

            # 检查是否需要发送通知
            if success and not task.notify_on_success:
                logger.info("任务执行成功但未启用成功通知")
                return

            if not success and not task.notify_on_failure:
                logger.info("任务执行失败但未启用失败通知")
                return

            # 检查通知类型
            if not task.notification_type:
                logger.info("未设置通知类型")
                return

            logger.info(f"通知类型: {task.notification_type}")

            # 根据通知类型发送不同的通知
            if task.notification_type in ['webhook', 'both']:
                logger.info("发送Webhook通知")
                self._send_webhook_notification(task, success)

            if task.notification_type in ['email', 'both']:
                logger.info("发送邮件通知")
                self._send_email_notification(task, success)

        except Exception as e:
            logger.error(f"发送通知失败: {str(e)}", exc_info=True)

    def _send_webhook_notification(self, task, success):
        """发送Webhook通知"""
        try:

            logger.info("=== 开始发送Webhook通知 ===")

            all_webhook_bots = NotificationService.get_active_bots(scope='ui_automation')
            if not all_webhook_bots:
                logger.warning("没有找到任何启用的webhook机器人配置")
                return

            logger.info(f"找到 {len(all_webhook_bots)} 个启用的webhook机器人配置")

            # 构建详细的执行信息
            execution_details = self._build_execution_details(task, success)
            status_text = '成功' if success else '失败'
            task_type_text = '测试套件执行' if task.task_type == 'TEST_SUITE' else '测试用例执行'
            last_result = task.last_result or {}
            result_message = last_result.get('message', '')
            local_run_time = timezone.localtime(task.last_run_time).strftime(
                '%Y-%m-%d %H:%M:%S') if task.last_run_time else '未知'

            title = f"UI自动化定时任务执行{status_text}"
            content = MessageTemplates.render(
                'UI_EXECUTION_SUCCESS' if success else 'UI_EXECUTION_FAILURE',
                {
                    'task_name': task.name,
                    'run_time': local_run_time,
                    'engine': task.engine.upper(),
                    'browser': task.browser.capitalize(),
                    'duration': execution_details.get('duration_formatted', '0秒'),
                    'total': execution_details.get('total_count', 0),
                    'passed': execution_details.get('passed_count', 0),
                    'failed': execution_details.get('failed_count', 0),
                    'pass_rate': execution_details.get('pass_rate', '0%'),
                    'error_message': task.error_message or result_message if not success else '',
                    'extra': f"执行结果: {result_message}" if result_message else '',
                }
            )

            for bot in all_webhook_bots:
                if not bot.get('enabled', True) or not bot.get('webhook_url'):
                    logger.info(f"跳过未启用或无URL的机器人: {bot.get('name', 'Unknown')}")
                    continue

                result = NotificationService.send_webhook(
                    bot,
                    content=content,
                    title=title,
                    is_success=success
                )

                log_kwargs = {
                    'task': task,
                    'task_name': task.name,
                    'task_type': task.task_type,
                    'notification_type': 'task_execution',
                    'sender_name': '系统Webhook通知',
                    'sender_email': 'system@notification.com',
                    'recipient_info': [{'name': bot.get('name', 'Unknown'), 'webhook_url': result['signed_url'] or result['webhook_url']}],
                    'webhook_bot_info': bot,
                    'notification_content': json.dumps(result['message_data'], ensure_ascii=False),
                    'status': 'success' if result['success'] else 'failed',
                    'sent_at': timezone.now()
                }
                if not result['success']:
                    log_kwargs['error_message'] = result['error'] or f"HTTP {result['status_code']}: {result['response_text']}"
                log_kwargs['response_info'] = {'status_code': result['status_code'], 'response': result['response_text']}

                UiNotificationLog.objects.create(**log_kwargs)

        except Exception as e:
            logger.error(f"发送Webhook通知失败: {str(e)}", exc_info=True)

    def _build_execution_details(self, task, success):
        """构建执行详情信息"""
        details = {
            'total_count': 0,
            'passed_count': 0,
            'failed_count': 0,
            'pass_rate': '0%',
            'duration': 0,
            'duration_formatted': '0秒',
            'failed_cases_html': '<p>无失败用例</p>'
        }

        # 获取最后执行结果
        last_result = task.last_result or {}
        success_count = last_result.get('success_count', 0)
        failed_count = last_result.get('failed_count', 0)
        total_count = success_count + failed_count
        
        details['total_count'] = total_count
        details['passed_count'] = success_count
        details['failed_count'] = failed_count
        
        # 计算通过率
        if total_count > 0:
            pass_rate = (success_count / total_count) * 100
            details['pass_rate'] = f'{pass_rate:.1f}%'
        
        # 处理执行时长
        duration = last_result.get('execution_time', 0) or last_result.get('duration', 0)
        details['duration'] = duration
        
        # 格式化执行时长
        if duration < 60:
            details['duration_formatted'] = f"{duration:.2f}秒"
        elif duration < 3600:
            minutes = int(duration // 60)
            seconds = int(duration % 60)
            details['duration_formatted'] = f"{minutes}分{seconds}秒"
        else:
            hours = int(duration // 3600)
            minutes = int((duration % 3600) // 60)
            seconds = int(duration % 60)
            details['duration_formatted'] = f"{hours}小时{minutes}分{seconds}秒"

        # 构建失败用例的HTML表格
        if failed_count > 0:
            failed_html = '<table class="stats-table">'
            failed_html += '<tr><th>用例名称</th><th>错误信息</th></tr>'
            
            # 尝试获取失败用例详情
            if 'failed_cases' in last_result:
                failed_cases = last_result['failed_cases']
                for i, case in enumerate(failed_cases[:10]):  # 最多显示10个失败用例
                    case_name = case.get('name', f'测试用例 {i+1}')
                    error_message = case.get('error', '无错误信息')
                    failed_html += f'''<tr>
                        <td>{case_name}</td>
                        <td style="color: #f44336;">{error_message}</td>
                    </tr>'''
                
                if len(failed_cases) > 10:
                    failed_html += f'<p style="margin-top: 10px; color: #666;">...还有 {len(failed_cases) - 10} 个失败用例未显示</p>'
            else:
                failed_html += '<tr><td>无详细信息</td><td>无详细信息</td></tr>'
            
            failed_html += '</table>'
            details['failed_cases_html'] = failed_html

        # 添加测试套件信息
        if task.task_type == 'TEST_SUITE' and hasattr(task, 'test_suite') and task.test_suite:
            details['suite_name'] = task.test_suite.name
            
        # 添加测试用例信息
        elif task.task_type == 'TEST_CASE' and hasattr(task, 'test_case') and task.test_case:
            details['case_name'] = task.test_case.name

        return details

    def _send_email_notification(self, task, success):
        """发送邮件通知"""
        try:
            # 获取收件人列表
            recipients = []
            if task.notify_emails:
                if isinstance(task.notify_emails, list):
                    recipients = task.notify_emails
                else:
                    recipients = [task.notify_emails]

            if not recipients:
                logger.warning("没有找到任何邮件收件人")
                return

            # 准备邮件内容
            subject = f"UI自动化定时任务执行{'成功' if success else '失败'}: {task.name}"
            execution_details = self._build_execution_details(task, success)

            # 构建额外信息行
            info_rows = [
                {"label": "任务类型:", "value": '测试套件执行' if task.task_type == 'TEST_SUITE' else '测试用例执行'},
                {"label": "执行引擎:", "value": task.engine.upper()},
                {"label": "浏览器:", "value": task.browser.capitalize()},
                {"label": "执行时长:", "value": execution_details.get('duration_formatted', '0秒')},
            ]

            # 构建额外 section
            extra_sections = []
            if task.task_type == 'TEST_SUITE' and hasattr(task, 'test_suite') and task.test_suite:
                extra_sections.append(NotificationService.build_info_section(
                    '测试套件信息',
                    [{"label": "套件名称:", "value": execution_details.get("suite_name", "N/A")}]
                ))
            elif task.task_type == 'TEST_CASE' and hasattr(task, 'test_case') and task.test_case:
                extra_sections.append(NotificationService.build_info_section(
                    '测试用例信息',
                    [{"label": "用例名称:", "value": execution_details.get("case_name", "N/A")}]
                ))

            message = NotificationService.build_task_execution_email(
                header_title=f"UI自动化定时任务执行{'成功' if success else '失败'}",
                task_name=task.name,
                success=success,
                execution_time=timezone.localtime(task.last_run_time).strftime('%Y-%m-%d %H:%M:%S') if task.last_run_time else '未知',
                info_rows=info_rows,
                stats=execution_details,
                extra_sections=extra_sections,
                error_message=task.error_message,
            )

            result = NotificationService.send_task_execution_notification(
                subject=subject,
                html_body=message,
                recipients=recipients,
            )

            # 记录通知日志
            UiNotificationLog.objects.create(
                task=task,
                task_name=task.name,
                task_type=task.task_type,
                notification_type='task_execution',
                sender_name='系统邮件通知',
                sender_email=result['from_email'] or '',
                recipient_info=[{'email': email} for email in result['recipients']],
                notification_content=message,
                status='success' if result['success'] else 'failed',
                error_message=result['error'] or '',
                sent_at=timezone.now()
            )

        except Exception as e:
            logger.error(f"发送邮件通知失败: {str(e)}", exc_info=True)


class RecordingViewSet(viewsets.GenericViewSet):
    """录制会话管理ViewSet"""
    permission_classes = [IsAuthenticated]
    
    @action(detail=False, methods=['post'])
    def start(self, request):
        """开始录制会话"""
        try:
            project_id = request.data.get('project_id')
            base_url = request.data.get('base_url')
            
            if not project_id or not base_url:
                return Response(
                    {'error': '项目ID和基础URL不能为空'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            project = get_object_or_404(Project, id=project_id)
            
            # 创建录制会话
            session = RecordingSession.objects.create(
                project=project,
                created_by=request.user,
                base_url=base_url
            )
            
            # 获取JWT token
            from rest_framework_simplejwt.tokens import AccessToken
            token = AccessToken.for_user(request.user)
            
            return Response({
                'session_id': str(session.id),
                'base_url': session.base_url,
                'token': str(token)
            }, status=status.HTTP_200_OK)
            
        except Exception as e:
            logger.error(f"开始录制会话失败: {str(e)}", exc_info=True)
            return Response(
                {'error': f'开始录制会话失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=False, methods=['post'])
    def start_popup(self, request):
        """开始弹窗录制：后端启动真实浏览器窗口，用户在窗口内操作即被记录。

        返回 session_id；若浏览器无法启动（如无图形界面/未安装 Chromium）
        则返回 500 并附带错误信息。
        """
        try:
            project_id = request.data.get('project_id')
            base_url = request.data.get('base_url')

            if not project_id or not base_url:
                return Response(
                    {'error': '项目ID和基础URL不能为空'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            project = get_object_or_404(Project, id=project_id)

            # 创建录制会话
            session = RecordingSession.objects.create(
                project=project,
                created_by=request.user,
                base_url=base_url
            )

            # 启动托管浏览器录制线程
            from .recording_engine import PopupRecorder, register_recorder, unregister_recorder
            rec = PopupRecorder(
                session_id=str(session.id),
                base_url=base_url,
                project_id=project_id,
                user_id=request.user.id,
            )
            # 并发上限校验（register_recorder 内部按 MAX_CONCURRENT_RECORDERS 抛错）
            try:
                register_recorder(rec)
            except RuntimeError as e:
                session.delete()
                return Response(
                    {'error': str(e)},
                    status=status.HTTP_429_TOO_MANY_REQUESTS
                )
            try:
                rec.start()
            except Exception as e:
                unregister_recorder(str(session.id))
                session.delete()
                return Response(
                    {'error': f'启动录制浏览器失败: {e}'},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR
                )

            # 事件驱动等待浏览器就绪（或启动失败），不再固定阻塞 1.5s。
            # 浏览器创建成功会立即唤醒；启动失败（如缺少图形界面/Chromium）也会唤醒并置 error。
            rec.wait_ready(timeout=10)
            if rec.error:
                unregister_recorder(str(session.id))
                session.status = 'cancelled'
                session.ended_at = timezone.now()
                session.save()
                return Response(
                    {'error': f'打开录制浏览器失败: {rec.error}'},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR
                )

            return Response({
                'session_id': str(session.id),
                'base_url': session.base_url,
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"开始弹窗录制失败: {str(e)}", exc_info=True)
            return Response(
                {'error': f'开始弹窗录制失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'])
    def stop_popup(self, request, pk=None):
        """停止弹窗录制：关闭浏览器窗口并统计已记录事件数。"""
        try:
            session = get_object_or_404(RecordingSession, id=pk)

            from .recording_engine import get_recorder, unregister_recorder
            rec = get_recorder(str(session.id))
            event_count = 0
            if rec:
                event_count = rec.stop()
                # 在请求线程中批量落库（录制线程不直接写库，避免连接问题导致步骤丢失）
                try:
                    flushed = rec.flush_events_to_db()
                    if flushed:
                        event_count = flushed
                except Exception as fe:
                    logger.error(f"落库录制事件失败: {fe}", exc_info=True)
                unregister_recorder(str(session.id))
            else:
                # 录制器线程已不存在（如服务重启），从数据库统计
                event_count = session.events.count()

            session.status = 'finished'
            session.ended_at = timezone.now()
            session.save()

            return Response({
                'ok': True,
                'session_id': str(session.id),
                'event_count': event_count,
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"停止弹窗录制失败: {str(e)}", exc_info=True)
            return Response(
                {'error': f'停止弹窗录制失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'])
    def events(self, request, pk=None):
        """上传录制事件"""
        try:
            session = get_object_or_404(RecordingSession, id=pk)
            events = request.data.get('events', [])
            
            # 保存事件
            for i, event_data in enumerate(events):
                RecordingEvent.objects.create(
                    session=session,
                    sequence=i + 1,
                    event_type=event_data.get('event_type'),
                    page_url=event_data.get('page_url'),
                    locator_snapshot=event_data.get('locator'),
                    input_value=event_data.get('input_value'),
                    text=event_data.get('text'),
                    element_meta=event_data.get('element_meta'),
                    extra=event_data.get('extra')
                )
            
            return Response({'ok': True}, status=status.HTTP_200_OK)
            
        except Exception as e:
            logger.error(f"上传录制事件失败: {str(e)}", exc_info=True)
            return Response(
                {'error': f'上传录制事件失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
    
    @action(detail=True, methods=['post'], url_path='save-as-testcase')
    def save_as_testcase(self, request, pk=None):
        """将录制保存为测试用例"""
        try:
            session = get_object_or_404(RecordingSession, id=pk)
            name = request.data.get('name')
            description = request.data.get('description', '')
            priority = request.data.get('priority', 'medium')
            events = request.data.get('events', [])
            
            if not name:
                return Response(
                    {'error': '用例名称不能为空'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            # 如果没有提供事件，则从数据库获取
            if not events:
                # 兜底：若 stop_popup 尚未落库（如录制器仍在内存缓冲），先补刷一次
                if session.events.count() == 0:
                    try:
                        from .recording_engine import get_recorder
                        rec = get_recorder(str(session.id))
                        if rec:
                            rec.flush_events_to_db()
                    except Exception as fe:
                        logger.error(f"保存前补刷录制事件失败: {fe}", exc_info=True)
                events = []
                for event in session.events.order_by('sequence'):
                    events.append({
                    'event_type': event.event_type,
                    'page_url': event.page_url,
                    'locator': event.locator_snapshot,
                    'candidates': event.candidates,
                    'input_value': event.input_value,
                    'text': event.text,
                    'element_meta': event.element_meta,
                    'extra': event.extra
                })
            
            # 创建测试用例
            test_case = TestCase.objects.create(
                name=name,
                description=description,
                project=session.project,
                status='draft',
                priority=priority,
                created_by=request.user
            )
            
            # 处理事件，生成测试步骤
            step_number = 1
            last_step = None
            for event in events:
                event_type = event.get('event_type')
                locator = event.get('locator')
                input_value = event.get('input_value')

                # 生成步骤
                if event_type == 'click':
                    # 查找或创建元素
                    element = self._find_or_create_element(session.project, locator, event)
                    TestCaseStep.objects.create(
                        test_case=test_case,
                        step_number=step_number,
                        action_type='click',
                        element=element,
                        description=f'点击{element.name if element else "元素"}'
                    )
                    last_step = None
                    step_number += 1
                elif event_type in ('input', 'change'):
                    # 查找或创建元素
                    element = self._find_or_create_element(session.project, locator, event)
                    # 合并连续的同元素 input/change：只保留最后一次输入值，避免重复 fill 步骤
                    if (element is not None and last_step is not None
                            and last_step.action_type == 'fill'
                            and last_step.element_id == element.id):
                        last_step.input_value = input_value
                        last_step.description = f'输入文本到{element.name if element else "元素"}'
                        last_step.save(update_fields=['input_value', 'description'])
                    else:
                        if event_type == 'change':
                            description = f'修改{element.name if element else "元素"}值'
                        else:
                            description = f'输入文本到{element.name if element else "元素"}'
                        last_step = TestCaseStep.objects.create(
                            test_case=test_case,
                            step_number=step_number,
                            action_type='fill',
                            element=element,
                            input_value=input_value,
                            description=description
                        )
                        step_number += 1
                elif event_type == 'key_press':
                    # 键盘操作（如输入完直接回车提交表单），不录会导致后续步骤整体错位
                    key_value = (event.get('extra') or {}).get('key') or 'Enter'
                    element = self._find_or_create_element(session.project, locator, event)
                    TestCaseStep.objects.create(
                        test_case=test_case,
                        step_number=step_number,
                        action_type='keyPress',
                        element=element,
                        key_value=key_value[:50],
                        description=f'在{element.name if element else "页面"}上按下 {key_value}'
                    )
                    last_step = None
                    step_number += 1
                elif event_type == 'navigate':
                    # 导航步骤，暂时跳过，因为会在测试开始时设置基础URL
                    pass
            
            # 更新会话状态
            session.status = 'finished'
            session.ended_at = timezone.now()
            session.save()
            
            # 序列化测试用例
            serializer = TestCaseSerializer(test_case)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
            
        except Exception as e:
            logger.error(f"保存测试用例失败: {str(e)}", exc_info=True)
            return Response(
                {'error': f'保存测试用例失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
    
    def _find_or_create_element(self, project, locator, event):
        """查找或创建元素。

        主定位器使用稳定定位（绝不依赖动态 id）；候选定位链写入
        Element.backup_locators，供回放时主定位器失效后回退。
        """
        element_meta = event.get('element_meta', {}) or {}
        raw_candidates = event.get('candidates') or []

        # 规范化候选链
        normalized = []
        for c in raw_candidates:
            if isinstance(c, dict) and c.get('value'):
                normalized.append({
                    'strategy': (c.get('strategy') or 'css'),
                    'value': c['value'],
                })
        # 若事件未携带候选链（例如历史数据），依据 element_meta 重建
        if not normalized:
            normalized = self._build_candidates_from_meta(element_meta)

        # 主定位器：优先使用传入 locator；若为动态 id 则改用候选链首条
        strategy = locator.get('strategy') if isinstance(locator, dict) else None
        value = locator.get('value') if isinstance(locator, dict) else None
        if strategy and value and not (strategy == 'id' and self._is_dynamic_id(value)):
            primary = {'strategy': strategy, 'value': value}
        elif normalized:
            primary = normalized[0]
        else:
            fallback = self._build_locator_from_meta(element_meta)
            if not fallback:
                return None
            primary = {'strategy': fallback['strategy'], 'value': fallback['value']}

        # 过滤候选链：丢弃动态 id、去重，并移除与主定位器相同的项
        chain = []
        seen = set()
        for c in normalized:
            cs = (c.get('strategy') or 'css').lower()
            cv = c.get('value')
            if not cv:
                continue
            if cs == 'id' and self._is_dynamic_id(cv):
                continue
            key = (cs, cv)
            if key in seen:
                continue
            seen.add(key)
            chain.append({'strategy': c.get('strategy') or 'css', 'value': cv})
        chain = [c for c in chain
                 if not (c['strategy'].lower() == primary['strategy'].lower()
                         and c['value'] == primary['value'])]
        backup_locators = chain or None

        # 查找现有元素（按主定位器）
        try:
            element = Element.objects.filter(
                project=project,
                locator_strategy__name=primary['strategy'],
                locator_value=primary['value'],
            ).first()
            if element:
                if backup_locators:
                    self._merge_backup_locators(element, backup_locators)
                return element

            # 通过任一候选（如 data-testid）复用已有元素
            for c in (chain or []):
                if c['strategy'].lower() == 'css' and c['value'].startswith('[data-testid='):
                    existing = Element.objects.filter(
                        project=project,
                        locator_strategy__name='css',
                        locator_value=c['value'],
                    ).first()
                    if existing:
                        self._merge_backup_locators(existing, backup_locators)
                        return existing

            # 创建新元素
            locator_strategy, _ = LocatorStrategy.objects.get_or_create(name=primary['strategy'])
            element_name = self._generate_element_name(event)
            element = Element.objects.create(
                project=project,
                name=element_name,
                locator_strategy=locator_strategy,
                locator_value=primary['value'],
                element_type=self._get_element_type(element_meta.get('tag', '')),
                backup_locators=backup_locators,
            )
            return element

        except Exception as e:
            logger.error(f"查找或创建元素失败: {str(e)}", exc_info=True)
            return None

    def _merge_backup_locators(self, element, backup_locators):
        """将新候选定位器合并进元素已有的 backup_locators（去重）。"""
        existing = element.backup_locators or []
        seen = {(b.get('strategy', '').lower(), b.get('value')) for b in existing if isinstance(b, dict)}
        changed = False
        for b in (backup_locators or []):
            key = (b.get('strategy', '').lower(), b.get('value'))
            if key not in seen:
                existing.append({'strategy': b.get('strategy') or 'css', 'value': b.get('value')})
                seen.add(key)
                changed = True
        if changed:
            element.backup_locators = existing
            element.save(update_fields=['backup_locators'])
    
    def _generate_element_name(self, event):
        """生成元素名称（优先用可辨识的定位属性，而非笼统的 event_type）"""
        element_meta = event.get('element_meta', {}) or {}
        candidates = [
            element_meta.get('id'),
            element_meta.get('name'),
            element_meta.get('data_testid'),
            element_meta.get('aria_label'),
            (element_meta.get('text') or '').strip(),
        ]
        for c in candidates:
            if c and str(c).strip():
                return f'录制元素 - {str(c).strip()[:20]}'
        tag = (element_meta.get('tag') or '').strip()
        if tag:
            return f'录制元素 - {tag.lower()}'
        return f'录制元素 - {event.get("event_type", "unknown")}'
    
    def _get_element_type(self, tag):
        """根据标签获取元素类型"""
        if not tag:
            return 'CONTAINER'
        tag_map = {
            'BUTTON': 'BUTTON',
            'INPUT': 'INPUT',
            'SELECT': 'DROPDOWN',
            'TEXTAREA': 'INPUT',
            'A': 'LINK',
            'DIV': 'CONTAINER',
            'SPAN': 'TEXT',
            'IMG': 'IMAGE'
        }
        return tag_map.get(str(tag).upper(), 'CONTAINER')

    def _build_locator_from_meta(self, element_meta):
        """根据 element_meta 构造单个稳定定位器（不依赖动态 id）。"""
        if not element_meta:
            return None
        for attr in ('data_testid', 'data-testid', 'data_cy', 'data-cy',
                     'data_test', 'data-test', 'data_qa', 'data-qa'):
            v = element_meta.get(attr)
            if v:
                return {'strategy': 'css', 'value': f'[data-testid="{v}"]'}
        name = element_meta.get('name')
        if name:
            return {'strategy': 'name', 'value': name}
        aria = element_meta.get('aria_label') or element_meta.get('aria-label')
        if aria:
            return {'strategy': 'css', 'value': f'[aria-label="{aria}"]'}
        role = element_meta.get('role')
        if role:
            return {'strategy': 'css', 'value': f'[role="{role}"]'}
        title = element_meta.get('title')
        if title:
            return {'strategy': 'css', 'value': f'[title="{title}"]'}
        tag = (element_meta.get('tag') or '').upper()
        text = (element_meta.get('text') or '').strip()
        classes = element_meta.get('classes') or []
        stable = [c for c in classes if c and ' ' not in c and self._is_stable_class(c)]
        # 可见短文本：放宽到任意元素（EP 菜单标题/标签多为 div/li 包裹），
        # 优先与稳定 class 组合成 class:has-text(锚定，最稳)，否则裸 text=
        if text and len(text) <= 50 and stable and tag:
            safe = text.replace('"', '\\"')
            return {'strategy': 'css', 'value': tag.lower() + '.' + '.'.join(stable) + f':has-text("{safe}")'}
        if text and len(text) <= 30:
            return {'strategy': 'text', 'value': text}
        if tag and stable:
            return {'strategy': 'css', 'value': tag.lower() + '.' + '.'.join(stable)}
        elem_id = element_meta.get('id')
        if elem_id and not self._is_dynamic_id(elem_id) and ':' not in elem_id:
            return {'strategy': 'id', 'value': elem_id}
        return None

    def _build_candidates_from_meta(self, element_meta):
        """根据 element_meta 构造有序候选定位链（框架无关、稳定优先）。"""
        if not element_meta:
            return []
        out = []
        seen = set()

        def push(strategy, value):
            if not value:
                return
            key = (str(strategy).lower(), value)
            if key in seen:
                return
            seen.add(key)
            out.append({'strategy': strategy, 'value': value})

        for attr in ('data_testid', 'data-testid', 'data_cy', 'data-cy',
                     'data_test', 'data-test', 'data_qa', 'data-qa'):
            v = element_meta.get(attr)
            if v:
                push('css', f'[data-testid="{v}"]')
                break
        name = element_meta.get('name')
        if name:
            push('name', name)
        aria = element_meta.get('aria_label') or element_meta.get('aria-label')
        if aria:
            push('css', f'[aria-label="{aria}"]')
        role = element_meta.get('role')
        if role:
            push('css', f'[role="{role}"]')
        title = element_meta.get('title')
        if title:
            push('css', f'[title="{title}"]')
        tag = (element_meta.get('tag') or '').upper()
        text = (element_meta.get('text') or '').strip()
        classes = element_meta.get('classes') or []
        stable = [c for c in classes if c and ' ' not in c and self._is_stable_class(c)]
        # 可见短文本：放宽到任意元素，优先 class:has-text 锚定，再补裸 text=
        if text and len(text) <= 50 and stable and tag:
            safe = text.replace('"', '\\"')
            push('css', tag.lower() + '.' + '.'.join(stable) + f':has-text("{safe}")')
        if text and len(text) <= 30:
            push('text', text)
        # 稳定 class 单独作为候选（不含 nth-of-type 位置，抵抗 DOM 重排）
        if stable:
            push('css', tag.lower() + '.' + '.'.join(stable))
        elem_id = element_meta.get('id')
        if elem_id and not self._is_dynamic_id(elem_id) and ':' not in elem_id:
            push('id', elem_id)
        return out

    def _is_stable_class(self, c):
        """判断 class 是否稳定（对应前端 isStableClass）。"""
        if not c:
            return False
        if re.match(r'^[0-9a-f]{6,}$', c, re.I):
            return False
        if re.search(r'\d{4,}', c):
            return False
        if re.match(r'^(el|vue|v|data-v|react|ng)-', c, re.I) and re.search(r'\d', c):
            return False
        return True

    def _is_dynamic_id(self, value: str) -> bool:
        """简单判断ID是否可能为动态ID：包含数字/长数字串/UUID样式等"""
        if not value:
            return False
        has_digit = bool(re.search(r'\d', value))
        long_number = bool(re.search(r'\d{4,}', value))
        uuid_like = bool(re.search(r'[0-9a-f]{8}-[0-9a-f]{4}', value, re.I))
        return has_digit or long_number or uuid_like


class UiNotificationLogViewSet(viewsets.ReadOnlyModelViewSet):
    """UI通知日志视图集（只读）"""
    queryset = UiNotificationLog.objects.all()
    serializer_class = UiNotificationLogSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['status', 'notification_type']
    search_fields = ['task_name', 'notification_content']
    ordering_fields = ['created_at', 'sent_at']
    ordering = ['-created_at']

    @action(detail=True, methods=['post'])
    def retry(self, request, pk=None):
        """重试发送通知"""
        log = self.get_object()
        if log.status == 'failed':
            # 这里应该触发实际的重试逻辑
            log.retry_count += 1
            log.is_retried = True
            log.save()
            return Response({'message': '通知已加入重试队列'})
        return Response({'error': '只能重试失败的通知'}, status=status.HTTP_400_BAD_REQUEST)


class UiTaskNotificationSettingViewSet(viewsets.ModelViewSet):
    """UI任务通知设置视图集"""
    queryset = UiTaskNotificationSetting.objects.all()
    serializer_class = UiTaskNotificationSettingSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['task', 'is_enabled', 'notification_type']


class AICaseViewSet(viewsets.ModelViewSet):
    queryset = AICase.objects.all()
    permission_classes = [IsAuthenticated]
    serializer_class = AICaseSerializer
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['project']
    search_fields = ['name', 'description', 'task_description']
    ordering = ['-created_at']

    def get_queryset(self):
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        # 返回用户有权限的项目下的AI用例，以及没有关联项目的AI用例
        return AICase.objects.filter(
            models.Q(project__in=accessible_projects) | models.Q(project__isnull=True)
        ).distinct()

    def perform_create(self, serializer):
        instance = serializer.save(created_by=self.request.user)

    def perform_update(self, serializer):
        instance = serializer.save()

    def perform_destroy(self, instance):
        instance.delete()

    @action(detail=True, methods=['post'])
    def run(self, request, pk=None):
        """执行 AI 用例"""
        ai_case = self.get_object()

        # 创建执行记录
        execution_record = AIExecutionRecord.objects.create(
            project=ai_case.project,
            ai_case=ai_case,
            case_name=ai_case.name,
            task_description=ai_case.task_description,
            status='running',
            executed_by=request.user,
            logs="正在分析任务...\n"
        )

        from .ai_execution_helpers import start_ai_execution_thread
        start_ai_execution_thread(
            execution_record,
            ai_case.task_description,
            STOP_SIGNALS,
        )

        return Response({
            'message': 'AI 用例开始执行',
            'execution_id': execution_record.id
        })


# 全局停止信号字典 {execution_id: bool}
STOP_SIGNALS = {}


class AIExecutionRecordViewSet(viewsets.ModelViewSet):
    """AI执行记录视图集"""
    queryset = AIExecutionRecord.objects.all()
    serializer_class = AIExecutionRecordSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['project', 'ai_case', 'status']
    ordering = ['-start_time']

    def get_queryset(self):
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        # 返回用户有权限的项目下的执行记录，以及没有关联项目的执行记录
        return AIExecutionRecord.objects.filter(
            models.Q(project__in=accessible_projects) | models.Q(project__isnull=True)
        ).distinct()

    def perform_destroy(self, instance):
        instance.delete()

    @action(detail=False, methods=['post'])
    def batch_delete(self, request):
        """批量删除AI执行记录"""
        try:
            ids = request.data.get('ids', [])

            # 验证ids参数
            if not ids:
                return Response({'error': '请选择要删除的记录'}, status=status.HTTP_400_BAD_REQUEST)

            # 确保ids是列表
            if not isinstance(ids, list):
                return Response({'error': 'ids参数格式错误，应为数组'}, status=status.HTTP_400_BAD_REQUEST)

            # 只能删除自己有权限的项目下的记录
            queryset = self.get_queryset()
            records_to_delete = queryset.filter(id__in=ids)

            # 检查是否有权限删除这些记录
            if not records_to_delete.exists():
                return Response({'error': '未找到可删除的记录或没有权限删除'}, status=status.HTTP_404_NOT_FOUND)

            # 获取可删除记录的ID列表，避免对distinct()后的queryset调用delete()
            deletable_ids = list(records_to_delete.values_list('id', flat=True))

            # 使用ID列表直接删除，避免distinct()的问题
            deleted_count = AIExecutionRecord.objects.filter(id__in=deletable_ids).delete()[0]

            return Response({'message': f'成功删除 {deleted_count} 条记录', 'deleted_count': deleted_count})
        except Exception as e:
            logger.error(f"批量删除AI执行记录失败: {str(e)}", exc_info=True)
            return Response({'error': f'批量删除失败: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'], url_path='nl_to_plan')
    def nl_to_plan(self, request):
        """P2 自然语言任务入口：把自然语言描述拆成结构化探索计划。

        纯转换、不落库、不触发执行；无可用 LLM 时后端优雅降级（原样返回描述）。
        """
        nl_text = request.data.get('task_description') or request.data.get('nl_text') or ''
        if not str(nl_text).strip():
            return Response({'error': '缺少任务描述参数'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            from .browser_explore import nl_to_plan as _nl_to_plan
            plan = _nl_to_plan(str(nl_text))
            return Response(plan)
        except Exception as e:
            logger.error(f"自然语言转计划失败: {e}", exc_info=True)
            return Response({'error': f'生成计划失败: {e}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'], url_path='run_adhoc')
    def run_adhoc(self, request):
        """执行临时 AI 任务"""
        project_id = request.data.get('project_id')
        task_description = request.data.get('task_description')
        execution_mode = request.data.get('execution_mode', 'text')  # 默认文本模式
        enable_gif = request.data.get('enable_gif', True)  # GIF录制开关，默认开启

        if not task_description:
            return Response({'error': '缺少任务描述参数'}, status=status.HTTP_400_BAD_REQUEST)

        # 获取项目对象（如果提供了project_id）
        project = None
        if project_id:
            try:
                project = Project.objects.get(id=project_id)
            except Project.DoesNotExist:
                return Response({'error': '项目不存在'}, status=status.HTTP_404_NOT_FOUND)

        # 创建执行记录
        execution_record = AIExecutionRecord.objects.create(
            project=project,
            case_name="Adhoc Task",
            task_description=task_description,
            execution_mode=execution_mode,
            status='running',
            executed_by=request.user,
            logs="正在分析任务...\n"
        )

        from .ai_execution_helpers import start_ai_execution_thread
        start_ai_execution_thread(
            execution_record,
            task_description,
            STOP_SIGNALS,
            execution_mode=execution_mode,
            enable_gif=enable_gif,
        )

        return Response({
            'message': 'AI 任务开始执行',
            'execution_id': execution_record.id
        })

    @action(detail=True, methods=['post'], url_path='stop')
    def stop_task(self, request, pk=None):
        """停止正在执行的任务"""
        try:
            execution_id = int(pk)
            if execution_id in STOP_SIGNALS:
                STOP_SIGNALS[execution_id] = True
                return Response({'message': '已发送停止信号'})
            else:
                # 如果不在内存中，可能已经结束，或者重启过服务
                # 尝试直接更新数据库状态
                record = self.get_object()
                if record.status == 'running':
                    record.status = 'stopped'
                    record.end_time = timezone.now()
                    record.logs += "\n[System] 任务被强制标记为停止（未在运行队列中找到）。"
                    record.save()
                    return Response({'message': '任务已标记为停止'})
                return Response({'message': '任务不在运行中'}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['get'], url_path='report')
    def generate_report(self, request, pk=None):
        """
        生成AI执行报告

        Query Parameters:
            report_type: 报告类型 (summary/detailed/performance)，默认为 summary

        Returns:
            执行报告数据
        """
        try:
            record = self.get_object()
            report_type = request.query_params.get('report_type', 'summary')

            # 导入报告生成器
            from .reports import AIExecutionReportGenerator

            # 生成报告
            generator = AIExecutionReportGenerator(record)

            if report_type == 'detailed':
                report = generator.generate_detailed_report()
            elif report_type == 'performance':
                report = generator.generate_performance_report()
            else:  # summary
                report = generator.generate_summary_report()

            return Response({
                'success': True,
                'data': report,
                'report_type': report_type
            })

        except Exception as e:
            logger.error(f"生成AI执行报告失败: {e}", exc_info=True)
            return Response({
                'success': False,
                'error': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['get'], url_path='export-pdf')
    def export_pdf(self, request, pk=None):
        """
        导出AI执行报告为PDF

        Query Parameters:
            report_type: 报告类型 (summary/detailed/performance)，默认为 summary

        Returns:
            PDF文件下载
        """
        try:
            record = self.get_object()
            report_type = request.query_params.get('report_type', 'summary')

            # 导入报告生成器
            from .reports import AIExecutionReportGenerator
            from .pdf_generator import AIReportPDFGenerator

            # 生成报告数据
            generator = AIExecutionReportGenerator(record)

            if report_type == 'detailed':
                report_data = generator.generate_detailed_report()
            elif report_type == 'performance':
                report_data = generator.generate_performance_report()
            else:  # summary
                report_data = generator.generate_summary_report()

            # 生成PDF
            pdf_generator = AIReportPDFGenerator(report_data, report_type)
            pdf_buffer = pdf_generator.generate()

            # 生成文件名
            timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
            safe_case_name = "".join([c if c.isalnum() or c in (' ', '_', '-') else '_' for c in record.case_name])
            filename = f"AI_Report_{safe_case_name}_{timestamp}.pdf"

            # 返回PDF文件
            response = HttpResponse(
                pdf_buffer.getvalue(),
                content_type='application/pdf'
            )
            response['Content-Disposition'] = f'attachment; filename="{filename}"'
            response['Content-Length'] = len(pdf_buffer.getvalue())

            return response

        except ImportError as e:
            logger.error(f"PDF生成库未安装: {e}")
            return Response({
                'success': False,
                'error': 'PDF生成功能需要安装 reportlab 库，请运行: pip install reportlab'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as e:
            logger.error(f"导出PDF失败: {e}", exc_info=True)
            return Response({
                'success': False,
                'error': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class UiDashboardViewSet(viewsets.ViewSet):
    """UI自动化仪表盘视图集"""
    permission_classes = [IsAuthenticated]

    @action(detail=False, methods=['get'])
    def stats(self, request):
        """获取仪表盘统计数据"""
        user = request.user

        # 获取用户可访问的项目ID列表
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        project_ids = accessible_projects.values_list('id', flat=True)

        # 统计数据
        project_count = accessible_projects.count()

        # 测试用例数量
        test_case_count = TestCase.objects.filter(project_id__in=project_ids).count()

        # 测试套件数量（包含用例总数）
        suite_count = TestSuite.objects.filter(project_id__in=project_ids).count()

        from .models import TestSuiteTestCase
        suite_test_case_count = TestSuiteTestCase.objects.filter(
            test_suite__project_id__in=project_ids
        ).count()

        # 测试执行数量（传统+新版）
        execution_count = TestExecution.objects.filter(project_id__in=project_ids).count()
        test_case_execution_count = TestCaseExecution.objects.filter(project_id__in=project_ids).count()
        total_execution_count = execution_count + test_case_execution_count

        return Response({
            'project_count': project_count,
            'test_case_count': test_case_count,
            'suite_count': suite_test_case_count,
            'execution_count': total_execution_count
        })


