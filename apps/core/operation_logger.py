"""
通用操作日志记录工具
供各 app 模块导入使用，消除重复代码
"""
import logging
from typing import Optional

logger = logging.getLogger(__name__)


def create_operation_log(
    model_class,
    operation_type: str,
    resource_type: str,
    resource_id,
    resource_name: str,
    user,
    description: Optional[str] = None,
):
    """
    通用操作日志记录器，接受模型类参数以复用逻辑。

    约定：模型类需定义 OPERATION_TYPE_CHOICES 和 RESOURCE_TYPE_CHOICES。

    Args:
        model_class: 操作日志模型类 (OperationLog / OperationRecord)
        operation_type: 操作类型
        resource_type: 资源类型
        resource_id: 资源ID
        resource_name: 资源名称
        user: 操作用户
        description: 操作描述（可选，不提供则自动生成）
    """
    if description is None:
        operation_text = dict(
            model_class.OPERATION_TYPE_CHOICES
        ).get(operation_type, operation_type)
        resource_text = dict(
            model_class.RESOURCE_TYPE_CHOICES
        ).get(resource_type, resource_type)
        description = f"{operation_text}{resource_text}「{resource_name}」"

    try:
        model_class.objects.create(
            operation_type=operation_type,
            resource_type=resource_type,
            resource_id=resource_id,
            resource_name=resource_name,
            description=description,
            user=user,
        )
    except Exception as e:
        logger.warning("记录操作日志失败: %s", e, exc_info=True)
