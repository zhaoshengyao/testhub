"""T4: 测试用例 Excel/CSV 批量导入 — 单元测试"""

import csv
import io

import openpyxl
from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.projects.models import Project
from apps.testcases.importers.base import (
    convert_priority,
    convert_tags,
    convert_test_type,
    convert_status,
)
from apps.testcases.importers.excel_importer import TestCaseExcelImporter
from apps.testcases.models import TestCase as TestCaseModel

User = get_user_model()


# ----------------------------------------------------------------------
# 工具函数：生成测试文件内容
# ----------------------------------------------------------------------

def make_xlsx(rows, headers=None):
    """生成 xlsx 文件 bytes

    :param rows: list of list，每行数据
    :param headers: list of str，表头
    """
    if headers is None:
        headers = ["标题", "描述", "前置条件", "步骤", "预期结果", "优先级", "类型", "标签"]
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def make_csv(rows, headers=None):
    """生成 csv 文件 bytes（utf-8-sig）"""
    if headers is None:
        headers = ["标题", "描述", "前置条件", "步骤", "预期结果", "优先级", "类型", "标签"]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    return buf.getvalue().encode("utf-8-sig")


# ----------------------------------------------------------------------
# 转换函数测试
# ----------------------------------------------------------------------

class ConvertFunctionTestCase(TestCase):
    def test_convert_priority_p0_to_critical(self):
        self.assertEqual(convert_priority("P0"), "critical")
        self.assertEqual(convert_priority("P1"), "high")
        self.assertEqual(convert_priority("P2"), "medium")
        self.assertEqual(convert_priority("P3"), "low")

    def test_convert_priority_chinese(self):
        self.assertEqual(convert_priority("紧急"), "critical")
        self.assertEqual(convert_priority("高"), "high")
        self.assertEqual(convert_priority("中"), "medium")
        self.assertEqual(convert_priority("低"), "low")

    def test_convert_priority_default(self):
        self.assertEqual(convert_priority(None), "medium")
        self.assertEqual(convert_priority("未知"), "medium")

    def test_convert_test_type(self):
        self.assertEqual(convert_test_type("功能"), "functional")
        self.assertEqual(convert_test_type("接口"), "api")
        self.assertEqual(convert_test_type("UI"), "ui")
        self.assertEqual(convert_test_type("性能"), "performance")
        self.assertEqual(convert_test_type("安全"), "security")
        self.assertEqual(convert_test_type(None), "functional")

    def test_convert_status(self):
        self.assertEqual(convert_status("草稿"), "draft")
        self.assertEqual(convert_status("激活"), "active")
        self.assertEqual(convert_status("废弃"), "deprecated")
        self.assertEqual(convert_status(None), "draft")

    def test_convert_tags_comma(self):
        self.assertEqual(convert_tags("登录,注册,退出"), ["登录", "注册", "退出"])

    def test_convert_tags_chinese_comma(self):
        self.assertEqual(convert_tags("登录，注册"), ["登录", "注册"])

    def test_convert_tags_json_array(self):
        self.assertEqual(convert_tags('["冒烟", "回归"]'), ["冒烟", "回归"])

    def test_convert_tags_empty(self):
        self.assertEqual(convert_tags(None), [])
        self.assertEqual(convert_tags(""), [])

    def test_convert_tags_single(self):
        self.assertEqual(convert_tags("冒烟测试"), ["冒烟测试"])


# ----------------------------------------------------------------------
# Excel 解析测试
# ----------------------------------------------------------------------

class ExcelParseTestCase(TestCase):
    def test_parse_xlsx_basic(self):
        rows = [
            ["登录测试", "验证登录", "用户已注册", "输入账号密码\n点击登录", "登录成功", "P0", "功能", "登录,冒烟"],
            ["注册测试", "验证注册", "无", "填写表单提交", "注册成功", "P1", "功能", "注册"],
        ]
        content = make_xlsx(rows)
        importer = TestCaseExcelImporter(content, "xlsx")
        result = importer.parse()

        self.assertEqual(result.total, 2)
        self.assertEqual(len(result.preview), 2)
        self.assertEqual(len(result.errors), 0)

        case = result.preview[0]
        self.assertEqual(case["title"], "登录测试")
        self.assertEqual(case["priority"], "critical")
        self.assertEqual(case["test_type"], "functional")
        self.assertEqual(case["tags"], ["登录", "冒烟"])
        self.assertEqual(case["row"], 2)

    def test_parse_xlsx_empty_title_marked_invalid(self):
        rows = [
            ["", "描述", "", "步骤", "预期", "P0", "功能", ""],
            ["有标题", "描述", "", "步骤", "预期", "P1", "功能", ""],
        ]
        content = make_xlsx(rows)
        importer = TestCaseExcelImporter(content, "xlsx")
        result = importer.parse()

        self.assertEqual(result.total, 2)
        self.assertEqual(len(result.preview), 1)
        self.assertEqual(len(result.errors), 1)
        self.assertEqual(result.errors[0]["row"], 2)
        self.assertEqual(result.errors[0]["reason"], "标题为空")

    def test_parse_xlsx_custom_mapping(self):
        headers = ["用例名", "说明", "前提", "操作", "期望", "级别", "分类", "标记"]
        rows = [
            ["自定义映射", "描述", "前提条件", "步骤1", "预期结果", "高", "接口", "API"],
        ]
        content = make_xlsx(rows, headers=headers)
        importer = TestCaseExcelImporter(
            content,
            "xlsx",
            field_mapping={
                "用例名": "title",
                "说明": "description",
                "操作": "steps",
                "期望": "expected_result",
                "级别": "priority",
                "分类": "test_type",
            },
        )
        result = importer.parse()

        self.assertEqual(result.total, 1)
        self.assertEqual(result.preview[0]["title"], "自定义映射")
        self.assertEqual(result.preview[0]["priority"], "high")
        self.assertEqual(result.preview[0]["test_type"], "api")


# ----------------------------------------------------------------------
# CSV 解析测试
# ----------------------------------------------------------------------

class CsvParseTestCase(TestCase):
    def test_parse_csv_basic(self):
        rows = [
            ["CSV用例", "描述", "前置", "步骤", "预期结果", "P2", "UI", "回归"],
        ]
        content = make_csv(rows)
        importer = TestCaseExcelImporter(content, "csv")
        result = importer.parse()

        self.assertEqual(result.total, 1)
        self.assertEqual(result.preview[0]["title"], "CSV用例")
        self.assertEqual(result.preview[0]["priority"], "medium")
        self.assertEqual(result.preview[0]["test_type"], "ui")
        self.assertEqual(result.preview[0]["tags"], ["回归"])

    def test_parse_csv_gbk_encoding(self):
        """测试 GBK 编码的 CSV 文件"""
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["标题", "预期结果"])
        writer.writerow(["GBK用例", "预期成功"])
        content = buf.getvalue().encode("gbk")
        importer = TestCaseExcelImporter(content, "csv")
        result = importer.parse()

        self.assertEqual(result.total, 1)
        self.assertEqual(result.preview[0]["title"], "GBK用例")

    def test_parse_csv_empty_title(self):
        rows = [
            ["", "描述", "", "", "预期", "", "", ""],
        ]
        content = make_csv(rows)
        importer = TestCaseExcelImporter(content, "csv")
        result = importer.parse()

        self.assertEqual(result.total, 1)
        self.assertEqual(len(result.errors), 1)
        self.assertEqual(result.errors[0]["reason"], "标题为空")


# ----------------------------------------------------------------------
# 文件类型校验
# ----------------------------------------------------------------------

class FileTypeValidationTestCase(TestCase):
    def test_unsupported_file_type(self):
        with self.assertRaises(ValueError) as ctx:
            TestCaseExcelImporter(b"", "json")
        self.assertIn("不支持的文件类型", str(ctx.exception))

    def test_empty_excel(self):
        """空 Excel（仅表头）"""
        content = make_xlsx([])
        importer = TestCaseExcelImporter(content, "xlsx")
        result = importer.parse()
        self.assertEqual(result.total, 0)
        self.assertEqual(len(result.preview), 0)


# ----------------------------------------------------------------------
# save 方法 — 数据库写入测试
# ----------------------------------------------------------------------

class SaveToDatabaseTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="importer", password="secret123")
        self.project = Project.objects.create(
            name="导入测试项目",
            owner=self.user,
            description="T4 测试",
        )

    def test_save_add_mode(self):
        rows = [
            ["用例A", "描述A", "前置A", "步骤A", "预期A", "P0", "功能", "冒烟"],
            ["用例B", "描述B", "前置B", "步骤B", "预期B", "P1", "接口", "回归"],
        ]
        content = make_xlsx(rows)
        importer = TestCaseExcelImporter(content, "xlsx")
        result = importer.save(
            project=self.project, user=self.user, import_mode="add"
        )

        self.assertEqual(result.created, 2)
        self.assertEqual(result.skipped, 0)
        self.assertEqual(result.failed, 0)
        self.assertEqual(TestCaseModel.objects.filter(project=self.project).count(), 2)

        case_a = TestCaseModel.objects.get(title="用例A")
        self.assertEqual(case_a.priority, "critical")
        self.assertEqual(case_a.test_type, "functional")
        self.assertEqual(case_a.author, self.user)
        self.assertEqual(case_a.tags, ["冒烟"])

    def test_save_skip_existing(self):
        # 先创建一条
        TestCaseModel.objects.create(
            project=self.project,
            author=self.user,
            title="已存在用例",
            expected_result="",
            priority="medium",
        )
        rows = [
            ["已存在用例", "描述", "", "步骤", "预期", "P0", "功能", ""],
            ["新用例", "描述", "", "步骤", "预期", "P1", "功能", ""],
        ]
        content = make_xlsx(rows)
        importer = TestCaseExcelImporter(content, "xlsx")
        result = importer.save(
            project=self.project, user=self.user, import_mode="skip_existing"
        )

        self.assertEqual(result.created, 1)
        self.assertEqual(result.skipped, 1)
        self.assertEqual(TestCaseModel.objects.filter(project=self.project).count(), 2)

    def test_save_with_preview_data(self):
        """使用预览数据直接 save（不走 parse）"""
        data = [
            {
                "row": 2,
                "title": "预览导入用例",
                "description": "从预览数据导入",
                "preconditions": "",
                "steps": "执行步骤",
                "expected_result": "预期成功",
                "priority": "high",
                "test_type": "api",
                "status": "draft",
                "tags": ["预览", "API"],
            }
        ]
        importer = TestCaseExcelImporter(b"\xff", "csv")  # dummy，不会读取文件
        result = importer.save(
            project=self.project,
            user=self.user,
            import_mode="add",
            data=data,
        )

        self.assertEqual(result.created, 1)
        case = TestCaseModel.objects.get(title="预览导入用例")
        self.assertEqual(case.priority, "high")
        self.assertEqual(case.test_type, "api")
        self.assertEqual(case.tags, ["预览", "API"])

    def test_save_empty_title_in_data(self):
        """data 中标题为空时标记 failed"""
        data = [
            {"row": 2, "title": "", "expected_result": ""},
        ]
        importer = TestCaseExcelImporter(b"\xff", "csv")
        result = importer.save(
            project=self.project, user=self.user, import_mode="add", data=data
        )

        self.assertEqual(result.created, 0)
        self.assertEqual(result.failed, 1)
        self.assertEqual(len(result.errors), 1)
