from rest_framework import generics, permissions, status, pagination
from rest_framework.decorators import api_view, permission_classes
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.response import Response
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters
from django.db import models, transaction
import copy
from .models import TestCase, TestCaseStep, TestCaseAttachment, TestCaseComment
from .serializers import (
    TestCaseSerializer, TestCaseListSerializer, TestCaseCreateSerializer, TestCaseUpdateSerializer,
    TestCaseWithStepsSerializer
)
from .importers.excel_importer import TestCaseExcelImporter
from apps.projects.models import Project

class TestCasePagination(pagination.PageNumberPagination):
    page_size = 10
    page_size_query_param = 'page_size'
    max_page_size = 500  # 用例列表「全选筛选结果」需一次拉全量（原 100 不够）

class TestCaseListCreateView(generics.ListCreateAPIView):
    queryset = TestCase.objects.all()
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = TestCasePagination
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['priority', 'test_type', 'project']
    search_fields = ['title', 'description']
    ordering_fields = ['created_at', 'updated_at', 'priority']
    ordering = ['-created_at']
    
    def get_serializer_class(self):
        if self.request.method == 'POST':
            return TestCaseCreateSerializer
        return TestCaseListSerializer
    
    def get_queryset(self):
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return TestCase.objects.filter(
            project__in=accessible_projects
        ).select_related(
            'author', 'assignee', 'project'
        ).prefetch_related(
            'versions'
        ).distinct()
    
    def get_user_accessible_projects(self, user):
        """获取用户有权限访问的项目"""
        return Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
    
    def perform_create(self, serializer):
        user = self.request.user
        project_id = self.request.data.get('project_id')
        
        # 获取用户有权限的项目
        accessible_projects = self.get_user_accessible_projects(user)
        
        if project_id:
            # 检查指定的项目是否存在且用户有权限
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
        
        serializer.save(author=user, project=project)

class TestCaseDetailView(generics.RetrieveUpdateDestroyAPIView):
    queryset = TestCase.objects.all()
    permission_classes = [permissions.IsAuthenticated]
    
    def get_serializer_class(self):
        if self.request.method in ['PUT', 'PATCH']:
            return TestCaseUpdateSerializer
        return TestCaseSerializer
    
    def get_queryset(self):
        user = self.request.user
        accessible_projects = Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
        return TestCase.objects.filter(
            project__in=accessible_projects
        ).select_related(
            'author', 'assignee', 'project'
        ).prefetch_related(
            'versions', 'step_details', 'attachments', 'comments'
        )
    
    def get_user_accessible_projects(self, user):
        """获取用户有权限访问的项目"""
        return Project.objects.filter(
            models.Q(owner=user) | models.Q(members=user)
        ).distinct()
    
    def perform_update(self, serializer):
        user = self.request.user
        project_id = self.request.data.get('project_id')
        
        if project_id:
            # 检查指定的项目是否存在且用户有权限
            accessible_projects = self.get_user_accessible_projects(user)
            try:
                project = accessible_projects.get(id=project_id)
                serializer.save(project=project)
            except Project.DoesNotExist:
                # 如果指定项目不存在或无权限，保持原项目不变
                serializer.save()
        else:
            # 没有指定项目，保持原项目不变
            serializer.save()


# ======================================================================
# Pipeline: 批量创建用例（含嵌套步骤）
# ======================================================================

class TestCaseBulkCreateView(generics.CreateAPIView):
    """批量创建用例（含嵌套 TestCaseStep），事务保证原子性。

    请求体: {"cases": [{...}, {...}]} 或 [{...}, {...}]
    每个 case 可含 step_details 嵌套步骤列表。
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = TestCaseWithStepsSerializer

    def create(self, request, *args, **kwargs):
        items = request.data if isinstance(request.data, list) else request.data.get('cases', [])
        if not items:
            return Response(
                {'detail': '请提供 cases 列表'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        created_ids = []
        errors = []
        with transaction.atomic():
            for i, raw_item in enumerate(items):
                # 深拷贝避免修改不可变的 DRF 解析数据
                item = copy.deepcopy(raw_item)
                # 确保必填字段有值
                if 'author' not in item:
                    item['author'] = request.user.id
                if 'project' not in item:
                    project = _get_project_for_user(request.user, None)
                    if project:
                        item['project'] = project.id
                    else:
                        errors.append({'index': i, 'detail': '用户无可访问项目'})
                        continue
                if 'status' not in item:
                    item['status'] = 'draft'

                ser = TestCaseWithStepsSerializer(data=item)
                if ser.is_valid():
                    tc = ser.save()
                    created_ids.append(tc.id)
                else:
                    errors.append({'index': i, 'detail': ser.errors})

        resp_status = status.HTTP_201_CREATED if not errors else status.HTTP_207_MULTI_STATUS
        return Response({
            'count': len(created_ids),
            'ids': created_ids,
            'errors': errors,
        }, status=resp_status)


# ======================================================================
# T4: Excel/CSV 批量导入
# ======================================================================

def _get_file_type(filename: str) -> str:
    """从文件名提取类型后缀"""
    if not filename:
        raise ValueError("文件名不能为空")
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in ("xlsx", "csv"):
        raise ValueError(f"不支持的文件类型: .{ext}，仅支持 .xlsx / .csv")
    return ext


def _get_project_for_user(user, project_id):
    """获取用户有权限的项目"""
    accessible = Project.objects.filter(
        models.Q(owner=user) | models.Q(members=user)
    ).distinct()
    if project_id:
        try:
            return accessible.get(id=project_id)
        except Project.DoesNotExist:
            pass
    return accessible.first()


class TestCaseImportPreviewView(generics.CreateAPIView):
    """用例导入预览：上传文件 -> 解析 -> 返回预览数据（不入库）"""

    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, *args, **kwargs):
        file_obj = request.FILES.get("file")
        if not file_obj:
            return Response(
                {"detail": "请上传文件（字段名 file）"}, status=status.HTTP_400_BAD_REQUEST
            )

        try:
            file_type = _get_file_type(file_obj.name)
        except ValueError as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

        # 自定义字段映射（可选）
        field_mapping = None
        raw_mapping = request.data.get("field_mapping")
        if raw_mapping:
            if isinstance(raw_mapping, str):
                import json
                try:
                    field_mapping = json.loads(raw_mapping)
                except json.JSONDecodeError:
                    return Response(
                        {"detail": "field_mapping 不是合法的 JSON"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            elif isinstance(raw_mapping, dict):
                field_mapping = raw_mapping

        try:
            importer = TestCaseExcelImporter(
                file_content=file_obj.read(),
                file_type=file_type,
                field_mapping=field_mapping,
            )
            result = importer.parse()
        except Exception as e:
            return Response(
                {"detail": f"文件解析失败: {str(e)}"}, status=status.HTTP_400_BAD_REQUEST
            )

        return Response(result.to_preview_dict(), status=status.HTTP_200_OK)


class TestCaseImportBatchView(generics.CreateAPIView):
    """用例批量导入：接收预览确认后的数据列表，写入数据库"""

    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def post(self, request, *args, **kwargs):
        project_id = request.data.get("project_id")
        import_mode = request.data.get("import_mode", "add")
        data = request.data.get("data")

        # 如果前端传了文件而非预览数据，直接解析文件并导入
        if data is None:
            file_obj = request.FILES.get("file")
            if not file_obj:
                return Response(
                    {"detail": "请提供 data（预览数据）或 file（文件上传）"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                file_type = _get_file_type(file_obj.name)
            except ValueError as e:
                return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

            field_mapping = None
            raw_mapping = request.data.get("field_mapping")
            if isinstance(raw_mapping, str):
                import json
                try:
                    field_mapping = json.loads(raw_mapping)
                except json.JSONDecodeError:
                    pass
            elif isinstance(raw_mapping, dict):
                field_mapping = raw_mapping

            try:
                importer = TestCaseExcelImporter(
                    file_content=file_obj.read(),
                    file_type=file_type,
                    field_mapping=field_mapping,
                )
            except Exception as e:
                return Response(
                    {"detail": f"文件解析失败: {str(e)}"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        else:
            if not isinstance(data, list):
                return Response(
                    {"detail": "data 必须是数组"}, status=status.HTTP_400_BAD_REQUEST
                )
            importer = None

        # 获取项目
        project = _get_project_for_user(request.user, project_id)
        if not project:
            return Response(
                {"detail": "未找到可访问的项目，请先创建项目"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if importer is not None:
            result = importer.save(
                project=project,
                user=request.user,
                import_mode=import_mode,
            )
        else:
            # 使用预览数据直接创建一个临时 importer 调用 save
            dummy = TestCaseExcelImporter(b"\xff", "csv")
            result = dummy.save(
                project=project,
                user=request.user,
                import_mode=import_mode,
                data=data,
            )

        resp_status = status.HTTP_200_OK if result.failed == 0 else status.HTTP_207_MULTI_STATUS
        return Response(result.to_import_dict(), status=resp_status)
