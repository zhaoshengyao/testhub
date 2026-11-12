# -*- coding: utf-8 -*-
"""安全扫描执行编排（方案 §6.2 执行流）。

多引擎**串行**跑（同一 target_type 的引擎合并进一次 ScanRun），每个引擎一个子进程，
解析出的 Finding 边扫边落库并推 WS（前端"边扫边出结果"）。

与性能模块的三点差异：
1. 引擎可能**不可用**或**目标类型不匹配** —— 一律降级并在 ``engine_status`` 记录原因，绝不静默；
2. 每个引擎的 cwd 不同（前端 SCA 要进 frontend/，Python SCA 要在项目根找 requirements.txt），
   所以 ``LongRunningTaskRunner(cwd=...)`` 必须显式指定；
3. 引擎实际扫描文件数为 0 是**异常信号**（工具没扫到东西），单独记在 ``engine_files`` 供前端告警。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Dict, List, Optional

from django.db import connection
from django.utils import timezone

from apps.core import long_task as lt
from apps.core.env_shim import ProjectEnvironmentShim
from apps.core.ws_protocol import push_log, push_sample

from .adapters import get_adapter, resolve_scan_dir
from .models import (
    ENGINE_API_SECURITY,
    ENGINE_NPM_AUDIT,
    SEVERITY_INFO,
    SEVERITY_MEDIUM,
    ApiSecurityRule,
    Finding,
    FindingIgnore,
    ScanRun,
    ScanTask,
)

logger = logging.getLogger(__name__)

MODULE = 'security'

#: 单个引擎最多落库多少条 Finding。防止规则过宽时把库撑爆（超出部分丢弃并记日志）
MAX_FINDINGS_PER_ENGINE = 2000

SEVERITY_KEYS = ('critical', 'high', 'medium', 'low', 'info')


def _empty_counts() -> Dict[str, int]:
    return {k: 0 for k in SEVERITY_KEYS}


def _effective_ignore_fingerprints(project) -> set:
    """当前**仍在生效**的白名单指纹（``expires_at`` 已过期的自动排除）。

    两个落库位点（代码引擎 :func:`run_scan` / 接口安全 :func:`run_api_security_scan`）
    **必须共用这一个入口**。各写一份裸查询的后果：只给其中一处加了过期过滤，
    另一处会让「临时加白 N 天」静默退化成永久压制（无告警、无痕迹）。
    """
    return set(FindingIgnore.effective_fingerprints(project))


def run_scan(run: ScanRun) -> Dict[str, Any]:
    """执行一次扫描（阻塞）。由 Celery task 在 longrun 队列调用。

    :return: ``{'status', 'counts', 'engine_status', 'engine_files', 'artifacts', 'error'}``
    """
    cfg = run.config_snapshot or {}
    target_type = cfg.get('target_type', 'code')

    # S4：接口安全**不走子进程**。adapter 框架的契约是「子进程 + stdout JSON」，
    # 而接口安全是纯 Python 的 HTTP 重放 + 判定，硬塞进 adapter 会同时扭曲两层设计。
    if target_type == ScanTask.TARGET_API:
        return run_api_security_scan(run)

    engines: List[str] = list(cfg.get('engines') or [])
    scan_path = cfg.get('scan_path') or '.'
    task_config: Dict = cfg.get('config') or {}
    #: 每引擎可单独指定路径：{"npm_audit": "frontend"}
    per_engine_paths: Dict = cfg.get('paths') or {}

    main_run_dir = lt.ensure_run_dir(MODULE, run.id)
    artifacts_dir = lt.artifacts_dir(MODULE, run.id)

    counts = _empty_counts()
    engine_status: Dict[str, str] = {}
    engine_files: Dict[str, int] = {}
    error_parts: List[str] = []

    # 白名单指纹：命中即置为 ignored（跨次扫描持续生效；已过期的除外）
    ignore_fps = _effective_ignore_fingerprints(run.project)

    def _on_event(event: Dict[str, Any]) -> None:
        from apps.core.ws_protocol import push_task_event
        push_task_event(MODULE, run.id, event)

    if not engines:
        return {
            'status': lt.STATUS_FAILED, 'counts': counts, 'engine_status': {},
            'engine_files': {}, 'artifacts': {}, 'error': '未指定任何扫描引擎',
        }

    cancelled = False
    for engine in engines:
        if lt.cancel_requested(main_run_dir):
            cancelled = True
            break

        adapter = get_adapter(engine)
        if adapter is None:
            engine_status[engine] = 'skipped:未知引擎'
            continue
        if target_type not in adapter.target_types:
            engine_status[engine] = f'skipped:目标类型不匹配({target_type})'
            continue

        ok, reason = adapter.available()
        if not ok:
            # 降级不静默：原因要能在前端"工具健康/执行详情"里看到
            engine_status[engine] = f'skipped:{reason}'
            push_log(MODULE, run.id, f'引擎 {adapter.display} 跳过：{reason}', level='warning')
            continue

        # 每个引擎独立 cwd：命令里的 "." 与相对 requirements.txt 都依赖它
        rel = per_engine_paths.get(engine) or scan_path
        if engine == ENGINE_NPM_AUDIT and not per_engine_paths.get(engine):
            rel = per_engine_paths.get(engine) or 'frontend'
        try:
            eng_dir = resolve_scan_dir(rel)
        except ValueError as exc:
            engine_status[engine] = f'skipped:{exc}'
            error_parts.append(f'{engine}: {exc}')
            continue

        try:
            cmd = adapter.build_command(eng_dir, task_config)
        except RuntimeError as exc:
            # tool_registry 在工具不可用时抛 RuntimeError
            engine_status[engine] = f'skipped:{exc}'
            error_parts.append(f'{engine}: {exc}')
            continue

        push_log(MODULE, run.id, f'开始扫描：{adapter.display}（{eng_dir}）')

        eng_run_dir = lt.ensure_run_dir(MODULE, f'{run.id}_{engine}')
        runner = lt.LongRunningTaskRunner(
            cmd, eng_run_dir, cwd=eng_dir, timeout=adapter.timeout, on_event=_on_event,
        )

        finished = threading.Event()

        def _watch_cancel() -> None:
            while not finished.is_set():
                if lt.cancel_requested(main_run_dir):
                    runner.cancel(reason='用户取消')
                    break
                time.sleep(0.5)

        watcher = threading.Thread(target=_watch_cancel, daemon=True, name=f'sec-cancel-{engine}')
        runner.start()
        if runner.process is not None:
            watcher.start()

        try:
            runner.wait()
        finally:
            finished.set()
            if watcher.is_alive():
                watcher.join(timeout=1)
            # 采样/回调可能持有自己的 DB 连接，显式关闭避免 SQLite 句柄悬挂
            try:
                connection.close()
            except Exception:  # noqa: BLE001
                pass

        stdout = runner.stdout_text()
        if runner.status == lt.STATUS_CANCELLED:
            engine_status[engine] = 'cancelled'
            cancelled = True
            break

        # 退出码非 0 不一定是真失败：pip-audit/npm audit 在"发现漏洞"时也会返回非 0。
        # 因此判定依据是"有没有解析出 JSON"，而不是 returncode。
        n_files = adapter.scanned_files(stdout)
        engine_files[engine] = n_files

        try:
            parsed = list(adapter.parse_output(stdout))
        except Exception as exc:  # noqa: BLE001
            engine_status[engine] = f'failed:解析输出失败 {exc}'
            error_parts.append(f'{engine}: 解析失败 {exc}')
            logger.exception('引擎输出解析失败 engine=%s run=%s', engine, run.id)
            continue

        if not parsed:
            # 先分辨「输出不可解析」与「真没扫到文件」：两者排查方向完全相反。
            # 前者是工具/管道问题（输出截断、引擎异常退出），后者才是路径或
            # .gitignore 配置问题。混为一谈会把用户引向错误的排查方向。
            parse_err = adapter.output_parse_error(stdout)
            if parse_err:
                engine_status[engine] = f'failed:{parse_err}'
                error_parts.append(f'{engine}: {parse_err}')
                logger.warning('引擎输出不可解析 engine=%s run=%s stdout_len=%d',
                               engine, run.id, len(stdout or ''))
                continue
            # n_files: 0=扫描了 0 个文件（异常），-1=引擎不告知此信息（视为正常）
            if n_files == 0:
                engine_status[engine] = 'warn:未扫描到任何文件（检查路径/是否被 gitignore 排除）'
                error_parts.append(f'{engine}: 扫描到 0 个文件')
            else:
                engine_status[engine] = 'ok'
            continue

        saved = 0
        for item in parsed:
            if saved >= MAX_FINDINGS_PER_ENGINE:
                logger.warning('引擎 %s 结果超过上限 %s，已截断 run=%s',
                               engine, MAX_FINDINGS_PER_ENGINE, run.id)
                break
            severity = item.get('severity') or SEVERITY_INFO
            fp = Finding.make_fingerprint(
                item.get('engine', engine), item.get('rule_id', ''),
                item.get('target', ''), item.get('location', ''),
            )
            obj, created = Finding.objects.get_or_create(
                run=run, fingerprint=fp,
                defaults={
                    'project': run.project,
                    'engine': item.get('engine', engine),
                    'rule_id': item.get('rule_id', ''),
                    'severity': severity,
                    'raw_severity': item.get('raw_severity', ''),
                    'title': item.get('title', '')[:500],
                    'description': item.get('description', ''),
                    'target': item.get('target', ''),
                    'location': item.get('location', ''),
                    'cwe': item.get('cwe', ''),
                    'cve': item.get('cve', ''),
                    'status': Finding.STATUS_IGNORED if fp in ignore_fps else Finding.STATUS_OPEN,
                    'raw': item.get('raw') or {},
                },
            )
            if not created:
                continue
            saved += 1
            counts[severity] = counts.get(severity, 0) + 1
            # 实时推送：前端"边扫边出结果"
            push_sample(MODULE, run.id, {
                'id': obj.id, 'engine': obj.engine, 'severity': severity,
                'title': obj.title, 'target': obj.target, 'location': obj.location,
                'rule_id': obj.rule_id, 'cve': obj.cve, 'status': obj.status,
            })

        engine_status[engine] = 'ok'
        push_log(MODULE, run.id, f'{adapter.display} 完成，新增 {saved} 条漏洞')

    if cancelled:
        status = lt.STATUS_CANCELLED
    elif error_parts:
        # 部分引擎失败：整体仍算 success（有结果产出），但错误要留在 error_message 里
        status = lt.STATUS_SUCCESS
    else:
        status = lt.STATUS_SUCCESS

    return {
        'status': status,
        'counts': counts,
        'engine_status': engine_status,
        'engine_files': engine_files,
        'artifacts': {'dir': str(artifacts_dir)},
        'error': '；'.join(error_parts),
    }


# --------------------------------------------------------------------------- #
# S4 · 接口安全测试（自研，纯 Python，无子进程）
# --------------------------------------------------------------------------- #

#: 把 ``projects.ProjectEnvironment`` 伪装成 ``api_testing.Environment`` 的适配器。
#: 实现统一在 ``apps.core.env_shim``（性能模块也要用同一适配，避免同一语义两份实现），
#: 这里保留 ``_EnvShim`` 名字以兼容既有引用与测试。
_EnvShim = ProjectEnvironmentShim


def _truthy(value: Any) -> bool:
    """宽松布尔解析：前端表单/JSON 传进来的可能是 ``'true'`` / ``'1'`` / ``'yes'``。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in ('1', 'true', 'yes', 'on')


def is_production_environment(env) -> bool:
    """生产环境判据（方案 §5.2）。

    用**显式字段**而不是名字/URL 关键词启发式 —— 后者换个命名就失效，
    而这条判据是防误伤生产的唯一硬拦截（风险 S4-2，等级高）。
    """
    return bool(getattr(env, 'is_production', False))


def resolve_target_environment(run: ScanRun, cfg: Dict[str, Any]):
    """定位目标环境：优先 ``config_snapshot.environment_id``，回退 ``task.environment``。

    环境必须属于本 Run 的项目 —— 否则可通过构造 environment_id 探测他人环境。
    """
    from apps.projects.models import ProjectEnvironment

    env_id = cfg.get('environment_id')
    if not env_id and run.task_id:
        env_id = run.task.environment_id
    if not env_id:
        return None
    return ProjectEnvironment.objects.filter(id=env_id, project_id=run.project_id).first()


def load_api_rules(run: ScanRun, cfg: Dict[str, Any]):
    """加载本次要执行的接口安全规则。

    :return: ``(rules, skipped_dangerous, error)``

    过滤顺序（**先过滤后报错**，保证错误文案说得清是"没规则"还是"全被拦了"）：
    1. 启用中 + （全局内置 或 本项目自定义）；
    2. 指定 ``rule_ids`` 时只取这些；
    3. 未放行危险规则时剔除 ``risk_level='dangerous'`` 并**记录被剔除的名字**。
    """
    from django.db.models import Q

    qs = ApiSecurityRule.objects.filter(is_active=True).filter(
        Q(project__isnull=True) | Q(project_id=run.project_id)
    )
    rule_ids = [x for x in (cfg.get('rule_ids') or []) if str(x).strip()]
    if rule_ids:
        qs = qs.filter(id__in=rule_ids)

    # 只有"真的会被跳过"时才记名单 —— 放行后仍报"已跳过"会误导用户以为规则没跑
    skipped_dangerous: List[str] = []
    if not _truthy(cfg.get('allow_dangerous')):
        skipped_dangerous = list(
            qs.filter(risk_level=ApiSecurityRule.RISK_DANGEROUS).values_list('name', flat=True)
        )
        qs = qs.exclude(risk_level=ApiSecurityRule.RISK_DANGEROUS)

    rules = list(qs.order_by('category', 'name'))
    if not rules:
        if skipped_dangerous:
            return [], skipped_dangerous, (
                f'没有可执行的规则：{len(skipped_dangerous)} 条规则属危险级别，'
                '需显式勾选「允许危险规则」'
            )
        return [], skipped_dangerous, '没有可执行的接口安全规则（未选择或均已停用）'
    return rules, skipped_dangerous, ''


def run_api_security_scan(run: ScanRun) -> Dict[str, Any]:
    """执行一次接口安全扫描（HTTP 重放 + 判定，纯 Python）。

    **刻意不复用 ``ApiExecutionEngine.execute_api_request()``**（方案 §5.1）：
    它①无条件下调 ``record_history()``（每次变体写一行请求历史 → 2000 条污染）；
    ②``environment`` 形参要的是 api_testing 的 FK，而 ``ScanTask.environment`` 是
    ``projects.ProjectEnvironment``（类型不符直接抛错）；③不读 ``base_url`` 字段。
    这里改用同一引擎的三个底层 public 方法 ``render_request`` / ``send_request`` /
    ``build_response_payload`` —— 结论仍是"不改 api_testing 任何源码"。

    :return: 与 ``run_scan`` 同构的 ``{'status','counts','engine_status',
             'engine_files','artifacts','error'}``
    """
    from apps.api_testing.execution_engine import ApiExecutionEngine, ExecutionContext

    from . import api_security

    engine = ENGINE_API_SECURITY
    cfg = run.config_snapshot or {}

    main_run_dir = lt.ensure_run_dir(MODULE, run.id)
    artifacts_dir = lt.artifacts_dir(MODULE, run.id)

    counts = _empty_counts()
    engine_status: Dict[str, str] = {}
    engine_files: Dict[str, int] = {}
    error_parts: List[str] = []
    artifacts: Dict[str, Any] = {'dir': str(artifacts_dir)}
    #: 接口安全没有"扫描文件数"的概念 —— 置 -1，前端显示"不适用"而不是"⚠ 0"
    engine_files[engine] = -1

    def _result(status_: str) -> Dict[str, Any]:
        return {
            'status': status_,
            'counts': counts,
            'engine_status': engine_status,
            'engine_files': engine_files,
            'artifacts': artifacts,
            'error': '；'.join(error_parts),
        }

    def _fail(reason: str, status_: str = lt.STATUS_FAILED) -> Dict[str, Any]:
        engine_status[engine] = f'failed:{reason}'
        error_parts.append(reason)
        push_log(MODULE, run.id, reason, level='error')
        return _result(status_)

    # ---- 1. 目标环境 ----
    env = resolve_target_environment(run, cfg)
    if env is None:
        return _fail('未指定目标环境（接口安全测试必须明确 base_url 所属环境）')

    # ---- 2. 生产环境硬拦截（方案 §5.2 / 风险 S4-2，等级：高）----
    if is_production_environment(env) and not _truthy(cfg.get('allow_production')):
        return _fail('生产环境禁止执行接口安全测试')

    # ---- 3. 规则 ----
    rules, skipped_dangerous, rule_error = load_api_rules(run, cfg)
    if rule_error:
        return _fail(rule_error)
    if skipped_dangerous:
        push_log(
            MODULE, run.id,
            f'已跳过 {len(skipped_dangerous)} 条危险规则（未放行）：'
            + '、'.join(skipped_dangerous[:5])
            + ('…' if len(skipped_dangerous) > 5 else ''),
            level='warning',
        )

    # ---- 4. 待测接口 ----
    request_ids: List[int] = []
    for raw_id in (cfg.get('api_request_ids') or []):
        try:
            request_ids.append(int(raw_id))
        except (TypeError, ValueError):
            continue
    if not request_ids:
        return _fail('未指定待测接口（api_request_ids 为空）')

    from django.db.models import Q

    from apps.api_testing.models import ApiRequest

    qs = ApiRequest.objects.filter(id__in=request_ids).filter(
        # 集合为空的历史数据放行（本项目早期接口可不挂集合），挂了集合就必须同项目
        Q(collection__project_id=run.project_id) | Q(collection__isnull=True)
    )
    api_requests = list(qs)
    missing = sorted(set(request_ids) - {r.id for r in api_requests})
    if missing:
        error_parts.append(f'忽略无效或不属于本项目的接口 ID：{missing}')
        push_log(MODULE, run.id, f'忽略无效或不属于本项目的接口 ID：{missing}', level='warning')
    if not api_requests:
        return _fail('没有任何可执行的接口（ID 无效或不属于本项目）')

    # ---- 5. 执行参数 ----
    try:
        max_variants = int(cfg.get('max_variants') or api_security.MAX_VARIANTS_PER_RUN)
    except (TypeError, ValueError):
        max_variants = api_security.MAX_VARIANTS_PER_RUN
    max_variants = max(1, min(max_variants, api_security.MAX_VARIANTS_PER_RUN))
    try:
        delay = float(cfg.get('delay') if cfg.get('delay') is not None else api_security.DEFAULT_DELAY)
    except (TypeError, ValueError):
        delay = api_security.DEFAULT_DELAY
    # 上限 10s：配错了也不该把一次扫描拖成永不结束
    delay = max(0.0, min(delay, 10.0))
    use_baseline = _truthy(cfg.get('compare_baseline', True))
    need_baseline = use_baseline and api_security.needs_baseline([r.category for r in rules])

    ignore_fps = _effective_ignore_fingerprints(run.project)

    ctx = ExecutionContext.from_environment(_EnvShim(env), project_id=run.project_id)
    exec_engine = ApiExecutionEngine()

    variants_run = 0
    hits = 0
    suppressed = 0
    send_errors = 0
    sent_ok = 0
    first_send_error = ''
    capped = False
    cancelled = False
    per_rule: Dict[str, Dict[str, int]] = {}

    def _send(api_request, overrides):
        """真正发一次 HTTP 请求。``sent_ok`` 在这里自增 —— 复用基线响应**不算**发请求，
        在调用点自增会把「实际请求数」虚报成 2 倍（排查时会被带偏）。"""
        nonlocal sent_ok
        rendered = exec_engine.render_request(api_request, ctx, overrides=overrides)
        response, elapsed = exec_engine.send_request(rendered['request_kwargs'])
        payload = exec_engine.build_response_payload(response)
        sent_ok += 1
        return rendered, response, payload, elapsed

    push_log(
        MODULE, run.id,
        f'接口安全测试开始：{len(api_requests)} 个接口 × {len(rules)} 条规则'
        f'（环境 {env.name}，间隔 {delay}s，基线比对 {"开" if need_baseline else "关"}）',
    )

    for api_request in api_requests:
        if cancelled:
            break

        base_request = {
            'method': api_request.method,
            'url': api_request.url,
            'headers': api_request.headers,
            'params': api_request.params,
            'body': api_request.body,
        }

        # 基线：未注入的原样请求。用途①抑制"接口本来就返回报错文案"的误报；
        # 用途②给 unauth 的"无凭证"变体直接复用响应，省掉一次重复请求。
        baseline: Optional[Dict[str, Any]] = None
        baseline_response = None
        if need_baseline:
            if lt.cancel_requested(main_run_dir):
                cancelled = True
                break
            try:
                baseline_response = _send(api_request, {})
                _r, resp_b, payload_b, _e = baseline_response
                baseline = {
                    'status_code': resp_b.status_code,
                    'body': payload_b.get('body') or '',
                }
            except Exception as exc:  # noqa: BLE001
                send_errors += 1
                first_send_error = first_send_error or f'{type(exc).__name__}: {exc}'
                logger.warning('接口安全基线请求失败 run=%s req=%s: %s', run.id, api_request.id, exc)
            if delay:
                time.sleep(delay)

        for rule in rules:
            if cancelled or capped:
                break
            stat = per_rule.setdefault(f'{rule.category}#{rule.id}', {'variants': 0, 'hits': 0})

            rule_spec = {
                'category': rule.category,
                'payload_template': rule.payload_template,
                'matcher': rule.matcher,
            }
            all_variants = api_security.generate_variants(base_request, rule_spec)
            if not all_variants:
                continue

            left = max_variants - variants_run
            if len(all_variants) > left:
                variants = all_variants[:max(0, left)]
                capped = True
                engine_status[engine] = (
                    f'warn:已达变体上限（{max_variants}），后续规则未执行，结果不完整'
                )
                push_log(
                    MODULE, run.id,
                    f'已达变体上限 {max_variants}，停止生成新变体（结果不完整）',
                    level='warning',
                )
                if not variants:
                    break
            else:
                variants = all_variants

            for variant in variants:
                if lt.cancel_requested(main_run_dir):
                    cancelled = True
                    break

                variants_run += 1
                stat['variants'] += 1
                overrides = variant.get('overrides') or {}

                if not overrides and baseline_response is not None:
                    # 与基线完全相同的请求（unauth 且原本就没带凭证头）→ 复用响应
                    _rendered, response, resp_payload, _elapsed = baseline_response
                else:
                    try:
                        _rendered, response, resp_payload, _elapsed = _send(
                            api_request, overrides)
                    except Exception as exc:  # noqa: BLE001
                        send_errors += 1
                        first_send_error = first_send_error or f'{type(exc).__name__}: {exc}'
                        logger.warning(
                            '接口安全变体请求失败 run=%s req=%s rule=%s: %s',
                            run.id, api_request.id, rule.id, exc,
                        )
                        if delay:
                            time.sleep(delay)
                        continue

                status_code = response.status_code
                body = resp_payload.get('body') or ''
                hit, reason = api_security.judge_response(
                    rule.category, rule.matcher,
                    status_code=status_code, body=body, json_body=resp_payload.get('json'),
                )

                # 注入后响应与"未注入"基线一字不差 → 注入没生效，判为误报并丢弃。
                # 只对注入式类别生效（unauth/idor 的命中条件本身就是"响应无差别"）。
                if hit and api_security.should_suppress_by_baseline(
                    rule.category, status_code, body, baseline
                ):
                    suppressed += 1
                    if delay:
                        time.sleep(delay)
                    continue

                if hit:
                    target = f'{api_request.method} {api_request.url}'
                    location = variant.get('location') or ''
                    fp = Finding.make_fingerprint(engine, str(rule.id), target, location)
                    obj, created = Finding.objects.get_or_create(
                        run=run, fingerprint=fp,
                        defaults={
                            'project': run.project,
                            'engine': engine,
                            'rule_id': str(rule.id),
                            'severity': rule.severity or SEVERITY_MEDIUM,
                            'title': (
                                f'[{rule.get_category_display()}] {rule.name}'
                                f' @ {api_request.name}'
                            )[:500],
                            'description': reason,
                            'target': target[:500],
                            'location': location[:500],
                            'cwe': api_security.CATEGORY_CWE.get(rule.category, ''),
                            'cve': '',
                            'status': (
                                Finding.STATUS_IGNORED if fp in ignore_fps else Finding.STATUS_OPEN
                            ),
                            'raw': api_security.build_evidence(
                                method=api_request.method,
                                url=_rendered.get('url', api_request.url),
                                headers=_rendered.get('headers') or {},
                                params=_rendered.get('params') or {},
                                body=_rendered.get('body'),
                                status_code=status_code,
                                response_body=body,
                                response_headers=resp_payload.get('headers') or {},
                                elapsed_ms=_elapsed,
                                category=rule.category,
                                rule_id=rule.id,
                                injection=variant.get('injection') or {},
                                reason=reason,
                            ),
                        },
                    )
                    if created:
                        hits += 1
                        stat['hits'] += 1
                        severity = rule.severity or SEVERITY_MEDIUM
                        counts[severity] = counts.get(severity, 0) + 1
                        push_sample(MODULE, run.id, {
                            'id': obj.id, 'engine': engine, 'severity': severity,
                            'title': obj.title, 'target': obj.target, 'location': obj.location,
                            'rule_id': obj.rule_id, 'cve': '', 'status': obj.status,
                        })
                        push_log(
                            MODULE, run.id,
                            f'命中漏洞：{rule.name} → {api_request.name} {location}',
                            level='warning',
                        )

                if delay:
                    time.sleep(delay)

    # ---- 6. 收尾 ----
    if send_errors:
        error_parts.append(
            f'{send_errors} 个变体请求失败（首个错误：{first_send_error}）'
        )
        push_log(MODULE, run.id, f'{send_errors} 个变体请求失败', level='warning')

    if cancelled:
        engine_status[engine] = 'cancelled'
        status_: str = lt.STATUS_CANCELLED
    elif sent_ok == 0 and send_errors:
        # 一个请求都没成功 → 环境不可达/配置错误。必须显式失败：
        # 报"ok + 0 命中"会让用户把"打不出去"误读成"没有漏洞"（09-11 教训）。
        failed_reason = f'所有请求均失败（{first_send_error}）'
        engine_status[engine] = f'failed:{failed_reason}'
        error_parts.append(failed_reason)
        status_ = lt.STATUS_FAILED
    elif capped:
        # engine_status 已在循环里写成 warn（保留那里更具体的文案），这里只补 error_message
        error_parts.append(f'已达变体上限 {max_variants}，部分规则未执行完，结果不完整')
        status_ = lt.STATUS_SUCCESS
    else:
        engine_status[engine] = 'ok'
        status_ = lt.STATUS_SUCCESS

    summary = {
        'engine': engine,
        'environment': {
            'id': env.id, 'name': env.name, 'base_url': env.base_url,
            'is_production': is_production_environment(env),
        },
        'target_type': ScanTask.TARGET_API,
        'requests': len(api_requests),
        'rules': len(rules),
        'variants_run': variants_run,
        'requests_ok': sent_ok,
        'findings': hits,
        'suppressed_by_baseline': suppressed,
        'send_errors': send_errors,
        'capped': capped,
        'cancelled': cancelled,
        'max_variants': max_variants,
        'delay': delay,
        'compare_baseline': need_baseline,
        'allow_dangerous': _truthy(cfg.get('allow_dangerous')),
        'skipped_dangerous': skipped_dangerous,
        'per_rule': per_rule,
        'generated_at': timezone.now().isoformat(),
    }
    try:
        summary_path = artifacts_dir / 'api_security_summary.json'
        summary_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8',
        )
        artifacts['summary'] = str(summary_path)
    except OSError as exc:  # noqa: BLE001
        logger.warning('接口安全摘要写入失败 run=%s: %s', run.id, exc)

    push_log(
        MODULE, run.id,
        f'接口安全测试结束：{variants_run} 个变体，命中 {hits} 条'
        f'（基线抑制 {suppressed}，请求失败 {send_errors}）',
    )
    return _result(status_)
