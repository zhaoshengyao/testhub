"""UI 用例生成 + SPA 导航提取 单元测试（无需真实浏览器）

覆盖：
- _parse_ui_cases_json / _ui_action_type / _ui_priority 纯函数
- _extract_nav_items 在 SPA 菜单树下的提取逻辑（用 FakePage 模拟，不启浏览器）
- _generate_ui_cases_from_snapshots（mock LLM，验证落库 + 不降级铁律）
"""

import asyncio
import json
from unittest.mock import AsyncMock, patch

from django.test import TestCase
from django.contrib.auth import get_user_model

User = get_user_model()


# ──────────────────────────────────────────────
# 纯函数测试
# ──────────────────────────────────────────────
class PureHelperTests(TestCase):
    def test_parse_ui_cases_json_plain(self):
        from apps.pipeline.services import _parse_ui_cases_json
        data = [{'name': 'x', 'steps': []}]
        self.assertEqual(_parse_ui_cases_json(json.dumps(data)), data)

    def test_parse_ui_cases_json_fenced(self):
        from apps.pipeline.services import _parse_ui_cases_json
        data = [{'name': 'x'}]
        txt = '```json\n' + json.dumps(data) + '\n```'
        self.assertEqual(_parse_ui_cases_json(txt), data)

    def test_parse_ui_cases_json_trailing_text(self):
        from apps.pipeline.services import _parse_ui_cases_json
        data = [{'name': 'x'}]
        txt = '好的，结果如下：' + json.dumps(data) + ' 以上为用例'
        self.assertEqual(_parse_ui_cases_json(txt), data)

    def test_parse_ui_cases_json_invalid(self):
        from apps.pipeline.services import _parse_ui_cases_json
        self.assertEqual(_parse_ui_cases_json('no json here'), [])
        self.assertEqual(_parse_ui_cases_json(''), [])
        self.assertEqual(_parse_ui_cases_json('[{"bad":'), [])

    def test_ui_action_type_mapping(self):
        from apps.pipeline.services import _ui_action_type
        self.assertEqual(_ui_action_type('click'), 'click')
        self.assertEqual(_ui_action_type('填写'), 'fill')
        self.assertEqual(_ui_action_type('断言'), 'assert')
        self.assertEqual(_ui_action_type('点击【系统】菜单'), 'click')
        self.assertEqual(_ui_action_type(None), 'click')
        self.assertEqual(_ui_action_type('unknown-thing'), 'click')

    def test_ui_priority_mapping(self):
        from apps.pipeline.services import _ui_priority
        self.assertEqual(_ui_priority('high'), 'high')
        self.assertEqual(_ui_priority('高'), 'high')
        self.assertEqual(_ui_priority('critical'), 'high')
        self.assertEqual(_ui_priority('低'), 'low')
        self.assertEqual(_ui_priority('中'), 'medium')
        self.assertEqual(_ui_priority(None), 'medium')

    def test_css_attr_selector_escaping(self):
        from apps.ui_automation.site_explorer import _css_attr_selector
        # 路由路径含斜杠，应被双引号包裹且不破坏选择器
        sel = _css_attr_selector('.el-menu-item', 'index', '/system/user')
        self.assertEqual(sel, '.el-menu-item[index="/system/user"]')

    def test_compute_element_locator_input_id_priority(self):
        from apps.ui_automation.site_explorer import _compute_element_locator
        strat, val, backs = _compute_element_locator(
            'input', '', 'username', 'uname', '请输入', '')
        self.assertEqual(strat, 'id')
        self.assertEqual(val, 'username')
        # 有 id 时仍带 name/placeholder 作为备份
        self.assertEqual(
            backs,
            [{'strategy': 'name', 'value': 'uname'},
             {'strategy': 'placeholder', 'value': '请输入'}],
        )

    def test_compute_element_locator_input_name_fallback(self):
        from apps.ui_automation.site_explorer import _compute_element_locator
        strat, val, backs = _compute_element_locator(
            'input', '', '', 'q', '搜索', '')
        self.assertEqual(strat, 'name')
        self.assertEqual(val, 'q')
        self.assertEqual(backs, [{'strategy': 'placeholder', 'value': '搜索'}])

    def test_compute_element_locator_input_placeholder_fallback(self):
        from apps.ui_automation.site_explorer import _compute_element_locator
        strat, val, backs = _compute_element_locator(
            'input', '', '', '', '搜索', '')
        self.assertEqual(strat, 'placeholder')
        self.assertEqual(val, '搜索')
        self.assertEqual(backs, [])

    def test_compute_element_locator_button_has_text(self):
        from apps.ui_automation.site_explorer import _compute_element_locator
        strat, val, backs = _compute_element_locator(
            'button', '新增', '', '', '', '')
        self.assertEqual(strat, 'css')
        self.assertEqual(val, 'button:has-text("新增")')
        self.assertEqual(backs, [{'strategy': 'text', 'value': '新增'}])

    def test_compute_element_locator_button_preserves_ep_spacing(self):
        """Element Plus 按钮 '登 录' 中间空格须原样保留（has-text 子串匹配）。"""
        from apps.ui_automation.site_explorer import _compute_element_locator
        strat, val, backs = _compute_element_locator(
            'button', '登 录', '', '', '', '')
        self.assertEqual(val, 'button:has-text("登 录")')

    def test_compute_element_locator_button_no_text(self):
        from apps.ui_automation.site_explorer import _compute_element_locator
        strat, val, backs = _compute_element_locator(
            'button', '', '', '', '', '')
        self.assertEqual(strat, 'css')
        self.assertEqual(val, 'button')
        self.assertEqual(backs, [])

    def test_compute_element_locator_link_href(self):
        from apps.ui_automation.site_explorer import _compute_element_locator
        strat, val, backs = _compute_element_locator(
            'link', '详情', '', '', '', '/user/1')
        self.assertEqual(strat, 'css')
        self.assertEqual(val, 'a[href="/user/1"]')
        self.assertEqual(backs, [{'strategy': 'text', 'value': '详情'}])

    def test_finalize_elements_assigns_index_and_locator(self):
        from apps.ui_automation.site_explorer import _finalize_elements
        raw = [{'tag': 'button', 'text': '新增', 'id': '', 'name': '',
                'placeholder': '', 'href': ''},
               {'tag': 'input', 'placeholder': '项目名', 'name': 'pn',
                'type': 'text', 'id': '', 'text': ''}]
        out = _finalize_elements(raw)
        self.assertEqual(out[0]['index'], 1)
        self.assertEqual(out[0]['locator']['strategy'], 'css')
        self.assertEqual(out[0]['locator']['value'], 'button:has-text("新增")')
        self.assertEqual(out[1]['index'], 2)
        self.assertEqual(out[1]['locator']['strategy'], 'name')
        self.assertEqual(out[1]['locator']['value'], 'pn')

    def test_iter_numbered_elements_covers_dialogs(self):
        """连续编号必须覆盖整页元素 + 对话框表单元素。"""
        from apps.pipeline.services import _iter_numbered_elements
        snap = {
            'elements': [
                {'tag': 'button', 'text': '新增', 'index': 1,
                 'locator': {'strategy': 'css', 'value': 'button:has-text("新增")'}},
            ],
            'dialogs': [{
                'name': '新增项目',
                'elements': [
                    {'tag': 'input', 'placeholder': '编号', 'index': 1,
                     'locator': {'strategy': 'placeholder', 'value': '编号'}},
                    {'tag': 'button', 'text': '保存', 'index': 2,
                     'locator': {'strategy': 'css', 'value': 'button:has-text("保存")'}},
                ],
            }],
        }
        seqs = list(_iter_numbered_elements(snap))
        self.assertEqual([s for s, _ in seqs], [1, 2, 3])
        self.assertEqual(seqs[0][1]['tag'], 'button')   # 新增（整页）
        self.assertEqual(seqs[1][1]['tag'], 'input')    # 编号（对话框）
        self.assertEqual(seqs[2][1]['tag'], 'button')   # 保存（对话框）

    def test_build_prompt_denoise_and_dialog_block(self):
        """去噪：重复『查看』只渲染一次并附说明；对话框字段单独成块且连续编号。"""
        from apps.pipeline.services import _build_ui_prompt_for_page
        snap = {
            'url': 'http://x/p', 'title': '项目',
            'elements': [
                {'tag': 'button', 'text': '新增项目', 'index': 1,
                 'locator': {'strategy': 'css', 'value': 'button:has-text("新增项目")'}},
                {'tag': 'button', 'text': '查看', 'index': 2,
                 'locator': {'strategy': 'css', 'value': 'button:has-text("查看")'}},
                {'tag': 'button', 'text': '查看', 'index': 3,
                 'locator': {'strategy': 'css', 'value': 'button:has-text("查看")'}},
                {'tag': 'button', 'text': '查看', 'index': 4,
                 'locator': {'strategy': 'css', 'value': 'button:has-text("查看")'}},
                {'tag': 'input', 'placeholder': '项目编号', 'name': 'code',
                 'type': 'text', 'index': 5,
                 'locator': {'strategy': 'name', 'value': 'code'}},
            ],
            'dialogs': [{
                'name': '新增项目',
                'elements': [
                    {'tag': 'input', 'placeholder': '请输入项目编号', 'name': 'pcode',
                     'type': 'text', 'index': 1,
                     'locator': {'strategy': 'placeholder', 'value': '请输入项目编号'}},
                    {'tag': 'input', 'placeholder': '请输入项目名称', 'name': 'pname',
                     'type': 'text', 'index': 2,
                     'locator': {'strategy': 'placeholder', 'value': '请输入项目名称'}},
                    {'tag': 'button', 'text': '保存', 'index': 3,
                     'locator': {'strategy': 'css', 'value': 'button:has-text("保存")'}},
                ],
            }],
        }
        text = _build_ui_prompt_for_page(snap)
        # 去噪：重复的『查看』按钮只渲染一条（无 "[3] 按钮：查看" / "[4] 按钮：查看"）
        self.assertNotIn('[3] 按钮：查看', text)
        self.assertNotIn('[4] 按钮：查看', text)
        self.assertIn('[2] 按钮：查看', text)
        self.assertIn('在列表中出现 3 次', text)  # 重复说明
        # 对话框区块
        self.assertIn('【对话框表单】', text)
        self.assertIn('点击『新增项目』按钮后弹窗', text)
        # 对话框字段连续编号（整页 5 个元素 → 对话框从 6 开始）
        self.assertIn('[6] 输入框：请输入项目编号', text)
        self.assertIn('[7] 输入框：请输入项目名称', text)
        self.assertIn('[8] 按钮：保存', text)


# ──────────────────────────────────────────────
# SPA 导航提取（FakePage，不启浏览器）
# ──────────────────────────────────────────────
class FakeEl:
    def __init__(self, text, href=None, index=None, cls=''):
        self._text = text
        self._href = href
        self._index = index
        self._cls = cls

    async def text_content(self):
        return self._text

    async def get_attribute(self, name):
        return {'href': self._href, 'index': self._index, 'class': self._cls}.get(name)

    async def is_visible(self):
        return True

    async def click(self, timeout=3000):
        return None


class FakePage:
    def __init__(self, elements_by_selector):
        self._map = elements_by_selector

    async def query_selector_all(self, sel):
        return self._map.get(sel, [])

    async def wait_for_timeout(self, ms):
        return None


class ExtractNavItemsTests(TestCase):
    def _run(self, elements_by_selector):
        page = FakePage(elements_by_selector)
        return asyncio.run(_extract_nav_items_wrapped(page))

    def test_extract_link_and_menu_item(self):
        from apps.ui_automation.site_explorer import _extract_nav_items

        page = FakePage({
            'a[href]': [FakeEl('首页', href='/index')],
            '.el-menu-item': [
                FakeEl('系统管理', index='/system'),
                FakeEl('用户列表', index='/system/user'),
            ],
            '.el-sub-menu__title': [],  # 无嵌套子菜单
        })
        items = asyncio.run(_extract_nav_items(page))
        by_text = {it['text']: it for it in items}
        self.assertIn('首页', by_text)
        self.assertEqual(by_text['首页']['href'], '/index')
        self.assertEqual(by_text['首页']['kind'], 'link')
        self.assertIn('系统管理', by_text)
        self.assertEqual(by_text['系统管理']['index'], '/system')
        self.assertEqual(by_text['系统管理']['kind'], 'menu-item')
        # 子菜单项：index 路由被拼进可重定位 selector
        self.assertIn('user', by_text['用户列表']['selector'])
        self.assertEqual(by_text['用户列表']['index'], '/system/user')
        # 子菜单标题不应出现
        self.assertNotIn('el-sub-menu__title', [it.get('kind') for it in items])

    def test_skip_dangerous_and_duplicates(self):
        from apps.ui_automation.site_explorer import _extract_nav_items
        page = FakePage({
            'a[href]': [
                FakeEl('删除', href='/delete'),
                FakeEl('系统管理', href='/system'),
                FakeEl('系统管理', href='/system2'),  # 重复文本
            ],
            '.el-menu-item': [],
            '.el-sub-menu__title': [],
        })
        items = asyncio.run(_extract_nav_items(page))
        texts = [it['text'] for it in items]
        self.assertNotIn('删除', texts)          # 危险词跳过
        self.assertEqual(texts.count('系统管理'), 1)  # 去重


# ──────────────────────────────────────────────
# UI 用例生成（mock LLM）
# ──────────────────────────────────────────────
class GenerateUiCasesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='ui_gen', password='pass')
        from apps.projects.models import Project
        self.project = Project.objects.create(name='UI生成项目', owner=self.user)
        self.writer_model = type('M', (), {'model_name': 'test-writer'})()

    def _fake_llm(self, cases):
        return {
            'choices': [{'message': {'content': json.dumps(cases, ensure_ascii=False)}}],
            'usage': {'prompt_tokens': 10, 'completion_tokens': 20, 'total_tokens': 30},
        }

    def test_generate_creates_cases_and_steps(self):
        from apps.pipeline.services import _generate_ui_cases_from_snapshots
        from apps.ui_automation.models import TestCase as UiTestCase, TestCaseStep

        snaps = [{
            'url': 'http://x/system/user', 'title': '用户管理',
            'elements': [
                {'tag': 'button', 'text': '新增'},
                {'tag': 'input', 'placeholder': '搜索', 'name': 'q', 'type': 'text'},
            ],
        }]
        cases = [{
            'name': '新增用户流程', 'priority': 'high', 'description': '描述',
            'steps': [
                {'action_type': '填写', 'description': '在搜索框输入', 'input_value': '张三'},
                {'action_type': 'click', 'description': '点击【新增】按钮'},
                {'action_type': '断言', 'description': '出现成功提示',
                 'assert_type': 'textContains', 'assert_value': '成功'},
            ],
        }]
        holder = {'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0}
        with patch(
            'apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
            new=AsyncMock(return_value=self._fake_llm(cases)),
        ):
            ui_ids, elem_ids = _generate_ui_cases_from_snapshots(
                snaps, self.project, self.user, self.writer_model, usage_holder=holder,
            )

        self.assertEqual(len(ui_ids), 1)
        self.assertEqual(elem_ids, [])  # 该用例未用 element_ref，不应创建元素
        # 验证落库
        ui_tc = UiTestCase.objects.get(id=ui_ids[0])
        self.assertEqual(ui_tc.name, '新增用户流程')
        self.assertEqual(ui_tc.priority, 'high')
        self.assertEqual(ui_tc.project_id, self.project.id)
        steps = list(ui_tc.steps.order_by('step_number'))
        self.assertEqual(len(steps), 3)
        self.assertEqual(steps[0].action_type, 'fill')  # 中文映射
        self.assertEqual(steps[0].input_value, '张三')
        self.assertEqual(steps[1].action_type, 'click')
        self.assertEqual(steps[2].action_type, 'assert')
        self.assertEqual(steps[2].assert_type, 'textContains')
        self.assertEqual(steps[2].assert_value, '成功')
        # token 用量已累加
        self.assertEqual(holder['total_tokens'], 30)

    def test_generate_binds_element_via_element_ref(self):
        """LLM 返回 element_ref 时，应创建 Element 并绑定到步骤（解决无锚点用例）。"""
        from apps.pipeline.services import _generate_ui_cases_from_snapshots
        from apps.ui_automation.models import (
            Element, LocatorStrategy, TestCase as UiTestCase, TestCaseStep,
        )

        snaps = [{
            'url': 'http://x/system/user', 'title': '用户管理',
            'elements': [
                {'tag': 'input', 'placeholder': '搜索', 'name': 'q', 'type': 'text',
                 'index': 1,
                 'locator': {'strategy': 'name', 'value': 'q',
                             'backups': [{'strategy': 'placeholder', 'value': '搜索'}]}},
                {'tag': 'button', 'text': '新增', 'index': 2,
                 'locator': {'strategy': 'css', 'value': 'button:has-text("新增")',
                             'backups': [{'strategy': 'text', 'value': '新增'}]}},
            ],
        }]
        cases = [{
            'name': '搜索并新增', 'priority': 'medium', 'description': '描述',
            'steps': [
                {'action_type': 'fill', 'element_ref': 1, 'input_value': '张三',
                 'description': '填写搜索框'},
                {'action_type': 'click', 'element_ref': 2, 'description': '点击新增'},
                {'action_type': 'assert', 'description': '成功',
                 'assert_type': 'textContains', 'assert_value': '成功'},
            ],
        }]
        with patch(
            'apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
            new=AsyncMock(return_value=self._fake_llm(cases)),
        ):
            ui_ids, elem_ids = _generate_ui_cases_from_snapshots(
                snaps, self.project, self.user, self.writer_model,
            )

        self.assertEqual(len(ui_ids), 1)
        self.assertEqual(len(elem_ids), 2)  # 两个带 ref 的步骤各绑定一个元素

        ui_tc = UiTestCase.objects.get(id=ui_ids[0])
        steps = list(ui_tc.steps.order_by('step_number'))
        # 步骤 1（fill）→ 绑定 name=q 元素
        self.assertIsNotNone(steps[0].element)
        self.assertEqual(steps[0].element.locator_value, 'q')
        self.assertEqual(steps[0].element.locator_strategy.name, 'name')
        self.assertEqual(
            steps[0].element.backup_locators,
            [{'strategy': 'placeholder', 'value': '搜索'}],
        )
        # 步骤 2（click）→ 绑定 css has-text 元素
        self.assertIsNotNone(steps[1].element)
        self.assertEqual(steps[1].element.locator_strategy.name, 'css')
        self.assertEqual(steps[1].element.locator_value, 'button:has-text("新增")')
        # 步骤 3（assert）→ 不绑定元素
        self.assertIsNone(steps[2].element)

        # 元素库仅 2 个，且按 (project, page, name) 去重
        self.assertEqual(Element.objects.count(), 2)
        # LocatorStrategy 按需创建
        self.assertTrue(LocatorStrategy.objects.filter(name='css').exists())
        self.assertTrue(LocatorStrategy.objects.filter(name='name').exists())

    def test_generate_binds_element_reuses_on_rerun(self):
        """重跑同一快照应复用 Element（get_or_create），不重复建库。"""
        from apps.pipeline.services import _generate_ui_cases_from_snapshots
        from apps.ui_automation.models import Element

        snaps = [{
            'url': 'http://x/p', 'title': 't',
            'elements': [
                {'tag': 'button', 'text': '查询', 'index': 1,
                 'locator': {'strategy': 'css', 'value': 'button:has-text("查询")',
                             'backups': [{'strategy': 'text', 'value': '查询'}]}},
            ],
        }]
        cases = [{
            'name': '查询', 'steps': [
                {'action_type': 'click', 'element_ref': 1, 'description': '点击查询'},
            ],
        }]
        for _ in range(2):
            with patch(
                'apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
                new=AsyncMock(return_value=self._fake_llm(cases)),
            ):
                _generate_ui_cases_from_snapshots(
                    snaps, self.project, self.user, self.writer_model,
                )
        self.assertEqual(Element.objects.count(), 1)

    def test_generate_binds_dialog_elements_full_crud(self):
        """完整 CRUD 流：点击新增→填对话框字段→保存，对话框元素也要绑上 Element。"""
        from apps.pipeline.services import _generate_ui_cases_from_snapshots
        from apps.ui_automation.models import (
            Element, TestCase as UiTestCase, TestCaseStep,
        )

        snaps = [{
            'url': 'http://x/p', 'title': '项目',
            'elements': [
                {'tag': 'button', 'text': '新增项目', 'index': 1,
                 'locator': {'strategy': 'css', 'value': 'button:has-text("新增项目")'}},
            ],
            'dialogs': [{
                'name': '新增项目',
                'elements': [
                    {'tag': 'input', 'placeholder': '请输入项目编号', 'name': 'pcode',
                     'type': 'text', 'index': 1,
                     'locator': {'strategy': 'placeholder', 'value': '请输入项目编号'}},
                    {'tag': 'input', 'placeholder': '请输入项目名称', 'name': 'pname',
                     'type': 'text', 'index': 2,
                     'locator': {'strategy': 'placeholder', 'value': '请输入项目名称'}},
                    {'tag': 'button', 'text': '保存', 'index': 3,
                     'locator': {'strategy': 'css', 'value': 'button:has-text("保存")'}},
                ],
            }],
        }]
        # 完整流：ref 1=新增按钮(整页)，2/3=对话框输入框，4=对话框保存按钮
        cases = [{
            'name': '新增项目完整流', 'priority': 'high',
            'steps': [
                {'action_type': 'click', 'element_ref': 1, 'description': '点击新增项目'},
                {'action_type': 'waitFor', 'description': '等待弹窗'},
                {'action_type': 'fill', 'element_ref': 2, 'input_value': 'AUTO001',
                 'description': '填项目编号'},
                {'action_type': 'fill', 'element_ref': 3, 'input_value': '自动化测试项目',
                 'description': '填项目名称'},
                {'action_type': 'click', 'element_ref': 4, 'description': '点击保存'},
                {'action_type': 'waitFor', 'description': '等待提交'},
                {'action_type': 'assert', 'assert_type': 'textContains',
                 'assert_value': '成功', 'description': '断言成功'},
            ],
        }]
        with patch(
            'apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
            new=AsyncMock(return_value=self._fake_llm(cases)),
        ):
            ui_ids, elem_ids = _generate_ui_cases_from_snapshots(
                snaps, self.project, self.user, self.writer_model,
            )

        self.assertEqual(len(ui_ids), 1)
        self.assertEqual(len(elem_ids), 4)  # 新增按钮 + 2 输入框 + 保存按钮

        tc = UiTestCase.objects.get(id=ui_ids[0])
        steps = list(tc.steps.order_by('step_number'))
        # 步骤绑定到正确元素（含对话框字段）
        self.assertEqual(steps[0].element.locator_value, 'button:has-text("新增项目")')
        self.assertEqual(steps[2].element.locator_value, '请输入项目编号')  # 对话框字段
        self.assertEqual(steps[3].element.locator_value, '请输入项目名称')  # 对话框字段
        self.assertEqual(steps[4].element.locator_value, 'button:has-text("保存")')  # 对话框按钮
        # waitFor / assert 不绑元素
        self.assertIsNone(steps[5].element)
        self.assertIsNone(steps[6].element)
        # 元素库共 4 个（整页 1 + 对话框 3）
        self.assertEqual(Element.objects.count(), 4)

    def test_empty_snapshots_raises(self):
        from apps.pipeline.services import _generate_ui_cases_from_snapshots
        with self.assertRaises(RuntimeError):
            _generate_ui_cases_from_snapshots(
                [], self.project, self.user, self.writer_model,
            )

    def test_zero_parsed_cases_raises(self):
        from apps.pipeline.services import _generate_ui_cases_from_snapshots
        snaps = [{'url': 'http://x', 'title': 't', 'elements': []}]
        with patch(
            'apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
            new=AsyncMock(return_value=self._fake_llm([])),  # 模型返回空数组
        ):
            with self.assertRaises(RuntimeError):
                _generate_ui_cases_from_snapshots(
                    snaps, self.project, self.user, self.writer_model,
                )

    def test_empty_output_error_points_to_snapshot_not_model(self):
        """模型 200 但输出 []：报错须指向快照质量，不得甩锅 writer 配置。"""
        from apps.pipeline.services import _generate_ui_cases_from_snapshots
        snaps = [{
            'url': 'http://x/index', 'title': '首页',
            'elements': [{
                'tag': 'button', 'text': '新增', 'index': 1,
                'locator': {'strategy': 'css', 'value': 'button:has-text("新增")',
                            'backups': []},
            }],
        }]
        with patch(
            'apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
            new=AsyncMock(return_value=self._fake_llm([])),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                _generate_ui_cases_from_snapshots(
                    snaps, self.project, self.user, self.writer_model,
                )
        msg = str(ctx.exception)
        self.assertIn('调用成功', msg)
        self.assertIn('返回 0 条用例', msg)
        self.assertIn('page_snapshots', msg)
        self.assertNotIn('检查 writer 模型可用性/配置', msg)

    def test_all_calls_failed_error_keeps_model_diagnosis(self):
        """所有页面调用均抛异常：仍应提示检查 writer 模型，并带根因。"""
        from apps.pipeline.services import _generate_ui_cases_from_snapshots
        snaps = [{
            'url': 'http://x/index', 'title': '首页',
            'elements': [{
                'tag': 'button', 'text': '新增', 'index': 1,
                'locator': {'strategy': 'css', 'value': 'button:has-text("新增")',
                            'backups': []},
            }],
        }]
        with patch(
            'apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
            new=AsyncMock(side_effect=Exception('连接超时')),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                _generate_ui_cases_from_snapshots(
                    snaps, self.project, self.user, self.writer_model,
                )
        msg = str(ctx.exception)
        self.assertIn('调用均失败', msg)
        self.assertIn('连接超时', msg)
        self.assertIn('检查 writer 模型可用性/配置', msg)

    def test_rate_limited_page_logged_to_run(self):
        """某页因智谱限流(429)跳过时，应在 run.stage_logs 留下可排查提示。"""
        from unittest.mock import MagicMock
        from apps.pipeline.services import _generate_ui_cases_from_snapshots
        snap = {
            'url': 'http://x/project', 'title': 't',
            'elements': [{
                'tag': 'button', 'text': '新增项目', 'index': 1,
                'locator': {'strategy': 'css',
                            'value': 'button:has-text("新增项目")', 'backups': []},
            }],
            'dialogs': [],
        }
        run = MagicMock()
        run.stage_logs = []
        run.artifacts = {}
        with patch(
            'apps.requirement_analysis.models.AIModelService.call_openai_compatible_api',
            new=AsyncMock(side_effect=Exception(
                '智谱 API返回错误 429: 您的账户已达到速率限制')),
        ):
            # 全部失败会抛 RuntimeError，但限流提示应在抛错前已写入 stage_logs
            with self.assertRaises(RuntimeError):
                _generate_ui_cases_from_snapshots(
                    [snap], self.project, self.user, self.writer_model, run=run,
                )
        self.assertTrue(
            any('限流' in str(m.get('msg', '')) for m in run.stage_logs),
            '限流跳过的页面应在 stage_logs 留下提示，便于用户排查',
        )


# ──────────────────────────────────────────────
# 重跑清理：clear_pipeline_artifacts 清理自动采集的元素
# ──────────────────────────────────────────────
class ClearPipelineArtifactsElementTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='clear_el', password='pass')
        from apps.projects.models import Project
        self.project = Project.objects.create(name='清理项目', owner=self.user)
        from apps.ui_automation.models import LocatorStrategy
        self.ls = LocatorStrategy.objects.create(name='css')

    def _make_element(self, label):
        from apps.ui_automation.models import Element
        return Element.objects.create(
            project=self.project, page='http://x/p', name=label,
            element_type='BUTTON', locator_strategy=self.ls,
            locator_value='button', created_by=self.user,
        )

    def _make_case_with_step(self, element):
        from apps.ui_automation.models import (
            TestCase as UiTestCase, TestCaseStep as UiTestCaseStep,
        )
        tc = UiTestCase.objects.create(
            name='用例', description='d', project=self.project,
            status='draft', priority='medium', created_by=self.user,
        )
        UiTestCaseStep.objects.create(
            test_case=tc, step_number=1, action_type='click', element=element,
        )
        return tc

    def test_clear_removes_only_artifact_recorded_elements(self):
        """严格按 artifacts 记录的 ID 删元素（用户铁律：不捞现存记录再决定删什么）。

        元素由 _ensure_element 按 (project, page, name) get_or_create，删除后可自动重建。
        """
        from apps.pipeline.services import clear_pipeline_artifacts
        from apps.ui_automation.models import Element, TestCase as UiTestCase

        el_a = self._make_element('A')
        el_b = self._make_element('B')
        el_c = self._make_element('C')  # 不在 artifacts 中 → 绝不能删
        tc_x = self._make_case_with_step(el_a)
        tc_y = self._make_case_with_step(el_b)

        artifacts = {
            'ui_case_ids': [tc_x.id],
            'ui_element_ids': [el_a.id, el_b.id],
        }
        clear_pipeline_artifacts(artifacts)

        # 只删 artifacts 记录的 ID；未记录的 el_c 保留
        self.assertFalse(Element.objects.filter(id=el_a.id).exists())
        self.assertFalse(Element.objects.filter(id=el_b.id).exists())
        self.assertTrue(Element.objects.filter(id=el_c.id).exists())
        self.assertFalse(UiTestCase.objects.filter(id=tc_x.id).exists())
        self.assertTrue(UiTestCase.objects.filter(id=tc_y.id).exists())

    def test_clear_no_element_ids_keeps_elements(self):
        from apps.pipeline.services import clear_pipeline_artifacts
        from apps.ui_automation.models import Element

        el = self._make_element('C')
        clear_pipeline_artifacts({'ui_case_ids': [], 'ui_element_ids': []})
        self.assertTrue(Element.objects.filter(id=el.id).exists())
