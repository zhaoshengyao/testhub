# -*- coding: utf-8 -*-
"""把 docs/tester.md 同步到激活的 writer PromptConfig（2026-11-23）。

背景：改 docs/tester.md 文件本身不影响已落库的 PromptConfig.content，
load_defaults 只把文件内容返回给前端、由用户手动保存。批量升级时需要一条
可审计、可回滚的命令。

用法（默认 dry-run，不改库）::

    python manage.py sync_writer_prompt
    python manage.py sync_writer_prompt --apply            # 实际写入（先备份）
    python manage.py sync_writer_prompt --apply --backup-dir logs/prompt_backups

安全约定：
- 只有显式 --apply 才写库；否则只打印差异。
- --apply 时先把旧 content 备份成 JSON（含时间戳），备份失败则中止写入。
- 只改「激活的 writer 配置」，不碰 reviewer、不碰未激活配置。
"""
import json
import os
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = '同步 docs/tester.md 到激活的 writer 提示词配置（默认 dry-run）'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='实际写入数据库（默认只预览）')
        parser.add_argument('--backup-dir', default='logs/prompt_backups', help='备份目录')

    def handle(self, *args, **options):
        from apps.requirement_analysis.models import PromptConfig

        path = Path(settings.BASE_DIR) / 'docs' / 'tester.md'
        if not path.exists():
            raise CommandError(f'提示词文件不存在: {path}')
        new_content = path.read_text(encoding='utf-8')

        configs = list(PromptConfig.objects.filter(prompt_type='writer', is_active=True))
        if not configs:
            raise CommandError('没有激活的 writer 提示词配置，请先到配置中心创建/启用')

        changed = [c for c in configs if c.content != new_content]
        if not changed:
            self.stdout.write(self.style.SUCCESS('所有激活的 writer 配置已是最新，无需同步'))
            return

        for c in changed:
            self.stdout.write(
                f'将更新 [{c.id}] {c.name}: {len(c.content)} -> {len(new_content)} 字符'
            )

        if not options['apply']:
            self.stdout.write(self.style.WARNING('dry-run 模式，未写库。加 --apply 才会实际同步。'))
            return

        backup_dir = Path(options['backup_dir'])
        if not backup_dir.is_absolute():
            backup_dir = Path(settings.BASE_DIR) / backup_dir
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')

        for c in changed:
            backup = backup_dir / f'writer_{c.id}_{stamp}.json'
            backup.write_text(
                json.dumps({
                    'config_id': c.id,
                    'name': c.name,
                    'content': c.content,
                    'backed_up_at': datetime.now().isoformat(),
                }, ensure_ascii=False, indent=2),
                encoding='utf-8',
            )
            self.stdout.write(f'  备份 -> {backup}')

            c.content = new_content
            c.save(update_fields=['content', 'updated_at'])
            self.stdout.write(self.style.SUCCESS(f'  已同步 [{c.id}] {c.name}'))

        self.stdout.write(self.style.SUCCESS(f'完成：同步 {len(changed)} 条配置'))
