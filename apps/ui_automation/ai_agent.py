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


AI_PAGE_TEXT_PER_PAGE_LIMIT = 4000  # 与 ai_base 同值；此处再定义一次避免循环导入


def _format_page_texts(page_texts) -> str:
    """把逐步采集的 page_texts 拼成带页头的正文，按 (url, text) 去重保序，单页截断。"""
    seen = set()
    parts = []
    for item in page_texts or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get('url') or '').strip()
        title = str(item.get('title') or '').strip()
        text = str(item.get('text') or '').strip()
        if not text:
            continue
        key = (url, text)
        if key in seen:
            continue
        seen.add(key)
        if len(text) > AI_PAGE_TEXT_PER_PAGE_LIMIT:
            text = text[:AI_PAGE_TEXT_PER_PAGE_LIMIT] + '\n…（本页正文超长已截断）'
        header = f"【页面 {url}】" + (f" {title}" if title else '')
        parts.append(f"{header}\n{text}")
    return '\n\n'.join(parts)


def extract_structured_page_content(history, page_texts=None) -> Dict:
    """
    从 browser-use 的 AgentHistoryList 中抽取结构化页面内容。

    优先级（2026-12-01 批次5 起）：
      1. page_texts —— run_task 的 on_step_end 钩子逐步读 document.body.innerText 的
         真实 DOM 正文（确定性采集，不依赖 LLM 是否调用 extract_content）
      2. extracted_content —— Agent 主动调 extract_content 动作时才有
      3. model_thoughts 的 memory/next_goal —— 仍比 str(history) 的动作日志接近业务语义

    背景（2026-11-23）：此前 access_and_analyze_page 对非 dict 返回值统一走
    str(history)[:1000]，拿到的是「浏览器动作日志」（点击了什么、元素匹配等），
    不是页面业务内容——放大截断数字只会放大噪音。

    browser-use 的 AgentHistoryList 提供（**注意均为方法**，见 _history_field）：
      - extracted_content(): list[str]，Agent 通过 extract_content 抽取的页面文本
      - final_result(): 最后一步抽取内容
      - model_thoughts(): 每步 current_state（含 next_goal / memory 等）

    全程容错，任何字段缺失/异常都返回空内容，由调用方降级。

    Returns:
        {'page_content': str, 'summary': str, 'extracted_count': int, 'thought_count': int,
         'source': 'page_texts'|'extracted'|'thoughts'|'', 'page_text_count': int}
    """
    result = {'page_content': '', 'summary': '', 'extracted_count': 0, 'thought_count': 0,
              'source': '', 'page_text_count': 0}
    if history is None and not page_texts:
        return result

    try:
        # 1) 确定性采集的 DOM 正文优先
        formatted = _format_page_texts(page_texts)
        result['page_text_count'] = len([
            i for i in (page_texts or []) if isinstance(i, dict) and str(i.get('text') or '').strip()
        ])
        if formatted:
            result['page_content'] = formatted
            result['source'] = 'page_texts'

        # 2) extracted_content（Agent 主动抽取）
        if not result['page_content']:
            extracted = list(_history_field(history, 'extracted_content') or [])
            chunks = [str(c).strip() for c in extracted if c and str(c).strip()]
            result['extracted_count'] = len(extracted)
            if chunks:
                seen = set()
                unique = []
                for c in chunks:
                    if c not in seen:
                        seen.add(c)
                        unique.append(c)
                result['page_content'] = '\n'.join(unique)
                result['source'] = 'extracted'

        # 3) model_thoughts 的 memory/next_goal（动作日志语义，最后卷底）
        if not result['page_content']:
            thoughts = list(_history_field(history, 'model_thoughts') or [])
            chunks = []
            for thought in thoughts:
                for attr in ('memory', 'next_goal'):
                    val = getattr(thought, attr, None)
                    if val and str(val).strip():
                        chunks.append(f"{attr}: {str(val).strip()}")
            result['thought_count'] = len(thoughts)
            if chunks:
                seen = set()
                unique = []
                for c in chunks:
                    if c not in seen:
                        seen.add(c)
                        unique.append(c)
                result['page_content'] = '\n'.join(unique)
                result['source'] = 'thoughts'

        final = _history_field(history, 'final_result')
        if final:
            result['summary'] = str(final).strip()[:500]
    except Exception as e:
        logger.warning(f"抽取 AgentHistoryList 结构化内容失败，将走兜底路径: {e}")

    return result


def run_full_process_sync(task_description: str, analysis_callback=None, step_callback=None, should_stop=None, execution_mode='text', enable_gif=True, case_name=None, return_structured=False, collect_page_text=False, collect_elements=False):
    logger.info(f"DEBUG: Entering run_full_process_sync with execution_mode=text, enable_gif={enable_gif}")

    agent = BrowserAgent(execution_mode='text', enable_gif=enable_gif, case_name=case_name)

    logger.info(f"DEBUG: Agent created successfully ({type(agent).__name__}), starting asyncio.run")
    history = asyncio.run(agent.run_full_process(task_description, analysis_callback, step_callback, should_stop, collect_page_text=collect_page_text, collect_elements=collect_elements))

    if return_structured:
        structured = extract_structured_page_content(history, page_texts=getattr(agent, 'page_texts', None))
        # 2026-12-16：AI 页面识别链路顺手采集的可交互元素快照（编排元素库沉淀用）
        structured['page_elements'] = getattr(agent, 'page_elements', [])
        structured['history'] = history  # 保留原始对象，供调用方兜底
        return structured
    return history
