"""
UI自动化操作日志记录 — 委托到 core.operation_logger 共享实现
"""
from .models import OperationRecord
from apps.core.operation_logger import create_operation_log


def log_operation(operation_type, resource_type, resource_id, resource_name, user, description=None):
    """
    记录 UI 自动化操作日志

    参数与 core.operation_logger.create_operation_log 一致。
    """
    create_operation_log(
        model_class=OperationRecord,
        operation_type=operation_type,
        resource_type=resource_type,
        resource_id=resource_id,
        resource_name=resource_name,
        user=user,
        description=description,
    )
