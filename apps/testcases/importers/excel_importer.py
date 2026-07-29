"""Excel/CSV 测试用例导入器"""

import csv
import io
import logging
from typing import Any, Dict, List, Optional

import openpyxl

from .base import (
    DEFAULT_FIELD_MAPPING,
    VALID_MODEL_FIELDS,
    ImportResult,
    ParsedCase,
    validate_case,
)

logger = logging.getLogger(__name__)


class TestCaseExcelImporter:
    """Excel (.xlsx) / CSV 测试用例导入器

    用法::

        importer = TestCaseExcelImporter(file_content, "xlsx")
        result = importer.parse()       # 返回 ImportResult（含预览）
        # 或直接调用 importer.save(project, user, import_mode="add")

    支持自定义字段映射::

        importer = TestCaseExcelImporter(
            file_content, "csv",
            field_mapping={"用例名": "title", ...}
        )
    """

    def __init__(
        self,
        file_content: bytes,
        file_type: str,
        field_mapping: Optional[Dict[str, str]] = None,
    ):
        self.file_content = file_content
        self.file_type = file_type.lower()
        if self.file_type not in ("xlsx", "csv"):
            raise ValueError(f"不支持的文件类型: {self.file_type}，仅支持 xlsx / csv")

        # 合并自定义映射与默认映射（自定义优先）
        merged = dict(DEFAULT_FIELD_MAPPING)
        if field_mapping:
            for header, field in field_mapping.items():
                if field in VALID_MODEL_FIELDS:
                    merged[header] = field
        self.field_mapping = merged

    # ------------------------------------------------------------------
    # 解析入口
    # ------------------------------------------------------------------

    def parse(self) -> ImportResult:
        """解析文件，返回 ImportResult（含预览数据和校验结果）"""
        try:
            raw_rows = self._read_rows()
        except Exception as exc:
            logger.exception("解析文件失败")
            result = ImportResult()
            result.errors.append({"row": 0, "reason": f"文件解析失败: {str(exc)}"})
            return result

        return self._build_result(raw_rows)

    # ------------------------------------------------------------------
    # 文件读取
    # ------------------------------------------------------------------

    def _read_rows(self) -> List[Dict[str, Any]]:
        """读取文件，返回 [{表头: 值, ...}, ...]"""
        if self.file_type == "xlsx":
            return self._read_excel()
        return self._read_csv()

    def _read_excel(self) -> List[Dict[str, Any]]:
        wb = openpyxl.load_workbook(
            io.BytesIO(self.file_content), read_only=True, data_only=True
        )
        ws = wb.active
        rows_iter = ws.iter_rows(values_only=True)
        try:
            headers = [str(cell).strip() if cell is not None else "" for cell in next(rows_iter)]
        except StopIteration:
            wb.close()
            return []

        result: List[Dict[str, Any]] = []
        for row in rows_iter:
            row_dict: Dict[str, Any] = {}
            for idx, header in enumerate(headers):
                if not header:
                    continue
                value = row[idx] if idx < len(row) else None
                row_dict[header] = value
            result.append(row_dict)
        wb.close()
        return result

    def _read_csv(self) -> List[Dict[str, Any]]:
        # utf-8-sig 兼容带 BOM 的文件；fallback gbk 兼容 Windows 记事本导出
        for encoding in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
            try:
                text = self.file_content.decode(encoding)
                break
            except (UnicodeDecodeError, LookupError):
                continue
        else:
            text = self.file_content.decode("utf-8-sig", errors="replace")

        reader = csv.DictReader(io.StringIO(text))
        result: List[Dict[str, Any]] = []
        for row in reader:
            cleaned = {k.strip() if k else "": v for k, v in row.items()}
            result.append(cleaned)
        return result

    # ------------------------------------------------------------------
    # 映射 + 校验
    # ------------------------------------------------------------------

    def _build_result(self, raw_rows: List[Dict[str, Any]]) -> ImportResult:
        result = ImportResult()
        result.total = len(raw_rows)

        for idx, raw in enumerate(raw_rows):
            row_number = idx + 2  # Excel 行号从 2 开始（1 为表头）

            # 字段映射：表头 -> 模型字段
            mapped: Dict[str, Any] = {}
            for header, value in raw.items():
                field = self.field_mapping.get(header)
                if field:
                    mapped[field] = value

            parsed = validate_case(ParsedCase(row=row_number, data=mapped))

            if parsed.is_valid:
                result.preview.append(
                    {
                        "row": parsed.row,
                        "title": parsed.data["title"],
                        "description": parsed.data.get("description", ""),
                        "preconditions": parsed.data.get("preconditions", ""),
                        "steps": parsed.data.get("steps", ""),
                        "expected_result": parsed.data.get("expected_result", ""),
                        "priority": parsed.data.get("priority", "medium"),
                        "test_type": parsed.data.get("test_type", "functional"),
                        "status": parsed.data.get("status", "draft"),
                        "tags": parsed.data.get("tags", []),
                    }
                )
            else:
                result.errors.append({"row": parsed.row, "reason": parsed.error})

        return result

    # ------------------------------------------------------------------
    # 保存到数据库
    # ------------------------------------------------------------------

    def save(
        self,
        project,
        user,
        import_mode: str = "add",
        data: Optional[List[Dict[str, Any]]] = None,
    ) -> ImportResult:
        """将解析后的数据保存到数据库

        :param project: Project 模型实例
        :param user: 当前登录用户（作为 author）
        :param import_mode: add | skip_existing
        :param data: 预览后确认导入的数据列表；为空时自动 parse
        """
        from apps.testcases.models import TestCase

        result = ImportResult()

        if data is None:
            parsed_result = self.parse()
            data = parsed_result.preview
            # 如果解析阶段已有错误，合并到结果中
            result.errors = list(parsed_result.errors)

        result.total = len(data)

        for item in data:
            try:
                title = item.get("title", "").strip()
                if not title:
                    result.failed += 1
                    result.errors.append({"row": item.get("row", 0), "reason": "标题为空"})
                    continue

                if import_mode == "skip_existing":
                    if TestCase.objects.filter(
                        project=project, title=title
                    ).exists():
                        result.skipped += 1
                        continue

                TestCase.objects.create(
                    project=project,
                    author=user,
                    title=title,
                    description=item.get("description", ""),
                    preconditions=item.get("preconditions", ""),
                    steps=item.get("steps", ""),
                    expected_result=item.get("expected_result", ""),
                    priority=item.get("priority", "medium"),
                    test_type=item.get("test_type", "functional"),
                    status=item.get("status", "draft"),
                    tags=item.get("tags", []),
                )
                result.created += 1
            except Exception as exc:
                logger.exception("导入用例失败: %s", item.get("title", ""))
                result.failed += 1
                result.errors.append(
                    {
                        "row": item.get("row", 0),
                        "title": item.get("title", ""),
                        "reason": str(exc),
                    }
                )

        return result
