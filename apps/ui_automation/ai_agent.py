import logging
import asyncio
from typing import Dict
from .ai_base import BaseBrowserAgent

logger = logging.getLogger('django')

class BrowserAgent(BaseBrowserAgent):
    """
    Standard Browser Agent for Text Mode.
    Inherits all base functionality without applying dangerous visual patches.
    """
    def __init__(self, execution_mode='text', enable_gif=True, case_name=None):
        # 注意：enable_gif / case_name 必须"透传"给基类构造函数。
        # 基类的默认值是 enable_gif=True / case_name=None，若先赋值再调用 super()
        # 会被基类默认值静默覆盖 —— 导致前端"GIF 录制"开关失效（永远录制）、
        # 且 case_name 永远被重置为 "Adhoc Task"。
        super().__init__(execution_mode='text', enable_gif=enable_gif, case_name=case_name)

# ============================================================================
# EXPORTED FUNCTIONS (FACTORY)
# ============================================================================

def get_agent_class(execution_mode='text'):
    # 始终返回文本模式实现
    return BrowserAgent

def run_ai_task_sync(task_description: str, planned_tasks=None, callback=None, should_stop=None, execution_mode='text'):
    agent = BrowserAgent(execution_mode='text')
    return asyncio.run(agent.run_task(task_description, planned_tasks, callback, should_stop))
    
def analyze_task_sync(task_description: str, execution_mode='text'):
    agent = BrowserAgent(execution_mode='text')
    return asyncio.run(agent.analyze_task(task_description))

def _history_field(history, name):
    """兼容 browser-use 历史字段的两种形态：可调用方法 / 普通属性。

    2026-11-23 实测：当前 browser-use 的 AgentHistoryList 里
    extracted_content / final_result / model_thoughts 全是 **方法**
    （`list(history.extracted_content)` 会抛 `'method' object is not iterable`），
    而早期版本/测试替身里它们是 list 属性。统一在这个 helper 里归一化，
    避免结构化抽取再次静默降级到 str(history) 动作日志。
    """
    value = getattr(history, name, None)
    if value is None:
        return None
    if callable(value):
        value = value()
    return value


def extract_structured_page_content(history) -> Dict:
    """
    从 browser-use 的 AgentHistoryList 中抽取结构化页面内容。

    背景（2026-11-23）：此前 access_and_analyze_page 对非 dict 返回值统一走
    str(history)[:1000]，拿到的是「浏览器动作日志」（点击了什么、元素匹配等），
    不是页面业务内容——放大截断数字只会放大噪音。

    browser-use 的 AgentHistoryList 提供（**注意均为方法**，见 _history_field）：
      - extracted_content(): list[str]，Agent 通过 extract_content 抽取的页面文本
      - final_result(): 最后一步抽取内容
      - model_thoughts(): 每步 current_state（含 next_goal / memory 等）

    本函数优先聚合 extracted_content，其次用 model_thoughts 的 memory 文本补充；
    全程容错，任何字段缺失/异常都返回空内容，由调用方降级。

    Returns:
        {'page_content': str, 'summary': str, 'extracted_count': int, 'thought_count': int}
    """
    result = {'page_content': '', 'summary': '', 'extracted_count': 0, 'thought_count': 0}
    if history is None:
        return result

    try:
        chunks = []
        extracted = list(_history_field(history, 'extracted_content') or [])
        chunks.extend(str(c).strip() for c in extracted if c and str(c).strip())
        result['extracted_count'] = len(extracted)

        # extracted_content 为空时，退而求其次用 model_thoughts 的 memory/next_goal
        # （仍比 str(history) 的动作日志更接近业务语义）
        thoughts = list(_history_field(history, 'model_thoughts') or [])
        if not chunks:
            for thought in thoughts:
                for attr in ('memory', 'next_goal'):
                    val = getattr(thought, attr, None)
                    if val and str(val).strip():
                        chunks.append(f"{attr}: {str(val).strip()}")
            result['thought_count'] = len(thoughts)

        # 去重保序
        seen = set()
        unique = []
        for c in chunks:
            if c not in seen:
                seen.add(c)
                unique.append(c)
        result['page_content'] = '\n'.join(unique)

        final = _history_field(history, 'final_result')
        if final:
            result['summary'] = str(final).strip()[:500]
    except Exception as e:
        logger.warning(f"抽取 AgentHistoryList 结构化内容失败，将走兜底路径: {e}")

    return result


def run_full_process_sync(task_description: str, analysis_callback=None, step_callback=None, should_stop=None, execution_mode='text', enable_gif=True, case_name=None, return_structured=False):
    logger.info(f"DEBUG: Entering run_full_process_sync with execution_mode=text, enable_gif={enable_gif}")

    agent = BrowserAgent(execution_mode='text', enable_gif=enable_gif, case_name=case_name)

    logger.info(f"DEBUG: Agent created successfully ({type(agent).__name__}), starting asyncio.run")
    history = asyncio.run(agent.run_full_process(task_description, analysis_callback, step_callback, should_stop))

    if return_structured:
        structured = extract_structured_page_content(history)
        structured['history'] = history  # 保留原始对象，供调用方兜底
        return structured
    return history
