# -*- coding: utf-8 -*-
"""
RequirementAnalysis 解析与重构工具测试：测试用例内容的解析、格式转换、重构和优先级映射。
"""
from django.test import TestCase
from apps.requirement_analysis.views import TestCaseGenerationTaskViewSet
from apps.requirement_analysis.case_parser import map_priority


class TestCaseParseTableFormatTest(TestCase):
    """表格格式解析测试"""

    def setUp(self):
        self.viewset = TestCaseGenerationTaskViewSet()

    def test_parse_empty_content(self):
        result = self.viewset._parse_test_cases_content('')
        self.assertEqual(result, [])

    def test_parse_none_content(self):
        result = self.viewset._parse_test_cases_content(None)
        self.assertEqual(result, [])

    def test_parse_simple_table(self):
        content = """| 用例ID | 测试目标 | 前置条件 | 预期结果 | 优先级 |
|--------|--------|--------|--------|--------|
| TC-001 | 登录测试 | 用户已注册 | 登录成功 | P1 |
| TC-002 | 退出测试 | 用户已登录 | 退出成功 | P2 |"""
        result = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]['caseId'], 'TC-001')
        self.assertEqual(result[0]['scenario'], '登录测试')
        self.assertEqual(result[0]['precondition'], '用户已注册')
        self.assertEqual(result[0]['expected'], '登录成功')
        self.assertEqual(result[0]['priority'], 'P1')

    def test_parse_table_with_steps(self):
        content = """| 用例ID | 测试目标 | 前置条件 | 测试步骤 | 预期结果 | 优先级 |
|--------|--------|--------|--------|--------|--------|
| TC-001 | 登录 | 用户存在 | 1.打开页面 2.输入信息 | 登录成功 | P1 |"""
        result = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['steps'], '1.打开页面 2.输入信息')

    def test_parse_table_skip_separator_row(self):
        content = """| 用例ID | 测试目标 |
|--------|--------|
| TC-001 | Test 1 |"""
        result = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(result), 1)

    def test_parse_table_with_escaped_pipe(self):
        content = r"""| 用例ID | 测试目标 |
|--------|--------|
| TC-001 | 测试\|管道符 |"""
        result = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(result), 1)
        self.assertIn('|', result[0]['scenario'])

    def test_parse_table_with_html_pipe(self):
        content = """| 用例ID | 测试目标 |
|--------|--------|
| TC-001 | 测试&#124;管道 |"""
        result = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(result), 1)
        self.assertIn('|', result[0]['scenario'])

    def test_parse_insufficient_rows(self):
        """少于2行的表格返回空"""
        content = """| 用例ID | 测试目标 |"""
        result = self.viewset._parse_test_cases_content(content)
        self.assertEqual(result, [])

    def test_skip_short_rows(self):
        content = """| 用例ID | 测试目标 | 前置条件 |
|--------|--------|--------|
| TC-001 | Test |"""
        result = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(result), 0)  # row shorter than headers

    def test_parse_with_bold_markdown(self):
        content = """| 用例ID | 测试目标 | 预期结果 |
|--------|--------|--------|
| TC-001 | **登录测试** | 登录**成功** |"""
        result = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(result), 1)
        # bold markers should be stripped
        self.assertNotIn('**', result[0]['scenario'])
        self.assertEqual(result[0]['scenario'], '登录测试')

    def test_parse_table_chinese_headers(self):
        content = """| 编号 | 场景 | 前置条件 | 步骤 | 预期 | 优先级 |
|------|------|--------|------|------|------|
| 001 | 支付测试 | 余额充足 | 1.选择商品 2.支付 | 支付成功 | 高 |"""
        result = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['caseId'], '001')
        self.assertEqual(result[0]['scenario'], '支付测试')
        self.assertEqual(result[0]['precondition'], '余额充足')
        self.assertEqual(result[0]['steps'], '1.选择商品 2.支付')
        self.assertEqual(result[0]['expected'], '支付成功')

    def test_parse_table_english_headers(self):
        content = """| ID | Title | Precondition | Steps | Expected | Priority |
|----|-------|-------------|-------|----------|----------|
| TC-01 | Search Test | Search box visible | 1. Type query | Results shown | high |"""
        result = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['caseId'], 'TC-01')
        self.assertEqual(result[0]['scenario'], 'Search Test')


class TestCaseParseTextFormatTest(TestCase):
    """文本格式解析测试"""

    def setUp(self):
        self.viewset = TestCaseGenerationTaskViewSet()

    def test_parse_numbered_cases(self):
        content = """1. 登录功能测试
前置条件: 用户已注册
测试步骤: 1.打开登录页 2.输入账号密码 3.点击登录
预期结果: 登录成功
优先级: P1

2. 退出功能测试
前置条件: 用户已登录
测试步骤: 1.点击退出按钮
预期结果: 退出成功
优先级: P2"""
        result = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]['scenario'], '登录功能测试')
        self.assertEqual(result[0]['precondition'], '用户已注册')
        self.assertEqual(result[0]['steps'], '1.打开登录页 2.输入账号密码 3.点击登录')
        self.assertEqual(result[0]['expected'], '登录成功')
        self.assertEqual(result[0]['priority'], 'P1')

    def test_parse_chinese_numbered_cases(self):
        content = """一、用户注册测试
前置条件: 未注册
测试步骤: 填写表单

二、数据导出测试
前置条件: 有数据
预期结果: 下载成功"""
        result = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]['scenario'], '一、用户注册测试')
        self.assertEqual(result[1]['scenario'], '二、数据导出测试')

    def test_parse_dot_numbered_cases(self):
        content = """1.测试A
前置条件: 条件A

2)测试B
前置条件: 条件B

3、测试C
预期结果: 结果C"""
        result = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(result), 3)
        self.assertEqual(result[0]['scenario'], '测试A')

    def test_parse_test_case_labeled(self):
        content = """测试用例: 用户管理
前置条件: 管理员登录
测试步骤: 进入管理页面
预期结果: 正常显示"""
        result = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['scenario'], '用户管理')

    def test_parse_colon_separators(self):
        content = """1. 测试冒号
前置条件：冒号全角
测试步骤：步骤1
预期结果: 半角冒号"""
        result = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['precondition'], '冒号全角')
        self.assertEqual(result[0]['steps'], '步骤1')
        self.assertEqual(result[0]['expected'], '半角冒号')

    def test_parse_with_prefix_no_separator(self):
        """没有分隔符的前缀：直接移除前缀"""
        content = """1. 测试A
前置条件直接写内容
测试步骤无分隔符
预期结果这样也行"""
        result = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(result), 1)
        # 没有分隔符时，extract_field_value 移除前缀并返回剩余部分
        self.assertEqual(result[0]['precondition'], '直接写内容')
        self.assertEqual(result[0]['steps'], '无分隔符')


class TestCaseReconstructTest(TestCase):
    """重构测试（parse → reconstruct 往返）"""

    def setUp(self):
        self.viewset = TestCaseGenerationTaskViewSet()

    def test_table_roundtrip(self):
        content = """| 用例ID | 测试目标 | 前置条件 | 预期结果 | 优先级 |
|--------|--------|--------|--------|--------|
| TC-001 | 登录 | 用户存在 | 成功登录 | P1 |
| TC-002 | 退出 | 已登录 | 成功退出 | P2 |"""
        parsed = self.viewset._parse_test_cases_content(content)
        reconstructed = self.viewset._reconstruct_test_cases_content(parsed)
        self.assertIn('TC-001', reconstructed)
        self.assertIn('TC-002', reconstructed)
        self.assertIn('登录', reconstructed)
        self.assertNotIn('**', reconstructed)  # 确保不含有markdown加粗标记

    def test_table_roundtrip_single_case(self):
        content = """| 用例ID | 测试目标 | 预期结果 |
|--------|--------|--------|
| TC-SOLO | 单个测试 | 结果 |"""
        parsed = self.viewset._parse_test_cases_content(content)
        reconstructed = self.viewset._reconstruct_test_cases_content(parsed)
        self.assertIn('TC-SOLO', reconstructed)

    def test_text_roundtrip(self):
        content = """1. 登录功能
前置条件: 用户存在
测试步骤: 输入凭据
预期结果: 登录成功

2. 注册功能
前置条件: 新用户
测试步骤: 填写表单
预期结果: 注册成功"""
        parsed = self.viewset._parse_test_cases_content(content)
        reconstructed = self.viewset._reconstruct_test_cases_content(parsed)
        self.assertIn('登录功能', reconstructed)
        self.assertIn('注册功能', reconstructed)

    def test_reconstruct_empty(self):
        result = self.viewset._reconstruct_test_cases_content([])
        self.assertEqual(result, '')

    def test_reconstruct_preserves_priority(self):
        parsed = [
            {'scenario': 'Test A', 'precondition': 'P', 'steps': 'S', 'expected': 'E', 'priority': 'P0'},
            {'scenario': 'Test B', 'precondition': 'P', 'steps': 'S', 'expected': 'E', 'priority': 'P3'},
        ]
        reconstructed = self.viewset._reconstruct_test_cases_content(parsed)
        self.assertIn('P0', reconstructed)
        self.assertIn('P3', reconstructed)

    def test_roundtrip_empty_case_skipped(self):
        content = """| 用例ID | 测试目标 |
|--------|--------|
| | |"""
        parsed = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(parsed), 0)


class MapPriorityTest(TestCase):
    """优先级映射测试（映射逻辑位于 case_parser.map_priority，视图直接调用该模块级函数）"""

    def test_map_chinese_priority(self):
        self.assertEqual(map_priority('最高'), 'critical')
        self.assertEqual(map_priority('高'), 'high')
        self.assertEqual(map_priority('中'), 'medium')
        self.assertEqual(map_priority('低'), 'low')

    def test_map_p_priority(self):
        self.assertEqual(map_priority('P0'), 'critical')
        self.assertEqual(map_priority('P1'), 'high')
        self.assertEqual(map_priority('P2'), 'medium')
        self.assertEqual(map_priority('P3'), 'low')

    def test_map_unknown_priority(self):
        self.assertEqual(map_priority('unknown'), 'medium')
        self.assertEqual(map_priority(''), 'medium')


class ExtractFieldValueTest(TestCase):
    """字段值提取测试"""

    def setUp(self):
        self.viewset = TestCaseGenerationTaskViewSet()

    def test_extract_with_colon(self):
        self.assertEqual(self.viewset._extract_field_value('前置条件: 用户已登录'), '用户已登录')

    def test_extract_with_chinese_colon(self):
        self.assertEqual(self.viewset._extract_field_value('前置条件：用户已登录'), '用户已登录')

    def test_extract_with_bracket(self):
        self.assertEqual(self.viewset._extract_field_value('前置条件】用户已登录'), '用户已登录')

    def test_extract_no_separator(self):
        self.assertEqual(self.viewset._extract_field_value('前置条件用户已登录'), '用户已登录')

    def test_extract_no_prefix(self):
        self.assertEqual(self.viewset._extract_field_value('直接内容'), '直接内容')

    def test_extract_multiple_colons(self):
        self.assertEqual(self.viewset._extract_field_value('步骤: 打开URL: http://example.com'), '打开URL: http://example.com')


class ReconstructTableFormatTest(TestCase):
    """表格格式重构详细测试"""

    def setUp(self):
        self.viewset = TestCaseGenerationTaskViewSet()

    def test_reconstruct_with_steps_uses_8_columns(self):
        test_cases = [{
            'caseId': 'TC-001', 'scenario': 'Login', 'precondition': 'User exists',
            'steps': '1. Open\n2. Login', 'expected': 'Success', 'priority': 'P1'
        }]
        result = self.viewset._reconstruct_table_format(test_cases)
        # with steps → 8 column headers
        self.assertIn('测试步骤', result)
        self.assertIn('1. Open<br>2. Login', result)

    def test_reconstruct_without_steps_uses_7_columns(self):
        test_cases = [{
            'caseId': 'TC-001', 'scenario': 'Login', 'precondition': 'User exists',
            'steps': '', 'expected': 'Success', 'priority': 'P1'
        }]
        result = self.viewset._reconstruct_table_format(test_cases)
        self.assertIn('测试目标', result)

    def test_newlines_converted_to_br(self):
        test_cases = [{
            'caseId': 'TC-001', 'scenario': 'Multi\nline', 'precondition': 'Line1\nLine2',
            'steps': 'Step1\nStep2', 'expected': 'Exp1\nExp2', 'priority': 'P1'
        }]
        result = self.viewset._reconstruct_table_format(test_cases)
        # Newlines in cell data should be converted to <br>
        self.assertIn('<br>', result)
        self.assertIn('Line1<br>Line2', result)
        self.assertIn('Step1<br>Step2', result)
        self.assertIn('Exp1<br>Exp2', result)
        # Machine-original newlines within data cells should be gone
        self.assertNotIn('Line1\nLine2', result)
        self.assertNotIn('Step1\nStep2', result)

    def test_reconstruct_text_not_mistaken_for_table(self):
        test_cases = [{
            'scenario': 'My Test', 'precondition': 'P',
            'steps': 'S', 'expected': 'E', 'priority': 'P1'
        }]
        result = self.viewset._reconstruct_text_format(test_cases)
        self.assertNotIn('|', result)
        self.assertIn('My Test', result)


class DesignMethodParseTest(TestCase):
    """2026-12-16 第 9 列「设计方法」解析（表格 + 文本两种格式）。"""

    def setUp(self):
        self.viewset = TestCaseGenerationTaskViewSet()

    def test_parse_table_with_design_method_column(self):
        content = (
            "| 用例ID | 测试目标 | 前置条件 | 测试步骤 | 预期结果 | 优先级 | 测试类型 | 测试数据 | 设计方法 |\n"
            "|--------|--------|--------|--------|--------|--------|--------|--------|--------|\n"
            "| TC-001 | 新增合同正向 | 已登录 | 打开新增页 | 保存成功 | P0 | 功能 | AUTO_01 | 场景法 |\n"
            "| TC-002 | 合同名超长 | 已登录 | 输入31字 | 拦截 | P1 | 功能 | 31字串 | 边界值 |\n"
        )
        parsed = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]['design_method'], '场景法')
        self.assertEqual(parsed[1]['design_method'], '边界值')

    def test_parse_table_without_design_method_column(self):
        content = (
            "| 用例ID | 测试目标 | 前置条件 | 测试步骤 | 预期结果 | 优先级 |\n"
            "|--------|--------|--------|--------|--------|--------|\n"
            "| TC-001 | 登录成功 | 已注册 | 输入凭据 | 进入首页 | P0 |\n"
        )
        parsed = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(parsed), 1)
        self.assertNotIn('design_method', parsed[0])

    def test_parse_text_with_design_method_line(self):
        content = (
            "1. 登录功能\n"
            "前置条件: 用户存在\n"
            "测试步骤: 输入凭据\n"
            "预期结果: 登录成功\n"
            "设计方法: 等价类\n"
        )
        parsed = self.viewset._parse_test_cases_content(content)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]['design_method'], '等价类')
