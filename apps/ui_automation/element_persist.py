"""AI 链路元素沉淀：把浏览器 Agent 采集的可交互元素快照落库到项目元素库。

2026-12-16：AI 页面识别（ai_recognition）链路的 Agent 访问目标系统后，
此前只产出用例文本，页面元素被丢弃——编排时项目元素库为空，被迫重走
流水线探索。本模块把 capture_interactive_elements 采集的快照
（{'url','page_id','title','elements':[...]}，元素含 locator/strategy/value）
去重写入 ui_automation.Element，命名与来源标注与流水线 _ensure_element
同规则，保证两条链路沉淀的元素可互相复用。
"""
import logging

logger = logging.getLogger(__name__)

# 单页入库上限：AI 识别关心的是业务页骨架（菜单/列表/表单），
# 无上限的超长列表页会把元素库撑爆（80 个足够覆盖一屏业务元素）。
MAX_ELEMENTS_PER_PAGE = 80


def persist_page_elements(project, user, page_elements, source_label='AI页面识别'):
    """把页面元素快照写入项目元素库。

    Args:
        project: apps.projects.Project 实例（必填，元素按项目隔离）。
        user: 创建人（Element.created_by）。
        page_elements: [{'url','page_id','title','elements':[...]}]，
            元素为 site_explorer._finalize_elements 产出（含 locator dict）。
        source_label: 元素描述里的来源标注。

    Returns:
        {'created': int, 'reused': int, 'skipped': int, 'pages': int}
    """
    from .models import Element, LocatorStrategy

    if project is None or user is None:
        return {'created': 0, 'reused': 0, 'skipped': 0, 'pages': 0}

    created = reused = skipped = 0
    pages = 0
    for snap in page_elements or []:
        if not isinstance(snap, dict):
            continue
        page_url = str(snap.get('url') or '')[:200]
        title = str(snap.get('title') or '')[:60]
        if not page_url:
            continue
        pages += 1
        for raw in (snap.get('elements') or [])[:MAX_ELEMENTS_PER_PAGE]:
            if not isinstance(raw, dict):
                continue
            loc = raw.get('locator') or {}
            value = str(loc.get('value') or '').strip()
            if not value:
                skipped += 1
                continue
            strategy_name = str(loc.get('strategy') or 'css')
            backups = loc.get('backups') or []
            ls, _ = LocatorStrategy.objects.get_or_create(
                name=strategy_name, defaults={'description': strategy_name})
            tag = str(raw.get('tag') or '').lower()
            type_map = {
                'input': 'INPUT', 'textarea': 'INPUT',
                'button': 'BUTTON',
                'a': 'LINK',
                'select': 'DROPDOWN',
                'checkbox': 'CHECKBOX', 'radio': 'RADIO',
                'table': 'TABLE', 'form': 'FORM',
            }
            elem_type = type_map.get(tag, 'CONTAINER')
            label = str(raw.get('text') or raw.get('name')
                        or raw.get('placeholder') or tag or '元素')[:80]
            name = f'{label}@{page_url}'
            _, was_created = Element.objects.get_or_create(
                project=project, page=page_url, name=name,
                defaults={
                    'element_type': elem_type,
                    'locator_strategy': ls,
                    'locator_value': value,
                    'backup_locators': backups or None,
                    'created_by': user,
                    'description': f'{source_label}自动采集：{tag} {label}'
                                   + (f'（{title}）' if title else ''),
                },
            )
            if was_created:
                created += 1
            else:
                reused += 1
    if created or reused:
        logger.info(
            f"[元素沉淀] project={getattr(project, 'name', project)} "
            f"来源={source_label}：新建 {created}，复用 {reused}，"
            f"无定位器跳过 {skipped}，覆盖页面 {pages}")
    return {'created': created, 'reused': reused,
            'skipped': skipped, 'pages': pages}
