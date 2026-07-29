"""Swagger / OpenAPI 导入器

支持 Swagger 2.0 和 OpenAPI 3.x 格式，
解析 paths 中的接口定义，并自动提取响应 schema 保存到 response_schema。
"""

import logging
from typing import Any, Dict, List, Optional

from .base import BaseImporter, ImportItem

logger = logging.getLogger(__name__)


class SwaggerImporter(BaseImporter):
    """Swagger / OpenAPI 导入器"""

    import_type = "swagger"

    def parse(self, data: Dict[str, Any]) -> List[ImportItem]:
        if not isinstance(data, dict):
            raise ValueError("Swagger/OpenAPI 数据必须是 JSON 对象")

        # 区分 Swagger 2.0 和 OpenAPI 3.x
        swagger_version = data.get("swagger", "")
        openapi_version = data.get("openapi", "")

        if swagger_version or openapi_version:
            return self._parse_openapi_spec(data)
        else:
            # 兼容旧版数组格式（直接传入 requests 列表）
            raise ValueError(
                "无法识别的 Swagger/OpenAPI 格式：缺少 'swagger' 或 'openapi' 版本字段"
            )

    def _parse_openapi_spec(self, spec: Dict[str, Any]) -> List[ImportItem]:
        """解析标准 OpenAPI / Swagger 规范文档"""
        items: List[ImportItem] = []
        paths = spec.get("paths", {})
        base_url = self._build_base_url(spec)

        for path, methods in paths.items():
            if not isinstance(methods, dict):
                continue

            # 提取 path 级别的公共参数（Swagger 2.0 / OpenAPI 3.x 均支持）
            path_level_params = methods.get("parameters", []) if isinstance(methods.get("parameters"), list) else []

            for method, operation in methods.items():
                # 跳过非 HTTP 方法字段（如 parameters, summary 等 path 级别属性）
                if method.lower() not in ("get", "post", "put", "delete", "patch", "head", "options"):
                    continue
                if not isinstance(operation, dict):
                    continue

                # 合并 path 级别参数到操作级别参数
                operation = self._merge_path_params(operation, path_level_params)

                try:
                    item = self._parse_operation(path, method, operation, spec, base_url)
                    if item:
                        items.append(item)
                except Exception as e:
                    logger.warning("解析接口失败 %s %s: %s", method.upper(), path, e)

        return items

    def _build_base_url(self, spec: Dict[str, Any]) -> str:
        """构建基础 URL"""
        # OpenAPI 3.x: servers
        servers = spec.get("servers", [])
        if servers and isinstance(servers, list):
            first = servers[0]
            if isinstance(first, dict) and first.get("url"):
                return first["url"].rstrip("/")

        # Swagger 2.0: host + basePath + schemes
        host = spec.get("host", "")
        base_path = spec.get("basePath", "")
        schemes = spec.get("schemes", ["https"])
        if host:
            scheme = schemes[0] if schemes else "https"
            return f"{scheme}://{host}{base_path}".rstrip("/")

        return ""

    def _merge_path_params(self, operation: Dict[str, Any], path_level_params: List[Dict]) -> Dict[str, Any]:
        """合并 path 级别参数到操作级别参数（操作级参数优先覆盖同名的 path 级参数）"""
        if not path_level_params:
            return operation

        op_params = list(operation.get("parameters", []) or [])
        if not op_params:
            merged = dict(operation)
            merged["parameters"] = path_level_params
            return merged

        # 以 name+in 为 key，操作级参数优先覆盖 path 级
        existing_keys = {
            (p.get("name"), p.get("in"))
            for p in op_params
            if isinstance(p, dict)
        }
        merged_params = list(op_params)
        for pp in path_level_params:
            if isinstance(pp, dict) and (pp.get("name"), pp.get("in")) not in existing_keys:
                merged_params.append(pp)

        merged = dict(operation)
        merged["parameters"] = merged_params
        return merged

    def _parse_operation(
        self,
        path: str,
        method: str,
        operation: Dict[str, Any],
        spec: Dict[str, Any],
        base_url: str,
    ) -> Optional[ImportItem]:
        """解析单个接口操作"""
        # 接口名称：优先 operationId，其次 summary，最后 method + path
        name = (
            operation.get("operationId")
            or operation.get("summary")
            or f"{method.upper()} {path}"
        )
        description = operation.get("description", "") or operation.get("summary", "")

        # 构建完整 URL
        url = f"{base_url}{path}" if base_url else path

        # 解析参数
        headers: Dict[str, str] = {}
        params: Dict[str, str] = {}
        parameters = operation.get("parameters", []) or []

        # 合并 path 级别参数
        path_level_params = []
        # parameters 可能同时出现在 operation 和 path 级别

        for param in parameters:
            if not isinstance(param, dict):
                continue
            # 处理 $ref 引用（简化处理，不递归解析）
            if "$ref" in param:
                param = self._resolve_ref(param["$ref"], spec)

            if not isinstance(param, dict):
                continue

            param_in = param.get("in", "")
            param_name = param.get("name", "")
            param_default = param.get("default", "")

            if param_in == "query":
                params[param_name] = str(param_default) if param_default else ""
            elif param_in == "header":
                headers[param_name] = str(param_default) if param_default else ""

        # 解析请求体
        body = {"type": "none", "data": {}}
        request_body = operation.get("requestBody", {})
        if request_body:
            body = self._parse_request_body(request_body, spec)

        # Swagger 2.0 的 body 参数
        for param in parameters:
            if isinstance(param, dict) and param.get("in") == "body":
                schema = param.get("schema", {})
                if schema:
                    body = {"type": "json", "data": self._resolve_schema_example(schema, spec)}

        # 解析响应 schema
        response_schema = self._extract_response_schema(operation, spec)

        return ImportItem(
            name=name,
            method=method,
            url=url,
            description=description,
            headers=headers,
            params=params,
            body=body,
            assertions=[],
            response_schema=response_schema,
        )

    def _extract_response_schema(self, operation: Dict[str, Any], spec: Dict[str, Any], _visited: Optional[set] = None) -> Dict[str, Any]:
        """从接口操作的响应定义中提取 200 响应的 schema"""
        responses = operation.get("responses", {})
        if not responses:
            return {}

        if _visited is None:
            _visited = set()

        # 优先 200，其次 2xx，最后 default
        response = None
        for code in ("200", "201", "default"):
            if code in responses:
                response = responses[code]
                break

        if not response:
            # 尝试任意 2xx
            for code, resp in responses.items():
                if str(code).startswith("2"):
                    response = resp
                    break

        if not response or not isinstance(response, dict):
            return {}

        # OpenAPI 3.x: response.content.application/json.schema
        content = response.get("content", {})
        if content:
            json_content = content.get("application/json", {})
            if isinstance(json_content, dict):
                schema = json_content.get("schema", {})
                if schema:
                    return self._resolve_schema_ref(schema, spec, _visited)

        # Swagger 2.0: response.schema
        schema = response.get("schema", {})
        if schema:
            return self._resolve_schema_ref(schema, spec, _visited)

        return {}

    def _resolve_schema_ref(self, schema: Dict[str, Any], spec: Dict[str, Any], _visited: Optional[set] = None) -> Dict[str, Any]:
        """解析 schema 中的 $ref 引用，内置循环引用保护"""
        if not isinstance(schema, dict):
            return {}

        if _visited is None:
            _visited = set()

        if "$ref" in schema:
            ref_path = schema["$ref"]
            # 循环引用保护：已访问过的引用直接返回原始引用信息
            if ref_path in _visited:
                return {"$ref": ref_path, "_circular": True}
            _visited.add(ref_path)
            resolved = self._resolve_ref(ref_path, spec)
            if resolved:
                return self._resolve_schema_ref(resolved, spec, _visited)
            return {}

        # 递归解析嵌套 schema
        result = dict(schema)

        # 处理 properties 中的引用
        if "properties" in result:
            resolved_props = {}
            for key, val in result["properties"].items():
                if isinstance(val, dict):
                    resolved_props[key] = self._resolve_schema_ref(val, spec, _visited)
                else:
                    resolved_props[key] = val
            result["properties"] = resolved_props

        # 处理 items 中的引用
        if "items" in result and isinstance(result["items"], dict):
            result["items"] = self._resolve_schema_ref(result["items"], spec, _visited)

        # 处理 allOf / oneOf / anyOf
        for keyword in ("allOf", "oneOf", "anyOf"):
            if keyword in result:
                result[keyword] = [
                    self._resolve_schema_ref(s, spec, _visited) if isinstance(s, dict) else s
                    for s in result[keyword]
                ]

        return result

    def _resolve_ref(self, ref: str, spec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """解析 $ref 引用路径，如 #/definitions/User 或 #/components/schemas/User"""
        if not ref.startswith("#/"):
            return None

        parts = ref[2:].split("/")
        current: Any = spec
        for part in parts:
            # 处理 URL 编码的 ~1 和 ~0
            part = part.replace("~1", "/").replace("~0", "~")
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                return None

        return current if isinstance(current, dict) else None

    def _parse_request_body(self, request_body: Dict[str, Any], spec: Dict[str, Any]) -> Dict[str, Any]:
        """解析 OpenAPI 3.x 的 requestBody"""
        if "$ref" in request_body:
            request_body = self._resolve_ref(request_body["$ref"], spec) or {}

        content = request_body.get("content", {})
        json_content = content.get("application/json", {})
        if isinstance(json_content, dict):
            schema = json_content.get("schema", {})
            if schema:
                example = self._resolve_schema_example(schema, spec)
                return {"type": "json", "data": example}

        return {"type": "none", "data": {}}

    def _resolve_schema_example(self, schema: Dict[str, Any], spec: Dict[str, Any], _visited: Optional[set] = None) -> Any:
        """根据 schema 生成示例数据，内置循环引用保护"""
        if not isinstance(schema, dict):
            return {}

        if _visited is None:
            _visited = set()

        if "$ref" in schema:
            ref_path = schema["$ref"]
            # 循环引用保护：已访问过的引用返回占位符
            if ref_path in _visited:
                return {}
            _visited.add(ref_path)
            resolved = self._resolve_ref(ref_path, spec)
            if resolved:
                return self._resolve_schema_example(resolved, spec, _visited)
            return {}

        # 如果有 example，直接返回
        if "example" in schema:
            return schema["example"]

        schema_type = schema.get("type", "object")

        if schema_type == "object":
            result = {}
            properties = schema.get("properties", {})
            for key, prop in properties.items():
                if isinstance(prop, dict):
                    result[key] = self._resolve_schema_example(prop, spec, _visited)
            return result

        if schema_type == "array":
            items = schema.get("items", {})
            if isinstance(items, dict):
                example_item = self._resolve_schema_example(items, spec, _visited)
                return [example_item]
            return []

        if schema_type == "string":
            return schema.get("default", "")

        if schema_type == "integer":
            return schema.get("default", 0)

        if schema_type == "number":
            return schema.get("default", 0.0)

        if schema_type == "boolean":
            return schema.get("default", False)

        return {}
