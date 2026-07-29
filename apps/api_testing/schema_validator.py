"""JSON Schema 校验封装

提供对 API 响应进行 JSON Schema 级别校验的能力，
支持 Draft 2020-12 / Draft 7 等 jsonschema 库内置规范。
"""

from typing import Any, Dict, List, Optional, Tuple

from jsonschema import Draft7Validator, FormatChecker
from jsonschema.exceptions import ValidationError, SchemaError


class SchemaValidationResult:
    """Schema 校验结果"""

    def __init__(
        self,
        passed: bool,
        errors: Optional[List[Dict[str, Any]]] = None,
        schema: Optional[Dict[str, Any]] = None,
    ):
        self.passed = passed
        self.errors = errors or []
        self.schema = schema

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "errors": self.errors,
            "schema": self.schema,
        }

    @property
    def first_error_message(self) -> Optional[str]:
        if not self.errors:
            return None
        return self.errors[0].get("message")

    @property
    def first_error_path(self) -> Optional[str]:
        if not self.errors:
            return None
        path = self.errors[0].get("path", [])
        return ".".join(str(p) for p in path) if path else "(root)"


def validate_response(instance: Any, schema: Dict[str, Any]) -> SchemaValidationResult:
    """校验响应实例是否符合给定的 JSON Schema。

    Args:
        instance: 待校验的 Python 对象（通常为 response.json() 的结果）
        schema: JSON Schema 字典

    Returns:
        SchemaValidationResult: 校验结果，包含 passed / errors / schema
    """
    if not schema or not isinstance(schema, dict):
        return SchemaValidationResult(
            passed=False,
            errors=[{"message": "Schema 为空或格式不正确", "path": []}],
            schema=schema,
        )

    # 先校验 schema 本身是否合法
    try:
        Draft7Validator.check_schema(schema)
    except SchemaError as e:
        return SchemaValidationResult(
            passed=False,
            errors=[{"message": f"Schema 本身不合法: {e.message}", "path": list(e.path)}],
            schema=schema,
        )

    validator = Draft7Validator(schema, format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(instance), key=lambda e: list(e.path))

    if not errors:
        return SchemaValidationResult(passed=True, errors=[], schema=schema)

    error_details = [
        {
            "message": err.message,
            "path": list(err.path),
            "schema_path": list(err.schema_path),
            "validator": err.validator,
            "validator_value": err.validator_value,
        }
        for err in errors
    ]

    return SchemaValidationResult(
        passed=False,
        errors=error_details,
        schema=schema,
    )


def infer_schema_from_example(example: Any) -> Dict[str, Any]:
    """从示例响应推断 JSON Schema（快速生成）。

    支持基础类型：dict / list / str / int / float / bool / None。
    """
    return _infer_type(example)


def _infer_type(value: Any) -> Dict[str, Any]:
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, int):
        return {"type": "integer"}
    if isinstance(value, float):
        return {"type": "number"}
    if isinstance(value, str):
        return {"type": "string"}
    if isinstance(value, list):
        if not value:
            return {"type": "array", "items": {}}
        # 取第一个元素推断 items schema
        return {"type": "array", "items": _infer_type(value[0])}
    if isinstance(value, dict):
        properties = {}
        required = []
        for key, val in value.items():
            properties[key] = _infer_type(val)
            required.append(key)
        schema: Dict[str, Any] = {
            "type": "object",
            "properties": properties,
        }
        if required:
            schema["required"] = required
        return schema

    return {"type": "string"}
