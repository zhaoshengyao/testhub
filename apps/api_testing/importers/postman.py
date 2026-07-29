import json
from typing import Any, Dict, List

from .base import BaseImporter, ImportItem


class PostmanImporter(BaseImporter):
    """Postman Collection v2.0 / v2.1 导入器"""

    import_type = "postman"

    def parse(self, data: Dict[str, Any]) -> List[ImportItem]:
        info = data.get("info") or {}
        collection_name = info.get("name", "Postman导入")
        self.options.setdefault("default_collection_name", collection_name)

        items = []
        for item in data.get("item", []):
            self._collect_items(item, items)
        return items

    def _collect_items(self, node: Dict[str, Any], items: List[ImportItem]) -> None:
        """递归处理文件夹和请求"""
        if not isinstance(node, dict):
            return

        request = node.get("request")
        if request:
            items.append(self._parse_request(node))
        else:
            # 文件夹：递归处理子项
            for child in node.get("item", []):
                self._collect_items(child, items)

    def _parse_request(self, node: Dict[str, Any]) -> ImportItem:
        request = node.get("request") or {}
        name = node.get("name") or "未命名接口"
        method = request.get("method", "GET")
        url = self._parse_url(request.get("url"))
        description = self._extract_description(node, request)
        headers = self._parse_headers(request.get("header", []))
        params = self._parse_query(request.get("url"))
        body = self._parse_body(request.get("body"))
        auth = self._parse_auth(request.get("auth"))
        assertions = self._extract_assertions(node)

        return ImportItem(
            name=name,
            method=method,
            url=url,
            description=description,
            headers=headers,
            params=params,
            body=body,
            auth=auth,
            assertions=assertions,
        )

    def _parse_url(self, url: Any) -> str:
        if isinstance(url, str):
            return url
        if isinstance(url, dict):
            protocol = url.get("protocol", "http")
            host = url.get("host")
            if isinstance(host, list):
                host = ".".join(host)
            path = url.get("path", "")
            if isinstance(path, list):
                path = "/".join(path)

            if host:
                base = f"{protocol}://{host}"
                if path:
                    if path.startswith("/"):
                        return f"{base}{path}"
                    return f"{base}/{path}"
                return base
            return path
        return ""

    def _parse_query(self, url: Any) -> Dict[str, str]:
        params = {}
        if isinstance(url, dict):
            for query in url.get("query", []):
                if isinstance(query, dict):
                    key = query.get("key")
                    value = query.get("value", "")
                    if key:
                        params[key] = value
        return params

    def _parse_headers(self, headers: List[Any]) -> Dict[str, str]:
        result = {}
        for header in headers:
            if isinstance(header, dict):
                key = header.get("key")
                value = header.get("value", "")
                if key:
                    result[key] = value
        return result

    def _parse_body(self, body: Any) -> Dict[str, Any]:
        if not isinstance(body, dict):
            return {"type": "none", "data": {}}

        mode = body.get("mode", "none")
        if mode == "raw":
            raw = body.get("raw", "")
            # 尝试识别 JSON
            try:
                json.loads(raw)
                return {"type": "json", "data": raw}
            except (json.JSONDecodeError, TypeError):
                return {"type": "raw", "data": raw}

        if mode == "urlencoded":
            data = {}
            for item in body.get("urlencoded", []):
                if isinstance(item, dict):
                    key = item.get("key")
                    value = item.get("value", "")
                    if key:
                        data[key] = value
            return {"type": "form", "data": data}

        if mode == "formdata":
            data = {}
            for item in body.get("formdata", []):
                if isinstance(item, dict):
                    key = item.get("key")
                    value = item.get("value", "")
                    if key:
                        data[key] = value
            return {"type": "form", "data": data}

        if mode == "graphql":
            graphql = body.get("graphql", {})
            return {"type": "json", "data": graphql}

        return {"type": "none", "data": {}}

    def _parse_auth(self, auth: Any) -> Dict[str, Any]:
        if not isinstance(auth, dict):
            return {}
        auth_type = auth.get("type", "")
        return {"type": auth_type, "config": auth.get(auth_type, {})}

    def _extract_assertions(self, node: Dict[str, Any]) -> List[Dict[str, Any]]:
        """从 event / response 中提取简单断言"""
        assertions = []
        for event in node.get("event", []):
            listen = event.get("listen", "")
            script = event.get("script", {})
            exec_lines = script.get("exec") if isinstance(script, dict) else []
            if listen == "test" and exec_lines:
                assertions.append({
                    "type": "postman_test",
                    "source": "script",
                    "script": "\n".join(exec_lines),
                    "enabled": True,
                })

        responses = node.get("response", [])
        if responses and isinstance(responses, list):
            first = responses[0]
            if isinstance(first, dict):
                status = first.get("code") or first.get("status")
                if status:
                    assertions.append({
                        "type": "status_code",
                        "expected": status,
                        "enabled": True,
                    })

        return assertions

    def _extract_description(self, node: Dict[str, Any], request: Dict[str, Any]) -> str:
        desc = node.get("description")
        if isinstance(desc, str):
            return desc
        if isinstance(desc, dict):
            return desc.get("content", "")
        return request.get("description", "")
