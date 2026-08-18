"""
候选定位链回退解析（框架无关）。

录制时 Element.backup_locators 存了一条有序候选定位链；
回放时若主定位器未能精确命中（0 个或歧义），按候选链顺序尝试，
返回第一个「恰好命中 1 个元素」的定位器；若都没有精确命中，
则返回第一个「至少命中 1 个」的；都失败则退回主定位器（保持原行为）。

count_fn(strategy, value) -> int  由调用方按引擎（Playwright/Selenium）提供，
返回该定位器在当前页面的匹配元素数量；异常时按 0 处理。

同步引擎（Selenium / sync Playwright）用 choose_locator；
异步引擎（async Playwright）必须用 choose_locator_async，
否则 `.count()` 返回的是协程对象而非整数，回退逻辑会完全失效。
"""

import inspect


def build_chain(primary_strategy, primary_value, backups):
    """主定位器 + 候选链去重后的有序列表。"""
    chain = [{'strategy': primary_strategy, 'value': primary_value}]
    seen = {((primary_strategy or 'css').lower(), primary_value)}
    for b in (backups or []):
        if not isinstance(b, dict):
            continue
        s = (b.get('strategy') or 'css')
        v = b.get('value')
        if not v:
            continue
        key = (s.lower(), v)
        if key in seen:
            continue
        seen.add(key)
        chain.append({'strategy': s, 'value': v})
    return chain


def normalize_count(n):
    """把 count_fn 的返回值规整为非负整数；非数字（如未 await 的协程）按 0 处理。"""
    if isinstance(n, bool) or not isinstance(n, int):
        try:
            n = int(n)
        except (TypeError, ValueError):
            return 0
    return n if n > 0 else 0


def select_from_counts(chain, counts, primary_strategy, primary_value):
    """按匹配数选出最佳定位器。

    选择策略（兼顾框架无关与 Vue/Element Plus 等动态 UI）：
    1. 精确命中（恰好 1 个）优先——最稳；
    2. 文本定位器（text）即使命中多个也可选：容器与子节点常同时命中同一文本，
       执行时取 .first 即可点中最内层可点击元素（如 Element Plus 按钮里的 <span>）；
    3. 以上都没有时，选「匹配数最少」的候选（最具体、最不易误命中）；
    4. 全部 0 匹配则退回主定位器（沿用原有严格行为，由引擎负责超时/报错）。
    """
    text_fallback = None
    best_any = None  # (strategy, value, n) 匹配数最少且 >=1
    for c, n in zip(chain, counts):
        s = (c['strategy'] or 'css')
        v = c['value'] or ''
        if not v:
            continue
        n = normalize_count(n)
        if n == 1:
            return s, v
        if s.lower() == 'text' and n >= 1 and text_fallback is None:
            text_fallback = (s, v)
        if n >= 1 and (best_any is None or n < best_any[2]):
            best_any = (s, v, n)

    if text_fallback:
        return text_fallback
    if best_any:
        return best_any[0], best_any[1]
    # 全部失败则退回主定位器
    return primary_strategy, primary_value


def choose_locator(primary_strategy, primary_value, backups, count_fn):
    """同步版：从主定位器 + 候选链中选出最佳定位器，返回 (strategy, value)。"""
    chain = build_chain(primary_strategy, primary_value, backups)
    counts = []
    for c in chain:
        try:
            n = count_fn(c['strategy'] or 'css', c['value'] or '')
        except Exception:
            n = 0
        if inspect.isawaitable(n):
            # 误把异步 count 传进同步版本：关闭协程避免 "never awaited" 警告
            try:
                n.close()
            except Exception:
                pass
            n = 0
        counts.append(n)
    return select_from_counts(chain, counts, primary_strategy, primary_value)


async def choose_locator_async(primary_strategy, primary_value, backups, count_fn):
    """异步版：count_fn 可为协程函数（async Playwright 的 .count()）。"""
    chain = build_chain(primary_strategy, primary_value, backups)
    counts = []
    for c in chain:
        try:
            n = count_fn(c['strategy'] or 'css', c['value'] or '')
            if inspect.isawaitable(n):
                n = await n
        except Exception:
            n = 0
        counts.append(n)
    return select_from_counts(chain, counts, primary_strategy, primary_value)
