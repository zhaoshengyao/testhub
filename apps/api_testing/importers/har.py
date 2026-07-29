import json
from typing import Any, Dict, List
from urllib.parse import urlparse

from .base import BaseImporter, ImportItem


class HarImporter(BaseImporter):
    """HAR (HTTP Archive) 导入器"""

    import_type = "har"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.filter_domain = self.options.get("filter_domain", "")

    def parse(self, data: Dict[str, Any]) -> List[ImportItem]:
        log = data.get("log", {})
        entries = log.get("entries", [])

        collection_name = "HAR导入"
        try:
            pages = log.get("pages", [])
            if pages and isinstance(pages[0], dict):
                title = pages[0].get("title")
                if title:
                    collection_name = title
        except (IndexError, AttributeError):
            pass
        self.options.setdefault("default_collection_name", collection_name)

        items = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            request = entry.get("request", {})
            url = request.get("url", "")
            if self.filter_domain and not self._domain_match(url, self.filter_domain):
                continue
            item = self._parse_entry(request, entry.get("response"))
            if item:
                items.append(item)
        return items

    def _domain_match(self, url: str, domain: str) -> bool:
        parsed = urlparse(url)
        hostname = parsed.hostname or ""
        return domain.lower() in hostname.lower()

    def _parse_entry(self, request: Dict[str, Any], response: Any) -> ImportItem:
        url = request.get("url", "")
        if not url:
            return None

        method = request.get("method", "GET")
        name = self._make_name(method, url)
        headers = self._parse_headers(request.get("headers", []))
        params = self._parse_query(request.get("queryString", []))
        body = self._parse_body(request.get("postData"))
        assertions = self._extract_assertions(response)

        return ImportItem(
            name=name,
            method=method,
            url=url,
            description="",
            headers=headers,
            params=params,
            body=body,
            assertions=assertions,
        )

    def _make_name(self, method: str, url: str) -> str:
        from urllib.parse import urlparse

        parsed = urlparse(url)
        path = parsed.path or "/"
        return f"{method} {path}"

    def _parse_headers(self, headers: List[Any]) -> Dict[str, str]:
        result = {}
        for header in headers:
            if isinstance(header, dict):
                name = header.get("name")
                value = header.get("value", "")
                if name:
                    result[name] = value
        return result

    def _parse_query(self, query: List[Any]) -> Dict[str, str]:
        result = {}
        for item in query:
            if isinstance(item, dict):
                name = item.get("name")
                value = item.get("value", "")
                if name:
                    result[name] = value
        return result

    def _parse_body(self, post_data: Any) -> Dict[str, Any]:
        if not isinstance(post_data, dict):
            return {"type": "none", "data": {}}

        mime_type = post_data.get("mimeType", "").lower()
        text = post_data.get("text", "")
        params = post_data.get("params", [])

        if "json" in mime_type:
            try:
                json.loads(text)
                return {"type": "json", "data": text}
            except (json.JSONDecodeError, TypeError):
                return {"type": "raw", "data": text}

        if "form" in mime_type or "urlencoded" in mime_type:
            data = {}
            for item in params:
                if isinstance(item, dict):
                    name = item.get("name")
                    value = item.get("value", "")
                    if name:
                        data[name] = value
            return {"type": "form", "data": data}

        if text:
            return {"type": "raw", "data": text}

        return {"type": "none", "data": {}}

    def _extract_assertions(self, response: Any) -> List[Dict[str, Any]]:
        if not isinstance(response, dict):
            return []
        status = response.get("status")
        if status:
            return [{"type": "status_code", "expected": status, "enabled": True}]
        return []
