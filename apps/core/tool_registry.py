"""
外部工具注册表 —— 性能 / 安全扫描 / MQTT 三模块共用的工具探测层。

设计要点
--------
1. **单一事实来源**：工具路径只在 `settings.EXTERNAL_TOOL_PATHS` 配一次，
   各模块不各写一份绝对路径（避免换机器就全线失效）。
2. **三级解析**：settings 显式路径 → ``shutil.which()`` → ``sys.executable -m <module>``。
   第三级是关键：Windows 下 venv 的 console script（bandit.exe 等）常常不在 PATH 上，
   但 ``python -m bandit`` 一定可用。
3. **铁律 9**：注册表里**只有 pip 包**。
   任何需要下载 exe / 安装软件的工具都不登记（DAST 已整体砍掉）。
   `npm` 是唯一非 pip 条目 —— 它是 Node 内置子命令，而前端项目本身依赖 Node；
   无 Node 的环境会解析失败并降级为"未启用"，不影响其余能力（R6）。

不做什么
--------
- 不做工具安装/下载（违反铁律 9）；
- 不在 import 时探测（探测要跑子进程，很慢）—— 只在显式调用时做，可传 `probe=False` 跳过。
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from django.conf import settings

logger = logging.getLogger(__name__)

#: 版本探测超时（秒）。探测只是增强信息，失败不能拖慢启动。
VERSION_PROBE_TIMEOUT = 8.0

_VERSION_RE = re.compile(r'(\d+(?:\.\d+)+)')


@dataclass
class ToolSpec:
    """一个工具的静态描述。"""

    name: str
    display: str
    #: `python -m <module>` 回退用的模块名；为空表示不支持 -m 方式
    module: str = ''
    #: 版本探测参数
    version_arg: str = '--version'
    #: 版本探测超时（秒）。semgrep 冷启动实测 ~6s，需单独放宽
    version_timeout: float = 8.0
    #: 用途说明（给前端"工具健康"面板展示）
    purpose: str = ''
    #: 是否为核心能力（缺失时前端应显著提示）
    required: bool = False
    #: 备注/坑（如 semgrep 不能用 --config auto）
    notes: str = ''


@dataclass
class ToolInfo:
    """工具探测结果。"""

    name: str
    display: str
    #: 解析出的可执行文件路径；`python -m` 回退时为 sys.executable
    path: str = ''
    #: 解析方式：settings-path / which / python -m / not-found
    resolved_by: str = 'not-found'
    exists: bool = False
    executable: bool = False
    version: Optional[str] = None
    #: 'venv-script'（需用 python -m 调）| 'system-cmd'（可直接执行）
    kind: str = 'system-cmd'
    #: venv-script 时的 Python 模块名（供 command() 展开）
    module: str = ''
    purpose: str = ''
    required: bool = False
    notes: str = ''
    error: str = ''

    @property
    def available(self) -> bool:
        return self.exists and self.executable

    def command(self, args: Optional[Sequence[str]] = None) -> List[str]:
        """构造完整命令行。

        ``venv-script`` 类型会被展开成 ``[sys.executable, '-m', module, *args]``，
        调用方不必关心工具到底是怎么被找到的。
        """
        args = list(args or [])
        if self.kind == 'venv-script' and self.module:
            return [sys.executable, '-m', self.module, *args]
        return [self.path, *args]

    def to_dict(self) -> Dict[str, object]:
        return {
            'name': self.name,
            'display': self.display,
            'path': self.path,
            'resolved_by': self.resolved_by,
            'exists': self.exists,
            'executable': self.executable,
            'available': self.available,
            'version': self.version,
            'kind': self.kind,
            'purpose': self.purpose,
            'required': self.required,
            'notes': self.notes,
            'error': self.error,
        }


# --------------------------------------------------------------------------- #
# 工具清单（铁律 9：只有 pip 包 + Node 内置子命令）
# --------------------------------------------------------------------------- #

TOOL_SPECS: Dict[str, ToolSpec] = {
    'semgrep': ToolSpec(
        name='semgrep',
        display='Semgrep（SAST 静态扫描）',
        purpose='多语言静态代码扫描，找出注入 / 硬编码等代码缺陷',
        required=True,
        # 实测冷启动 ~6s，默认 8s 超时会偶发失败
        version_timeout=25.0,
        notes='装在独立 venv（venv-semgrep），绝不进主 venv。'
              '⚠️ 禁止 --config auto（强制联网上报元数据）；用 p/python 或本地规则文件；'
              '默认只扫 git 跟踪的文件，非 git 目录需 --no-git-ignore。',
    ),
    'bandit': ToolSpec(
        name='bandit',
        display='Bandit（Python SAST 快扫）',
        module='bandit',
        purpose='Python 代码安全缺陷快速扫描，作为 semgrep 的补充',
        required=False,
        notes='主 venv 内 console script。',
    ),
    'detect_secrets': ToolSpec(
        name='detect_secrets',
        display='detect-secrets（密钥泄露扫描）',
        module='detect_secrets',
        purpose='扫描代码中硬编码的密钥 / Token（替代 trivy 的 secret 能力）',
        required=True,
        notes='⚠️ 默认就输出 JSON，加 --json 反而报错；默认只扫 git 跟踪文件，需 --all-files。',
    ),
    'pip_audit': ToolSpec(
        name='pip_audit',
        display='pip-audit（Python 依赖 CVE）',
        module='pip_audit',
        purpose='扫描 Python 依赖的已知漏洞（替代 trivy 的依赖 CVE 能力）',
        required=True,
        notes='需要联网查漏洞库；离线环境会失败并降级为"未启用"。',
    ),
    'npm': ToolSpec(
        name='npm',
        display='npm audit（前端依赖 CVE）',
        purpose='扫描 package-lock.json 的已知漏洞；本项目前端 513 个依赖，pip 工具看不到',
        required=False,
        notes='Node 内置子命令，非 pip 包。无 Node 环境时前端 SCA 降级为"未启用"（R6）。',
    ),
}


# --------------------------------------------------------------------------- #
# 解析
# --------------------------------------------------------------------------- #

def _settings_path(name: str) -> str:
    paths = getattr(settings, 'EXTERNAL_TOOL_PATHS', {}) or {}
    return (paths.get(name) or '').strip()


def _probe_version(cmd: Sequence[str], timeout: float = VERSION_PROBE_TIMEOUT) -> Optional[str]:
    """跑 `--version` 取版本号。任何异常都返回 None（探测失败不该影响主流程）。"""
    try:
        proc = subprocess.run(
            list(cmd),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout,
            creationflags=0x08000000 if os.name == 'nt' else 0,  # 隐藏控制台窗口
        )
        text = (proc.stdout or b'').decode('utf-8', errors='replace')
    except Exception:  # noqa: BLE001
        return None
    # 取第一个形如 1.2.3 的串（bandit 输出多行，首行含版本号）
    m = _VERSION_RE.search(text)
    return m.group(1) if m else None


def _module_importable(module: str) -> bool:
    """验证 ``python -m <module>`` 的模块是否**真的可导入**。

    P1 教训：``python -m 不存在的模块`` 也能构造出命令，但一跑必然失败；
    只断言 ``sys.executable`` 存在会把「没装依赖」谎报成「可用」。
    ``find_spec`` 只定位不执行模块代码，是安全且准确的验证方式。
    """
    if not module:
        return False
    try:
        import importlib.util
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError, ModuleNotFoundError):
        return False


def resolve(name: str, probe: bool = True) -> ToolInfo:
    """解析一个工具。

    解析顺序：settings 显式路径 → ``shutil.which()`` → ``sys.executable -m <module>``。

    :param probe: 是否跑 `--version` 探测版本号（默认 True，关闭可显著加速）
    """
    spec = TOOL_SPECS.get(name)
    if spec is None:
        return ToolInfo(name=name, display=name, error=f'未登记的工具: {name}')

    info = ToolInfo(
        name=name, display=spec.display, purpose=spec.purpose,
        required=spec.required, notes=spec.notes, module=spec.module,
    )

    # 1) settings 显式路径
    configured = _settings_path(name)
    if configured:
        info.path = configured
        info.resolved_by = 'settings-path'
        if os.path.isfile(configured):
            info.exists = True
            info.executable = os.access(configured, os.X_OK)
            info.kind = 'system-cmd'
            if not info.executable:
                info.error = '文件存在但不可执行'
        else:
            info.error = f'配置的路径不存在: {configured}'

    # 2) shutil.which（PATH 上找）
    if not info.exists:
        found = shutil.which(name) or shutil.which(f'{name}.exe') or shutil.which(f'{name}.cmd')
        if found:
            info.path = found
            info.exists = True
            info.executable = os.access(found, os.X_OK)
            info.resolved_by = 'which'
            info.kind = 'system-cmd'
            info.error = ''

    # 3) python -m <module> 回退（venv console script 不在 PATH 时的关键路径）
    if not info.exists and spec.module:
        if _module_importable(spec.module):
            info.path = sys.executable
            info.exists = True
            info.executable = True
            info.resolved_by = 'python -m'
            info.kind = 'venv-script'
            info.error = ''
        else:
            # 模块不存在 → 不可用，绝不能谎报（换机器未装依赖时最易踩）
            info.resolved_by = 'not-found'
            info.error = (
                f'模块 {spec.module} 无法导入，依赖可能未安装；'
                f'可执行文件也未被找到。请先安装依赖或配置 '
                f'settings.EXTERNAL_TOOL_PATHS["{name}"]。'
            )

    if not info.exists:
        info.error = info.error or (
            f'未找到工具。可配置 settings.EXTERNAL_TOOL_PATHS["{name}"] 指向可执行文件'
        )
        return info

    if probe and info.executable:
        if info.kind == 'venv-script':
            info.version = _probe_version(
                [sys.executable, '-m', spec.module, spec.version_arg], timeout=spec.version_timeout)
        else:
            info.version = _probe_version([info.path, spec.version_arg], timeout=spec.version_timeout)
    return info


def resolve_all(probe: bool = True) -> Dict[str, ToolInfo]:
    return {name: resolve(name, probe=probe) for name in TOOL_SPECS}


def available_tools(probe: bool = False) -> Dict[str, ToolInfo]:
    """只返回可用工具。"""
    return {k: v for k, v in resolve_all(probe=probe).items() if v.available}


def missing_required(probe: bool = False) -> List[str]:
    """缺失的**核心**工具名列表（供启动自检 / 健康面板提示）。"""
    return [name for name, info in resolve_all(probe=probe).items()
            if info.required and not info.available]


def build_command(name: str, args: Optional[Sequence[str]] = None) -> List[str]:
    """一步到位：解析工具并构造命令行。

    工具不可用时抛出 ``RuntimeError``，调用方需自行捕获并降级
    （例如把引擎标记为"未启用"并写明原因，而不是静默失败）。
    """
    info = resolve(name, probe=False)
    if not info.available:
        raise RuntimeError(f'工具不可用: {name} —— {info.error or "解析失败"}')
    return info.command(args)
