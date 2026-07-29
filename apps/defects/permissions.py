from rest_framework import permissions


class IsDefectReporterOrAssigneeOrAdmin(permissions.BasePermission):
    """报告人、处理人或管理员可编辑"""

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        # 管理员
        if request.user.is_superuser:
            return True
        # 报告人
        if obj.created_by == request.user:
            return True
        # 处理人
        if obj.assignee == request.user:
            return True
        return False


class CanCloseDefect(permissions.BasePermission):
    """仅报告人或管理员可关闭"""

    def has_permission(self, request, view):
        return request.user and request.user.is_authenticated

    def has_object_permission(self, request, view, obj):
        if request.user.is_superuser:
            return True
        return obj.created_by == request.user


class CanDeleteDefect(permissions.BasePermission):
    """仅管理员可删除"""

    def has_permission(self, request, view):
        return request.user and request.user.is_superuser


class CanAssignDefect(permissions.BasePermission):
    """仅管理员可指派"""

    def has_permission(self, request, view):
        return request.user and request.user.is_superuser
