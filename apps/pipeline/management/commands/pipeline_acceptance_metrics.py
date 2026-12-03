# -*- coding: utf-8 -*-
"""功能用例深度验收指标（批次5，2026-12-01）。

对照 docs/功能用例业务深度优化方案_2026-11-23_v2.md §五 的 6 项指标，
对一条或多条已完成的 PipelineRun **只读**采集并打印，可同时导出 JSON 供两次跑对照。

用法::

    python manage.py pipeline_acceptance_metrics --run <pipeline_run_id> [--run ...]
    python manage.py pipeline_acceptance_metrics --run <id> --json logs/acceptance.json
    python manage.py pipeline_acceptance_metrics --list            # 列出最近 20 条 run 便于选 id

指标口径
--------
1. 规则覆盖率：``business_model.business_rules[].id`` 是否出现在某条 TestCase.tags 的 ``rule:<id>``。
2. 状态流转覆盖：每个 ``state_machines[].transitions`` 的 from/to 状态名是否同时出现在同一条用例的
   标题/描述/步骤里（启发式，输出 covered/total）。
3. 跨页业务流用例：tags 含 ``cross_page_candidate`` 的用例数（P1 未实施，仅记录）。
4. 业务实体用例：标题+描述命中 ``--business-keywords``（默认 审批,台账,合同,凭证,报销,发票），
   且 tags 含 ``business_deep`` 或标题不以 ``NAV_`` 开头。
5. 评审：``_auto_review`` 只做自动通过，没有结构化评分——输出评审状态与纳入评审的用例数
   （含/不含第二批 business_deep），**没有数值分**。
6. 用例总数：``testcase_ids + business_case_ids``；另打印规则数/状态机数、generation_log 的
   页面正文来源（``page_texts`` 新路径 / 旧格式 / 无）。

本命令不写库、不触发任何外部服务，可在真机上安全执行。
"""
import json

from django.core.management.base import BaseCommand, CommandError

DEFAULT_BUSINESS_KEYWORDS = '审批,台账,合同,凭证,报销,发票'
STRUCTURED_PAGE_START = '[STRUCTURED_PAGE_CONTENT]\n'
STRUCTURED_PAGE_END = '\n[/STRUCTURED_PAGE_CONTENT]\n'


def _page_text_source(task) -> str:
    """generation_log 中页面正文的来源：page_texts（新）/ legacy（旧格式）/ none。"""
    log = getattr(task, 'generation_log', '') or ''
    if STRUCTURED_PAGE_START not in log:
        return 'none'
    return 'page_texts' if STRUCTURED_PAGE_END in log else 'legacy'


def _tags(case) -> list:
    tags = getattr(case, 'tags', None) or []
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except Exception:  # noqa: BLE001
            tags = []
    return [str(t) for t in tags if t]


def _rule_coverage(model: dict, cases) -> dict:
    rule_ids = [str(r.get('id') or '').strip()
                for r in (model.get('business_rules') or []) if isinstance(r, dict)]
    rule_ids = [r for r in rule_ids if r]
    covered = set()
    for case in cases:
        for tag in _tags(case):
            if tag.startswith('rule:'):
                covered.add(tag[5:].strip())
    covered_in_model = {r for r in rule_ids if r in covered}
    missing = [r for r in rule_ids if r not in covered]
    return {
        'total': len(rule_ids),
        'covered': len(covered_in_model),
        'percent': round(100.0 * len(covered_in_model) / len(rule_ids), 1) if rule_ids else 0.0,
        'missing': missing,
    }


def _state_transition_coverage(model: dict, cases) -> dict:
    total = 0
    covered = 0
    detail = []
    for sm in (model.get('state_machines') or []):
        if not isinstance(sm, dict):
            continue
        entity = str(sm.get('entity') or '').strip() or '(未命名实体)'
        for tr in (sm.get('transitions') or []):
            if not isinstance(tr, dict):
                continue
            frm = str(tr.get('from') or '').strip()
            to = str(tr.get('to') or '').strip()
            if not frm or not to:
                continue
            total += 1
            hit = False
            for case in cases:
                blob = ' '.join([
                    str(getattr(case, 'title', '') or ''),
                    str(getattr(case, 'description', '') or ''),
                    str(getattr(case, 'steps', '') or ''),
                ])
                if frm in blob and to in blob:
                    hit = True
                    break
            covered += 1 if hit else 0
            detail.append({'entity': entity, 'from': frm, 'to': to, 'covered': hit})
    return {'total': total, 'covered': covered, 'detail': detail}


# 跳转类标题标记：标题含「跳转至/跳转到」的用例是页面间导航（如「验证从A点击B跳转至C」），
# 不属于真实业务操作，不计入「业务实体用例」（批次6 口径优化，验收报告 §五-2）
NAV_JUMP_MARKERS = ('跳转至', '跳转到')


def _keyword_list(keywords) -> list:
    return [k.strip() for k in keywords.split(',') if k.strip()]


def _case_blob(case) -> str:
    return str(getattr(case, 'title', '') or '') + ' ' + str(getattr(case, 'description', '') or '')


def _is_nav_jump_title(case) -> bool:
    title = str(getattr(case, 'title', '') or '')
    return not title.upper().startswith('NAV_') and any(m in title for m in NAV_JUMP_MARKERS)


def _business_entity_cases(cases, keywords) -> list:
    kw = _keyword_list(keywords)
    hits = []
    for case in cases:
        title = str(getattr(case, 'title', '') or '')
        if title.upper().startswith('NAV_') or any(m in title for m in NAV_JUMP_MARKERS):
            continue
        if any(k in _case_blob(case) for k in kw):
            hits.append(case)
    return hits


class Command(BaseCommand):
    help = '功能用例深度验收指标（只读）：规则覆盖率 / 状态流转 / 跨页 / 业务实体 / 评审 / 用例总数'

    def add_arguments(self, parser):
        parser.add_argument('--run', action='append', dest='run_ids', default=[],
                            help='PipelineRun id（UUID 或整型），可重复传多个')
        parser.add_argument('--list', action='store_true', dest='list_runs',
                            help='列出最近 20 条 PipelineRun（id / 名称 / 状态 / 来源）后退出')
        parser.add_argument('--json', dest='json_path', default='',
                            help='把结构化结果写到该文件（UTF-8 JSON）')
        parser.add_argument('--business-keywords', dest='keywords', default=DEFAULT_BUSINESS_KEYWORDS,
                            help=f'业务实体关键词，逗号分隔（默认 {DEFAULT_BUSINESS_KEYWORDS}）')

    def _resolve_run(self, raw: str):
        from apps.pipeline.models import PipelineRun
        run = PipelineRun.objects.filter(id=raw).first()
        if run is not None:
            return run
        # 允许传 created_at 序号：按创建时间排序后的第 N 条（1-based）
        try:
            n = int(raw)
        except ValueError:
            raise CommandError(f'PipelineRun 不存在：{raw}')
        qs = PipelineRun.objects.order_by('created_at')
        if 1 <= n <= qs.count():
            return qs[n - 1]
        raise CommandError(f'PipelineRun 不存在：{raw}')

    def handle(self, *args, **options):
        if options['list_runs']:
            self._list_runs()
            return
        run_ids = options['run_ids']
        if not run_ids:
            raise CommandError('请传 --run <pipeline_run_id>（或 --list 查看可用 run）')

        from apps.testcases.models import TestCase

        report = {'runs': []}
        for raw in run_ids:
            run = self._resolve_run(raw)
            report['runs'].append(self._collect(run, TestCase, options['keywords']))

        self._print(report)
        json_path = options.get('json_path')
        if json_path:
            with open(json_path, 'w', encoding='utf-8') as fh:
                json.dump(report, fh, ensure_ascii=False, indent=2)
            self.stdout.write(f'\nJSON 已写入：{json_path}')

    # ── 采集 ──────────────────────────────────────────────
    def _collect(self, run, TestCase, keywords) -> dict:
        from apps.requirement_analysis.models import TestCaseGenerationTask
        from apps.reviews.models import TestCaseReview

        artifacts = run.artifacts or {}
        model = artifacts.get('business_model') or {}
        testcase_ids = list(artifacts.get('testcase_ids') or [])
        business_case_ids = list(artifacts.get('business_case_ids') or [])
        all_ids = list(dict.fromkeys(testcase_ids + business_case_ids))
        cases = list(TestCase.objects.filter(id__in=all_ids))
        biz_cases = list(TestCase.objects.filter(id__in=business_case_ids)) if business_case_ids else []

        rule_cov = _rule_coverage(model, cases)
        state_cov = _state_transition_coverage(model, cases)
        cross_page = [c for c in cases if 'cross_page_candidate' in _tags(c)]
        entity_hits = _business_entity_cases(cases, keywords)
        # 口径透明：统计「若不过滤会被计入」的跳转类用例（标题含跳转标记且命中关键词）
        kw_list = _keyword_list(keywords)
        nav_jump_hits = [c for c in cases
                         if _is_nav_jump_title(c)
                         and any(k in _case_blob(c) for k in kw_list)]

        # 评审：只有状态，没有数值分
        review_id = artifacts.get('review_id')
        review = TestCaseReview.objects.filter(id=review_id).first() if review_id else None
        review_info = {
            'review_id': review_id,
            'status': getattr(review, 'status', '') or '',
            'testcase_count': review.testcases.count() if review is not None else 0,
            'note': '_auto_review 只做自动通过，无结构化评分（v2 §五「评审分数」在当前系统不可采集）',
        }

        # 页面正文来源（ai_recognition 才有）；artifacts['requirement_task_id'] 存的是 task.task_id（services.py:1555）
        task = None
        task_id = artifacts.get('requirement_task_id')
        if task_id:
            task = TestCaseGenerationTask.objects.filter(task_id=task_id).first()
        source = _page_text_source(task) if task is not None else 'n/a'

        return {
            'run_id': str(run.id),
            'name': run.name,
            'status': run.status,
            'source': run.source,
            'error_message': getattr(run, 'error_message', '') or '',
            'failed_stage': artifacts.get('failed_stage') or '',
            'reaped_by': artifacts.get('reaped_by') or '',
            'project': str(run.project_id),
            'page_text_source': source,
            'business_model': {
                'entities': len(model.get('entities') or []),
                'business_rules': len(model.get('business_rules') or []),
                'state_machines': len(model.get('state_machines') or []),
            },
            'rule_coverage': rule_cov,
            'state_transition_coverage': {
                'total': state_cov['total'],
                'covered': state_cov['covered'],
                'detail': state_cov['detail'],
            },
            'cross_page_cases': len(cross_page),
            'business_entity_cases': len(entity_hits),
            'business_entity_titles': [c.title for c in entity_hits[:20]],
            'nav_jump_filtered': len(nav_jump_hits),
            'nav_jump_filtered_titles': [c.title for c in nav_jump_hits[:10]],
            'review': review_info,
            'case_counts': {
                'testcase_ids': len(testcase_ids),
                'business_case_ids': len(business_case_ids),
                'total': len(all_ids),
                'business_deep_tagged': sum(1 for c in cases if 'business_deep' in _tags(c)),
                'nav_prefixed': sum(1 for c in cases if str(c.title or '').upper().startswith('NAV_')),
            },
        }

    # ── 输出 ──────────────────────────────────────────────
    def _list_runs(self):
        from apps.pipeline.models import PipelineRun
        runs = PipelineRun.objects.order_by('-created_at')[:20]
        if not runs:
            self.stdout.write('（没有 PipelineRun 记录）')
            return
        self.stdout.write(f'{"#":>3}  {"id":38}  {"状态":10}  {"来源":16}  名称')
        for i, r in enumerate(runs, 1):
            self.stdout.write(f'{i:>3}  {str(r.id):38}  {r.status:10}  {r.source:16}  {r.name}')

    def _print(self, report):
        w = self.stdout.write
        for run in report['runs']:
            w('=' * 78)
            w(f"流水线：{run['name']}  [{run['status']} / {run['source']}]  id={run['run_id']}")
            if run.get('error_message') or run.get('reaped_by'):
                w(f"失败信息：{run.get('error_message') or '（无 error_message）'}"
                  + (f"  ── 由 {run.get('reaped_by')} 外部改判（改判时阶段：{run.get('failed_stage') or '?'}）"
                     if run.get('reaped_by') else ''))
            w(f"页面正文来源：{run['page_text_source']}")
            bm = run['business_model']
            w(f"业务模型：实体 {bm['entities']}  规则 {bm['business_rules']}  状态机 {bm['state_machines']}")
            rc = run['rule_coverage']
            w(f"[1] 规则覆盖率：{rc['covered']}/{rc['total']} = {rc['percent']}%"
              + (f"   缺：{', '.join(rc['missing'][:10])}" if rc['missing'] else ''))
            sc = run['state_transition_coverage']
            w(f"[2] 状态流转覆盖：{sc['covered']}/{sc['total']}")
            for d in sc['detail']:
                w(f"      {'✓' if d['covered'] else '✗'} {d['entity']}: {d['from']} → {d['to']}")
            w(f"[3] 跨页业务流用例（cross_page_candidate）：{run['cross_page_cases']}（P1 未实施，仅记录）")
            w(f"[4] 业务实体用例：{run['business_entity_cases']}")
            w(f"    （口径：排除 NAV_ 前缀与「跳转至/跳转到」标题，本次过滤跳转类 {run['nav_jump_filtered']} 条）")
            for t in run['business_entity_titles']:
                w(f"      · {t}")
            rv = run['review']
            w(f"[5] 评审：status={rv['status']}  纳入用例 {rv['testcase_count']}  review_id={rv['review_id']}")
            w(f"    {rv['note']}")
            cc = run['case_counts']
            w(f"[6] 用例总数：{cc['total']}（首批 {cc['testcase_ids']} + 第二批 {cc['business_case_ids']}；"
              f"business_deep 标签 {cc['business_deep_tagged']}，NAV_ 前缀 {cc['nav_prefixed']}）")
        w('=' * 78)
