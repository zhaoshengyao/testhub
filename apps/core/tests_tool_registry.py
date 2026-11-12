"""
S0 共享基建 `apps/core/tool_registry.py` 的单元测试。

约束：不联网、不起服务、不真跑外部工具（版本探测一律 probe=False）。
"""

import os
import sys
import unittest
from unittest import mock

from django.test import SimpleTestCase, override_settings

from apps.core.tool_registry import (
    TOOL_SPECS,
    ToolInfo,
    available_tools,
    build_command,
    missing_required,
    resolve,
    resolve_all,
)


class ResolveTests(SimpleTestCase):
    """三级解析：settings 显式路径 → which() → python -m <module>。"""

    def test_unknown_tool(self):
        info = resolve('definitely_not_a_tool', probe=False)
        self.assertFalse(info.available)
        self.assertIn('未登记', info.error)

    @override_settings(EXTERNAL_TOOL_PATHS={'semgrep': sys.executable})
    def test_settings_path_wins(self):
        """显式配置的路径优先级最高。"""
        info = resolve('semgrep', probe=False)
        self.assertEqual(info.resolved_by, 'settings-path')
        self.assertTrue(info.exists)
        self.assertEqual(info.path, sys.executable)
        self.assertEqual(info.kind, 'system-cmd')

    @override_settings(EXTERNAL_TOOL_PATHS={'semgrep': r'D:\not\exists\semgrep.exe'})
    def test_settings_path_missing_reports_error(self):
        info = resolve('semgrep', probe=False)
        self.assertFalse(info.exists)
        self.assertIn('不存在', info.error)

    @override_settings(EXTERNAL_TOOL_PATHS={'bandit': ''})
    def test_fallback_to_python_dash_m(self):
        """PATH 上找不到 console script 时，必须回退到 `python -m <module>`。

        这是 Windows 上的关键路径 —— venv/Scripts 常常不在子进程 PATH 里。
        """
        with mock.patch('apps.core.tool_registry.shutil.which', return_value=None), \
             mock.patch('apps.core.tool_registry._module_importable', return_value=True):
            info = resolve('bandit', probe=False)
        self.assertEqual(info.resolved_by, 'python -m')
        self.assertTrue(info.available)
        self.assertEqual(info.kind, 'venv-script')

    @override_settings(EXTERNAL_TOOL_PATHS={'bandit': ''})
    def test_nonexistent_module_reports_unavailable(self):
        """P1：python -m 回退必须验证模块真的可导入，绝不能谎报可用。

        换机器未装依赖时，`python -m 不存在的模块` 也能构造出命令但一跑必败，
        旧代码会把它标成「可用」，导致扫描引擎空转且不报错。
        """
        with mock.patch('apps.core.tool_registry.shutil.which', return_value=None), \
             mock.patch('apps.core.tool_registry._module_importable', return_value=False):
            info = resolve('bandit', probe=False)
        self.assertFalse(info.available)
        self.assertIn('无法导入', info.error)
        self.assertEqual(info.resolved_by, 'not-found')

    @override_settings(EXTERNAL_TOOL_PATHS={'npm': ''})
    def test_which_resolution(self):
        with mock.patch('apps.core.tool_registry.shutil.which', return_value='/usr/bin/npm'):
            info = resolve('npm', probe=False)
        self.assertEqual(info.resolved_by, 'which')
        self.assertEqual(info.path, '/usr/bin/npm')
        self.assertEqual(info.kind, 'system-cmd')

    @override_settings(EXTERNAL_TOOL_PATHS={'npm': ''})
    def test_not_found_when_no_module_fallback(self):
        """npm 没有 -m 回退，which 失败即不可用（且要给出可操作的错误提示）。"""
        with mock.patch('apps.core.tool_registry.shutil.which', return_value=None):
            info = resolve('npm', probe=False)
        self.assertFalse(info.available)
        self.assertIn('EXTERNAL_TOOL_PATHS', info.error)


class CommandTests(SimpleTestCase):
    """命令行构造：调用方不该关心工具是怎么被找到的。"""

    def test_venv_script_expands_to_dash_m(self):
        info = ToolInfo(name='bandit', display='bandit', kind='venv-script',
                        module='bandit', path=sys.executable)
        self.assertEqual(info.command(['-r', '.']),
                         [sys.executable, '-m', 'bandit', '-r', '.'])

    def test_system_cmd_is_direct(self):
        info = ToolInfo(name='semgrep', display='semgrep', kind='system-cmd',
                        path=r'C:\tools\semgrep.exe')
        self.assertEqual(info.command(['--json']), [r'C:\tools\semgrep.exe', '--json'])

    @override_settings(EXTERNAL_TOOL_PATHS={'bandit': ''})
    def test_build_command_success(self):
        with mock.patch('apps.core.tool_registry.shutil.which', return_value=None), \
             mock.patch('apps.core.tool_registry._module_importable', return_value=True):
            cmd = build_command('bandit', ['-r', 'apps/'])
        self.assertEqual(cmd[:3], [sys.executable, '-m', 'bandit'])
        self.assertEqual(cmd[3:], ['-r', 'apps/'])

    @override_settings(EXTERNAL_TOOL_PATHS={'npm': ''})
    def test_build_command_raises_when_unavailable(self):
        """工具不可用要**显式报错**，不能静默返回空命令让调用方跑出空结果。"""
        with mock.patch('apps.core.tool_registry.shutil.which', return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                build_command('npm', ['audit'])
        self.assertIn('npm', str(ctx.exception))


class RegistryInventoryTests(SimpleTestCase):
    """注册表清单本身的约束（铁律 9 的代码化守卫）。"""

    def test_all_specs_have_purpose(self):
        for name, spec in TOOL_SPECS.items():
            self.assertTrue(spec.purpose, f'{name} 缺少用途说明（前端面板需要展示）')

    def test_no_exe_only_tools_registered(self):
        """铁律 9：注册表里不能有需要下载 exe 的工具。

        DAST（nuclei）已整体砍掉，这里确保它不会被悄悄加回来。
        """
        forbidden = {'nuclei', 'trivy', 'zap', 'wapiti', 'mosquitto_pub', 'jmeter'}
        self.assertFalse(forbidden & set(TOOL_SPECS.keys()),
                         f'注册表包含需下载软件的工具: {forbidden & set(TOOL_SPECS.keys())}')

    def test_expected_tools_present(self):
        self.assertEqual(
            set(TOOL_SPECS.keys()),
            {'semgrep', 'bandit', 'detect_secrets', 'pip_audit', 'npm'},
        )

    def test_resolve_all_covers_all_specs(self):
        with mock.patch('apps.core.tool_registry._probe_version', return_value=None):
            result = resolve_all(probe=True)
        self.assertEqual(set(result.keys()), set(TOOL_SPECS.keys()))

    def test_missing_required_shape(self):
        with mock.patch('apps.core.tool_registry._probe_version', return_value=None):
            missing = missing_required(probe=True)
        self.assertIsInstance(missing, list)


class SummaryTests(SimpleTestCase):
    def test_available_tools_filters(self):
        with mock.patch('apps.core.tool_registry._probe_version', return_value=None):
            tools = available_tools(probe=True)
        for info in tools.values():
            self.assertTrue(info.available)


if __name__ == '__main__':
    unittest.main()
