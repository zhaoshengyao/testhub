# -*- coding: utf-8 -*-
"""清理长任务产物目录（方案 R9）。

``TASK_RUNS_ROOT/<module>/<run_id>/`` 随执行次数线性增长（单次 locust HTML
报告可达数百 KB，安全扫描还会留下各引擎原始 stdout JSON），必须有一条
**可审计、默认安全**的清理路径。

设计要点
--------
1. **默认 dry-run**，必须显式 ``--yes`` 才真删（与项目「危险操作先确认」铁律一致）；
2. **默认只删磁盘文件，不删 DB 记录** —— ``PerfMetricSample`` / ``stats_summary`` /
   ``ScanRun`` 全部保留；但会把 ``artifacts`` 字段置空，否则前端"下载报告"会点出 404。
   ⚠️ **唯一例外是 ``--findings``**：它按「每 (项目, 指纹) 保留最近 N 次观测」裁剪
   ``Finding`` 行（``Finding`` 是"每次扫描一份观测快照"，接上周期调度后会无界增长）。
   不加 ``--findings`` 时本命令**一行 DB 记录都不会删**。裁剪只删**较老的观测行**，
   代表行（组内 ``Max(id)``）必然在保留集合内 → 「问题清单」聚合与白名单不受影响；
3. 目录结构**不是一层**：引擎目录与主 run 目录**平级**（``12/`` 与 ``12_semgrep/``），
   必须按 ``split('_')[0]`` 归并到同一 run_id，否则漏删占空间的大头；
4. ``pending`` / ``running`` 的 run **绝不删**；
5. 删除前用 ``os.path.realpath`` 校验目标必须位于 ``TASK_RUNS_ROOT/<module>`` 之内
   （防目录穿越 / 符号链接逃逸）。
"""
import os
import shutil
from collections import OrderedDict
from datetime import datetime, timedelta
from pathlib import Path

from django.apps import apps as django_apps
from django.core.management.base import BaseCommand, CommandError
from django.db import models as django_models
from django.utils import timezone

from apps.core import long_task as lt

#: module → (app_label, model_name, 展示名)
MODULE_MODELS = OrderedDict([
    ('perf', ('perf_testing', 'PerfTestRun', '性能测试')),
    ('security', ('security_testing', 'ScanRun', '安全扫描')),
])

#: 正在跑 / 待跑的状态 —— 绝不删
ACTIVE_STATUSES = ('pending', 'running')


def _human_size(num: float) -> str:
    """人类可读体积。"""
    for unit in ('B', 'KB', 'MB', 'GB'):
        if num < 1024 or unit == 'GB':
            return f'{num:.0f}{unit}' if unit == 'B' else f'{num:.1f}{unit}'
        num /= 1024.0
    return f'{num:.1f}TB'


def _dir_size(path: Path) -> int:
    """递归统计目录字节数（只读，不跟随符号链接）。"""
    total = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            fp = os.path.join(root, name)
            try:
                total += os.path.getsize(fp)
            except OSError:
                continue
    return total


def _dir_mtime(path: Path) -> float:
    """目录自身 mtime 与内部文件最大 mtime 取较大者。"""
    newest = 0.0
    try:
        newest = path.stat().st_mtime
    except OSError:
        pass
    for root, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                newest = max(newest, os.path.getmtime(os.path.join(root, name)))
            except OSError:
                continue
    return newest


def _is_within(child: Path, parent: Path) -> bool:
    """child 是否位于 parent 之内（两者都应为已 realpath 的绝对路径）。"""
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


class Command(BaseCommand):
    help = '清理 TASK_RUNS_ROOT 下过期的长任务产物目录（默认 dry-run，只删文件不删 DB 记录）'

    def add_arguments(self, parser):
        parser.add_argument(
            '--days', type=int, default=30,
            help='保留最近 N 天（判据 = DB 的 finished_at；孤儿目录用文件 mtime）。默认 30',
        )
        parser.add_argument(
            '--module', default='all',
            help='perf / security / all（默认 all）',
        )
        parser.add_argument(
            '--orphans-only', action='store_true',
            help='只清「DB 里已无对应记录」的目录（这些目录不可能属于在跑任务，可无视保留期）',
        )
        parser.add_argument(
            '--yes', action='store_true',
            help='真正执行删除。不加则只打印清单（dry-run）',
        )
        parser.add_argument(
            '--findings', action='store_true',
            help='同时裁剪 Finding 观测行（每 (项目, 指纹) 只保留最近 N 次观测）。'
                 '不加本开关时一行 DB 记录都不会删',
        )
        parser.add_argument(
            '--keep-observations', type=int, default=5,
            help='配合 --findings：每个 (项目, 指纹) 保留的观测行数。默认 5',
        )

    # ------------------------------------------------------------------ #

    def handle(self, *args, **options):
        days = options['days']
        if days < 0:
            raise CommandError('--days 不能为负数')
        only_orphans = options['orphans_only']
        do_delete = options['yes']
        modules = self._resolve_modules(options['module'])

        root = lt.task_runs_root()
        root_real = Path(os.path.realpath(root))

        self.stdout.write(f'TASK_RUNS_ROOT = {root}')
        self.stdout.write(
            f'模式 = {"删除（--yes）" if do_delete else "dry-run（未加 --yes，不会删除任何文件）"}'
            f' | 保留 {days} 天 | 模块 = {",".join(modules)}'
            f'{" | 仅孤儿目录" if only_orphans else ""}'
        )
        self.stdout.write('=' * 72)

        grand_dirs = 0
        grand_bytes = 0
        grand_orphans = 0

        for module in modules:
            app_label, model_name, display = MODULE_MODELS[module]
            model = django_apps.get_model(app_label, model_name)

            module_root = root / module
            self.stdout.write(f'\n### {module}（{display}）  {module_root}')

            if not module_root.is_dir():
                self.stdout.write('  目录不存在，跳过')
                continue

            module_root_real = Path(os.path.realpath(module_root))
            if not _is_within(module_root_real, root_real):
                self.stdout.write(self.style.ERROR(
                    f'  ✗ 模块目录不在 TASK_RUNS_ROOT 内，拒绝处理：{module_root_real}'
                ))
                continue

            grouped, unrecognized, blocked = self._collect_dirs(module_root, module_root_real)

            for name in unrecognized:
                self.stdout.write(f'  - 未识别（目录名非 <数字>[_引擎]，不删）：{name}')
            for name, why in blocked:
                self.stdout.write(self.style.ERROR(f'  ✗ 路径校验失败，不删：{name} —— {why}'))

            if not grouped:
                self.stdout.write('  无候选目录')
                continue

            cutoff = timezone.now() - timedelta(days=days)
            dirs_n, bytes_n, orphans_n = self._process_module(
                module, model, grouped, cutoff, only_orphans, do_delete,
            )
            grand_dirs += dirs_n
            grand_bytes += bytes_n
            grand_orphans += orphans_n

        self.stdout.write('\n' + '=' * 72)
        verb = '已删除' if do_delete else '待删除（dry-run）'
        self.stdout.write(self.style.SUCCESS(
            f'{verb}：{grand_dirs} 个目录 / {_human_size(grand_bytes)}'
            f'（其中孤儿目录 {grand_orphans} 个）'
        ))
        if not do_delete and grand_dirs:
            self.stdout.write(self.style.WARNING(
                '以上仅为清单。确认无误后重新执行并加 --yes 才会真正删除。'
            ))

        if options['findings']:
            if 'security' in modules:
                self._prune_findings(options['keep_observations'], do_delete)
            else:
                self.stdout.write(
                    '\n--findings 仅对 security 模块有效，本次未指定该模块，已跳过。'
                )

    # ------------------------------------------------------------------ #

    def _resolve_modules(self, raw: str):
        key = (raw or 'all').strip().lower()
        if key == 'all':
            return list(MODULE_MODELS.keys())
        if key not in MODULE_MODELS:
            raise CommandError(
                f'未知模块 {raw!r}，可选：{", ".join(MODULE_MODELS)} / all'
            )
        return [key]

    def _collect_dirs(self, module_root: Path, module_root_real: Path):
        """遍历模块目录，按 run_id 归并（含平级的 ``<id>_<engine>`` 目录）。

        :return: (grouped, unrecognized, blocked)
                 grouped: ``{run_id: [Path, ...]}``
        """
        grouped = OrderedDict()
        unrecognized = []
        blocked = []

        for child in sorted(module_root.iterdir()):
            if not child.is_dir():
                continue  # 模块目录下的直属文件不碰
            if child.is_symlink():
                continue  # 软链接一律不碰，彻底排除逃逸可能
            head = child.name.split('_', 1)[0]
            if not head.isdigit():
                unrecognized.append(child.name)
                continue

            real = Path(os.path.realpath(child))
            if real == module_root_real or not _is_within(real, module_root_real):
                blocked.append((child.name, f'realpath 逃出模块目录 → {real}'))
                continue

            grouped.setdefault(int(head), []).append(child)

        return grouped, unrecognized, blocked

    def _process_module(self, module, model, grouped, cutoff, only_orphans, do_delete):
        """处理单个模块的全部 run 目录，返回 (目录数, 字节数, 孤儿数)。"""
        from django.db import connection

        dirs_deleted = 0
        bytes_deleted = 0
        orphans_deleted = 0

        for run_id, dirs in grouped.items():
            total = sum(_dir_size(d) for d in dirs)
            names = ', '.join(d.name for d in dirs)
            run = model.objects.filter(id=run_id).first()

            if run is not None:
                status = getattr(run, 'status', '')
                if status in ACTIVE_STATUSES:
                    self.stdout.write(f'  · run {run_id} [{status}] 跳过（在跑/待跑）：{names}')
                    continue
                if only_orphans:
                    self.stdout.write(f'  · run {run_id} 跳过（--orphans-only 只清孤儿）：{names}')
                    continue
                ref = (
                    getattr(run, 'finished_at', None)
                    or getattr(run, 'started_at', None)
                    or getattr(run, 'created_at', None)
                )
                ref_label = 'finished_at' if getattr(run, 'finished_at', None) else 'created_at'
                if ref is not None and ref > cutoff:
                    self.stdout.write(
                        f'  · run {run_id} 跳过（{ref_label}={ref:%Y-%m-%d %H:%M} 在保留期内）：{names}'
                    )
                    continue
            else:
                if not only_orphans:
                    newest = max((_dir_mtime(d) for d in dirs), default=0.0)
                    if newest:
                        ref_dt = datetime.fromtimestamp(
                            newest, tz=timezone.get_current_timezone()
                        )
                        if ref_dt > cutoff:
                            self.stdout.write(f'  · run {run_id} 孤儿但目录较新，保留：{names}')
                            continue

            kind = '孤儿' if run is None else '过期'
            if run is None:
                orphans_deleted += 1

            if not do_delete:
                self.stdout.write(self.style.WARNING(
                    f'  → [待删·{kind}] run {run_id}  {_human_size(total)}  {names}'
                ))
            else:
                ok = self._remove(dirs)
                if not ok:
                    self.stdout.write(self.style.ERROR(
                        f'  ✗ 删除部分失败：run {run_id}  {names}'
                    ))
                    continue
                # ⚠️ 文件删了字段还留着 → 前端下载按钮 404。只清路径，不删记录。
                if run is not None and getattr(run, 'artifacts', None):
                    model.objects.filter(id=run_id).update(artifacts={})
                try:
                    connection.close()
                except Exception:  # noqa: BLE001
                    pass
                self.stdout.write(self.style.SUCCESS(
                    f'  ✓ [已删·{kind}] run {run_id}  释放 {_human_size(total)}  {names}'
                ))

            dirs_deleted += len(dirs)
            bytes_deleted += total

        return dirs_deleted, bytes_deleted, orphans_deleted

    def _prune_findings(self, keep: int, do_delete: bool):
        """按「每 (项目, 指纹) 保留最近 N 次观测」裁剪 ``Finding`` 行（C6）。

        ``Finding`` 是**每次扫描一份观测快照**（见 ``models.Finding`` docstring），
        不裁剪就会随扫描次数无界增长。这里保留**组内最新 N 行**
        （= 最近 N 次扫描的证据包），代表行（``Max(id)``）必然在保留集合内，
        因此不影响「问题清单」视图的聚合口径与白名单压制。
        """
        from django.db import connection

        from apps.security_testing.models import Finding

        self.stdout.write('\n' + '=' * 72)
        self.stdout.write(f'### Finding 观测行裁剪（每 (项目, 指纹) 保留最近 {keep} 次观测）')
        if keep < 1:
            # 0 会把所有观测都删掉 → 直接拒绝
            raise CommandError('--keep-observations 至少为 1')

        # ⚠️ 必须显式 order_by() 清掉 Meta.ordering，否则它会混进 GROUP BY 导致分组错乱
        groups = list(
            Finding.objects.values('project_id', 'fingerprint')
            .annotate(n=django_models.Count('id'))
            .filter(n__gt=keep)
            .order_by()
        )
        pending = sum(g['n'] - keep for g in groups)
        self.stdout.write(f'超限指纹数 = {len(groups)}，涉及观测行 = {pending}')

        if not groups:
            self.stdout.write('  无超限指纹，无需裁剪')
            return

        if not do_delete:
            for g in groups[:20]:
                self.stdout.write(self.style.WARNING(
                    f'  → [待删] project={g["project_id"]} fp={g["fingerprint"][:12]}… '
                    f'现有 {g["n"]} 行 → 保留 {keep}，删 {g["n"] - keep}'
                ))
            if len(groups) > 20:
                self.stdout.write(f'  …还有 {len(groups) - 20} 个指纹')
            self.stdout.write(self.style.WARNING(
                '以上仅为清单，加 --yes 才会真删（只删较老的观测行，代表行始终保留）。'
            ))
            return

        removed = 0
        for g in groups:
            ids = list(
                Finding.objects.filter(
                    project_id=g['project_id'], fingerprint=g['fingerprint'],
                ).order_by('-id').values_list('id', flat=True)
            )
            stale = ids[keep:]
            # 分批删：SQLite 的 SQL 变量数有上限，大组直接 id__in 会超
            for i in range(0, len(stale), 500):
                removed += Finding.objects.filter(id__in=stale[i:i + 500]).delete()[0]
            # 长循环里主动关连接，避免 SQLite 连接长时间持有（与 _process_module 一致）
            try:
                connection.close()
            except Exception:  # noqa: BLE001
                pass

        self.stdout.write(self.style.SUCCESS(
            f'已裁剪 Finding 观测行 {removed} 条（保留期 = 每指纹最近 {keep} 次观测）'
        ))

    def _remove(self, dirs) -> bool:
        """逐个 rmtree；单个失败不影响其余，返回是否全部成功。"""
        all_ok = True
        for d in dirs:
            try:
                shutil.rmtree(d)
            except OSError as exc:
                self.stdout.write(self.style.ERROR(f'    删除失败 {d}: {exc}'))
                all_ok = False
        return all_ok
