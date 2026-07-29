from rest_framework import permissions


class IsGroupOwnerOrAdmin(permissions.BasePermission):
    """变量组权限：管理员或组创建人可修改"""

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        user = request.user
        if user.is_staff or user.is_superuser:
            return True
        if hasattr(obj, 'created_by') and obj.created_by == user:
            return True
        return False
