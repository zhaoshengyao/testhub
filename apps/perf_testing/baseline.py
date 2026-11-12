# -*- coding: utf-8 -*-
"""性能基线对比与趋势（P4-b）—— **纯计算**，不碰 ORM 查询、不碰 DRF。

为什么单独成模块：对比要读两份 ``stats_summary``、按一张固定的**指标映射表**算
Δ / Δ% / 方向 / 是否越阈。这张表如果散落在视图、序列化器、前端三处，就必然分叉
（本项目最贵的教训之一：**同一语义别写两遍**）。

两条铁律落在这里：

1. **键名映射集中一处**：``stats_summary`` 里的键是 locust 口径（``p95`` / ``rps`` /
   ``fail_ratio`` …，见 ``services.parse_stats_csv``），而 ``threshold_rules`` 里的键是
   业务口径（``p95_ms`` / ``p99_ms`` / ``fail_ratio`` / ``rps_min``）—— 两者的对应
   关系**只在本文件**声明一次。
2. **方向语义集中一处**：延迟类"变大 = 变坏"，吞吐类"变小 = 变坏"，失败率
   "变大 = 变坏"。前端只消费 ``direction`` / ``breached``，不自己再判一次。

⚠️ 改动 ``services.parse_stats_csv`` / ``parse_history_row`` 的**键名**时，
本文件的 :data:`METRIC_DEFS` 必须同步重核 —— 否则对比会静默全变 "n/a"。
"""
from __future__ import annotations

VERDICT_IMPROVED = 'improved'
VERDICT_UNCHANGED = 'unchanged'
VERDICT_REGRESSED = 'regressed'
VERDICT_INCOMPARABLE = 'incomparable'

#: 指标映射表（**唯一权威**）。
#:
#: 每项字段：
#: - ``key``         前端/展示用的稳定键
#: - ``label``       中文名（与既有页面口径一致）
#: - ``unit``        单位后缀
#: - ``summary_key`` ``stats_summary`` 里的键（locust 口径）
#: - ``higher_is_worse`` True = 数值变大是恶化（延迟/失败率）；False = 变小是恶化（吞吐）
#: - ``threshold_key``  取 ``threshold_rules`` 里哪个键做**绝对阈值**判定（无则不判）
#: - ``threshold_cmp``  ``'max'`` = 目标**不得超过**阈值；``'min'`` = 目标**不得低于**阈值
#: - ``informational``  仅展示、不参与 verdict 汇总（如总请求数：受时长/提前结束影响，
#:                      把它算进"变好变坏"会得出误导性结论）
METRIC_DEFS = [
    {
        'key': 'p50', 'label': 'P50 响应时间', 'unit': 'ms', 'summary_key': 'p50',
        'higher_is_worse': True, 'threshold_key': None, 'threshold_cmp': None,
    },
    {
        'key': 'p95', 'label': 'P95 响应时间', 'unit': 'ms', 'summary_key': 'p95',
        'higher_is_worse': True, 'threshold_key': 'p95_ms', 'threshold_cmp': 'max',
    },
    {
        'key': 'p99', 'label': 'P99 响应时间', 'unit': 'ms', 'summary_key': 'p99',
        'higher_is_worse': True, 'threshold_key': 'p99_ms', 'threshold_cmp': 'max',
    },
    {
        'key': 'avg_ms', 'label': '平均响应时间', 'unit': 'ms', 'summary_key': 'avg_ms',
        'higher_is_worse': True, 'threshold_key': None, 'threshold_cmp': None,
    },
    {
        'key': 'rps', 'label': '吞吐 RPS', 'unit': 'req/s', 'summary_key': 'rps',
        'higher_is_worse': False, 'threshold_key': 'rps_min', 'threshold_cmp': 'min',
    },
    {
        'key': 'fail_ratio', 'label': '失败率', 'unit': '', 'summary_key': 'fail_ratio',
        'higher_is_worse': True, 'threshold_key': 'fail_ratio', 'threshold_cmp': 'max',
    },
    {
        'key': 'total_requests', 'label': '总请求数', 'unit': '', 'summary_key': 'total_requests',
        'higher_is_worse': False, 'threshold_key': None, 'threshold_cmp': None,
        'informational': True,
    },
]


def run_brief(run) -> dict:
    """执行记录的精简描述（对比结果里"跟什么比"的那一半信息）。"""
    return {
        'id': run.id,
        'status': run.status,
        'finished_at': run.finished_at,
        'environment': run.environment.name if run.environment_id else None,
        'scenario': run.scenario_id,
    }


def _threshold_breached(metric_def: dict, target_value, rule_value) -> bool:
    """绝对阈值判定。阈值缺失或目标值缺失 → 不判越阈（不能凭缺失值判"违规"）。"""
    if rule_value is None or target_value is None:
        return False
    try:
        rule = float(rule_value)
    except (TypeError, ValueError):
        return False

    cmp_ = metric_def.get('threshold_cmp')
    if cmp_ == 'max':
        return float(target_value) > rule
    if cmp_ == 'min':
        return float(target_value) < rule
    return False


def _compare_metric(metric_def: dict, baseline_value, target_value, threshold_rules: dict) -> dict:
    item = {
        'key': metric_def['key'],
        'label': metric_def['label'],
        'unit': metric_def.get('unit', ''),
        'informational': bool(metric_def.get('informational')),
        'baseline': baseline_value,
        'target': target_value,
        'delta': None,
        'delta_pct': None,
        'direction': 'n/a',
        'breached': False,
        'threshold': None,
        'threshold_cmp': metric_def.get('threshold_cmp'),
    }

    thr_key = metric_def.get('threshold_key')
    if thr_key:
        item['threshold'] = threshold_rules.get(thr_key)

    # 任一端缺失（N/A / 未采集）→ 单指标 n/a，不参与 verdict 汇总
    if baseline_value is None or target_value is None:
        # 即便基线缺失，绝对阈值仍可对照目标单独判（阈值本身就是"目标不得越线"）
        item['breached'] = _threshold_breached(metric_def, target_value, item['threshold'])
        return item

    delta = target_value - baseline_value
    # 除零：基线为 0 时百分比无意义 → None（绝不产出 inf/NaN）
    delta_pct = (delta / baseline_value) if baseline_value else None

    if delta == 0:
        direction = 'same'
    elif metric_def['higher_is_worse']:
        direction = 'worse' if delta > 0 else 'better'
    else:
        direction = 'worse' if delta < 0 else 'better'

    breached = _threshold_breached(metric_def, target_value, item['threshold'])

    # 相对阈值：regression_pct = 相对基线允许恶化的百分比上限。
    # ⚠️ 需要把"恶化多少"统一成**正数**（吞吐类变小才是恶化，其 delta_pct 为负），
    #    否则 rps 恶化永远不会被判越阈。
    regression_pct = threshold_rules.get('regression_pct')
    if regression_pct is not None and delta_pct is not None:
        try:
            limit = float(regression_pct)
        except (TypeError, ValueError):
            limit = None
        if limit is not None:
            worsen_ratio = delta_pct if metric_def['higher_is_worse'] else -delta_pct
            if worsen_ratio > limit:
                breached = True

    item.update({
        'delta': round(delta, 4),
        'delta_pct': None if delta_pct is None else round(delta_pct, 4),
        'direction': direction,
        'breached': breached,
    })
    return item


def compare_runs(baseline_run, target_run, threshold_rules=None) -> dict:
    """把一次目标执行与基线执行对比。

    **纯函数**：只读两个 run 对象的 ``stats_summary`` / ``status`` / ``environment``，
    不查库、不写库。任何"数据不全"的情况都降级为 ``comparable=False`` + ``warnings``
    或单指标 ``n/a``，**绝不抛异常/返回 NaN**（否则前端只能看到 500 或空表）。
    """
    threshold_rules = threshold_rules or {}
    b_summary = (baseline_run.stats_summary or {}) if baseline_run else {}
    t_summary = (target_run.stats_summary or {}) if target_run else {}

    warnings = []
    comparable = True

    if baseline_run is None or baseline_run.status != 'success' or not b_summary:
        comparable = False
        warnings.append('基线执行缺少统计汇总（可能未成功完成），无法对比')
    if target_run is None or target_run.status != 'success' or not t_summary:
        comparable = False
        warnings.append('目标执行缺少统计汇总（可能未成功完成），无法对比')

    if baseline_run is not None and target_run is not None:
        if baseline_run.environment_id != target_run.environment_id:
            warnings.append('目标执行与基线不在同一环境，结果仅供参考')
        if baseline_run.scenario_id != target_run.scenario_id:
            warnings.append('目标执行与基线不在同一场景，结果仅供参考')

    metrics = [
        _compare_metric(d, b_summary.get(d['summary_key']), t_summary.get(d['summary_key']),
                        threshold_rules)
        for d in METRIC_DEFS
    ]

    # verdict 汇总：只看"两端都有值 + 非 informational"的指标
    compared = [m for m in metrics if m['direction'] != 'n/a' and not m['informational']]
    if not compared:
        verdict = VERDICT_INCOMPARABLE
    elif any(m['direction'] == 'worse' for m in compared):
        verdict = VERDICT_REGRESSED
    elif any(m['direction'] == 'better' for m in compared):
        verdict = VERDICT_IMPROVED
    else:
        verdict = VERDICT_UNCHANGED

    return {
        'baseline_run': run_brief(baseline_run) if baseline_run is not None else None,
        'target_run': run_brief(target_run) if target_run is not None else None,
        'comparable': comparable,
        'warnings': warnings,
        'metrics': metrics,
        'verdict': verdict,
    }


def trend_point(run) -> dict:
    """趋势图的一个数据点（升序序列里的一项，可直接喂 ECharts）。"""
    summary = run.stats_summary or {}
    return {
        'run_id': run.id,
        'finished_at': run.finished_at,
        'environment_name': run.environment.name if run.environment_id else '',
        'status': run.status,
        'p95': summary.get('p95'),
        'p99': summary.get('p99'),
        'avg_ms': summary.get('avg_ms'),
        'rps': summary.get('rps'),
        'fail_ratio': summary.get('fail_ratio'),
        'duration': run.duration,
    }


def build_trend(runs) -> list:
    """把（已按时间**升序**的）run 列表转成趋势点列表。"""
    return [trend_point(r) for r in runs]
