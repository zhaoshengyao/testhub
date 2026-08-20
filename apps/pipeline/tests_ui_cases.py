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
            ids = _generate_ui_cases_from_snapshots(
                snaps, self.project, self.user, self.writer_model, usage_holder=holder,
            )

        self.assertEqual(len(ids), 1)
        # 验证落库
        ui_tc = UiTestCase.objects.get(id=ids[0])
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
