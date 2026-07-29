from rest_framework import viewsets, status, permissions
from rest_framework.decorators import action
from rest_framework.response import Response
from django.contrib.auth import get_user_model
from django.db.models import Q
from .models import VariableGroup, Variable
from .serializers import VariableGroupSerializer, VariableSerializer, VariableBulkUpdateSerializer
from apps.api_testing.crypto import VariableCrypto
import logging

User = get_user_model()
logger = logging.getLogger(__name__)


class IsOwnerOrAdminOrReadOnly(permissions.BasePermission):
    """项目成员可读，创建人或管理员可写"""

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        user = request.user
        if user.is_staff or user.is_superuser:
            return True
        if hasattr(obj, 'created_by') and obj.created_by == user:
            return True
        return False


class VariableGroupViewSet(viewsets.ModelViewSet):
    """变量组管理"""
    serializer_class = VariableGroupSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwnerOrAdminOrReadOnly]
    filterset_fields = ['project', 'scope', 'name']
    search_fields = ['name', 'description']

    def get_queryset(self):
        user = self.request.user
        queryset = VariableGroup.objects.all()
        # Non-admin users see groups from their projects + global groups
        if not user.is_superuser:
            queryset = queryset.filter(
                Q(scope='GLOBAL') |
                Q(project__members=user) |
                Q(project__owner=user) |
                Q(created_by=user)
            ).distinct()
        scope = self.request.query_params.get('scope')
        if scope:
            queryset = queryset.filter(scope=scope)
        project_id = self.request.query_params.get('project_id')
        if project_id:
            queryset = queryset.filter(
                Q(project_id=project_id) | Q(scope='GLOBAL')
            ).distinct()
        return queryset


class VariableViewSet(viewsets.ModelViewSet):
    """变量管理"""
    serializer_class = VariableSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwnerOrAdminOrReadOnly]
    filterset_fields = ['group', 'type', 'is_active', 'key']
    search_fields = ['key', 'description']

    def get_queryset(self):
        user = self.request.user
        queryset = Variable.objects.select_related('group', 'created_by')
        if not user.is_superuser:
            queryset = queryset.filter(
                Q(group__scope='GLOBAL') |
                Q(group__project__members=user) |
                Q(group__project__owner=user) |
                Q(created_by=user)
            ).distinct()
        group_id = self.request.query_params.get('group_id')
        if group_id:
            queryset = queryset.filter(group_id=group_id)
        return queryset

    @action(detail=False, methods=['post'], url_path='bulk-update')
    def bulk_update(self, request):
        """批量更新变量值"""
        serializer = VariableBulkUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        variables_data = serializer.validated_data['variables']
        crypto = VariableCrypto()
        user = request.user
        updated = []

        for var_data in variables_data:
            key = var_data['key']
            group_id = var_data.get('group_id')
            value = var_data.get('value', '')
            var_type = var_data.get('type', 'string')

            # 解析目标变量组用于归属校验
            target_group = None
            if group_id:
                try:
                    target_group = VariableGroup.objects.get(id=group_id)
                except VariableGroup.DoesNotExist:
                    updated.append({'key': key, 'status': 'group_not_found'})
                    continue
            else:
                # 未指定 group_id：仅允许操作当前用户自建的 GLOBAL 组
                target_group = VariableGroup.objects.filter(
                    scope='GLOBAL', created_by=user
                ).first()

            # 归属校验：管理员、组创建者、组所属项目成员/负责人方可写
            if not self._group_writable_for(user, target_group):
                updated.append({'key': key, 'status': 'forbidden'})
                continue

            try:
                # Find existing variable by key and group
                filters = {'key': key}
                if group_id:
                    filters['group_id'] = group_id
                else:
                    filters['group__scope'] = 'GLOBAL'
                    filters['group__created_by'] = user

                var_obj = Variable.objects.get(**filters)

                # Handle secret encryption
                if var_type == 'secret':
                    if value != '********':
                        var_obj.value = crypto.encrypt(value)
                    # else keep original
                else:
                    var_obj.value = value
                var_obj.type = var_type
                var_obj.save()
                updated.append({'id': var_obj.id, 'key': var_obj.key, 'status': 'updated'})
            except Variable.DoesNotExist:
                # Create new if group_id provided
                if group_id:
                    new_var = Variable(
                        group_id=group_id,
                        key=key,
                        value=crypto.encrypt(value) if var_type == 'secret' else value,
                        type=var_type,
                        description=var_data.get('description', ''),
                        created_by=user,
                    )
                    new_var.save()
                    updated.append({'id': new_var.id, 'key': new_var.key, 'status': 'created'})
                else:
                    updated.append({'key': key, 'status': 'skipped_no_group'})

        return Response({'results': updated}, status=status.HTTP_200_OK)

    def _group_writable_for(self, user, group):
        """校验用户是否可写目标变量组（与 IsOwnerOrAdminOrReadOnly 一致）"""
        if group is None:
            return False
        if user.is_staff or user.is_superuser:
            return True
        if group.created_by_id == user.id:
            return True
        if group.project_id:
            project = group.project
            if project.owner_id == user.id or user in project.members.all():
                return True
        return False

    @action(detail=False, methods=['get'], url_path='resolve')
    def resolve(self, request):
        """解析变量引用 — 供其他模块调用

        返回指定范围内所有变量的 key-value 映射，
        secret 类型自动解密。
        """
        crypto = VariableCrypto()
        project_id = request.query_params.get('project_id')
        group_id = request.query_params.get('group_id')

        queryset = self.get_queryset().filter(is_active=True)
        if group_id:
            queryset = queryset.filter(group_id=group_id)
        elif project_id:
            queryset = queryset.filter(
                Q(group__project_id=project_id) | Q(group__scope='GLOBAL')
            ).distinct()

        result = {}
        for var in queryset:
            val = var.value
            if var.type == 'secret':
                val = crypto.decrypt(val)
            elif var.type == 'number':
                try:
                    val = float(val) if '.' in val else int(val)
                except (ValueError, TypeError):
                    pass
            elif var.type == 'boolean':
                val = val.lower() in ('true', '1', 'yes')
            result[var.key] = val

        return Response(result)

    @action(detail=True, methods=['post'], url_path='toggle-active')
    def toggle_active(self, request, pk=None):
        """启用/禁用变量"""
        var = self.get_object()
        var.is_active = not var.is_active
        var.save()
        return Response({'id': var.id, 'key': var.key, 'is_active': var.is_active})
