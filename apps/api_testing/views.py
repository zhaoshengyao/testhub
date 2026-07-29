from rest_framework import viewsets, status
from rest_framework.decorators import action, api_view
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters
from django.db import models
from django.utils import timezone
from django.http import HttpResponse, FileResponse, Http404, HttpResponseNotFound
from django.views.static import serve
from django.conf import settings
from django.views.decorators.csrf import csrf_exempt
import requests
import time
import os
import json
import logging
import subprocess
import traceback
import shutil
from pathlib import Path
from datetime import datetime, timedelta

from .models import (
    ApiProject, ApiCollection, ApiRequest, Environment,
    RequestHistory, TestSuite, TestExecution, TestSuiteRequest,
    ScheduledTask, TaskExecutionLog, NotificationLog,
    TaskNotificationSetting, OperationLog, AIServiceConfig,
)

from .serializers import (
    ApiProjectSerializer, ApiCollectionSerializer, ApiRequestSerializer,
    EnvironmentSerializer, RequestHistorySerializer, TestSuiteSerializer,
    TestSuiteRequestSerializer, TestExecutionSerializer,
    ScheduledTaskSerializer, TaskExecutionLogSerializer,
    NotificationLogSerializer, TaskNotificationSettingSerializer,
    NotificationLogDetailSerializer,
    TaskNotificationSettingDetailSerializer, OperationLogSerializer,
    AIServiceConfigSerializer
)

logger = logging.getLogger(__name__)

from .utils import execute_assertions
from .execution_engine import ApiExecutionEngine, ExecutionContext
from .operation_logger import log_operation
from apps.core.variable_resolver import VariableResolver
from .importers import get_importer, SwaggerImporter
from apps.core.notification_service import NotificationService
from apps.core.message_templates import MessageTemplates
from apps.core.security import validate_url_scheme, UnsafeUrlScheme


API_DEBUG_RUNTIME_SESSION_KEY = 'api_testing_runtime_variables'


def _get_runtime_scope_key(api_request, environment_id=None):
    project_id = None
    if getattr(api_request, 'collection_id', None) and getattr(api_request, 'collection', None):
        project_id = api_request.collection.project_id
    return f"{project_id or 'global'}:{environment_id or 'none'}"


def _accessible_api_requests(user):
    """返回用户可访问的 ApiRequest 查询集（对象级鉴权，与 ApiRequestViewSet.get_queryset 同口径）。

    规则：接口所属集合的项目为用户所有/参与，或无集合但由用户创建。
    供按 body 传 id 直查 ApiRequest 的 action 使用，防止 IDOR。
    """
    accessible_projects = ApiProject.objects.filter(
        models.Q(owner=user) | models.Q(members=user)
    )
    return ApiRequest.objects.filter(
        models.Q(collection__project__in=accessible_projects)
        | models.Q(collection__isnull=True, created_by=user)
    ).distinct()


from rest_framework.pagination import PageNumberPagination
import copy

from apps.core.pagination import StandardPagination


class ApiProjectViewSet(viewsets.ModelViewSet):
    queryset = ApiProject.objects.all()
    serializer_class = ApiProjectSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['project_type', 'status', 'owner']
    search_fields = ['name', 'description']
    ordering_fields = ['created_at', 'name', 'start_date']
    ordering = ['-created_at']
    
    def get_queryset(self):
        user = self.request.user
        return ApiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).select_related('owner').prefetch_related('members').distinct()
    
    def perform_create(self, serializer):
        """创建项目时记录日志"""
        instance = serializer.save()
        log_operation(
            operation_type='create',
            resource_type='project',
            resource_id=instance.id,
            resource_name=instance.name,
            user=self.request.user
        )
    
    def perform_update(self, serializer):
        """更新项目时记录日志"""
        instance = serializer.save()
        log_operation(
            operation_type='edit',
            resource_type='project',
            resource_id=instance.id,
            resource_name=instance.name,
            user=self.request.user
        )
    
    def perform_destroy(self, instance):
        """删除项目时记录日志"""
        log_operation(
            operation_type='delete',
            resource_type='project',
            resource_id=instance.id,
            resource_name=instance.name,
            user=self.request.user
        )
        instance.delete()
    
    @action(detail=False, methods=['post'], url_path='create-sample')
    def create_sample_project(self, request):
        """创建示例项目（宠物店）"""
        if ApiProject.objects.filter(name='宠物店API示例项目').exists():
            return Response({'message': '示例项目已存在'}, status=status.HTTP_400_BAD_REQUEST)
        
        # 创建示例项目
        project = ApiProject.objects.create(
            name='宠物店API示例项目',
            description='参考Apifox宠物店示例，包含用户管理、宠物管理、订单管理等接口',
            project_type='HTTP',
            status='IN_PROGRESS',
            owner=request.user,
            start_date=datetime.now().date()
        )
        
        # 创建示例数据
        self._create_sample_data(project, request.user)
        
        serializer = self.get_serializer(project)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['post'], url_path='discover-swagger')
    def discover_swagger(self, request):
        """探测站点常见路径下的 Swagger/OpenAPI 规范文档。

        入参 ``base_url``（站点根域名或文档地址均可）；命中返回解析出的
        ``swagger_url``、标题、版本与接口数量，供前端自动填充导入入口。
        """
        base_url = (request.data.get('base_url') or '').strip()
        if not base_url:
            return Response({'error': 'base_url 不能为空'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            from apps.api_testing.openapi_fetch import discover_openapi_spec
            url, spec = discover_openapi_spec(base_url)
        except Exception as exc:  # noqa: BLE001
            logger.warning('Swagger 探测失败 base_url=%s: %s', base_url, exc)
            return Response({'error': f'探测失败：{exc}'}, status=status.HTTP_400_BAD_REQUEST)

        info = spec.get('info') if isinstance(spec.get('info'), dict) else {}
        return Response({
            'swagger_url': url,
            'title': info.get('title', ''),
            'version': info.get('version', ''),
            'path_count': len(spec.get('paths', {}) or {}),
        })

    def _create_sample_data(self, project, user):
        """创建示例数据"""
        # 用户管理集合
        user_collection = ApiCollection.objects.create(
            project=project,
            name='用户管理',
            description='用户注册、登录、信息管理相关接口',
            order=1
        )
        
        # 用户注册接口
        ApiRequest.objects.create(
            collection=user_collection,
            name='用户注册',
            description='新用户注册接口',
            method='POST',
            url='{{base_url}}/api/users/register',
            headers={'Content-Type': 'application/json'},
            body={
                'type': 'json',
                'data': {
                    'username': 'testuser',
                    'email': 'test@example.com',
                    'password': 'password123'
                }
            },
            created_by=user,
            order=1
        )
        
        # 用户登录接口
        ApiRequest.objects.create(
            collection=user_collection,
            name='用户登录',
            description='用户登录获取token',
            method='POST',
            url='{{base_url}}/api/users/login',
            headers={'Content-Type': 'application/json'},
            body={
                'type': 'json',
                'data': {
                    'username': 'testuser',
                    'password': 'password123'
                }
            },
            created_by=user,
            order=2
        )
        
        # 宠物管理集合
        pet_collection = ApiCollection.objects.create(
            project=project,
            name='宠物管理',
            description='宠物信息增删改查接口',
            order=2
        )
        
        # 获取宠物列表
        ApiRequest.objects.create(
            collection=pet_collection,
            name='获取宠物列表',
            description='分页获取宠物列表',
            method='GET',
            url='{{base_url}}/api/pets',
            headers={'Authorization': 'Bearer {{token}}'},
            params={'page': '1', 'limit': '10'},
            created_by=user,
            order=1
        )
        
        # 创建宠物
        ApiRequest.objects.create(
            collection=pet_collection,
            name='创建宠物',
            description='添加新宠物信息',
            method='POST',
            url='{{base_url}}/api/pets',
            headers={
                'Content-Type': 'application/json',
                'Authorization': 'Bearer {{token}}'
            },
            body={
                'type': 'json',
                'data': {
                    'name': '小白',
                    'category': 'dog',
                    'age': 2,
                    'price': 1000
                }
            },
            created_by=user,
            order=2
        )


class ApiCollectionViewSet(viewsets.ModelViewSet):
    queryset = ApiCollection.objects.all()
    serializer_class = ApiCollectionSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['project', 'parent']
    
    def get_queryset(self):
        user = self.request.user
        return ApiCollection.objects.filter(
            project__in=ApiProject.objects.filter(
                models.Q(owner=user) | models.Q(members=user)
            )
        ).select_related('project', 'parent').prefetch_related('children').distinct()

    def perform_create(self, serializer):
        """创建集合时记录日志"""
        instance = serializer.save()
        log_operation(
            operation_type='create',
            resource_type='collection',
            resource_id=instance.id,
            resource_name=instance.name,
            user=self.request.user
        )

    def perform_update(self, serializer):
        """更新集合时记录日志"""
        instance = serializer.save()
        log_operation(
            operation_type='edit',
            resource_type='collection',
            resource_id=instance.id,
            resource_name=instance.name,
            user=self.request.user
        )

    def perform_destroy(self, instance):
        """删除集合时记录日志"""
        log_operation(
            operation_type='delete',
            resource_type='collection',
            resource_id=instance.id,
            resource_name=instance.name,
            user=self.request.user
        )
        instance.delete()

    @action(detail=False, methods=['get'])
    def search(self, request):
        """按关键字搜索当前用户可见的集合（名称/描述），可选按项目过滤。"""
        keyword = (request.query_params.get('keyword') or '').strip()
        project_id = request.query_params.get('project') or None

        qs = self.get_queryset()
        if project_id:
            qs = qs.filter(project_id=project_id)
        if keyword:
            qs = qs.filter(
                models.Q(name__icontains=keyword)
                | models.Q(description__icontains=keyword)
            )

        total = qs.count()
        qs = qs[:50]
        serializer = self.get_serializer(qs, many=True)
        return Response({'results': serializer.data, 'count': total})

    @action(detail=True, methods=['post'], url_path='execute-and-report')
    def execute_and_report(self, request, pk=None):
        """一键执行采集集合下的全部 HTTP 接口并生成 Allure 报告（Phase 2 闭环，异步化）。

        流程：取集合下全部 HTTP 接口 → 复用/创建同名 TestSuite → 同步 TestSuiteRequest
        → 预创建 TestExecution(PENDING) → 投递 Celery 任务异步执行 + 生成报告。
        立即返回 execution_id，前端轮询 GET /api-testing/test-executions/{id}/ 获取进度与 report_url，
        避免大集合同步执行阻塞请求线程。
        """
        from .tasks import run_api_collection_execution
        from .models import TestSuite, TestSuiteRequest, TestExecution

        collection = self.get_object()

        # 仅取 HTTP 接口（WebSocket 等无法用统一引擎执行）
        requests = collection.requests.filter(request_type='HTTP').order_by('id')
        if not requests.exists():
            return Response(
                {'error': '该集合没有可执行的 HTTP 接口'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # 复用同名 TestSuite（幂等：避免重复累积 / 与采集集合失同步）
        suite_name = f"采集集合-{collection.id}"
        suite, _ = TestSuite.objects.get_or_create(
            project=collection.project,
            name=suite_name,
            defaults={'created_by': request.user, 'environment': None, 'continue_on_failure': False},
        )

        # 重建该 suite 的请求列表，保证与采集集合当前内容一致
        suite.testsuiterequest_set.all().delete()
        for i, req in enumerate(requests):
            TestSuiteRequest.objects.create(
                test_suite=suite,
                request=req,
                order=i,
                enabled=True,
                assertions=req.assertions or [],
                extractors=req.extractors or [],
            )

        # 预创建执行记录（PENDING），立即返回供前端轮询，避免大集合阻塞请求线程
        execution = TestExecution.objects.create(
            test_suite=suite,
            status='PENDING',
            executed_by=request.user,
        )

        # 异步执行：真实 HTTP + 生成 Allure 在 Celery worker 中跑
        run_api_collection_execution.delay(execution.id, request.user.id)

        return Response({
            'execution_id': execution.id,
            'status': execution.status,
            'report_url': None,
        })


class ApiRequestViewSet(viewsets.ModelViewSet):
    queryset = ApiRequest.objects.all()
    serializer_class = ApiRequestSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ['collection', 'method', 'request_type']
    search_fields = ['name', 'url']
    
    def get_queryset(self):
        user = self.request.user
        accessible_projects = ApiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        )

        queryset = ApiRequest.objects.filter(
            models.Q(
                collection__project__in=accessible_projects
            ) | models.Q(
                collection__isnull=True,
                created_by=user
            )
        ).select_related('collection', 'collection__project', 'created_by').distinct()

        project_id = self.request.query_params.get('project')
        if project_id:
            queryset = queryset.filter(
                models.Q(collection__project_id=project_id) | models.Q(
                    collection__isnull=True,
                    created_by=user
                )
            ).distinct()

        return queryset

    def perform_create(self, serializer):
        """创建接口时记录日志"""
        instance = serializer.save()
        log_operation(
            operation_type='create',
            resource_type='request',
            resource_id=instance.id,
            resource_name=instance.name,
            user=self.request.user
        )

    def perform_update(self, serializer):
        """更新接口时记录日志"""
        instance = serializer.save()
        log_operation(
            operation_type='edit',
            resource_type='request',
            resource_id=instance.id,
            resource_name=instance.name,
            user=self.request.user
        )

    def perform_destroy(self, instance):
        """删除接口时记录日志"""
        log_operation(
            operation_type='delete',
            resource_type='request',
            resource_id=instance.id,
            resource_name=instance.name,
            user=self.request.user
        )
        instance.delete()

    @action(detail=True, methods=['post'])
    def copy(self, request, *args, **kwargs):
        """复制接口 — 克隆所有字段，JSON 字段深拷贝"""
        import copy as copy_module
        original = self.get_object()
        # 用字段迭代方式创建新对象（排除 id/created_at/updated_at）
        new = ApiRequest(**{
            f.name: getattr(original, f.name)
            for f in ApiRequest._meta.fields
            if f.name not in ('id', 'created_at', 'updated_at')
        })
        new.name = f"{original.name} (副本)"
        new.order = (original.order or 0) + 1
        new.created_by = request.user
        # JSON 字段深拷贝（避免共享引用）
        for json_field in ['headers', 'params', 'body', 'assertions', 'extractors']:
            setattr(new, json_field, copy_module.deepcopy(getattr(original, json_field)))
        if original.auth:
            new.auth = copy_module.deepcopy(original.auth)
        if original.response_schema:
            new.response_schema = copy_module.deepcopy(original.response_schema)
        new.save()
        serializer = self.get_serializer(new)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def execute(self, request, pk=None):
        """执行单个API请求，支持提取器提取变量"""
        logger.debug(f"ApiRequestViewSet.execute called, pk={pk}")
        
        try:
            # 经 get_object() 复用 get_queryset 归属过滤，防止越权执行他人接口
            api_request = self.get_object()
            environment_id = request.data.get('environment_id')
            extractors = request.data.get('extractors', [])
            runtime_variables = request.data.get('runtime_variables') or {}

            environment = None
            if environment_id:
                environment = Environment.objects.filter(id=environment_id).first()
                if not environment:
                    return Response({'error': '指定的环境不存在'}, status=status.HTTP_400_BAD_REQUEST)

            execution_engine = ApiExecutionEngine()
            context = ExecutionContext.from_environment(environment)
            scope_key = _get_runtime_scope_key(api_request, environment_id)
            session_runtime_variables = request.session.get(API_DEBUG_RUNTIME_SESSION_KEY, {}).get(scope_key, {})
            merged_runtime_variables = {}
            if isinstance(session_runtime_variables, dict):
                merged_runtime_variables.update(session_runtime_variables)
            if isinstance(runtime_variables, dict):
                merged_runtime_variables.update(runtime_variables)
            if merged_runtime_variables:
                context.set_runtime_variables(merged_runtime_variables)

            overrides = {
                'url': request.data.get('url', api_request.url),
                'method': request.data.get('method', api_request.method),
                'params': request.data.get('params', api_request.params),
                'headers': request.data.get('headers', api_request.headers),
                'body': request.data.get('body', api_request.body),
                'assertions': request.data.get('assertions', api_request.assertions),
                'extractors': extractors,
            }

            result = execution_engine.execute_api_request(
                api_request=api_request,
                environment=environment,
                executed_by=request.user,
                runtime_context=context,
                overrides=overrides,
            )

            if result.get('extracted_variables'):
                runtime_store = request.session.get(API_DEBUG_RUNTIME_SESSION_KEY, {})
                scoped_runtime_variables = runtime_store.get(scope_key, {})
                if not isinstance(scoped_runtime_variables, dict):
                    scoped_runtime_variables = {}
                scoped_runtime_variables.update(result.get('extracted_variables', {}))
                runtime_store[scope_key] = scoped_runtime_variables
                request.session[API_DEBUG_RUNTIME_SESSION_KEY] = runtime_store
                request.session.modified = True

            history = result.get('history')
            response = result.get('response')

            return Response({
                'success': result.get('success', True),
                'history_id': history.id if history else None,
                'status_code': response.status_code if response else None,
                'response_time': result.get('response_time'),
                'assertions_results': result.get('assertions_results'),
                'extractor_results': result.get('extractor_results', []),
                'extracted_variables': result.get('extracted_variables', {}),
                'runtime_variables': context.snapshot().get('runtime', {}),
                'response_data': result.get('response_data'),
                'request_info': result.get('rendered'),
            })

        except Exception as e:
            logger.error(f'执行接口失败: {str(e)}\n{traceback.format_exc()}')
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['post'], url_path='import-preview')
    def import_preview(self, request):
        """阶段一：解析导入文件，返回预览数据（不写入数据库）"""
        try:
            project_id = request.data.get('project_id')
            collection_id = request.data.get('collection_id')
            import_type = request.data.get('import_type', 'postman')
            import_mode = request.data.get('import_mode', 'add')
            options = request.data.get('options', {})
            data = request.data.get('data')

            if not project_id:
                return Response({'error': '项目ID不能为空'}, status=status.HTTP_400_BAD_REQUEST)

            project = ApiProject.objects.filter(id=project_id).first()
            if not project:
                return Response({'error': '项目不存在'}, status=status.HTTP_400_BAD_REQUEST)

            collection = None
            if collection_id:
                collection = ApiCollection.objects.filter(id=collection_id, project=project).first()

            if import_mode not in ('add', 'skip_existing'):
                return Response({'error': 'import_mode 仅支持 add 或 skip_existing'}, status=status.HTTP_400_BAD_REQUEST)

            # 获取导入器类
            try:
                importer_cls = get_importer(import_type)
            except ValueError as e:
                return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

            if not data:
                return Response({'error': f'{import_type} 导入需要提供 data 字段'}, status=status.HTTP_400_BAD_REQUEST)

            importer = importer_cls(
                project=project,
                collection=collection,
                created_by=request.user,
                import_mode=import_mode,
                options=options,
            )
            result = importer.preview(data)

            # 获取 collection 信息（预览阶段不创建 collection）
            default_name = options.get("default_collection_name") or f"{import_type}导入"
            if collection:
                collection_name = collection.name
                collection_id_out = collection.id
            else:
                collection_name = default_name
                collection_id_out = None

            return Response({
                'import_type': import_type,
                'collection_id': collection_id_out,
                'collection_name': collection_name,
                **result.to_preview_dict(),
            })

        except Exception as e:
            logger.error(f'导入预览失败: {str(e)}')
            return Response({'error': f'预览失败: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'], url_path='import-batch')
    def import_batch(self, request):
        """批量导入接口：支持 Swagger / Postman / HAR

        两阶段模式：
        - 阶段一：调用 import-preview 获取预览数据
        - 阶段二：传入 preview_data 确认导入

        旧版一步到位模式仍兼容（直接传入 data）。
        """
        try:
            project_id = request.data.get('project_id')
            collection_id = request.data.get('collection_id')
            import_type = request.data.get('import_type', 'swagger')
            import_mode = request.data.get('import_mode', 'add')
            options = request.data.get('options', {})
            data = request.data.get('data')
            preview_data = request.data.get('preview_data')
            requests_data = request.data.get('requests', [])

            if not project_id:
                return Response({'error': '项目ID不能为空'}, status=status.HTTP_400_BAD_REQUEST)

            project = ApiProject.objects.filter(id=project_id).first()
            if not project:
                return Response({'error': '项目不存在'}, status=status.HTTP_400_BAD_REQUEST)

            collection = None
            if collection_id:
                collection = ApiCollection.objects.filter(id=collection_id, project=project).first()
                if not collection:
                    return Response({'error': '集合不存在或不属于指定项目'}, status=status.HTTP_400_BAD_REQUEST)

            if import_mode not in ('add', 'skip_existing'):
                return Response({'error': 'import_mode 仅支持 add 或 skip_existing'}, status=status.HTTP_400_BAD_REQUEST)

            # ===== 两阶段模式：阶段二 — 接收前端确认的预览数据 =====
            if preview_data and isinstance(preview_data, list):
                try:
                    importer_cls = get_importer(import_type)
                except ValueError as e:
                    return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

                importer = importer_cls(
                    project=project,
                    collection=collection,
                    created_by=request.user,
                    import_mode=import_mode,
                    options=options,
                )
                result = importer.save(preview_data)
                collection_used = importer.collection if importer.collection else importer._get_or_create_collection()

                resp_status = status.HTTP_200_OK if result.failed == 0 else status.HTTP_207_MULTI_STATUS
                return Response({
                    **result.to_import_dict(),
                    'import_type': import_type,
                    'collection_id': collection_used.id,
                    'collection_name': collection_used.name,
                }, status=resp_status)

            # ===== 旧版一步到位模式 =====
            # Swagger / OpenAPI 导入
            if import_type in ('swagger', 'openapi'):
                # 如果提供了完整的 OpenAPI/Swagger 规范文档（data 字段），使用 SwaggerImporter
                if data and isinstance(data, dict) and ('swagger' in data or 'openapi' in data):
                    importer = SwaggerImporter(
                        project=project,
                        collection=collection,
                        created_by=request.user,
                        import_mode=import_mode,
                        options=options,
                    )
                    result = importer.import_data(data)
                    collection_used = importer.collection if importer.collection else importer._get_or_create_collection()
                    return Response({
                        'success': result.failed == 0 or result.created > 0,
                        'import_type': import_type,
                        'statistics': result.to_dict(),
                        'collection_id': collection_used.id,
                        'collection_name': collection_used.name,
                    }, status=status.HTTP_200_OK)
                # 旧版数组格式兼容
                return self._import_swagger(request, project, collection, requests_data, import_mode)

            # Postman / HAR
            try:
                importer_cls = get_importer(import_type)
            except ValueError as e:
                return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

            if not data:
                return Response({'error': f'{import_type} 导入需要提供 data 字段'}, status=status.HTTP_400_BAD_REQUEST)

            importer = importer_cls(
                project=project,
                collection=collection,
                created_by=request.user,
                import_mode=import_mode,
                options=options,
            )
            result = importer.import_data(data)

            collection_used = importer.collection if importer.collection else importer._get_or_create_collection()

            return Response({
                'success': result.failed == 0 or result.created > 0,
                'import_type': import_type,
                'statistics': result.to_dict(),
                'collection_id': collection_used.id,
                'collection_name': collection_used.name,
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f'批量导入接口失败: {str(e)}')
            return Response({'error': f'导入失败: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def _import_swagger(self, request, project, collection, requests_data, import_mode):
        """兼容旧版 Swagger / 数组格式导入"""
        if not requests_data:
            return Response({'error': '导入数据不能为空'}, status=status.HTTP_400_BAD_REQUEST)

        if collection is None:
            collection, _ = ApiCollection.objects.get_or_create(
                project=project,
                name='默认集合',
                defaults={'description': '批量导入的接口集合'}
            )

        total = len(requests_data)
        created = 0
        skipped = 0
        failed = 0
        errors = []
        existing_keys = set()

        if import_mode == 'skip_existing':
            existing = ApiRequest.objects.filter(collection=collection).values('method', 'url')
            existing_keys = {f"{item['method'].upper()}::{item['url']}" for item in existing}

        for req_data in requests_data:
            try:
                method = (req_data.get('method', 'GET') or 'GET').upper()
                url = req_data.get('url', '')

                if import_mode == 'skip_existing' and f"{method.upper()}::{url}" in existing_keys:
                    skipped += 1
                    continue

                request_data = {
                    'name': req_data.get('name', '未命名接口'),
                    'method': method,
                    'url': url,
                    'description': req_data.get('description', ''),
                    'headers': {},
                    'params': {},
                    'body': {'type': 'none', 'data': {}},
                    'request_type': 'HTTP',
                    'created_by': request.user,
                }

                if req_data.get('headers'):
                    request_data['headers'] = req_data.get('headers')
                if req_data.get('params'):
                    request_data['params'] = req_data.get('params')
                if req_data.get('body'):
                    request_data['body'] = req_data.get('body')

                if req_data.get('parameters'):
                    params = {}
                    for param in req_data.get('parameters'):
                        if param.get('in') == 'query':
                            params[param.get('name')] = param.get('default', '')
                    request_data['params'] = params

                if req_data.get('requestBody'):
                    request_data['body'] = {'type': 'json', 'data': {}}

                ApiRequest.objects.create(collection=collection, **request_data)
                created += 1
                existing_keys.add(f"{method.upper()}::{url}")

            except Exception as e:
                failed += 1
                errors.append(f"[{req_data.get('name', '未命名接口')}] {str(e)}")

        return Response({
            'success': failed == 0 or created > 0,
            'import_type': 'swagger',
            'statistics': {
                'total': total,
                'created': created,
                'skipped': skipped,
                'updated': 0,
                'failed': failed,
                'errors': errors,
            },
            'collection_id': collection.id,
            'collection_name': collection.name,
        }, status=status.HTTP_200_OK)


class EnvironmentViewSet(viewsets.ModelViewSet):
    queryset = Environment.objects.all()
    serializer_class = EnvironmentSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['scope', 'project', 'is_active', 'is_healthy']
    ordering = ['-created_at']

    def get_queryset(self):
        user = self.request.user
        return Environment.objects.filter(
            models.Q(scope='GLOBAL') |
            models.Q(
                scope='LOCAL',
                project__in=ApiProject.objects.filter(
                    models.Q(owner=user) | models.Q(members=user)
                )
            )
        ).select_related('project', 'created_by').distinct().order_by('-created_at')

    @action(detail=True, methods=['post'])
    def activate(self, request, pk=None):
        environment = self.get_object()

        if environment.scope == 'LOCAL' and environment.project:
            Environment.objects.filter(project=environment.project, scope='LOCAL').update(is_active=False)
        elif environment.scope == 'GLOBAL':
            Environment.objects.filter(scope='GLOBAL').update(is_active=False)

        environment.is_active = True
        environment.save()
        return Response({'message': '环境已激活'})

    @action(detail=True, methods=['post'])
    def render(self, request, pk=None):
        """传入模板字符串，返回渲染结果（secret 变量自动解密）。"""
        environment = self.get_object()
        template = request.data.get('template', '')
        if not isinstance(template, str):
            return Response(
                {'detail': 'template 必须是字符串'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        engine = ApiExecutionEngine()
        project_id = environment.project_id if environment.project else None
        context = ExecutionContext.from_environment(environment, project_id=project_id)
        try:
            rendered = engine.resolve_value(template, context)
        except ValueError as exc:
            return Response(
                {'detail': str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response({'template': template, 'rendered': rendered})

    @action(detail=True, methods=['post'])
    def health_check(self, request, pk=None):
        """对环境执行 HTTP 健康检查。"""
        environment = self.get_object()
        url = environment.health_check_url or environment.variables.get('base_url', '')
        if isinstance(url, dict):
            url = url.get('value') or ''
        url = (url or '').strip()
        if not url:
            return Response(
                {'healthy': False, 'error': '未配置健康检查 URL 或 base_url'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # 默认校验 TLS 证书（仅自签内网场景显式置 ENV_HEALTH_CHECK_VERIFY_SSL=False），review P2-6
        verify = getattr(settings, 'ENV_HEALTH_CHECK_VERIFY_SSL', True)
        try:
            validate_url_scheme(url)  # SSRF 防护：仅放行 http/https
        except UnsafeUrlScheme as exc:
            return Response(
                {'healthy': False, 'error': f'URL 协议不被允许：{exc}'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            resp = requests.get(url, timeout=10, verify=verify)
            healthy = resp.status_code < 500
        except requests.RequestException as exc:
            healthy = False
            resp = None
            error = str(exc)
        else:
            error = None

        environment.is_healthy = healthy
        environment.last_health_check = timezone.now()
        environment.save(update_fields=['is_healthy', 'last_health_check'])

        result = {
            'healthy': healthy,
            'last_health_check': environment.last_health_check,
        }
        if resp is not None:
            result['status_code'] = resp.status_code
        if error:
            result['error'] = error
        status_code = status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE
        return Response(result, status=status_code)

    @action(detail=False, methods=['post'])
    def batch_health_check(self, request):
        """批量健康检查：对当前用户可见的所有（或指定 project 的）环境执行健康检查。

        请求体可选参数::
            {"project_id": 1}   # 仅检查指定项目下的环境
        """
        queryset = self.get_queryset()
        project_id = request.data.get('project_id')
        if project_id:
            queryset = queryset.filter(project_id=project_id)

        results = []
        for env in queryset:
            url = env.health_check_url or env.variables.get('base_url', '')
            if isinstance(url, dict):
                url = url.get('value') or ''
            url = (url or '').strip()

            if not url:
                results.append({
                    'id': env.id,
                    'name': env.name,
                    'healthy': False,
                    'error': '未配置健康检查 URL 或 base_url',
                })
                continue

            # 默认校验 TLS 证书（仅自签内网场景显式置 ENV_HEALTH_CHECK_VERIFY_SSL=False），review P2-6
            verify = getattr(settings, 'ENV_HEALTH_CHECK_VERIFY_SSL', True)
            try:
                validate_url_scheme(url)  # SSRF 防护：仅放行 http/https
            except UnsafeUrlScheme as exc:
                results.append({
                    'id': env.id,
                    'name': env.name,
                    'healthy': False,
                    'error': f'URL 协议不被允许：{exc}',
                })
                continue
            try:
                resp = requests.get(url, timeout=10, verify=verify)
                healthy = resp.status_code < 500
                error = None
                status_code = resp.status_code
            except requests.RequestException as exc:
                healthy = False
                error = str(exc)
                status_code = None

            env.is_healthy = healthy
            env.last_health_check = timezone.now()
            env.save(update_fields=['is_healthy', 'last_health_check'])

            item = {
                'id': env.id,
                'name': env.name,
                'healthy': healthy,
                'last_health_check': env.last_health_check,
            }
            if status_code is not None:
                item['status_code'] = status_code
            if error:
                item['error'] = error
            results.append(item)

        total = len(results)
        healthy_count = sum(1 for r in results if r['healthy'])
        return Response({
            'total': total,
            'healthy': healthy_count,
            'unhealthy': total - healthy_count,
            'results': results,
        })

    def perform_create(self, serializer):
        instance = serializer.save()
        log_operation(
            operation_type='create',
            resource_type='environment',
            resource_id=instance.id,
            resource_name=instance.name,
            user=self.request.user
        )

    def perform_update(self, serializer):
        instance = serializer.save()
        log_operation(
            operation_type='edit',
            resource_type='environment',
            resource_id=instance.id,
            resource_name=instance.name,
            user=self.request.user
        )

    def perform_destroy(self, instance):
        log_operation(
            operation_type='delete',
            resource_type='environment',
            resource_id=instance.id,
            resource_name=instance.name,
            user=self.request.user
        )
        instance.delete()


class RequestHistoryViewSet(viewsets.ModelViewSet):
    queryset = RequestHistory.objects.all()
    serializer_class = RequestHistorySerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['request__request_type', 'status_code']
    ordering = ['-executed_at']
    pagination_class = StandardPagination

    def get_queryset(self):
        user = self.request.user
        return RequestHistory.objects.filter(
            request__collection__project__in=ApiProject.objects.filter(
                models.Q(owner=user) | models.Q(members=user)
            )
        ).select_related(
            'request', 'environment', 'executed_by',
            'request__created_by', 'environment__created_by', 'environment__project'
        ).distinct()

    @action(detail=False, methods=['post'], url_path='batch-delete')
    def batch_delete(self, request):
        ids = request.data.get('ids', [])
        if not ids:
            return Response({'error': '未提供要删除的记录ID'}, status=status.HTTP_400_BAD_REQUEST)

        valid_ids = list(self.get_queryset().filter(id__in=ids).values_list('id', flat=True))
        deleted_count, _ = RequestHistory.objects.filter(id__in=valid_ids).delete()
        return Response({'message': f'成功删除 {deleted_count} 条记录'})


class TestSuiteViewSet(viewsets.ModelViewSet):
    queryset = TestSuite.objects.all()
    serializer_class = TestSuiteSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['project']

    def get_queryset(self):
        user = self.request.user
        return TestSuite.objects.filter(
            project__in=ApiProject.objects.filter(
                models.Q(owner=user) | models.Q(members=user)
            )
        ).distinct()

    @action(detail=True, methods=['post'])
    def execute(self, request, pk=None):
        test_suite = self.get_object()
        execution = None

        try:
            execution = TestExecution.objects.create(
                test_suite=test_suite,
                status='RUNNING',
                start_time=timezone.now(),
                executed_by=request.user
            )
            engine = ApiExecutionEngine()
            engine.execute_test_suite(
                test_suite=test_suite,
                executed_by=request.user,
                execution=execution,
            )
            log_operation(
                operation_type='execute',
                resource_type='suite',
                resource_id=test_suite.id,
                resource_name=test_suite.name,
                user=request.user
            )
            return Response(TestExecutionSerializer(execution).data)
        except Exception as e:
            if execution is not None:
                execution.status = 'FAILED'
                execution.end_time = timezone.now()
                execution.save(update_fields=['status', 'end_time'])
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    def perform_create(self, serializer):
        instance = serializer.save()
        log_operation(
            operation_type='create',
            resource_type='suite',
            resource_id=instance.id,
            resource_name=instance.name,
            user=self.request.user
        )

    def perform_update(self, serializer):
        instance = serializer.save()
        log_operation(
            operation_type='edit',
            resource_type='suite',
            resource_id=instance.id,
            resource_name=instance.name,
            user=self.request.user
        )

    def perform_destroy(self, instance):
        log_operation(
            operation_type='delete',
            resource_type='suite',
            resource_id=instance.id,
            resource_name=instance.name,
            user=self.request.user
        )
        instance.delete()

    @action(detail=True, methods=['post'], url_path='add-requests')
    def add_requests(self, request, pk=None):
        test_suite = self.get_object()
        request_ids = request.data.get('request_ids', [])

        try:
            # 仅允许添加用户有权访问的接口，防止越权把他人接口挂入自己套件执行
            accessible_requests = _accessible_api_requests(request.user)
            for request_id in request_ids:
                api_request = accessible_requests.get(id=request_id)
                TestSuiteRequest.objects.get_or_create(
                    test_suite=test_suite,
                    request=api_request,
                    defaults={
                        'order': TestSuiteRequest.objects.filter(test_suite=test_suite).count(),
                        'enabled': True,
                        'assertions': copy.deepcopy(api_request.assertions or []),
                        'extractors': copy.deepcopy(getattr(api_request, 'extractors', []) or []),
                    }
                )
            return Response({'message': '添加成功'})
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'], url_path='sync-from-requests')
    def sync_from_requests(self, request, pk=None):
        test_suite = self.get_object()
        suite_requests = test_suite.testsuiterequest_set.select_related('request').all()

        for suite_request in suite_requests:
            suite_request.assertions = copy.deepcopy(suite_request.request.assertions or [])
            suite_request.extractors = copy.deepcopy(getattr(suite_request.request, 'extractors', []) or [])
            suite_request.save(update_fields=['assertions', 'extractors'])

        serializer = self.get_serializer(test_suite)
        return Response(serializer.data)


class TestSuiteRequestViewSet(viewsets.ModelViewSet):
    queryset = TestSuiteRequest.objects.all()
    serializer_class = TestSuiteRequestSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['test_suite', 'enabled']
    
    def get_queryset(self):
        user = self.request.user
        return TestSuiteRequest.objects.filter(
            test_suite__project__in=ApiProject.objects.filter(
                models.Q(owner=user) | models.Q(members=user)
            )
        ).select_related('test_suite', 'request', 'request__collection').distinct()

    @action(detail=True, methods=['post'], url_path='sync-from-request')
    def sync_from_request(self, request, pk=None):
        suite_request = self.get_object()
        suite_request.assertions = copy.deepcopy(suite_request.request.assertions or [])
        suite_request.extractors = copy.deepcopy(getattr(suite_request.request, 'extractors', []) or [])
        suite_request.save(update_fields=['assertions', 'extractors'])
        return Response(self.get_serializer(suite_request).data)


class TestExecutionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = TestExecution.objects.all()
    serializer_class = TestExecutionSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['status', 'test_suite']
    ordering = ['-created_at']
    pagination_class = StandardPagination
    
    def get_queryset(self):
        user = self.request.user
        return TestExecution.objects.filter(
            test_suite__project__in=ApiProject.objects.filter(
                models.Q(owner=user) | models.Q(members=user)
            )
        ).select_related('test_suite', 'test_suite__project', 'executed_by').distinct()
    
    @action(detail=True, methods=['post'], url_path='generate-allure-report')
    def generate_allure_report(self, request, pk=None):
        """生成Allure报告数据"""
        execution = self.get_object()

        try:
            from .allure_builder import build_allure_report
            build_allure_report(execution)
            # report_url 经签名 token 生成（报告文件存于 REPORTS_ROOT，不挂静态路由）
            report_url = self.get_serializer(execution).data.get('report_url')
            return Response({
                'message': 'Allure报告生成成功',
                'report_url': report_url,
            })
        except Exception as e:
            error_detail = str(e)
            error_traceback = traceback.format_exc()
            logger.error(f"生成Allure报告失败: {error_detail}\n{error_traceback}")
            return Response({
                'error': error_detail,
                'detail': error_traceback
            }, status=status.HTTP_400_BAD_REQUEST)


def api_test_execution_report(request, pk):
    """（鉴权）下载 Allure 报告。

    鉴权方式：有效签名 token（``?token=``，由 TestExecutionSerializer 生成，1 小时有效）。
    报告文件存放于 settings.REPORTS_ROOT，不挂静态路由，避免被公开访问。
    仅服务报告目录内文件，``?file=`` 经 basename 防目录穿越。
    token 由对执行记录有访问权限的用户在拉取详情时生成，等价于成员级鉴权，且可限时分享。
    """
    from apps.core.security import verify_report_token

    execution = get_object_or_404(TestExecution, pk=pk)

    token = request.GET.get('token')
    if not (token and verify_report_token(token, pk, scope='api')):
        return HttpResponse('报告访问被拒绝：缺少或无效 token', status=403)

    base = getattr(settings, 'REPORTS_ROOT', settings.MEDIA_ROOT)
    report_dir = os.path.join(base, 'api-testing', 'allure-reports', f'execution_{pk}')
    fname = os.path.basename(request.GET.get('file', 'summary.html'))
    file_path = os.path.join(report_dir, fname)
    if not os.path.isfile(file_path):
        return HttpResponseNotFound('报告文件不存在')

    # summary.html 为自包含页面；将其「查看完整 Allure 报告」按钮链接注入 token，
    # 使点击后（index.html）也能通过同一鉴权端点打开。
    if fname == 'summary.html':
        with open(file_path, 'rb') as fh:
            content = fh.read().decode('utf-8')
        if token:
            content = content.replace('href="index.html"', f'href="index.html?token={token}"')
        return HttpResponse(content, content_type='text/html; charset=utf-8')

    file_handle = open(file_path, 'rb')
    # Django 的 FileResponse 在响应发送完毕后会自动调用 close() 关闭底层文件句柄
    return FileResponse(file_handle, content_type='text/html; charset=utf-8')



class ScheduledTaskViewSet(viewsets.ModelViewSet):
    """定时任务视图集"""
    queryset = ScheduledTask.objects.all()
    serializer_class = ScheduledTaskSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['name', 'description']
    ordering_fields = ['created_at', 'updated_at', 'last_run_time']
    ordering = ['-created_at']
    
    def get_queryset(self):
        """根据用户权限过滤任务"""
        queryset = super().get_queryset()
        
        # 管理员可以看到所有任务
        if self.request.user.is_staff:
            return queryset
        
        # 普通用户只能看到自己创建的任务
        return queryset.filter(created_by=self.request.user)
    
    @action(detail=True, methods=['post'])
    def run_now(self, request, pk=None):
        """立即执行定时任务"""
        logger.info("=== run_now 方法被调用 ===")
        
        task = self.get_object()
        logger.info(f"获取任务对象: {task.id} - {task.name}")
        
        # 检查权限
        if not request.user.is_staff and task.created_by != request.user:
            logger.info("权限检查失败")
            return Response(
                {'error': '无权执行此任务'}, 
                status=status.HTTP_403_FORBIDDEN
            )
        
        try:
            # 创建执行日志
            execution_log = TaskExecutionLog.objects.create(
                task=task,
                status='PENDING',
                executed_by=request.user
            )
            logger.info(f"创建执行日志: {execution_log.id}")
            
            # 异步执行任务
            logger.info("调用 _execute_task_async 方法")
            self._execute_task_async(task, execution_log)
            
            logger.info("任务开始执行")
            return Response(
                {'message': '任务已开始执行', 'execution_id': execution_log.id},
                status=status.HTTP_200_OK
            )
            
        except Exception as e:
            return Response(
                {'error': f'执行任务失败: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
    
    @action(detail=True, methods=['post'])
    def activate(self, request, pk=None):
        """激活定时任务"""
        task = self.get_object()
        
        if task.status == 'ACTIVE':
            return Response(
                {'error': '任务已经是激活状态'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        task.status = 'ACTIVE'
        task.next_run_time = task.calculate_next_run()
        task.save()
        
        return Response(
            {'message': '任务已激活', 'next_run_time': task.next_run_time},
            status=status.HTTP_200_OK
        )
    
    @action(detail=True, methods=['post'])
    def pause(self, request, pk=None):
        """暂停定时任务"""
        task = self.get_object()
        
        if task.status == 'PAUSED':
            return Response(
                {'error': '任务已经是暂停状态'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        task.status = 'PAUSED'
        task.next_run_time = None
        task.save()
        
        return Response(
            {'message': '任务已暂停'},
            status=status.HTTP_200_OK
        )
    
    @action(detail=True, methods=['get'])
    def execution_logs(self, request, pk=None):
        """获取任务执行日志"""
        task = self.get_object()
        
        # 检查权限
        if not request.user.is_staff and task.created_by != request.user:
            return Response(
                {'error': '无权查看此任务的执行日志'}, 
                status=status.HTTP_403_FORBIDDEN
            )
        
        logs = TaskExecutionLog.objects.filter(task=task).order_by('-created_at')
        page = self.paginate_queryset(logs)
        
        if page is not None:
            serializer = TaskExecutionLogSerializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        
        serializer = TaskExecutionLogSerializer(logs, many=True)
        return Response(serializer.data)
    
    def _execute_task_async(self, task, execution_log):
        """异步执行任务"""
        import threading

        # 添加测试日志
        logger.info("=== _execute_task_async 方法被调用 ===")
        
        def execute():
            try:
                # 更新执行状态
                execution_log.status = 'RUNNING'
                execution_log.start_time = timezone.now()
                execution_log.save()
                
                # 执行任务
                if task.task_type == 'TEST_SUITE':
                    result = self._execute_test_suite(task)
                elif task.task_type == 'API_REQUEST':
                    result = self._execute_api_request(task)
                else:
                    raise ValueError(f"未知的任务类型: {task.task_type}")
                
                # 更新执行结果
                execution_log.status = 'COMPLETED'
                execution_log.end_time = timezone.now()
                execution_log.result = result
                execution_log.save()
                
                # 更新任务统计
                task.update_run_stats(success=True)
                task.last_result = result
                task.save()
                
                logger.info("=== 开始检查发送成功通知 ===")
                # 发送通知（如果配置了）
                # 检查任务是否有通知设置
                notification_setting = None
                if hasattr(task, 'notification_settings'):
                    try:
                        notification_setting = task.notification_settings.first()
                        logger.info(f"获取到通知设置: {notification_setting}")
                        if notification_setting:
                            logger.info(f"通知设置详情 - ID: {notification_setting.id}, 是否启用: {notification_setting.is_enabled}, 成功通知: {notification_setting.notify_on_success}")
                        else:
                            logger.info("没有找到通知设置")
                    except Exception as e:
                        logger.error(f"获取任务通知设置时出错: {e}", exc_info=True)
                else:
                    logger.info("任务没有notification_settings属性")
                
                if notification_setting and notification_setting.is_enabled:
                    logger.info("通知设置已启用，准备发送成功通知")
                    if notification_setting.notify_on_success:
                        logger.info("调用 _send_notification 方法发送成功通知")
                        self._send_notification(task, execution_log, success=True)
                    else:
                        logger.info("通知设置中未启用成功通知")
                else:
                    logger.info("通知设置未启用或不存在，跳过成功通知")
                logger.info("=== 结束检查发送成功通知 ===")
                
            except Exception as e:
                # 记录执行失败
                execution_log.status = 'FAILED'
                execution_log.end_time = timezone.now()
                execution_log.error_message = str(e)
                execution_log.save()
                
                # 更新任务统计
                task.update_run_stats(success=False)
                task.error_message = str(e)
                task.save()
                
                logger.info("=== 开始检查发送失败通知 ===")
                # 发送失败通知（如果配置了）
                # 检查任务是否有通知设置
                notification_setting = None
                if hasattr(task, 'notification_settings'):
                    try:
                        notification_setting = task.notification_settings.first()
                        logger.info(f"获取到通知设置（失败情况）: {notification_setting}")
                        if notification_setting:
                            logger.info(f"通知设置详情（失败情况） - ID: {notification_setting.id}, 是否启用: {notification_setting.is_enabled}, 失败通知: {notification_setting.notify_on_failure}")
                        else:
                            logger.info("没有找到通知设置（失败情况）")
                    except Exception as e:
                        logger.error(f"获取任务通知设置时出错（失败情况）: {e}", exc_info=True)
                else:
                    logger.info("任务没有notification_settings属性（失败情况）")
                
                if notification_setting and notification_setting.is_enabled:
                    logger.info("通知设置已启用，准备发送失败通知")
                    if notification_setting.notify_on_failure:
                        logger.info("调用 _send_notification 方法发送失败通知")
                        self._send_notification(task, execution_log, success=False)
                    else:
                        logger.info("通知设置中未启用失败通知")
                else:
                    logger.info("通知设置未启用或不存在，跳过失败通知")
                logger.info("=== 结束检查发送失败通知 ===")
        
        # 在新线程中执行
        thread = threading.Thread(target=execute)
        thread.daemon = True
        thread.start()
    
    def _execute_test_suite(self, task):
        """执行测试套件"""
        from .utils import execute_test_suite
        
        result = execute_test_suite(
            task.test_suite, 
            task.environment, 
            task.created_by
        )
        return result
    
    def _execute_api_request(self, task):
        """执行API请求"""
        from .utils import execute_api_request
        
        result = execute_api_request(
            task.api_request, 
            task.environment, 
            task.created_by
        )
        return result
    
    def _send_notification(self, task, execution_log, success=True):
        """发送通知邮件"""
        try:

            logger.info("=== _send_notification 方法被调用 ===")
            logger.info(f"任务ID: {task.id}, 任务名称: {task.name}, 执行状态: {success}")

            # 检查任务是否有通知设置
            notification_setting = None
            if hasattr(task, 'notification_settings'):
                try:
                    notification_setting = task.notification_settings.first()
                    logger.info(f"获取到通知设置: {notification_setting}")
                except Exception as e:
                    logger.error(f"获取任务通知设置时出错: {e}", exc_info=True)

            if not notification_setting:
                logger.warning(f"任务 {task.id} 没有通知设置")
                return

            logger.info(f"通知设置详情 - ID: {notification_setting.id}, 是否启用: {notification_setting.is_enabled}")

            if not notification_setting.is_enabled:
                logger.info(f"任务 {task.id} 的通知设置未启用")
                return

            # 检查是否应该发送通知
            execution_status = 'success' if success else 'failed'
            should_notify = notification_setting.should_notify(execution_status)
            logger.info(f"执行状态: {execution_status}, should_notify结果: {should_notify}")
            if not should_notify:
                logger.info(f"根据执行状态 {execution_status}，不应该发送通知")
                return

            logger.info("通过了通知条件检查")

            # 获取通知配置
            notification_config = notification_setting.get_notification_config()
            
            # 检查是否有通知配置或自定义配置
            has_config = notification_config is not None
            has_custom_bots = bool(notification_setting.custom_webhook_bots)
            has_custom_recipients = notification_setting.custom_recipients.exists()
            
            if not (has_config or has_custom_bots or has_custom_recipients):
                logger.warning("没有找到通知配置且无自定义设置")
                return

            if notification_config:
                logger.info(f"找到了通知配置: {notification_config.name}")
            else:
                logger.info("使用自定义通知设置")

            # 根据通知类型发送不同类型的通知
            logger.info(f"通知类型: {notification_setting.notification_type}")

            if notification_setting.notification_type in ['email', 'both']:
                logger.info("发送邮件通知")
                self._send_email_notification(task, execution_log, notification_setting, notification_config, success)

            if notification_setting.notification_type in ['webhook', 'both']:
                logger.info("发送Webhook通知")
                self._send_webhook_notification(task, execution_log, notification_setting, notification_config, success)

        except Exception as e:
            logger.error(f"发送通知失败: {str(e)}", exc_info=True)

    def _build_execution_details(self, task, execution_log, success):
        """构建执行详情信息"""
        details = {
            'total_count': 0,
            'passed_count': 0,
            'failed_count': 0,
            'pass_rate': '0%',
            'failed_cases_html': '<p>无失败用例</p>'
        }

        if execution_log.result:
            result_data = execution_log.result
            details['total_count'] = result_data.get('total_count', 0)
            details['passed_count'] = result_data.get('passed_count', 0)
            details['failed_count'] = result_data.get('failed_count', 0)

            # 计算通过率
            if details['total_count'] > 0:
                pass_rate = (details['passed_count'] / details['total_count']) * 100
                details['pass_rate'] = f'{pass_rate:.1f}%'

            # 构建失败用例的HTML表格
            if details['failed_count'] > 0 and 'results' in result_data:
                failed_cases = [r for r in result_data['results'] if not r.get('passed', True)]
                if failed_cases:
                    failed_html = '<table class="stats-table">'
                    failed_html += '<tr><th>用例名称</th><th>请求方法</th><th>URL</th><th>错误信息</th></tr>'
                    for case in failed_cases[:10]:  # 最多显示10个失败用例
                        failed_html += f'''<tr>
                            <td>{case.get('name', 'N/A')}</td>
                            <td>{case.get('method', 'N/A')}</td>
                            <td>{case.get('url', 'N/A')[:80]}...</td>
                            <td style="color: #f44336;">{case.get('error', 'N/A')}</td>
                        </tr>'''
                    failed_html += '</table>'
                    if len(failed_cases) > 10:
                        failed_html += f'<p style="margin-top: 10px; color: #666;">...还有 {len(failed_cases) - 10} 个失败用例未显示</p>'
                    details['failed_cases_html'] = failed_html

        # 添加测试套件信息
        if task.task_type == 'TEST_SUITE' and task.test_suite:
            details['suite_name'] = task.test_suite.name
            details['environment'] = task.test_suite.environment.name if task.test_suite.environment else 'N/A'

        # 添加API请求信息
        elif task.task_type == 'API_REQUEST' and task.api_request:
            details['method'] = task.api_request.method
            details['url'] = task.api_request.url

        return details

    def _send_email_notification(self, task, execution_log, notification_setting, notification_config, success):
        """发送邮件通知"""
        try:

            # 准备邮件内容
            subject = f"定时任务执行{'成功' if success else '失败'}: {task.name}"
            execution_details = self._build_execution_details(task, execution_log, success)

            # 构建额外信息行
            info_rows = [
                {"label": "任务类型:", "value": '测试套件执行' if task.task_type == 'TEST_SUITE' else 'API请求执行'},
                {"label": "触发方式:", "value": task.get_trigger_type_display()},
                {"label": "执行时长:", "value": f"{execution_log.duration:.2f} 秒"},
            ]

            # 构建额外 section
            extra_sections = []
            if task.task_type == 'TEST_SUITE':
                extra_sections.append(NotificationService.build_info_section(
                    '测试套件信息',
                    [
                        {"label": "套件名称:", "value": execution_details.get("suite_name", "N/A")},
                        {"label": "执行环境:", "value": execution_details.get("environment", "N/A")},
                    ]
                ))
            elif task.task_type == 'API_REQUEST':
                extra_sections.append(NotificationService.build_info_section(
                    'API请求信息',
                    [
                        {"label": "请求方法:", "value": execution_details.get("method", "N/A")},
                        {"label": "请求URL:", "value": execution_details.get("url", "N/A")},
                    ]
                ))

            message = NotificationService.build_task_execution_email(
                header_title=f"定时任务执行{'成功' if success else '失败'}",
                task_name=task.name,
                success=success,
                execution_time=timezone.localtime(execution_log.created_at).strftime('%Y-%m-%d %H:%M:%S'),
                info_rows=info_rows,
                stats=execution_details,
                extra_sections=extra_sections,
                error_message=execution_log.error_message,
            )

            # 获取收件人列表
            recipients = []
            if notification_setting.custom_recipients.exists():
                recipients = [user.email for user in notification_setting.custom_recipients.all() if user.email]
                logger.info(f"使用自定义收件人: {recipients}")

            if hasattr(task, 'notify_emails') and task.notify_emails:
                if isinstance(task.notify_emails, list):
                    recipients.extend(task.notify_emails)
                else:
                    recipients.append(task.notify_emails)
                logger.info(f"添加任务表单中的通知邮箱: {task.notify_emails}")

            from_email = getattr(settings, 'DEFAULT_FROM_EMAIL', None)
            result = NotificationService.send_task_execution_notification(
                subject=subject,
                html_body=message,
                recipients=recipients,
                from_email=from_email,
            )

            NotificationLog.objects.create(
                task=task,
                task_name=task.name,
                task_type=task.task_type,
                notification_type='task_execution',
                sender_name='系统邮件通知',
                sender_email=result['from_email'] or from_email or '',
                recipient_info=[{'email': email} for email in result['recipients']],
                notification_content=message if result['success'] else f"发送邮件通知失败: {result['error']}",
                status='success' if result['success'] else 'failed',
                error_message=result['error'] or '',
                sent_at=timezone.now()
            )

        except Exception as e:
            logger.error(f"发送邮件通知失败: {str(e)}", exc_info=True)
            try:
                NotificationLog.objects.create(
                    task=task,
                    task_name=task.name,
                    task_type=task.task_type,
                    notification_type='task_execution',
                    sender_name='系统邮件通知',
                    sender_email=getattr(settings, 'DEFAULT_FROM_EMAIL', ''),
                    recipient_info=[{'email': email} for email in recipients] if 'recipients' in locals() else [],
                    notification_content=f"发送邮件通知失败: {str(e)}",
                    status='failed',
                    error_message=str(e)
                )
            except Exception as e:
                logger.warning("Failed to log notification failure: %s", str(e), exc_info=True)

    def _send_webhook_notification(self, task, execution_log, notification_setting, notification_config, success):
        """发送Webhook通知"""
        try:
            logger.info("=== 开始发送Webhook通知 ===")

            all_webhook_bots = []

            # 使用统一的通知配置
            try:
                unified_bots = NotificationService.get_active_bots(scope='api_testing')
                all_webhook_bots.extend(unified_bots)
                logger.info(f"从统一通知配置获取 {len(unified_bots)} 个机器人")
            except Exception as e:
                logger.error(f"获取统一配置时出错: {e}")
                # 回退到旧的逻辑
                if notification_config:
                    bots = notification_config.get_webhook_bots()
                    for bot in bots:
                        if bot.get('enabled', True):
                            all_webhook_bots.append(bot)
                            logger.info(f"从 API 测试配置获取机器人: {bot.get('name')}")

            # 获取自定义机器人配置 (覆盖同名/同类型或者是累加，这里选择累加)
            if notification_setting.custom_webhook_bots:
                logger.info(f"发现自定义Webhook机器人配置: {len(notification_setting.custom_webhook_bots)}个")
                for bot_type, bot_config in notification_setting.custom_webhook_bots.items():
                    bot_data = {
                        'type': bot_type,
                        'name': bot_config.get('name', f'自定义{bot_type}机器人'),
                        'webhook_url': bot_config.get('webhook_url'),
                        'enabled': bot_config.get('enabled', True)
                    }
                    if bot_type == 'dingtalk' and bot_config.get('secret'):
                        bot_data['secret'] = bot_config.get('secret')

                    if bot_data.get('enabled', True) and bot_data.get('webhook_url'):
                        all_webhook_bots.append(bot_data)

            if not all_webhook_bots:
                logger.warning("没有找到任何启用的webhook机器人配置")
                return

            logger.info(f"总共找到 {len(all_webhook_bots)} 个待发送的webhook机器人")

            # 构建详细的执行信息
            execution_details = self._build_execution_details(task, execution_log, success)
            status_text = '成功' if success else '失败'
            task_type_text = '测试套件执行' if task.task_type == 'TEST_SUITE' else 'API请求执行'

            content_parts = [
                f"**定时任务执行{status_text}**",
                "",
                f"**任务名称**: {task.name}",
                f"**执行状态**: {status_text}",
                f"**执行时间**: {timezone.localtime(execution_log.created_at).strftime('%Y-%m-%d %H:%M:%S')}",
                f"**任务类型**: {task_type_text}",
                f"**执行时长**: {execution_log.duration:.2f} 秒",
                "",
                "**执行统计**:",
                f"- 总用例数: {execution_details.get('total_count', 0)}",
                f"- 成功用例: {execution_details.get('passed_count', 0)}",
                f"- 失败用例: {execution_details.get('failed_count', 0)}",
                f"- 通过率: {execution_details.get('pass_rate', '0%')}"
            ]

            if task.task_type == 'TEST_SUITE' and execution_details.get('suite_name'):
                content_parts.extend([
                    "",
                    "**测试套件信息**:",
                    f"- 套件名称: {execution_details.get('suite_name')}",
                    f"- 执行环境: {execution_details.get('environment', 'N/A')}"
                ])
            elif task.task_type == 'API_REQUEST' and execution_details.get('method'):
                content_parts.extend([
                    "",
                    "**API请求信息**:",
                    f"- 请求方法: {execution_details.get('method')}",
                    f"- 请求URL: {execution_details.get('url', 'N/A')[:60]}..."
                ])

            if execution_details.get('failed_count', 0) > 0 and execution_log.result and 'results' in execution_log.result:
                failed_cases = [r for r in execution_log.result['results'] if not r.get('passed', True)]
                if failed_cases:
                    content_parts.extend(["", f"**失败用例（前3个）**:"])
                    for i, case in enumerate(failed_cases[:3], 1):
                        content_parts.append(f"{i}. {case.get('name', 'N/A')}: {case.get('error', 'N/A')[:50]}")
                    if len(failed_cases) > 3:
                        content_parts.append(f"...还有 {len(failed_cases) - 3} 个失败用例")

            if execution_log.error_message:
                content_parts.extend(["", f"**错误信息**: {execution_log.error_message[:100]}..."])

            content = "\n".join(content_parts)
            title = f"定时任务执行{status_text}"

            for bot in all_webhook_bots:
                if not bot.get('enabled', True) or not bot.get('webhook_url'):
                    logger.info(f"跳过未启用或无URL的机器人: {bot.get('name', 'Unknown')}")
                    continue

                bot_type = bot.get('type', 'unknown')
                logger.info(f"发送通知到 {bot_type} 机器人: {bot.get('name', 'Unknown')}")

                result = NotificationService.send_webhook(
                    bot,
                    content=content,
                    title=title,
                    is_success=success
                )

                webhook_url = result['signed_url'] or result['webhook_url']
                display_url = webhook_url[:50] + '...' if len(webhook_url) > 50 else webhook_url

                NotificationLog.objects.create(
                    task=task,
                    task_name=task.name,
                    task_type=task.task_type,
                    notification_type='task_execution',
                    sender_name=f'系统Webhook通知-{bot_type}',
                    sender_email='',
                    recipient_info=[],
                    webhook_bot_info={
                        'bot_type': bot_type,
                        'bot_name': bot.get('name', 'Unknown'),
                        'webhook_url': display_url
                    },
                    notification_content=json.dumps(result['message_data'], ensure_ascii=False),
                    status='success' if result['success'] else 'failed',
                    error_message=result['error'] or '',
                    sent_at=timezone.now(),
                    response_info={
                        'status_code': result['status_code'],
                        'response_text': result['response_text'][:500]
                    }
                )

            logger.info("=== 结束发送Webhook通知 ===")

        except Exception as e:
            logger.error(f"发送Webhook通知失败: {str(e)}", exc_info=True)


class TaskExecutionLogViewSet(viewsets.ReadOnlyModelViewSet):
    """任务执行日志视图集"""
    queryset = TaskExecutionLog.objects.all()
    serializer_class = TaskExecutionLogSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['task', 'status']
    ordering = ['-created_at']
    
    def get_queryset(self):
        user = self.request.user
        return TaskExecutionLog.objects.filter(
            task__created_by=user
        ).select_related('task', 'executed_by')




# ================ 通知管理相关视图集 ================


class NotificationLogViewSet(viewsets.ReadOnlyModelViewSet):
    """通知日志视图集"""
    queryset = NotificationLog.objects.all()
    serializer_class = NotificationLogSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['status', 'notification_type']
    ordering = ['-created_at']
    
    def get_queryset(self):
        user = self.request.user
        # 修复查询逻辑：通过任务的创建者或相关项目过滤通知日志
        return NotificationLog.objects.filter(
            models.Q(
                task__test_suite__project__in=ApiProject.objects.filter(
                    models.Q(owner=user) | models.Q(members=user)
                )
            ) | models.Q(
                task__api_request__collection__project__in=ApiProject.objects.filter(
                    models.Q(owner=user) | models.Q(members=user)
                )
            ) | models.Q(
                task__created_by=user
            )
        ).distinct()
    
    @action(detail=True, methods=['get'], url_path='detail')
    def get_notification_detail(self, request, pk=None):
        """获取通知详情"""
        notification = self.get_object()
        serializer = NotificationLogDetailSerializer(notification)
        return Response(serializer.data)


class TaskNotificationSettingViewSet(viewsets.ModelViewSet):
    """定时任务通知设置视图集"""
    queryset = TaskNotificationSetting.objects.all()
    serializer_class = TaskNotificationSettingSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['task', 'is_enabled']
    ordering = ['-created_at']
    
    def get_queryset(self):
        user = self.request.user
        return TaskNotificationSetting.objects.filter(
            models.Q(
                task__test_suite__project__in=ApiProject.objects.filter(
                    models.Q(owner=user) | models.Q(members=user)
                )
            ) | models.Q(
                task__api_request__collection__project__in=ApiProject.objects.filter(
                    models.Q(owner=user) | models.Q(members=user)
                )
            ) | models.Q(
                task__created_by=user
            )
        ).distinct()
    
    @action(detail=True, methods=['post'], url_path='update-settings')
    def update_notification_settings(self, request, pk=None):
        """更新通知设置"""
        setting = self.get_object()
        serializer = TaskNotificationSettingDetailSerializer(setting, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        
        return Response(serializer.data)


# ================ 通知管理相关模型 ================




class OperationLogViewSet(viewsets.ReadOnlyModelViewSet):
    """操作日志视图集"""
    queryset = OperationLog.objects.all()
    serializer_class = OperationLogSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['operation_type', 'resource_type', 'user']
    ordering = ['-created_at']
    
    def get_queryset(self):
        """只返回当前用户相关的操作日志"""
        user = self.request.user
        # 可以根据需要调整权限逻辑，这里返回所有日志
        return OperationLog.objects.all().order_by('-created_at')


class ApiDashboardViewSet(viewsets.ViewSet):
    """API测试仪表盘视图集"""
    permission_classes = [IsAuthenticated]

    @action(detail=False, methods=['get'])
    def stats(self, request):
        """获取仪表盘统计数据"""
        user = request.user
        
        # 获取用户可访问的项目ID列表
        accessible_projects = ApiProject.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        project_ids = accessible_projects.values_list('id', flat=True)

        # 统计数据
        project_count = accessible_projects.count()
        
        # 接口数量 (通过项目关联)
        interface_count = ApiRequest.objects.filter(
            collection__project_id__in=project_ids
        ).count()
        
        # 测试套件数量
        suite_count = TestSuite.objects.filter(
            project_id__in=project_ids
        ).count()
        
        # 执行记录数量 (仅统计当前用户有权访问的)
        history_count = RequestHistory.objects.filter(
            request__collection__project_id__in=project_ids
        ).count()

        return Response({
            'project_count': project_count,
            'interface_count': interface_count,
            'suite_count': suite_count,
            'history_count': history_count
        })


class AIServiceConfigViewSet(viewsets.ModelViewSet):
    """AI服务配置视图集"""
    queryset = AIServiceConfig.objects.all()
    serializer_class = AIServiceConfigSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['service_type', 'role', 'is_active']
    search_fields = ['name', 'model_name']
    ordering_fields = ['created_at', 'name']
    ordering = ['-created_at']

    def get_queryset(self):
        user = self.request.user
        return AIServiceConfig.objects.filter(created_by=user)

    @action(detail=False, methods=['post'])
    def test_connection(self, request):
        """测试AI服务连接"""
        config_id = request.data.get('config_id')
        if not config_id:
            return Response({'error': '请提供配置ID'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            config = AIServiceConfig.objects.get(id=config_id, created_by=request.user)
        except AIServiceConfig.DoesNotExist:
            return Response({'error': '配置不存在'}, status=status.HTTP_404_NOT_FOUND)

        try:
            headers = {
                'Authorization': f'Bearer {config.api_key}',
                'Content-Type': 'application/json'
            }

            test_data = {
                'model': config.model_name,
                'messages': [{'role': 'user', 'content': 'Hello'}],
                'max_tokens': 10
            }

            response = requests.post(
                f"{config.base_url}/chat/completions",
                headers=headers,
                json=test_data,
                timeout=10
            )

            if response.status_code == 200:
                return Response({'message': '连接测试成功', 'status': 'success'})
            else:
                return Response({
                    'error': f'连接测试失败: {response.status_code}',
                    'details': response.text
                }, status=status.HTTP_400_BAD_REQUEST)

        except requests.exceptions.Timeout:
            return Response({'error': '连接超时'}, status=status.HTTP_408_REQUEST_TIMEOUT)
        except requests.exceptions.RequestException as e:
            return Response({'error': f'连接失败: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as e:
            return Response({'error': f'未知错误: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'])
    def complete_parameter_descriptions(self, request):
        """使用AI自动补全参数描述"""
        request_id = request.data.get('request_id')
        if not request_id:
            return Response({'error': '请提供请求ID'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            # 对象级鉴权：仅可补全自己有权访问的接口
            api_request = _accessible_api_requests(request.user).get(id=request_id)
        except ApiRequest.DoesNotExist:
            return Response({'error': '请求不存在'}, status=status.HTTP_404_NOT_FOUND)

        try:
            config = AIServiceConfig.objects.filter(
                role='description',
                is_active=True
            ).first()

            if not config:
                return Response({'error': '未找到可用的参数描述补全AI配置'}, status=status.HTTP_400_BAD_REQUEST)

            headers = {
                'Authorization': f'Bearer {config.api_key}',
                'Content-Type': 'application/json'
            }

            request_info = {
                'name': api_request.name,
                'description': api_request.description,
                'method': api_request.method,
                'url': api_request.url,
                'headers': api_request.headers,
                'params': api_request.params,
                'body': api_request.body
            }

            prompt = f"""请为以下API请求的参数生成详细的描述说明：

接口名称: {request_info['name']}
接口描述: {request_info['description']}
请求方法: {request_info['method']}
请求URL: {request_info['url']}

请求头参数:
{json.dumps(request_info['headers'], ensure_ascii=False, indent=2)}

URL参数:
{json.dumps(request_info['params'], ensure_ascii=False, indent=2)}

请求体参数:
{json.dumps(request_info['body'], ensure_ascii=False, indent=2)}

请为每个参数生成详细的描述说明，包括：
1. 参数用途
2. 数据类型
3. 是否必填
4. 取值范围或示例值
5. 其他注意事项

请返回JSON格式的结果，格式如下：
{{
  "headers": {{
    "参数名": "参数描述"
  }},
  "params": {{
    "参数名": "参数描述"
  }},
  "body": {{
    "参数名": "参数描述"
  }}
}}"""

            ai_data = {
                'model': config.model_name,
                'messages': [{'role': 'user', 'content': prompt}],
                'max_tokens': config.max_tokens,
                'temperature': config.temperature
            }

            response = requests.post(
                f"{config.base_url}/chat/completions",
                headers=headers,
                json=ai_data,
                timeout=30
            )

            if response.status_code == 200:
                result = response.json()
                content = result['choices'][0]['message']['content']
                try:
                    descriptions = json.loads(content)
                    return Response({'descriptions': descriptions})
                except json.JSONDecodeError:
                    return Response({'descriptions': {}, 'raw_content': content})
            else:
                return Response({
                    'error': f'AI服务调用失败: {response.status_code}',
                    'details': response.text
                }, status=status.HTTP_400_BAD_REQUEST)

        except requests.exceptions.Timeout:
            return Response({'error': 'AI服务调用超时'}, status=status.HTTP_408_REQUEST_TIMEOUT)
        except requests.exceptions.RequestException as e:
            return Response({'error': f'AI服务调用失败: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as e:
            return Response({'error': f'未知错误: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'])
    def generate_mock_data(self, request):
        """使用AI生成模拟数据"""
        schema = request.data.get('schema', {})
        count = request.data.get('count', 1)
        if not schema:
            return Response({'error': '请提供数据结构定义'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            config = AIServiceConfig.objects.filter(
                role='mock_data',
                is_active=True
            ).first()

            if not config:
                return Response({'error': '未找到可用的模拟数据生成AI配置'}, status=status.HTTP_400_BAD_REQUEST)

            headers = {
                'Authorization': f'Bearer {config.api_key}',
                'Content-Type': 'application/json'
            }

            prompt = f"""请根据以下数据结构定义，生成{count}条符合该结构的模拟数据：

数据结构定义：
{json.dumps(schema, ensure_ascii=False, indent=2)}

要求：
1. 数据必须符合给定的结构定义
2. 字符串字段生成有意义的中文内容
3. 数值字段生成合理的数值
4. 日期字段生成有效的日期时间
5. 布尔字段随机生成true/false
6. 数组字段生成适当数量的元素

请返回JSON数组格式的结果。"""

            ai_data = {
                'model': config.model_name,
                'messages': [{'role': 'user', 'content': prompt}],
                'max_tokens': config.max_tokens,
                'temperature': config.temperature
            }

            response = requests.post(
                f"{config.base_url}/chat/completions",
                headers=headers,
                json=ai_data,
                timeout=30
            )

            if response.status_code == 200:
                result = response.json()
                content = result['choices'][0]['message']['content']
                try:
                    mock_data = json.loads(content)
                    return Response({'data': mock_data})
                except json.JSONDecodeError:
                    return Response({'data': [], 'raw_content': content})
            else:
                return Response({
                    'error': f'AI服务调用失败: {response.status_code}',
                    'details': response.text
                }, status=status.HTTP_400_BAD_REQUEST)

        except requests.exceptions.Timeout:
            return Response({'error': 'AI服务调用超时'}, status=status.HTTP_408_REQUEST_TIMEOUT)
        except requests.exceptions.RequestException as e:
            return Response({'error': f'AI服务调用失败: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as e:
            return Response({'error': f'未知错误: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'])
    def normalize_parameter_names(self, request):
        """使用AI规范化参数名称"""
        parameters = request.data.get('parameters', [])
        if not parameters:
            return Response({'error': '请提供参数列表'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            config = AIServiceConfig.objects.filter(
                role='naming',
                is_active=True
            ).first()

            if not config:
                return Response({'error': '未找到可用的参数命名规范化AI配置'}, status=status.HTTP_400_BAD_REQUEST)

            headers = {
                'Authorization': f'Bearer {config.api_key}',
                'Content-Type': 'application/json'
            }

            params_info = '\n'.join([f"- {param.get('key', '')}: {param.get('value', '')}" for param in parameters])

            prompt = f"""请对以下API参数名称进行规范化处理，使其符合RESTful API命名规范：

{params_info}

请返回JSON格式的结果，包含：
1. 原始参数名
2. 建议的规范化参数名（使用小写字母、下划线分隔、语义清晰）
3. 修改原因

返回格式示例：
[
  {{
    "original": "userName",
    "suggested": "user_name",
    "reason": "使用下划线分隔单词，符合Python命名规范"
  }}
]"""

            ai_data = {
                'model': config.model_name,
                'messages': [{'role': 'user', 'content': prompt}],
                'max_tokens': config.max_tokens,
                'temperature': config.temperature
            }

            response = requests.post(
                f"{config.base_url}/chat/completions",
                headers=headers,
                json=ai_data,
                timeout=30
            )

            if response.status_code == 200:
                result = response.json()
                content = result['choices'][0]['message']['content']
                try:
                    suggestions = json.loads(content)
                    return Response({'suggestions': suggestions})
                except json.JSONDecodeError:
                    return Response({'suggestions': [], 'raw_content': content})
            else:
                return Response({
                    'error': f'AI服务调用失败: {response.status_code}',
                    'details': response.text
                }, status=status.HTTP_400_BAD_REQUEST)

        except requests.exceptions.Timeout:
            return Response({'error': 'AI服务调用超时'}, status=status.HTTP_408_REQUEST_TIMEOUT)
        except requests.exceptions.RequestException as e:
            return Response({'error': f'AI服务调用失败: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as e:
            return Response({'error': f'未知错误: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'])
    def extract_documentation(self, request):
        """使用AI提取API文档"""
        request_id = request.data.get('request_id')
        if not request_id:
            return Response({'error': '请提供请求ID'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            # 对象级鉴权：仅可提取自己有权访问的接口
            api_request = _accessible_api_requests(request.user).get(id=request_id)
        except ApiRequest.DoesNotExist:
            return Response({'error': '请求不存在'}, status=status.HTTP_404_NOT_FOUND)

        try:
            config = AIServiceConfig.objects.filter(
                role='doc_extractor',
                is_active=True
            ).first()

            if not config:
                return Response({'error': '未找到可用的API文档提取AI配置'}, status=status.HTTP_400_BAD_REQUEST)

            request_data = {
                'method': api_request.method,
                'url': api_request.url,
                'headers': api_request.headers,
                'params': api_request.params,
                'body': api_request.body,
                'description': api_request.description
            }

            headers = {
                'Authorization': f'Bearer {config.api_key}',
                'Content-Type': 'application/json'
            }

            prompt = f"""请根据以下API请求信息，生成详细的API文档：

请求方法: {request_data['method']}
请求URL: {request_data['url']}
请求头: {json.dumps(request_data['headers'], ensure_ascii=False)}
URL参数: {json.dumps(request_data['params'], ensure_ascii=False)}
请求体: {json.dumps(request_data['body'], ensure_ascii=False)}
描述: {request_data['description']}

请生成包含以下内容的API文档：
1. 接口概述
2. 请求参数说明（包括路径参数、查询参数、请求头、请求体）
3. 响应示例
4. 错误码说明

请以Markdown格式返回文档内容。"""

            ai_data = {
                'model': config.model_name,
                'messages': [{'role': 'user', 'content': prompt}],
                'max_tokens': config.max_tokens,
                'temperature': config.temperature
            }

            response = requests.post(
                f"{config.base_url}/chat/completions",
                headers=headers,
                json=ai_data,
                timeout=30
            )

            if response.status_code == 200:
                result = response.json()
                documentation = result['choices'][0]['message']['content']
                return Response({'documentation': documentation})
            else:
                return Response({
                    'error': f'AI服务调用失败: {response.status_code}',
                    'details': response.text
                }, status=status.HTTP_400_BAD_REQUEST)

        except requests.exceptions.Timeout:
            return Response({'error': 'AI服务调用超时'}, status=status.HTTP_408_REQUEST_TIMEOUT)
        except requests.exceptions.RequestException as e:
            return Response({'error': f'AI服务调用失败: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as e:
            return Response({'error': f'未知错误: {str(e)}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class PerformanceStatsViewSet(viewsets.ViewSet):
    """接口性能监控统计 API"""
    permission_classes = [IsAuthenticated]

    @action(detail=False, methods=['get'], url_path='overview')
    def overview(self, request):
        """性能概览：全局统计"""
        from django.db.models import Avg, Count
        from .models import RequestHistory
        import math

        project_id = request.query_params.get('project_id')
        time_range = request.query_params.get('time_range', '7d')
        now = timezone.now()

        range_map = {
            '1h': timedelta(hours=1),
            '6h': timedelta(hours=6),
            '24h': timedelta(hours=24),
            '7d': timedelta(days=7),
            '30d': timedelta(days=30),
            '90d': timedelta(days=90),
        }
        start_time = now - range_map.get(time_range, timedelta(days=7))

        queryset = RequestHistory.objects.filter(
            executed_at__gte=start_time,
            response_time__isnull=False,
        )
        if project_id:
            queryset = queryset.filter(request__collection__project_id=project_id)

        total_requests = queryset.count()
        avg_response_time = queryset.aggregate(avg=Avg('response_time'))['avg'] or 0
        error_count = queryset.filter(
            status_code__isnull=False
        ).exclude(status_code__range=(200, 299)).count()
        error_rate = (error_count / total_requests * 100) if total_requests > 0 else 0

        response_times = list(queryset.order_by('response_time').values_list('response_time', flat=True))
        p50 = _percentile(response_times, 50)
        p90 = _percentile(response_times, 90)
        p95 = _percentile(response_times, 95)
        p99 = _percentile(response_times, 99)

        return Response({
            'total_requests': total_requests,
            'avg_response_time': round(avg_response_time, 2),
            'p50': round(p50, 2),
            'p90': round(p90, 2),
            'p95': round(p95, 2),
            'p99': round(p99, 2),
            'error_rate': round(error_rate, 2),
            'error_count': error_count,
            'time_range': time_range,
        })

    @action(detail=False, methods=['get'], url_path='trend')
    def trend(self, request):
        """响应时间趋势数据（按时间维度聚合）"""
        from django.db.models import Avg, Count, Q
        from django.db.models.functions import TruncHour, TruncDay
        from .models import RequestHistory

        project_id = request.query_params.get('project_id')
        time_range = request.query_params.get('time_range', '7d')
        now = timezone.now()

        range_map = {
            '1h': timedelta(hours=1),
            '6h': timedelta(hours=6),
            '24h': timedelta(hours=24),
            '7d': timedelta(days=7),
            '30d': timedelta(days=30),
        }
        start_time = now - range_map.get(time_range, timedelta(days=7))

        queryset = RequestHistory.objects.filter(
            executed_at__gte=start_time,
            response_time__isnull=False,
        )
        if project_id:
            queryset = queryset.filter(request__collection__project_id=project_id)

        if time_range in ('1h', '6h', '24h'):
            trunc_func = TruncHour
            bucket_delta = timedelta(hours=1)
        else:
            trunc_func = TruncDay
            bucket_delta = timedelta(days=1)

        trends = queryset.annotate(
            time_bucket=trunc_func('executed_at')
        ).values('time_bucket').annotate(
            avg_time=Avg('response_time'),
            count=Count('id'),
            error_count=Count('id', filter=Q(
                status_code__isnull=False
            ) & ~Q(status_code__range=(200, 299))),
        ).order_by('time_bucket')

        result = []
        for t in trends:
            bucket_qs = queryset.filter(
                executed_at__gte=t['time_bucket'],
                executed_at__lt=t['time_bucket'] + bucket_delta,
            )
            times = list(bucket_qs.order_by('response_time').values_list('response_time', flat=True))
            result.append({
                'time': t['time_bucket'].isoformat() if t['time_bucket'] else None,
                'avg': round(t['avg_time'] or 0, 2),
                'p50': round(_percentile(times, 50), 2),
                'p90': round(_percentile(times, 90), 2),
                'p95': round(_percentile(times, 95), 2),
                'count': t['count'],
                'error_count': t['error_count'],
            })

        return Response(result)

    @action(detail=False, methods=['get'], url_path='by-endpoint')
    def by_endpoint(self, request):
        """按接口维度聚合统计"""
        from django.db.models import Avg, Count, Max, Min, Q
        from .models import RequestHistory

        project_id = request.query_params.get('project_id')
        time_range = request.query_params.get('time_range', '7d')
        now = timezone.now()

        range_map = {
            '1h': timedelta(hours=1),
            '6h': timedelta(hours=6),
            '24h': timedelta(hours=24),
            '7d': timedelta(days=7),
            '30d': timedelta(days=30),
        }
        start_time = now - range_map.get(time_range, timedelta(days=7))

        queryset = RequestHistory.objects.filter(
            executed_at__gte=start_time,
            response_time__isnull=False,
        )
        if project_id:
            queryset = queryset.filter(request__collection__project_id=project_id)

        endpoints = queryset.values(
            'request__id', 'request__name', 'request__method', 'request__url'
        ).annotate(
            avg_time=Avg('response_time'),
            count=Count('id'),
            error_count=Count('id', filter=Q(
                status_code__isnull=False
            ) & ~Q(status_code__range=(200, 299))),
            max_time=Max('response_time'),
            min_time=Min('response_time'),
        ).order_by('-avg_time')[:50]

        result = []
        for ep in endpoints:
            error_rate = (ep['error_count'] / ep['count'] * 100) if ep['count'] > 0 else 0
            result.append({
                'id': ep['request__id'],
                'name': ep['request__name'],
                'method': ep['request__method'],
                'url': ep['request__url'],
                'avg_time': round(ep['avg_time'] or 0, 2),
                'max_time': round(ep['max_time'] or 0, 2),
                'min_time': round(ep['min_time'] or 0, 2),
                'count': ep['count'],
                'error_count': ep['error_count'],
                'error_rate': round(error_rate, 2),
            })

        return Response(result)


def _percentile(sorted_values: list, percent: float) -> float:
    """计算百分位数"""
    import math
    if not sorted_values:
        return 0.0
    k = (len(sorted_values) - 1) * percent / 100
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_values[int(k)]
    d0 = sorted_values[int(f)] * (c - k)
    d1 = sorted_values[int(c)] * (k - f)
    return d0 + d1
