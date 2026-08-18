import json
import logging
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

from apps.api_testing.models import ApiCollection, ApiRequest
from apps.projects.models import Project

logger = logging.getLogger(__name__)


class ImportItem:
    """解析后的统一导入项"""

    def __init__(
        self,
        name: str = "未命名接口",
        method: str = "GET",
        url: str = "",
        description: str = "",
        headers: Optional[Dict[str, str]] = None,
        params: Optional[Dict[str, str]] = None,
        body: Optional[Dict[str, Any]] = None,
        auth: Optional[Dict[str, Any]] = None,
        assertions: Optional[List[Dict[str, Any]]] = None,
        response_schema: Optional[Dict[str, Any]] = None,
    ):
        self.name = name
        self.method = method.upper()
        self.url = url
        self.description = description
        self.headers = headers or {}
        self.params = params or {}
        self.body = body or {"type": "none", "data": {}}
        self.auth = auth or {}
        self.assertions = assertions or []
        self.response_schema = response_schema or {}

    def to_api_request_data(self, created_by) -> Dict[str, Any]:
        return {
            "name": self.name,
            "method": self.method,
            "url": self.url,
            "description": self.description,
            "headers": self.headers,
            "params": self.params,
            "body": self.body,
            "auth": self.auth,
            "request_type": "HTTP",
            "created_by": created_by,
            "assertions": self.assertions,
            "response_schema": self.response_schema,
        }

    def to_preview_dict(self) -> Dict[str, Any]:
        """预览阶段展示数据"""
        return {
            "name": self.name,
            "method": self.method,
            "url": self.url,
            "description": self.description,
            "headers": self.headers,
            "params": self.params,
            "body": self.body,
            "auth": self.auth,
            "assertions": self.assertions,
            "response_schema": self.response_schema,
        }


class ImportResult:
    """导入结果统计"""

    def __init__(self):
        self.total = 0
        self.created = 0
        self.skipped = 0
        self.updated = 0
        self.failed = 0
        self.errors: List[str] = []
        self.items: List[Dict[str, Any]] = []
        self.preview: List[Dict[str, Any]] = []

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total": self.total,
            "created": self.created,
            "skipped": self.skipped,
            "updated": self.updated,
            "failed": self.failed,
            "errors": self.errors,
        }

    def to_preview_dict(self) -> Dict[str, Any]:
        """预览阶段返回：包含 preview 列表和错误详情"""
        return {
            "total": self.total,
            "valid": len(self.preview),
            "invalid": len(self.errors),
            "preview": self.preview,
            "errors": self.errors,
        }

    def to_import_dict(self) -> Dict[str, Any]:
        """确认导入阶段返回：只含统计和错误"""
        return {
            "success": self.failed == 0,
            "created": self.created,
            "skipped": self.skipped,
            "updated": self.updated,
            "failed": self.failed,
            "errors": self.errors,
        }


class BaseImporter(ABC):
    """导入器基类"""

    import_type: str = ""

    def __init__(
        self,
        project: Project,
        collection: Optional[ApiCollection],
        created_by,
        import_mode: str = "add",
        options: Optional[Dict[str, Any]] = None,
    ):
        self.project = project
        self.collection = collection
        self.created_by = created_by
        self.import_mode = import_mode
        self.options = options or {}

    @abstractmethod
    def parse(self, data: Dict[str, Any]) -> List[ImportItem]:
        """将原始数据解析为统一的 ImportItem 列表"""
        raise NotImplementedError

    def _get_or_create_collection(self, default_name: str = "导入集合") -> ApiCollection:
        if self.collection:
            return self.collection
        default_name = self.options.get("default_collection_name") or default_name
        self.collection = ApiCollection.objects.get_or_create(
            project=self.project,
            name=default_name,
            defaults={"description": f"{self.import_type} 导入的接口集合"},
        )[0]
        return self.collection

    def _make_key(self, item: ImportItem) -> str:
        """去重键：method + url"""
        return f"{item.method.upper()}::{item.url}"

    def _exists(self, collection: ApiCollection, item: ImportItem) -> bool:
        return ApiRequest.objects.filter(
            collection=collection,
            method=item.method.upper(),
            url=item.url,
        ).exists()

    def import_data(self, data: Dict[str, Any]) -> ImportResult:
        result = ImportResult()
        try:
            items = self.parse(data)
        except Exception as e:
            logger.exception("解析 %s 导入数据失败", self.import_type)
            result.errors.append(f"解析失败: {str(e)}")
            return result

        result.total = len(items)
        collection = self._get_or_create_collection()

        for item in items:
            try:
                if self.import_mode == "skip_existing" and self._exists(collection, item):
                    result.skipped += 1
                    continue

                api_request = ApiRequest.objects.create(
                    collection=collection,
                    **item.to_api_request_data(self.created_by),
                )
                result.created += 1
                result.items.append(
                    {
                        "id": api_request.id,
                        "name": api_request.name,
                        "method": api_request.method,
                        "url": api_request.url,
                    }
                )
            except Exception as e:
                logger.exception("导入接口失败: %s", item.name)
                result.failed += 1
                result.errors.append(f"[{item.name}] {str(e)}")

        return result

    def preview(self, data: Dict[str, Any]) -> ImportResult:
        """阶段一：解析数据并生成预览列表，不写入数据库"""
        result = ImportResult()
        try:
            items = self.parse(data)
        except Exception as e:
            logger.exception("解析 %s 导入数据失败", self.import_type)
            result.errors.append(f"解析失败: {str(e)}")
            return result

        result.total = len(items)
        collection = self._get_or_create_collection()

        for item in items:
            try:
                is_duplicate = self._exists(collection, item)
                preview_entry = item.to_preview_dict()
                preview_entry["duplicate"] = is_duplicate
                if is_duplicate and self.import_mode == "skip_existing":
                    preview_entry["will_skip"] = True
                else:
                    preview_entry["will_skip"] = False
                result.preview.append(preview_entry)
            except Exception as e:
                result.errors.append(f"[{item.name}] {str(e)}")

        return result

    def save(self, preview_data: List[Dict[str, Any]]) -> ImportResult:
        """阶段二：接收前端确认的预览数据，写入数据库"""
        result = ImportResult()
        result.total = len(preview_data)
        collection = self._get_or_create_collection()

        for entry in preview_data:
            try:
                item = ImportItem(
                    name=entry.get("name", "未命名接口"),
                    method=entry.get("method", "GET"),
                    url=entry.get("url", ""),
                    description=entry.get("description", ""),
                    headers=entry.get("headers"),
                    params=entry.get("params"),
                    body=entry.get("body"),
                    auth=entry.get("auth"),
                    assertions=entry.get("assertions"),
                    response_schema=entry.get("response_schema"),
                )

                if entry.get("will_skip"):
                    result.skipped += 1
                    continue

                if self.import_mode == "skip_existing" and self._exists(collection, item):
                    result.skipped += 1
                    continue

                api_request = ApiRequest.objects.create(
                    collection=collection,
                    **item.to_api_request_data(self.created_by),
                )
                result.created += 1
                result.items.append(
                    {
                        "id": api_request.id,
                        "name": api_request.name,
                        "method": api_request.method,
                        "url": api_request.url,
                    }
                )
            except Exception as e:
                logger.exception("导入接口失败: %s", entry.get("name", ""))
                result.failed += 1
                result.errors.append(f"[{entry.get('name', '')}] {str(e)}")

        return result

    @classmethod
    def load_json(cls, raw: Any) -> Dict[str, Any]:
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str):
            return json.loads(raw)
        raise ValueError("导入数据必须是 JSON 对象或字符串")
