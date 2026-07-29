"""测试用例导入器基类与公共逻辑"""

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# Excel/CSV 表头 -> 模型字段名 的默认映射
DEFAULT_FIELD_MAPPING: Dict[str, str] = {
    "标题": "title",
    "用例标题": "title",
    "描述": "description",
    "用例描述": "description",
    "前置条件": "preconditions",
    "步骤": "steps",
    "操作步骤": "steps",
    "预期结果": "expected_result",
    "期望结果": "expected_result",
    "优先级": "priority",
    "类型": "test_type",
    "测试类型": "test_type",
    "标签": "tags",
    "状态": "status",
}

# 优先级中文/简写 -> 模型 choices 值
PRIORITY_MAP: Dict[str, str] = {
    "p0": "critical",
    "p1": "high",
    "p2": "medium",
    "p3": "low",
    "紧急": "critical",
    "高": "high",
    "中": "medium",
    "低": "low",
    "critical": "critical",
    "high": "high",
    "medium": "medium",
    "low": "low",
}

# 测试类型中文 -> 模型 choices 值
TYPE_MAP: Dict[str, str] = {
    "功能": "functional",
    "功能测试": "functional",
    "集成": "integration",
    "集成测试": "integration",
    "接口": "api",
    "接口测试": "api",
    "api": "api",
    "ui": "ui",
    "ui测试": "ui",
    "性能": "performance",
    "性能测试": "performance",
    "安全": "security",
    "安全测试": "security",
    "functional": "functional",
    "integration": "integration",
    "performance": "performance",
    "security": "security",
}

# 状态中文 -> 模型 choices 值
STATUS_MAP: Dict[str, str] = {
    "草稿": "draft",
    "激活": "active",
    "废弃": "deprecated",
    "draft": "draft",
    "active": "active",
    "deprecated": "deprecated",
}

VALID_MODEL_FIELDS = {
    "title",
    "description",
    "preconditions",
    "steps",
    "expected_result",
    "priority",
    "test_type",
    "tags",
    "status",
}

REQUIRED_FIELDS = {"title"}


class ParsedCase:
    """解析后的单条用例数据"""

    def __init__(self, row: int, data: Dict[str, Any]):
        self.row = row
        self.data = data
        self.error: Optional[str] = None

    @property
    def is_valid(self) -> bool:
        return self.error is None


def convert_priority(raw: Any) -> str:
    """将原始优先级文本转换为模型 choices 值"""
    if raw is None:
        return "medium"
    key = str(raw).strip().lower()
    return PRIORITY_MAP.get(key, "medium")


def convert_test_type(raw: Any) -> str:
    """将原始测试类型文本转换为模型 choices 值"""
    if raw is None:
        return "functional"
    key = str(raw).strip().lower()
    return TYPE_MAP.get(key, "functional")


def convert_status(raw: Any) -> str:
    """将原始状态文本转换为模型 choices 值"""
    if raw is None:
        return "draft"
    key = str(raw).strip().lower()
    return STATUS_MAP.get(key, "draft")


def convert_tags(raw: Any) -> List[str]:
    """将原始标签文本转换为列表，支持逗号分隔和 JSON 数组字符串"""
    if raw is None or raw == "":
        return []
    if isinstance(raw, list):
        return [str(t).strip() for t in raw if str(t).strip()]
    text = str(raw).strip()
    # 尝试 JSON 数组
    if text.startswith("["):
        import json

        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(t).strip() for t in parsed if str(t).strip()]
        except (json.JSONDecodeError, TypeError):
            pass
    # 逗号/分号分隔
    for sep in [",", "，", ";", "；"]:
        if sep in text:
            return [t.strip() for t in text.split(sep) if t.strip()]
    return [text]


def validate_case(parsed: ParsedCase) -> ParsedCase:
    """校验单条用例数据，填充 error 字段"""
    data = parsed.data

    # 必填字段：title
    title = str(data.get("title", "") or "").strip()
    if not title:
        parsed.error = "标题为空"
        return parsed
    data["title"] = title

    # expected_result 默认空字符串（模型不允许 blank，但导入时给默认值）
    if not data.get("expected_result"):
        data["expected_result"] = ""

    # 转换枚举字段
    data["priority"] = convert_priority(data.get("priority"))
    data["test_type"] = convert_test_type(data.get("test_type"))
    data["status"] = convert_status(data.get("status"))
    data["tags"] = convert_tags(data.get("tags"))

    # 文本字段确保为字符串
    for field in ("description", "preconditions", "steps", "expected_result"):
        val = data.get(field)
        if val is not None:
            data[field] = str(val).strip()
        else:
            data[field] = ""

    return parsed


class ImportResult:
    """导入结果统计"""

    def __init__(self):
        self.total = 0
        self.created = 0
        self.skipped = 0
        self.failed = 0
        self.errors: List[Dict[str, Any]] = []
        self.preview: List[Dict[str, Any]] = []

    def to_preview_dict(self) -> Dict[str, Any]:
        return {
            "total": self.total,
            "valid": len(self.preview),
            "invalid": len(self.errors),
            "preview": self.preview,
            "errors": self.errors,
        }

    def to_import_dict(self) -> Dict[str, Any]:
        return {
            "success": self.failed == 0,
            "created": self.created,
            "skipped": self.skipped,
            "failed": self.failed,
            "errors": self.errors,
        }
