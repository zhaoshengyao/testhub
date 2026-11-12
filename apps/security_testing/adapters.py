# -*- coding: utf-8 -*-
"""安全扫描引擎适配层（方案 §6.2）。

每个引擎做三件事：构造命令、解析输出、归一化严重度。
命令骨架全部来自 **2026-09-04 实测**，不是凭印象写的 —— 原方案里有两条命令是错的，
照抄会直接崩，修正点在下面各适配器的 docstring 里写清了原因。

三个必须记住的坑：
1. ``semgrep --config auto`` 强制联网上报元数据 → 用 ``p/python`` 或本地规则文件。
2. ``detect-secrets scan`` **不接受 --json**（默认就输出 JSON），加了会报 unrecognized arguments。
3. semgrep / detect-secrets 默认**只扫 git 跟踪的文件** → 非 git 目录会静默扫出 0 结果，
   必须显式处理并在 ScanRun.engine_files 记录实际文件数，前端为 0 时要告警。
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, Iterator, List, Optional

from django.conf import settings

from apps.core import tool_registry

from .models import (
    ENGINE_API_SECURITY, ENGINE_BANDIT, ENGINE_DETECT_SECRETS,
    ENGINE_NPM_AUDIT, ENGINE_PIP_AUDIT, ENGINE_SEMGREP,
    SEVERITY_CRITICAL, SEVERITY_HIGH, SEVERITY_INFO, SEVERITY_LOW, SEVERITY_MEDIUM,
)

logger = logging.getLogger(__name__)

#: 扫描时要排除的大目录（semgrep 扫 node_modules 会慢到不可用）
DEFAULT_EXCLUDES = (
    'node_modules', '.git', 'venv', 'venv312', 'venv-semgrep', '.venv',
    'dist', 'build', '__pycache__', '.idea', '.vscode', 'media',
    'private_task_runs', 'private_reports', 'backups', 'staticfiles',
)


def resolve_scan_dir(scan_path: str) -> str:
    """把任务里配的相对路径解析成磁盘绝对路径。

    ⚠️ 安全约束：结果必须落在 ``BASE_DIR`` 之内。扫描路径由用户在前端填，
    不加这道校验就是一个**任意目录读取漏洞**（能扫 /etc 并把源码片段存进 Finding.raw）。
    """
    base = str(settings.BASE_DIR)
    if not scan_path:
        return base
    candidate = os.path.abspath(os.path.join(base, scan_path))
    if not (candidate == base or candidate.startswith(base + os.sep)):
        raise ValueError(f'扫描路径超出项目目录: {scan_path}')
    return candidate


def _is_git_repo(path: str) -> bool:
    """判断路径是否在 git 工作树内（决定是否需要 --no-git-ignore）。"""
    cur = path
    while True:
        if os.path.isdir(os.path.join(cur, '.git')):
            return True
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            return False
        cur = parent


def _json_loads_loose(text: str) -> Optional[Dict[str, Any]]:
    """从可能混有非 JSON 前缀的输出里抠出 JSON 对象。

    多个工具会在 JSON 前面打印进度/告警（semgrep 尤其明显），
    直接 ``json.loads`` 整个 stdout 会失败。
    """
    if not text or not text.strip():
        return None
    start = text.find('{')
    if start < 0:
        return None
    # 从最后一个 '}' 往前找，避免截断在多行字符串中间
    end = text.rfind('}')
    if end <= start:
        return None
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None


def _clean(v) -> str:
    return ('' if v is None else str(v)).strip()


class BaseScannerAdapter:
    """引擎适配器基类。"""

    #: 与 Finding.ENGINE_* 一致
    engine: str = ''
    #: 中文名（前端/日志展示）
    display: str = ''
    #: tool_registry 里登记的工具名
    tool: str = ''
    #: 单个引擎的执行超时（秒）
    timeout: float = 600.0
    #: 该引擎适用的目标类型
    target_types: tuple = ('code',)

    def available(self) -> tuple:
        """返回 ``(可用, 原因)``。不可用时必须给出可读原因，供 engine_status 记录。"""
        info = tool_registry.resolve(self.tool, probe=False)
        if not info.available:
            return False, info.error or f'工具 {self.tool} 不可用'
        return True, ''

    def build_command(self, scan_dir: str, config: Optional[Dict] = None) -> List[str]:
        raise NotImplementedError

    def parse_output(self, stdout: str) -> Iterator[Dict[str, Any]]:
        """把引擎原始输出解析成归一化的 Finding dict 流。"""
        raise NotImplementedError

    def normalize_severity(self, raw: str) -> str:
        """把引擎原始严重度映射到统一五档。未命中一律降级为 info（不丢弃）。"""
        mapping = getattr(self, '_SEVERITY_MAP', {})
        return mapping.get(_clean(raw).upper(), SEVERITY_INFO)

    def scanned_files(self, stdout: str) -> int:
        """实际扫描的文件数。为 0 说明工具没扫到任何东西 —— 前端要显式告警而非显示"无漏洞"。"""
        return -1  # -1 = 引擎不提供该信息

    def output_parse_error(self, stdout: str) -> str:
        """stdout 不可解析时返回可读原因，正常则返回 ``''``。

        ⚠️ 存在的意义：把「**输出不可解析**」与「**引擎没扫到文件**」分开。
        两者给用户的排查指引完全相反 ——
        - 前者是工具/管道问题（输出被截断、引擎异常退出），该看日志与进程；
        - 后者才是路径写错或文件被 ``.gitignore`` 排除。
        历史上二者被混为一谈：stdout 被截断导致 JSON 解析失败，却被报成
        "未扫描到任何文件（检查路径/是否被 gitignore 排除）"，把用户引向错误方向
        （P0 修复的配套判据）。
        """
        text = (stdout or '').strip()
        if not text:
            return '引擎没有任何输出（可能启动失败或被外部杀死）'
        if _json_loads_loose(text) is not None:
            return ''
        return f'输出无法解析为 JSON（可能被截断或引擎报错）：{_clean(text)[:160]}'


# --------------------------------------------------------------------------- #
# 1) Semgrep —— SAST 主力
# --------------------------------------------------------------------------- #

class SemgrepAdapter(BaseScannerAdapter):
    """SAST 静态扫描。

    ⚠️ 不能 ``--config auto``：auto 模式强制要求开启 metrics（联网向 Semgrep Cloud
    上报扫描元数据）。对内网部署是硬伤，对安全模块更是合规问题 —— 扫描工具不该
    把用户代码的元数据外发。用 ``p/python``（只下载不上传）+ ``--metrics=off``。

    ⚠️ 默认只扫 git 跟踪的文件：非 git 目标必须加 ``--no-git-ignore``，
    否则用户新建未 git add 的文件会静默扫不到。

    ⚠️ 不要带 ``--severity``（实测）：与自定义 ``--config <本地规则文件>`` 组合会
    静默扫 0 个文件，用户配了规则却得到"无漏洞"的假结论。见 build_command 注释。
    """

    engine = ENGINE_SEMGREP
    display = 'Semgrep（SAST）'
    tool = 'semgrep'
    timeout = 900.0
    target_types = ('code',)

    _SEVERITY_MAP = {
        'ERROR': SEVERITY_HIGH,
        'WARNING': SEVERITY_MEDIUM,
        'INFO': SEVERITY_INFO,
    }

    def build_command(self, scan_dir: str, config: Optional[Dict] = None) -> List[str]:
        config = config or {}
        ruleset = config.get('semgrep_config') or 'p/python'
        args = [
            '--config', ruleset,
            '--json',
            '--metrics=off',
            '--disable-version-check',
            '--no-rewrite-rule-ids',
        ]
        # ⚠️ 绝不能加 `--severity INFO`（P1 修复，实测确认）：
        #    与自定义 `--config <本地规则文件>` 组合时，semgrep 会**静默扫 0 个文件**
        #    （files 0 → 1、findings 0 → 5 的唯一变量就是这个 flag），用户配了规则
        #    文件却拿到"无漏洞"的假结论。semgrep 默认即全量上报，本 flag 无收益。
        # 非 git 目录：不加 --no-git-ignore 会扫出 0 结果
        if not _is_git_repo(scan_dir):
            args.append('--no-git-ignore')
        for ex in DEFAULT_EXCLUDES:
            args += ['--exclude', ex]
        args.append('.')
        return tool_registry.build_command('semgrep', args)

    def parse_output(self, stdout: str) -> Iterator[Dict[str, Any]]:
        data = _json_loads_loose(stdout)
        if not data:
            return
        for item in data.get('results') or []:
            extra = item.get('extra') or {}
            meta = extra.get('metadata') or {}
            cwe = meta.get('cwe')
            if isinstance(cwe, list):
                cwe = cwe[0] if cwe else ''
            path = _clean(item.get('path'))
            line = (item.get('start') or {}).get('line')
            yield {
                'engine': self.engine,
                'rule_id': _clean(item.get('check_id')),
                'severity': self.normalize_severity(extra.get('severity')),
                'raw_severity': _clean(extra.get('severity')),
                'title': _clean(extra.get('message'))[:500] or _clean(item.get('check_id')),
                'description': _clean(extra.get('message')),
                'target': path,
                'location': f'{path}:{line}' if line else path,
                'cwe': _clean(cwe),
                'cve': '',
                'raw': item,
            }

    def scanned_files(self, stdout: str) -> int:
        data = _json_loads_loose(stdout)
        if not data:
            return 0
        scanned = ((data.get('paths') or {}).get('scanned')) or []
        return len(scanned)


# --------------------------------------------------------------------------- #
# 2) Bandit —— Python 快扫补充
# --------------------------------------------------------------------------- #

class BanditAdapter(BaseScannerAdapter):
    """Python 代码安全缺陷快扫，作为 semgrep 的补充（秒级出结果）。

    bandit 的 issue_confidence 也很有价值，但归一化模型里没这个字段，
    一并塞进 raw，避免信息丢失。
    """

    engine = ENGINE_BANDIT
    display = 'Bandit（Python SAST）'
    tool = 'bandit'
    timeout = 300.0
    target_types = ('code',)

    _SEVERITY_MAP = {
        'HIGH': SEVERITY_HIGH,
        'MEDIUM': SEVERITY_MEDIUM,
        'LOW': SEVERITY_LOW,
    }

    def build_command(self, scan_dir: str, config: Optional[Dict] = None) -> List[str]:
        args = ['-r', '-f', 'json', '-ll']  # -ll = 只报 MEDIUM 及以上
        for ex in ('/node_modules/', '/.git/', '/venv', '/venv312', '/venv-semgrep', '/dist/', '/build/'):
            args += ['--exclude', ex]
        args.append('.')
        return tool_registry.build_command('bandit', args)

    def parse_output(self, stdout: str) -> Iterator[Dict[str, Any]]:
        data = _json_loads_loose(stdout)
        if not data:
            return
        for item in data.get('results') or []:
            path = _clean(item.get('filename'))
            line = item.get('line_number')
            yield {
                'engine': self.engine,
                'rule_id': _clean(item.get('test_id')),
                'severity': self.normalize_severity(item.get('issue_severity')),
                'raw_severity': _clean(item.get('issue_severity')),
                'title': _clean(item.get('test_name'))[:500] or _clean(item.get('test_id')),
                'description': _clean(item.get('issue_text')),
                'target': path,
                'location': f'{path}:{line}' if line else path,
                'cwe': _clean((item.get('issue_cwe') or {}).get('id') if isinstance(item.get('issue_cwe'), dict) else ''),
                'cve': '',
                'raw': item,
            }

    def scanned_files(self, stdout: str) -> int:
        data = _json_loads_loose(stdout)
        if not data:
            return 0
        metrics = data.get('metrics') or {}
        # metrics 的 key 是每个扫过的文件名
        names = {k for k in metrics.keys() if not k.startswith('_')}
        return len(names) if names else 0


# --------------------------------------------------------------------------- #
# 3) detect-secrets —— 密钥泄露
# --------------------------------------------------------------------------- #

class DetectSecretsAdapter(BaseScannerAdapter):
    """硬编码密钥 / Token 扫描（替代 trivy 的 secret 能力）。

    ⚠️ **不要加 --json**：detect-secrets 默认就输出 JSON，加 --json 会报
    ``unrecognized arguments``。
    ⚠️ 默认只扫 git 跟踪文件，必须加 ``--all-files``。
    """

    engine = ENGINE_DETECT_SECRETS
    display = 'detect-secrets（密钥泄露）'
    tool = 'detect_secrets'
    timeout = 600.0
    target_types = ('code',)

    def normalize_severity(self, raw: str) -> str:
        # detect-secrets 没有严重度概念；硬编码密钥一律按高危处理
        return SEVERITY_HIGH

    def build_command(self, scan_dir: str, config: Optional[Dict] = None) -> List[str]:
        args = ['scan', '--all-files']
        for ex in DEFAULT_EXCLUDES:
            args += ['--exclude-files', f'^{ex}$']
        args.append('.')
        return tool_registry.build_command('detect_secrets', args)

    def parse_output(self, stdout: str) -> Iterator[Dict[str, Any]]:
        data = _json_loads_loose(stdout)
        if not data:
            return
        results = data.get('results') or {}
        for _file_key, items in results.items():
            for item in items or []:
                path = _clean(item.get('filename'))
                line = item.get('line_number')
                stype = _clean(item.get('type'))
                yield {
                    'engine': self.engine,
                    'rule_id': stype,
                    'severity': SEVERITY_HIGH,
                    'raw_severity': '',
                    'title': f'疑似硬编码密钥（{stype}）'[:500],
                    'description': f'在 {path} 第 {line} 行发现疑似 {stype} 类型的硬编码凭据，建议改用环境变量或密钥管理服务。',
                    'target': path,
                    'location': f'{path}:{line}' if line else path,
                    'cwe': 'CWE-798',
                    'cve': '',
                    'raw': item,
                }

    def scanned_files(self, stdout: str) -> int:
        # detect-secrets 不在 stdout 里告知"扫了多少文件"，results 为空只能说明
        # "本次没发现密钥"，不能说明"没扫到东西"。返回 -1 让 services.py 跳过告警。
        return -1


# --------------------------------------------------------------------------- #
# 4) pip-audit —— Python 依赖 CVE
# --------------------------------------------------------------------------- #

class PipAuditAdapter(BaseScannerAdapter):
    """Python 依赖已知漏洞扫描（替代 trivy 的依赖 CVE 能力）。

    需要联网查漏洞库；离线环境会失败并降级为"未启用"，不静默。
    """

    engine = ENGINE_PIP_AUDIT
    display = 'pip-audit（Python 依赖 CVE）'
    tool = 'pip_audit'
    timeout = 600.0
    target_types = ('deps',)

    def normalize_severity(self, raw: str) -> str:
        # pip-audit 输出里没有严重度字段，CVE 统一按高危
        return SEVERITY_HIGH

    def build_command(self, scan_dir: str, config: Optional[Dict] = None) -> List[str]:
        config = config or {}
        req = config.get('requirements_file') or 'requirements.txt'
        return tool_registry.build_command('pip_audit', ['--format', 'json', '-r', req])

    def parse_output(self, stdout: str) -> Iterator[Dict[str, Any]]:
        data = _json_loads_loose(stdout)
        if not data:
            return
        for dep in data.get('dependencies') or []:
            name = _clean(dep.get('name'))
            version = _clean(dep.get('version'))
            for vuln in dep.get('vulns') or []:
                vid = _clean(vuln.get('id'))
                cve = vid
                aliases = vuln.get('aliases') or []
                for a in aliases:
                    if str(a).upper().startswith('CVE'):
                        cve = str(a)
                        break
                fix = '、'.join(str(v) for v in (vuln.get('fix_versions') or []))
                yield {
                    'engine': self.engine,
                    'rule_id': vid,
                    'severity': SEVERITY_HIGH,
                    'raw_severity': '',
                    'title': f'{name} {version} 存在已知漏洞 {vid}'[:500],
                    'description': _clean(vuln.get('description'))
                                   or f'依赖 {name}=={version} 命中漏洞 {vid}。' + (f'建议升级到 {fix}。' if fix else ''),
                    'target': f'{name}=={version}',
                    'location': f'{name}=={version}',
                    'cwe': '',
                    'cve': cve,
                    'raw': {'dependency': dep, 'vuln': vuln},
                }

    def scanned_files(self, stdout: str) -> int:
        data = _json_loads_loose(stdout)
        if not data:
            return 0
        return len(data.get('dependencies') or [])


# --------------------------------------------------------------------------- #
# 5) npm audit —— 前端依赖 CVE
# --------------------------------------------------------------------------- #

class NpmAuditAdapter(BaseScannerAdapter):
    """前端依赖 CVE 扫描。npm 是 Node 内置子命令，零安装。

    本项目前端 513 个依赖，pip 系工具完全看不到 —— 这是必要补充。
    无 Node 环境时降级为"未启用"（记录在 engine_status，不静默）。
    """

    engine = ENGINE_NPM_AUDIT
    display = 'npm audit（前端依赖 CVE）'
    tool = 'npm'
    timeout = 600.0
    target_types = ('deps',)

    _SEVERITY_MAP = {
        'CRITICAL': SEVERITY_CRITICAL,
        'HIGH': SEVERITY_HIGH,
        'MODERATE': SEVERITY_MEDIUM,  # npm 用 moderate 而非 medium
        'LOW': SEVERITY_LOW,
        'INFO': SEVERITY_INFO,
    }

    def build_command(self, scan_dir: str, config: Optional[Dict] = None) -> List[str]:
        return tool_registry.build_command('npm', ['audit', '--json', '--prefix', '.'])

    def parse_output(self, stdout: str) -> Iterator[Dict[str, Any]]:
        data = _json_loads_loose(stdout)
        if not data:
            return
        vulns = data.get('vulnerabilities') or {}
        for pkg, info in vulns.items():
            if not isinstance(info, dict):
                continue
            severity = self.normalize_severity(info.get('severity'))
            via = info.get('via') or []
            # via 元素可能是字符串（传递依赖名）或字典（真实漏洞）
            titles, cves = [], []
            for v in via:
                if isinstance(v, dict):
                    titles.append(_clean(v.get('title')))
                    if v.get('cve'):
                        cves.append(_clean(v.get('cve')))
            range_ = _clean(info.get('range'))
            yield {
                'engine': self.engine,
                'rule_id': f'npm:{pkg}',
                'severity': severity,
                'raw_severity': _clean(info.get('severity')),
                'title': (titles[0] if titles else f'{pkg} 存在已知漏洞')[:500],
                'description': '；'.join(t for t in titles if t) or f'依赖 {pkg}（{range_}）存在已知漏洞。',
                'target': f'{pkg}@{range_}',
                'location': f'{pkg}@{range_}',
                'cwe': '',
                'cve': cves[0] if cves else '',
                'raw': info,
            }

    def scanned_files(self, stdout: str) -> int:
        data = _json_loads_loose(stdout)
        if not data:
            return 0
        return len(data.get('vulnerabilities') or {})


#: 引擎注册表（顺序即默认 UI 顺序）
ADAPTERS: Dict[str, BaseScannerAdapter] = {
    a.engine: a for a in (
        SemgrepAdapter(),
        BanditAdapter(),
        DetectSecretsAdapter(),
        PipAuditAdapter(),
        NpmAuditAdapter(),
    )
}


def get_adapter(engine: str) -> Optional[BaseScannerAdapter]:
    return ADAPTERS.get(engine)


def engines_for_target(target_type: str) -> List[str]:
    """某目标类型下可用的引擎（按注册表顺序）。"""
    return [e for e, a in ADAPTERS.items() if target_type in a.target_types]
