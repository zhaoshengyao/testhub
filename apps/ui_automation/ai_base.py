import logging

logger = logging.getLogger('django')

import os

# 禁用 browser-use 遥测
os.environ['ANONYMIZED_TELEMETRY'] = 'false'

import asyncio
import functools
import json
import re
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

# 加载环境变量
load_dotenv()

# ============================================================================
# PART 1: Common Patches (Pydantic, ActionModel, TokenCost, Basic Connection)
# ============================================================================

# Patch ChatOpenAI to allow setting attributes (required for browser-use token counting)
try:
    from pydantic import ConfigDict

    if hasattr(ChatOpenAI, 'model_config'):
        if isinstance(ChatOpenAI.model_config, dict):
            ChatOpenAI.model_config['extra'] = 'allow'
        else:
            ChatOpenAI.model_config = ConfigDict(extra='allow', arbitrary_types_allowed=True)
    else:
        ChatOpenAI.model_config = ConfigDict(extra='allow', arbitrary_types_allowed=True)
except ImportError:
    if hasattr(ChatOpenAI, 'model_config'):
        ChatOpenAI.model_config['extra'] = 'allow'

# 修改 ActionModel 配置以允许额外字段
try:
    from browser_use.tools.registry.views import ActionModel
    from pydantic import ConfigDict

    ActionModel.model_config = ConfigDict(arbitrary_types_allowed=True, extra='allow')
    logger.info("✅ Modified ActionModel.model_config to allow extra fields")
except Exception as e:
    logger.warning(f"⚠️ Failed to modify ActionModel config: {e}")

# ── 网关降级响应的抢救（2026-10-14 事故修复） ──
# 实测：内网共享网关（new-api + Qwen3.8-27B-FP8，192.168.2.10:3000）在
# **高压/限流时段**会返回"降级响应"：
#   a) completion_tokens > 0 但 message.content 为空字符串（内容被上游丢弃），秒回；
#   b) 长字符串中途切断（json 报 "Unterminated string starting at line N"），一步白烧 ~80s；
#   c) HTTP 429 Too Many Requests。
# 三种都不是模型 thinking 模式所致（实测 <arg_key:6124c78e> 与 chat_template_kwargs
# 均无效，且网关空闲时连续请求 5/5 全部正常）——是网关侧的限流/降级。
# 代码侧只能兜底：空响应与 429 用**指数退避**重试（秒回，成本远低于整步作废），
# 截断响应抢救出可解析部分。根治要找运维给该 key 提配额或换专用端点。
_MAX_LLM_ATTEMPTS = 6  # 单次调用最大尝试次数（空响应 / 429 时退避重试）
# 实测网关降级是突发性的（2026-10-14 冒烟：1 次成功后连续 4 次空 content，
# 间隔几分钟后 8/8 正常），4 次重试曾不够用。空响应秒回、重试成本极低，
# 6 次 + 指数退避最坏约 46s，仍远小于 240s 单次预算。
_LLM_RETRY_BASE_DELAY = 1.5  # 退避基数：1.5s → 3s → 6s → 12s → 24s


def _strip_code_fence(text):
    """剥掉 ```json ... ``` 代码围栏，返回裸 JSON 文本。"""
    if not text:
        return text
    s = text.strip()
    if s.startswith('```'):
        nl = s.find('\n')
        if nl != -1:
            s = s[nl + 1:]
        if s.rstrip().endswith('```'):
            s = s.rstrip()[:-3]
    return s.strip()


def _is_rate_limit_error(exc):
    """判断是否为网关限流（HTTP 429 / Too Many Requests）。

    langchain / httpx 会把 429 包成不同异常类型，这里统一按文本识别，
    避免漏判导致本可重试的限流直接判死整步。
    """
    text = f'{type(exc).__name__} {exc}'
    lowered = text.lower()
    return '429' in text or 'rate limit' in lowered or 'too many requests' in lowered


def _is_native_browser_use_llm(llm) -> bool:
    """判断是否为 browser-use 原生 LLM（browser_use.llm.ChatOpenAI 等）。

    原生模型与 langchain 模型是两套完全不同的协议，补丁必须区别对待：
    - 消息类型：原生用 browser_use.llm.messages（自己的 SystemMessage/UserMessage），
      langchain 用 langchain_core.messages——互不兼容；
    - 返回值：原生是 ChatInvokeCompletion（文本在 .completion），
      langchain 是 AIMessage（文本在 .content）；
    - output_format：原生自己解析结构化输出，langchain 需要 response_format 参数。

    2026-10-14 事故：Phase 2 浏览器探索用原生模型，而 ai_base 的补丁无条件按
    langchain 协议处理 → "Unknown message type: langchain_core...SystemMessage"，
    探索 17 秒内 6 连败、采集 0 请求。凡涉及 llm 的补丁都必须先过这个判断。

    2026-10-15 事故（第七轮修复自引入）：判定里放过 ``hasattr(llm,'provider')``
    想兜住"被包装的原生模型"，但 BaseBrowserAgent.__init__（本文件 ~1041 行）
    亲自给 **langchain** ChatOpenAI 设了 provider 属性 —— langchain 模型因此
    被误判成原生 → 消息消毒被跳过 → browser_use 原生消息直进 langchain ainvoke
    → "Unsupported message type: SystemMessage" → Stage 1 需求分析的浏览器代理
    打开原型 13 秒即 6 连败（16:53 / 17:11 两次重跑复现）。
    判定**只认类型定义所在模块**：langchain 模型（langchain_openai.*）挂什么
    属性都不是原生；browser_use 原生模型（browser_use.llm.*）不加属性也是原生。

    2026-11-20 事故（#43 修复自引入）：_ResilientChatOpenAI 继承原生
    ChatOpenAI，却定义在 apps.ui_automation.browser_explore → 模块名前缀判定
    失效、被误判成 langchain → 消息消毒塞进 langchain SystemMessage →
    原生 ainvoke 报 "Unknown message type: langchain_core...SystemMessage"，
    ai_explore 六步全败。故改为沿 MRO 查祖先的定义模块。
    不用 isinstance：browser_use.llm.base.BaseChatModel 是带非方法成员的
    typing.Protocol，issubclass() 会抛 TypeError。
    """
    module = type(llm).__module__ or ''
    if module.startswith('browser_use'):
        return True
    for cls in type(llm).__mro__[1:]:
        if (cls.__module__ or '').startswith('browser_use'):
            return True
    return False


def _extract_llm_content(response):
    """从 LLM 响应提取文本内容，兼容 langchain 与 browser-use 原生两种返回。

    - langchain（含 _ResponseWrapper）：.content 为字符串；
    - browser-use 原生 ChatInvokeCompletion：字符串模式下 .completion 为字符串。
    """
    content = getattr(response, 'content', None)
    if isinstance(content, str):
        return content
    completion = getattr(response, 'completion', None)
    if isinstance(completion, str):
        return completion
    return None


def _is_truncated_by_max_tokens(response):
    """判断响应是否因 max_tokens 用尽而被切断（finish_reason=length）。

    不同 Adapter 把 finish_reason 放在不同位置，这里都找一遍。
    """
    # browser-use 原生 ChatInvokeCompletion：finish_reason 在 stop_reason
    if getattr(response, 'stop_reason', None) == 'length':
        return True
    for holder_name in ('response_metadata', 'additional_kwargs'):
        holder = getattr(response, holder_name, None)
        if isinstance(holder, dict) and holder.get('finish_reason') == 'length':
            return True
    # 少数情况下 finish_reason 被塞进 usage / 顶层
    for holder_name in ('usage_metadata',):
        holder = getattr(response, holder_name, None)
        if isinstance(holder, dict):
            for key in ('finish_reason', 'output_token_details'):
                val = holder.get(key)
                if val == 'length':
                    return True
                if isinstance(val, dict) and val.get('finish_reason') == 'length':
                    return True
    return False


def _normalize_action_entries(raw_action):
    """把模型返回的 action 归一成 browser-use 期望的 ``[{动作名: {参数}}]`` 结构。

    实测模型（Qwen3.8-27B，字符串模式下无 schema 强约束）会产出多种畸形形状，
    每一种都必须容错，否则一个畸形响应就炸掉整个 agent 循环：
    1. 单个对象而非数组：``{"type": "click", "target_ids": [100]}``；
    2. 动作名写在 ``type`` / ``action`` 字段，元素用 ``target_ids`` / ``target_id`` /
       ``target`` 指代（browser-use 要的是 ``index``）；
    3. 参数直接是 int（``click: 100``）或字符串（``switch_tab: "tab-1"``）；
    4. 参数用 ``element_index`` 而不是 ``index``；
    5. 整个 action 是字符串 / None / 别的类型。

    ``get_model_output`` 补丁与 ``register_llm`` 补丁的响应包装**共用**本函数
    （同一语义只保留一处实现，避免只改一处留下缺口）。
    """
    if isinstance(raw_action, dict):
        raw_action = [raw_action]
    if not isinstance(raw_action, list):
        return []

    normalized = []
    for entry in raw_action:
        if isinstance(entry, str):
            # 模型把整个动作写成了 JSON 字符串
            try:
                entry = json.loads(entry)
            except Exception:
                logger.warning(f"⚠️ 跳过无法解析的 action 字符串: {entry[:80]}")
                continue
        if not isinstance(entry, dict) or not entry:
            if entry:
                logger.warning(f"⚠️ 跳过畸形 action 条目: {str(entry)[:80]}")
            continue

        # 形状 2：{"type": "click", "target_ids": [100]} → {"click": {"index": 100}}
        name = entry.get('type') or entry.get('action')
        if isinstance(name, str) and name:
            params = {k: v for k, v in entry.items() if k not in ('type', 'action')}
            target = params.pop('target_ids', None)
            if target is None:
                target = params.pop('target_id', None)
            if target is None:
                target = params.pop('target', None)
            if isinstance(target, (list, tuple)) and target:
                params['index'] = target[0]
            elif target is not None:
                params['index'] = target
            entry = {name: params}

        normalized_action = {}
        for action_name, action_params in entry.items():
            if isinstance(action_params, int) and not isinstance(action_params, bool):
                # 形状 3：参数直接是元素序号
                normalized_action[action_name] = {'index': action_params}
            elif action_name == 'switch_tab' and isinstance(action_params, str):
                normalized_action[action_name] = {'tab_id': action_params}
            elif isinstance(action_params, dict):
                params = {}
                for k, v in action_params.items():
                    params['index' if k == 'element_index' else k] = v
                normalized_action[action_name] = params
            else:
                normalized_action[action_name] = action_params
        normalized.append(normalized_action)
    return normalized


def _scan_json_state(text):
    """扫描 JSON 文本，返回 (in_string, str_start, bracket_stack)。"""
    in_string = False
    escape = False
    str_start = -1
    stack = []
    for i, ch in enumerate(text):
        if in_string:
            if escape:
                escape = False
            elif ch == '\\':
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
            str_start = i
        elif ch in '{[':
            stack.append(ch)
        elif ch in '}]':
            if stack:
                stack.pop()
    return in_string, str_start, stack


def _salvage_truncated_json(text):
    """从被截断的 JSON 里抢救出可解析的部分；抢救不出则返回 None。

    现象（2026-10-14）：网关常在长字符串中途切断响应
    （json 报 "Unterminated string starting at line N column M"），
    导致整步作废、白烧一轮 ~80s。

    策略（保守、逐层退让）：丢弃未完成字符串的残尾 → 补括号 → 尝试解析；
    失败就砍掉最后一个顶层字段再试，最多退让 12 层。宁可少拿字段，
    也不让整步白烧一轮。
    """
    if not text:
        return None
    s = _strip_code_fence(text)
    start = s.find('{')
    if start == -1:
        return None
    s = s[start:]

    for _ in range(12):
        in_string, str_start, stack = _scan_json_state(s)
        if in_string:
            # 截断发生在字符串内部：丢弃这个未完成的字符串（含其前的逗号）
            candidate = s[:str_start].rstrip().rstrip(',')
        else:
            candidate = s.rstrip().rstrip(',')
        # 按剩余未闭合的括号补齐（后开的先闭）
        for ch in reversed(stack):
            candidate += '}' if ch == '{' else ']'
        try:
            parsed = json_module.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
        # 退让一层：砍掉最后一个顶层字段
        s2 = s.rstrip().rstrip(',')
        cut = -1
        depth = 0
        instr = False
        esc = False
        for i, ch in enumerate(s2):
            if instr:
                if esc:
                    esc = False
                elif ch == '\\':
                    esc = True
                elif ch == '"':
                    instr = False
                continue
            if ch == '"':
                instr = True
            elif ch in '{[':
                depth += 1
            elif ch in '}]':
                depth -= 1
            elif ch == ',' and depth == 1:
                cut = i
        if cut == -1:
            return None
        s = s2[:cut]
    return None


# Patch Agent.get_model_output 方法
try:
    from browser_use.agent.service import Agent
    from browser_use.agent.message_manager.service import AgentOutput
    import json as json_module

    _original_get_model_output = Agent.get_model_output


    async def _patched_get_model_output(self, input_messages):
        """修补后的 get_model_output，直接从 response.content 解析 JSON"""
        # logger.info("🔧 _patched_get_model_output called")

        if hasattr(self, '_task_was_done') and self._task_was_done:
            logger.info("🔧 Task was marked as done, stopping LLM interaction")
            raise KeyboardInterrupt("Task finished")

        # browser-use 原生模型（Phase 2 浏览器探索的 browser_use.llm.ChatOpenAI）
        # 必须走**字符串模式**（output_format=None）：
        # ① 结构化模式会让它向网关发 response_format=json_schema，内网 new-api
        #    网关普遍只支持 json_object，有 400 风险；
        # ② 结构化模式下 ChatInvokeCompletion.completion 是已解析对象、没有 .content，
        #    与下面的 JSON 抢救 / 截断检测链路不兼容。
        # 字符串模式下 .completion 就是原始 JSON 文本，正好喂给下游解析。
        _native_llm = _is_native_browser_use_llm(self.llm)
        kwargs = {'output_format': None} if _native_llm else {'output_format': self.AgentOutput}

        # 超时不重试：wait_for 超时后底层 httpx 请求不会取消（迟到响应仍会触发回调），
        # 重试只会让未取消请求堆积、把网关打满（2026-10-13 事故：60s×2 → Step10 起彻底无响应）。
        # 但**空 content 是秒回的**（Qwen3 thinking 丢弃内容），必须重试——
        # 否则每步都有约 2/3 概率白烧一轮 ~80s，整条流水线必然超时。
        last_exception = None
        response = None
        for attempt in range(_MAX_LLM_ATTEMPTS):
            try:
                # 超时预算与 Agent 的 llm_timeout 对齐（240s）。
                # 实测内网网关 Qwen3.8-27B 生成仅 ~16 tok/s，正常步本身就要 13~80s。
                response = await asyncio.wait_for(
                    self.llm.ainvoke(input_messages, **kwargs),
                    timeout=240.0  # 与 Agent(llm_timeout=240) 对齐
                )
            except asyncio.TimeoutError as te:
                last_exception = te
                logger.warning(f"⚠️ LLM invocation timed out: {te}")
                break
            except Exception as e:
                last_exception = e
                if _is_rate_limit_error(e) and attempt < _MAX_LLM_ATTEMPTS - 1:
                    delay = _LLM_RETRY_BASE_DELAY * (2 ** attempt)  # 1.5s → 3s → 6s
                    logger.warning(f"⚠️ 网关限流（429），{delay:.1f}s 后重试")
                    await asyncio.sleep(delay)
                    continue
                logger.warning(f"⚠️ LLM invocation failed: {e}")
                break

            _content = _extract_llm_content(response)
            if isinstance(_content, str) and _content.strip():
                break  # 拿到非空内容，继续解析
            logger.warning(
                f"⚠️ LLM 返回空 content（网关降级，attempt {attempt + 1}/{_MAX_LLM_ATTEMPTS}），退避重试"
            )
            if attempt < _MAX_LLM_ATTEMPTS - 1:
                await asyncio.sleep(_LLM_RETRY_BASE_DELAY * (2 ** attempt))

        if response is None:
            logger.error(f"❌ LLM invocation failed after {_MAX_LLM_ATTEMPTS} attempts.")
            raise last_exception or ValueError('LLM returned no response')

        # 提取文本内容：langchain 响应在 .content，browser-use 原生在 .completion
        content = _extract_llm_content(response)
        if not response or content is None:
            error_msg = "LLM returned invalid response (no text content)"
            logger.error(f"❌ {error_msg}")
            raise ValueError(error_msg)

        # 检查content是否为空字符串
        if not content.strip():
            error_msg = "LLM returned empty content - possible API error or timeout"
            logger.error(f"❌ {error_msg}")
            raise ValueError(error_msg)

        # 输出被 max_tokens 顶格切断：JSON 必然语法残缺，本步基本注定失败。
        # 明确打日志，避免以后误判成「模型乱输出」而往错误方向排查
        # （2026-10-14 事故：max_tokens=1536 时每一步都在同一位置整齐切断）。
        if _is_truncated_by_max_tokens(response):
            logger.error(
                "❌ LLM 输出被 max_tokens 顶格切断（finish_reason=length）："
                f"本次 content {len(content)} 字符，必然 JSON 语法残缺。"
                "若频繁出现，请调大 ChatOpenAI(max_tokens=...)，不要用调小超时来掩盖。"
            )

        try:
            if content:
                try:
                    content_dict = json_module.loads(content)
                except json_module.JSONDecodeError:
                    # 网关常在字符串中途切断响应：抢救出可解析的部分，
                    # 至少让本步有 action 可走，而不是整步作废白烧一轮 ~80s。
                    salvaged = _salvage_truncated_json(content)
                    if salvaged is None:
                        raise
                    logger.warning("🔧 截断响应已抢救出可解析 JSON（丢弃未完成字段）")
                    content_dict = salvaged

                # 规范化 action 字典（容错各种畸形形状，详见 _normalize_action_entries）
                if 'action' in content_dict:
                    content_dict['action'] = _normalize_action_entries(content_dict['action'])

                parsed = AgentOutput.model_construct(
                    thinking=content_dict.get('thinking'),
                    evaluation_previous_goal=content_dict.get('evaluation_previous_goal'),
                    memory=content_dict.get('memory'),
                    next_goal=content_dict.get('next_goal'),
                    action=[]
                )

                class _ActionWrapper:
                    def __init__(self, action_dict):
                        self._action_dict = action_dict

                    def model_dump(self, **kwargs):
                        return self._action_dict

                    def get_index(self):
                        for action_params in self._action_dict.values():
                            if isinstance(action_params, dict) and 'index' in action_params:
                                return action_params['index']
                        return None

                action_list = []
                for action_dict in content_dict.get('action', []):
                    action_list.append(_ActionWrapper(action_dict))

                object.__setattr__(parsed, 'action', action_list)

                if len(parsed.action) > self.settings.max_actions_per_step:
                    parsed.action = parsed.action[:self.settings.max_actions_per_step]

                return parsed
        except Exception as e:
            # If our complex normalization fails, fall back to the original method
            logger.warning(f"⚠️ Custom output normalization failed, falling back: {e}")
            return await _original_get_model_output(self, input_messages)


    Agent.get_model_output = _patched_get_model_output
    logger.info("✅ Successfully patched Agent.get_model_output")
except Exception as e:
    logger.error(f"❌ Failed to patch Agent.get_model_output: {e}")

def _normalize_chat_usage(usage):
    """把 provider 返回的 usage 归一化为 browser-use 的 ChatInvokeUsage。

    browser-use 0.10.1 的 ChatInvokeUsage 要求 prompt_cached_tokens /
    prompt_cache_creation_tokens / prompt_image_tokens 三个字段存在（pydantic v2
    无默认值即必填），而自建网关返回的 usage 通常只有 prompt/completion/total
    三项 → 直接 add_usage 会抛 "3 validation errors"（日志累计 439 条）。
    这里补齐缺失字段为 0/None，保证统计落库。（P0-6 修复）
    """
    try:
        from browser_use.llm.views import ChatInvokeUsage
    except Exception:
        return usage  # 依赖缺失时交回原对象，让原有 try/except 兜底
    if isinstance(usage, ChatInvokeUsage):
        return usage

    def _get(name, default=0):
        if isinstance(usage, dict):
            return usage.get(name, default)
        return getattr(usage, name, default)

    try:
        return ChatInvokeUsage(
            prompt_tokens=int(_get('prompt_tokens', 0) or 0),
            prompt_cached_tokens=int(_get('prompt_cached_tokens', 0) or 0),
            prompt_cache_creation_tokens=int(_get('prompt_cache_creation_tokens', 0) or 0),
            prompt_image_tokens=int(_get('prompt_image_tokens', 0) or 0),
            completion_tokens=int(_get('completion_tokens', 0) or 0),
            total_tokens=int(_get('total_tokens', 0) or 0),
        )
    except Exception as e:
        logger.warning(f"⚠️ usage 归一化失败，保留原对象: {e}")
        return usage


# Patch TokenCost
try:
    from browser_use.tokens.service import TokenCost
    from langchain_core.messages import HumanMessage, SystemMessage as LangChainSystemMessage, AIMessage

    _original_register_llm = TokenCost.register_llm  # 原始实现（原生模型透传用）


    def _patched_register_llm(self, llm):
        """修补后的 register_llm，修复 langchain 兼容性"""
        # browser-use 原生模型（Phase 2 浏览器探索的 browser_use.llm.ChatOpenAI）：
        # 有自己的消息类型与序列化器，套下面的 langchain 适配层会直接抛
        # "Unknown message type"（2026-10-14 事故：探索 17 秒 6 连败、0 请求）。
        # 只包一层「消息/output_format 透传 + 容错统计」，其余原样交给原生 ainvoke。
        if _is_native_browser_use_llm(llm):
            instance_id = str(id(llm))
            if instance_id in self.registered_llms:
                return llm

            self.registered_llms[instance_id] = llm
            _original_ainvoke = llm.ainvoke
            _token_service = self

            async def _native_tracked_ainvoke(messages, output_format=None, **kwargs):
                result = await _original_ainvoke(messages, output_format, **kwargs)
                if getattr(result, 'usage', None):
                    try:
                        _token_service.add_usage(llm.model, _normalize_chat_usage(result.usage))
                    except Exception as e:
                        # 统计失败不能影响主流程（归一化已覆盖字段不匹配，此为最后兜底）
                        logger.warning(f"Failed to add token usage: {e}")
                return result

            setattr(llm, 'ainvoke', _native_tracked_ainvoke)
            return llm

        instance_id = str(id(llm))
        if instance_id in self.registered_llms:
            return llm

        self.registered_llms[instance_id] = llm
        _original_ainvoke = llm.ainvoke
        _token_service = self

        async def _fixed_tracked_ainvoke(messages, output_format=None, **kwargs):
            # Sanitize message contents
            def _content_to_str(content):
                if isinstance(content, str): return content
                if isinstance(content, list):
                    parts = []
                    for item in content:
                        if isinstance(item, str):
                            parts.append(item)
                        elif isinstance(item, dict):
                            if 'text' in item:
                                parts.append(str(item['text']))
                            elif 'image' in item or 'image_url' in item:
                                parts.append("[image]")
                        else:
                            parts.append(str(item))
                    return "\n".join(parts)
                if isinstance(content, dict):
                    if 'text' in content: return str(content['text'])
                    if 'content' in content: return str(content['content'])
                    if 'image' in content or 'image_url' in content: return "[image]"
                return str(content)

            def _sanitize_message(msg):
                msg_type_name = type(msg).__name__
                content = getattr(msg, 'content', msg)
                content_str = _content_to_str(content)
                if msg_type_name == 'SystemMessage': return LangChainSystemMessage(content=content_str)
                if msg_type_name in ('HumanMessage', 'UserMessage'): return HumanMessage(content=content_str)
                if msg_type_name == 'AIMessage': return AIMessage(content=content_str)
                if isinstance(msg, (HumanMessage, LangChainSystemMessage, AIMessage)): return type(msg)(
                    content=content_str)
                return HumanMessage(content=str(content_str))

            sanitized_messages = [_sanitize_message(m) for m in messages]

            output_format = kwargs.pop('output_format', None)
            if output_format:
                kwargs['response_format'] = {"type": "json_object"}

            # Add retry logic for LLM invocation
            max_retries = 2  # 重试次数为2次
            last_exception = None
            for attempt in range(max_retries):
                try:
                    result = await _original_ainvoke(sanitized_messages, **kwargs)
                    break
                except Exception as e:
                    last_exception = e
                    if "'str' object has no attribute 'model_dump'" in str(e):
                        logger.error(
                            "❌ LLM 端点返回了非 JSON 内容（如 HTML 页面）。"
                            "最常见原因：AI 配置中心的 base_url 缺少 /v1 后缀（代理把首页当 API 响应返回了）。"
                            "请检查该角色的 base_url 配置。")
                    if "response_format" in str(e):
                        kwargs.pop('response_format', None)
                        # retry immediately without response_format
                        continue

                    logger.warning(f"⚠️ LLM ainvoke failed (attempt {attempt + 1}/{max_retries}): {e}")
                    if attempt < max_retries - 1:
                        await asyncio.sleep(0.5)  # 等待0.5秒
            else:
                logger.error(f"❌ LLM ainvoke failed after {max_retries} attempts.")
                raise last_exception

            # Enhance response parsing
            import json as json_module
            clean_content = result.content.strip() if hasattr(result, 'content') else str(result).strip()

            # Remove Markdown
            if '```' in clean_content:
                match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', clean_content, re.DOTALL)
                if match:
                    clean_content = match.group(1).strip()
                else:
                    clean_content = re.sub(r'```[a-z]*', '', clean_content).replace('```', '').strip()

            parsed_data = None
            try:
                parsed_data = json_module.loads(clean_content)
            except Exception:
                try:
                    match = re.search(r'(\{.*\})', clean_content, re.DOTALL)
                    if match: parsed_data = json_module.loads(match.group(1))
                except Exception as e:
                    logger.warning(f"Failed to parse JSON with regex fallback: {e}")

            # Wrapper classes
            class _ActionWrapper:
                def __init__(self, action_dict):
                    self._dict = {}
                    for k, v in action_dict.items():
                        if isinstance(v, dict):
                            norm = {}
                            for subk, subv in v.items():
                                if subk == 'element_index':
                                    norm['index'] = subv
                                else:
                                    norm[subk] = subv
                            self._dict[k] = norm
                        else:
                            self._dict[k] = v
                    for k, v in self._dict.items(): setattr(self, k, v)

                def model_dump(self, **kwargs):
                    return self._dict

                def get_index(self):
                    for v in self._dict.values():
                        if isinstance(v, dict) and 'index' in v: return v['index']
                    return None

            # Construct AgentOutput manually
            agent_output = None
            if parsed_data and 'action' in parsed_data:
                # 模型可能不按 AgentOutput 结构返回（action 是字符串/dict/缺元素），
                # 归一化必须容错，否则一个畸形响应就炸掉整个 agent 循环
                parsed_data['action'] = _normalize_action_entries(parsed_data.get('action'))

                try:
                    from browser_use.agent.message_manager.service import AgentOutput
                    agent_output = AgentOutput.model_construct(
                        thinking=parsed_data.get('thinking'),
                        evaluation_previous_goal=parsed_data.get('evaluation_previous_goal'),
                        memory=parsed_data.get('memory'),
                        next_goal=parsed_data.get('next_goal'),
                        action=[]
                    )
                    action_list = []
                    for action_dict in parsed_data.get('action', []):
                        action_list.append(_ActionWrapper(action_dict))
                    object.__setattr__(agent_output, 'action', action_list)
                except Exception as e:
                    logger.error(f"🔧 Failed to create AgentOutput: {e}")

            class _ResponseWrapper:
                def __init__(self, orig, completion_obj):
                    self._orig = orig
                    self.content = getattr(orig, 'content', '')
                    self.response_metadata = getattr(orig, 'response_metadata', {})
                    self.completion = completion_obj
                    usage = getattr(orig, 'usage', None) or (
                        orig.response_metadata.get('token_usage') if hasattr(orig, 'response_metadata') else None)
                    if not usage: usage = {}
                    # Fix usage
                    usage = dict(usage) if hasattr(usage, '__dict__') else usage
                    usage.setdefault('prompt_tokens', 0)
                    usage.setdefault('completion_tokens', 0)
                    usage.setdefault('total_tokens', 0)
                    self.usage = usage

                def __getattr__(self, name): return getattr(self._orig, name)

            wrapped = _ResponseWrapper(result, agent_output)
            if hasattr(wrapped, 'usage') and wrapped.usage:
                try:
                    _token_service.add_usage(llm.model, _normalize_chat_usage(wrapped.usage))
                except Exception as e:
                    logger.warning(f"Failed to add token usage: {e}")

            return wrapped

        setattr(llm, 'ainvoke', _fixed_tracked_ainvoke)
        return llm


    TokenCost.register_llm = _patched_register_llm
    logger.info("✅ Successfully patched TokenCost.register_llm")
except Exception as e:
    logger.error(f"❌ Failed to patch TokenCost: {e}")

# Patch BrowserSession.connect (Windows CDP fix)
try:
    from browser_use.browser.session import BrowserSession
    import httpx

    _original_connect = BrowserSession.connect


    async def _patched_connect(self, cdp_url=None):
        if cdp_url: return await _original_connect(self, cdp_url=cdp_url)

        browser_profile = getattr(self, 'browser_profile', None)
        if hasattr(browser_profile, 'cdp_url') and browser_profile.cdp_url:
            return await _original_connect(self, cdp_url=browser_profile.cdp_url)

        port = 9222
        if hasattr(browser_profile, 'extra_chromium_args'):
            for arg in browser_profile.extra_chromium_args:
                if '--remote-debugging-port=' in str(arg):
                    try:
                        port = int(arg.split('=')[1]); break
                    except Exception as e:
                        logger.warning(f"Failed to extract port number from args: {e}")
        if hasattr(browser_profile, 'remote_debugging_port'):
            port = browser_profile.remote_debugging_port

        cdp_endpoint = f"http://localhost:{port}/json/version"

        for attempt in range(10): # 增加重试次数
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    response = await client.get(cdp_endpoint)
                    if response.status_code == 200 and response.text:
                        version_info = response.json()
                        browser_profile.cdp_url = version_info['webSocketDebuggerUrl']
                        return await _original_connect(self, cdp_url=browser_profile.cdp_url)
            except Exception:
                if attempt < 4: await asyncio.sleep(1.0)

        return await _original_connect(self, cdp_url=cdp_url)


    BrowserSession.connect = _patched_connect
    logger.info("✅ Successfully patched BrowserSession.connect")
except Exception as e:
    logger.error(f"❌ Failed to patch BrowserSession.connect: {e}")

# Patch ClickElementAction parameters
try:
    from browser_use.tools.views import ClickElementAction

    _original_click_init = ClickElementAction.__init__


    def _patched_click_init(self, **kwargs):
        fixed_kwargs = {}
        for key, value in kwargs.items():
            if isinstance(value, int) and key not in ['index']:
                fixed_kwargs['index'] = value
            else:
                fixed_kwargs[key] = value
        if len(kwargs) == 1:
            key, value = list(kwargs.items())[0]
            if isinstance(value, int) and key != 'index':
                fixed_kwargs = {'index': value}
        try:
            return _original_click_init(self, **fixed_kwargs)
        except TypeError:
            if fixed_kwargs and isinstance(list(fixed_kwargs.values())[0], int):
                return _original_click_init(self, **{'index': list(fixed_kwargs.values())[0]})
            raise


    ClickElementAction.__init__ = _patched_click_init
except Exception as e:
    logger.error(f"Failed to patch ClickElementAction: {e}", exc_info=True)

# Patch ToolRegistry
try:
    from browser_use.tools.registry.service import Registry as ToolRegistry

    # Force patch Registry class
    _original_execute_action = ToolRegistry.execute_action


    async def _patched_execute_action(self, action_name: str, params: dict, **kwargs):
        # 自动映射 switch_tab -> switch (强制映射)
        if action_name == 'switch_tab':
            logger.info(f"🔧 Force aliasing: switch_tab -> switch")
            action_name = 'switch'

        if isinstance(params, int):
            params = {'index': params}
        elif not isinstance(params, dict) and params is not None:
            # 针对 switch_tab 可能是纯字符串的情况
            if action_name in ['switch_tab', 'switch']:
                params = {'tab_id': params}
            else:
                params = {'value': params} if params else {}

        # 🔧 修复 input action 的参数格式：将 content/value 转换为 text
        # 适配不同LLM模型生成的参数格式
        if action_name in ['input', 'input_text'] and isinstance(params, dict):
            # 检查是否有 content 或 value 字段，转换为 text
            if 'text' not in params:
                if 'content' in params:
                    params['text'] = params.pop('content')
                    logger.info(f"🔧 Converted 'content' -> 'text' for input action: {params.get('index', '?')}")
                elif 'value' in params:
                    params['text'] = params.pop('value')
                    logger.info(f"🔧 Converted 'value' -> 'text' for input action: {params.get('index', '?')}")

        # 针对点击增加延迟，确保 UI 更新 (如弹窗弹出、下拉框展开)
        if action_name in ['click_element', 'click']:
            result = await _original_execute_action(self, action_name, params, **kwargs)
            # 增加延迟到 1.5s，并强制在点击后等待浏览器渲染
            # 尤其是对于 element-plus 等 UI 框架，下拉列表渲染需要时间
            await asyncio.sleep(1.5)
            return result

        return await _original_execute_action(self, action_name, params, **kwargs)


    ToolRegistry.execute_action = _patched_execute_action
    logger.info("✅ Successfully patched ToolRegistry.execute_action with alias support")
except Exception as e:
    logger.error(f"❌ Failed to patch ToolRegistry: {e}")

# Patch ScreenshotWatchdog GLOBALLY to fix timeouts
try:
    from browser_use.browser.watchdogs.screenshot_watchdog import ScreenshotWatchdog

    _original_on_screenshot_event = ScreenshotWatchdog.on_ScreenshotEvent

    # Check if already patched to avoid double patching
    if not getattr(_original_on_screenshot_event, '_is_patched_global', False):
        async def on_ScreenshotEvent(self, event):
            """
            Patched screenshot event handler with increased timeout and optimized parameters.
            """
            try:
                # Try original method first with strict timeout
                result = await asyncio.wait_for(
                    _original_on_screenshot_event(self, event),
                    timeout=3.0  # Reduced for fail-fast
                )
                return result
            except asyncio.TimeoutError:
                logger.warning(f"DEBUG: Watchdog timeout (3s), trying optimized approach...")
                try:
                    # Get CDP session
                    cdp_session = await self.browser_session.get_or_create_cdp_session(target_id=None)
                    if not cdp_session: raise Exception("Failed to get CDP session")

                    params = {'format': 'png', 'quality': 50, 'from_surface': True, 'capture_beyond_viewport': False}

                    # One quick retry
                    result = await asyncio.wait_for(
                        cdp_session.cdp_client.send.Page.captureScreenshot(params=params,
                                                                           session_id=cdp_session.session_id),
                        timeout=3.0
                    )
                    return result

                except Exception as ex:
                    # In Text Mode especially, we don't want to die on screenshot
                    logger.warning(f"DEBUG: Screenshot failed optimized, returning placeholder: {ex}")
                    import base64
                    # 1x1 transparent pixel
                    placeholder = base64.b64decode(
                        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==')
                    return {'data': placeholder}
            except Exception as e:
                logger.error(f"DEBUG: Screenshot unexpected error: {e}")
                import base64
                placeholder = base64.b64decode(
                    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==')
                return {'data': placeholder}


        on_ScreenshotEvent._is_patched_global = True
        ScreenshotWatchdog.on_ScreenshotEvent = on_ScreenshotEvent
        logger.info("✅ Applied Global ScreenshotWatchdog Patch")

    # Patch DOMWatchdog
    from browser_use.browser.watchdogs.dom_watchdog import DOMWatchdog

    _original_capture_clean_screenshot = DOMWatchdog._capture_clean_screenshot

    if not getattr(_original_capture_clean_screenshot, '_is_patched_global', False):
        async def _capture_clean_screenshot(self):
            try:
                # Very short timeout for DOM clean screenshot checks
                return await asyncio.wait_for(_original_capture_clean_screenshot(self), timeout=3.0)
            except Exception as e:
                logger.warning(f"DEBUG: Clean screenshot failed/timed out: {e}, continuing...")
                return None


        _capture_clean_screenshot._is_patched_global = True
        DOMWatchdog._capture_clean_screenshot = _capture_clean_screenshot
        logger.info("✅ Applied Global DOMWatchdog Patch")

except Exception as e:
    logger.error(f"❌ Failed to apply Global Watchdog patches: {e}")

# Patch Agent verdict
try:
    from browser_use.agent.service import Agent
    from browser_use.agent.message_manager.service import AgentOutput

    _original_judge_and_log = Agent._judge_and_log


    def _agent_output_getattr(self, name):
        if name == 'verdict':
            if hasattr(self, 'next_goal') and self.next_goal:
                if any(
                    w in str(self.next_goal).lower() for w in ['complete', 'done', 'finished', 'success']): return True
            if hasattr(self, 'evaluation_previous_goal') and self.evaluation_previous_goal:
                if any(w in str(self.evaluation_previous_goal).lower() for w in ['success', 'complete']): return True
            return False
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")


    if not hasattr(AgentOutput, '__getattr__'):
        AgentOutput.__getattr__ = _agent_output_getattr


    async def _patched_judge_and_log(self):
        try:
            return await _original_judge_and_log(self)
        except AttributeError as e:
            if 'verdict' in str(e):
                return None
            raise


    Agent._judge_and_log = _patched_judge_and_log
except Exception as e:
    logger.error(f"Failed to patch Agent verdict: {e}", exc_info=True)

# Patch LocalBrowserWatchdog._find_free_port to force port 9222 on Linux
try:
    from browser_use.browser.watchdogs.local_browser_watchdog import LocalBrowserWatchdog
    import platform

    _original_find_free_port = LocalBrowserWatchdog._find_free_port

    # 创建补丁函数 - 始终作为实例方法（接受 self）
    def _patched_find_free_port(self):
        if platform.system() == 'Linux':
            logger.info("🔧 Force using port 9222 for Linux environment")
            return 9222
        # 尝试调用原始方法，兼容不同签名
        try:
            return _original_find_free_port(self)
        except TypeError:
            # 如果原始方法不接受 self，尝试不带参数调用
            return _original_find_free_port()

    LocalBrowserWatchdog._find_free_port = _patched_find_free_port
    logger.info("✅ Successfully patched LocalBrowserWatchdog._find_free_port")
except Exception as e:
    logger.error(f"❌ Failed to patch LocalBrowserWatchdog._find_free_port: {e}")

# ============================================================================
# PART 2: Helper Classes
# ============================================================================

from langchain_core.callbacks import BaseCallbackHandler
from typing import Any


class RawResponseLogger(BaseCallbackHandler):
    def on_llm_new_token(self, token: str, **kwargs: Any) -> Any:
        pass

    def on_llm_end(self, response: Any, **kwargs: Any) -> Any:
        try:
            generation = response.generations[0][0]
            logger.info(f"DEBUG: Raw LLM Response: {generation.text}")
        except Exception as e:
            logger.warning(f"Failed to log raw LLM response: {e}", exc_info=True)
# ============================================================================

from browser_use import Agent, Controller
from browser_use.browser.profile import BrowserProfile


def _numbered_task_lines(text: str):
    """提取用户明确编号的步骤行（去掉编号），作为任务明细的权威来源。"""
    lines = []
    for raw in (text or '').splitlines():
        desc = raw.strip()
        if not desc:
            continue
        match = re.match(r'^\s*\d+[\.\s、:]+(.*)', desc)
        if not match:
            continue
        desc = match.group(1).strip()
        while True:
            match = re.match(r'^\s*\d+[\.\s、:]+(.*)', desc)
            if not match:
                break
            desc = match.group(1).strip()
        if desc:
            lines.append(desc)
    return lines


# 单页正文上限：约 3 页可完整进入 AI_PAGE_CONTENT_LIMIT(12000)；
# 超出部分截断，避免单个长列表页（台账/明细）挤掉其他业务页。
AI_PAGE_TEXT_PER_PAGE_LIMIT = 4000


async def capture_page_text(agent_instance) -> dict | None:
    """从 browser-use agent 当前所在页面确定性采集正文（批次5 修法 A）。

    背景：AgentHistory 的 state 只含 page_info/interacted_element/screenshot，没有 DOM 文本；
    而 extracted_content 只在 LLM 主动调 extract_content 动作时才有——真实跑时几乎必然为空，
    Stage 1.5 于是退到 model_thoughts 的「Navigated/Typed/Clicked」动作日志，
    导致 business_model 出现 0 规则/0 状态机。

    这里在每步结束时直接读 document.body.innerText，不依赖 LLM 工具选择。
    browser-use actor Page.evaluate 要求传入箭头函数字符串（"() => ..."），
    返回 str；任何异常（页面跳转中、target 已关闭等）都返回 None，不影响主流程。
    """
    try:
        session = getattr(agent_instance, 'browser_session', None)
        if session is None:
            return None
        page = await session.get_current_page()
        if page is None:
            return None
        url = ''
        title = ''
        try:
            url = str(await page.get_url() or '')
        except Exception:
            url = ''
        try:
            title = str(await page.get_title() or '')
        except Exception:
            title = ''
        text = await page.evaluate(
            '() => (document.body && document.body.innerText || "")'
        )
        text = str(text or '').strip()
        if not text:
            return None
        return {'url': url, 'title': title, 'text': text}
    except Exception as e:
        logger.debug(f"capture_page_text 跳过本步（页面可能正在跳转）: {e}")
        return None


async def capture_interactive_elements(agent_instance) -> dict | None:
    """从 browser-use agent 当前页面采集可交互元素快照（2026-12-16）。

    背景：AI 页面识别（ai_recognition）链路的 Agent 访问了目标系统页面，
    但只采集正文文本——可交互元素被丢弃，导致该链路生成的用例在自动化
    编排时项目元素库为空，被迫再走一遍流水线探索（重复劳动）。

    复用 site_explorer.capture_page_snapshot_js（纯 page.evaluate，兼容
    browser-use Page），与 AI 探索链路产出同构的元素快照（含 index+locator）。
    采集纯 DOM 读，不点击任何东西，不影响 Agent 正在进行的操作；
    任何异常返回 None，不影响主流程（与 capture_page_text 同等克制）。
    """
    try:
        from .site_explorer import capture_page_snapshot_js

        session = getattr(agent_instance, 'browser_session', None)
        if session is None:
            return None
        page = await session.get_current_page()
        if page is None:
            return None
        snapshot = await capture_page_snapshot_js(page)
        elements = snapshot.get('elements') or []
        if not elements:
            return None
        return {
            'url': snapshot.get('url') or '',
            'page_id': snapshot.get('page_id') or '',
            'title': snapshot.get('title') or '',
            'elements': elements,
        }
    except Exception as e:
        logger.debug(f"capture_interactive_elements 跳过本步: {e}")
        return None


class BaseBrowserAgent:
    def __init__(self, execution_mode='text', enable_gif=True, case_name=None):
        self.execution_mode = 'text'
        self.enable_gif = enable_gif  # GIF录制开关
        self.case_name = case_name or "Adhoc Task"  # 用例名称
        # 2026-12-01（批次5）：run_task 的 on_step_end 钩子逐步采集的真实页面正文
        # [{'url','title','text'}]，供 extract_structured_page_content 优先使用。
        # 初始化在 __init__ 而不是 run_task，是为了让测试替身/子类也能读到空列表。
        self.page_texts = []
        # 2026-12-16：AI 页面识别链路逐步采集的可交互元素快照
        # [{'url','page_id','title','elements':[...]}]，供编排元素库沉淀。
        self.page_elements = []

        # Load Config from DB
        from apps.requirement_analysis.models import AIModelConfig

        # Select Config (always use text mode config)
        role_name = 'browser_use_text'
        config_obj = AIModelConfig.objects.filter(role=role_name, is_active=True).first()

        model_config = {}
        if config_obj:
            model_config = {
                'api_key': config_obj.api_key,
                'base_url': config_obj.base_url,
                'model_name': config_obj.model_name,
                'provider': config_obj.model_type,
                'temperature': config_obj.temperature  # 读取配置的temperature
            }

        self.api_key = model_config.get('api_key') or os.getenv('AUTH_TOKEN')
        # Ollama 不校验密钥：api_key 为空时回退为占位值 'ollama'，避免 ChatOpenAI 因空 key 报错
        if not self.api_key and model_config.get('provider') == 'ollama':
            self.api_key = 'ollama'
        self.base_url = model_config.get('base_url') or os.getenv('BASE_URL')
        # Ollama 缺省 base_url 时指向本地服务
        if not self.base_url and model_config.get('provider') == 'ollama':
            self.base_url = 'http://localhost:11434/v1'
        self.model_name = model_config.get('model_name') or os.getenv('MODEL_NAME')
        self.provider = model_config.get('provider', 'openai')

        if not self.api_key:
            raise ValueError(f"No API Key found for mode: {execution_mode}")

        # 智能temperature处理：特殊模型强制使用特定temperature值
        # 格式: {'模型名称关键字': temperature值}
        special_model_temperature_map = {
            'kimi-2.5': 1.0,  # Moonshot AI Kimi 2.5 只支持 temperature=1
            'kimi-k2.5': 1.0,  # Moonshot AI Kimi K2.5 只支持 temperature=1
            'kimi': 1.0,  # 通用Kimi模型匹配（兜底）
            # 未来可以在这里添加其他特殊模型，例如：
            # 'claude-3.5-sonnet': 0.7,
            # 'gpt-4-turbo': 0.0,
        }

        # 确定最终使用的temperature值
        final_temperature = 0.0  # 默认值
        model_name_lower = self.model_name.lower()

        # 1. 优先检查是否是特殊模型
        for model_keyword, temp in special_model_temperature_map.items():
            if model_keyword in model_name_lower:
                final_temperature = temp
                logger.info(f"✅ 检测到特殊模型 '{self.model_name}'，使用强制 temperature={temp}")
                break
        else:
            # 2. 如果不是特殊模型，使用配置中的值
            if 'temperature' in model_config:
                final_temperature = model_config['temperature']
                logger.info(f"📋 使用配置的 temperature={final_temperature}")
            else:
                # 3. 如果配置中没有，使用默认值
                final_temperature = 0.0
                logger.info(f"⚙️ 使用默认 temperature={final_temperature}")

        self.llm = ChatOpenAI(
            model=self.model_name,
            api_key=self.api_key,
            base_url=self.base_url,
            temperature=final_temperature,
            # 输出上限：内网共享网关（Qwen3.8-27B）实测生成 ~20 tok/s，单次调用预算 240s
            # ⇒ 硬上限约 4800 token，这里取 3072（≈154s）留出收尾余量。
            # ⚠️ 这个值**不能拍小**：2026-10-14 曾设为 1536，结果模型真实需要 ~1729 token，
            # 每一步都在同一位置被 finish_reason=length 整齐切断 → JSON 语法错误 →
            # 整步作废（连续 4 次失败、最终超时）。实测 3072 下同类请求 finish_reason=stop。
            max_tokens=3072,
            callbacks=[RawResponseLogger()]
        )

        # browser-use requirement
        try:
            object.__setattr__(self.llm, 'provider', self.provider)
            object.__setattr__(self.llm, 'model', self.model_name)
        except Exception:
            if not hasattr(self.llm, '__pydantic_extra__') or self.llm.__pydantic_extra__ is None:
                self.llm.__pydantic_extra__ = {}
            self.llm.__pydantic_extra__['provider'] = self.provider
            self.llm.__pydantic_extra__['model'] = self.model_name

    def _format_action(self, action):
        # 与步骤落库（extract_step_info）共用同一格式化实现，避免日志与回放两套口径。
        from .ai_execution_helpers import format_agent_action
        return format_agent_action(action)

    async def analyze_task(self, task_description: str):
        try:
            # 明确要求：用户输入里的每个编号行 = 一个独立步骤，禁止合并。
            # 此前弱 prompt 导致模型把 "1.访问…\n2.输入…\n3.输入…\n4.点击…" 合并成
            # 一个元素，后续 mark_task_complete(task_id=1) 一勾全绿，明细完全失真。
            prompt = (
                "Break down this task into minimal atomic steps.\n"
                "RULES:\n"
                "1. Each numbered line in the user input is ONE separate step. NEVER merge multiple lines into one element.\n"
                "2. Keep the same language and wording as the user input.\n"
                f"Task:\n{task_description}\n"
                "Return ONLY a JSON array of strings, one element per step."
            )
            response = await self.llm.ainvoke(prompt)
            content = response.content.strip() if hasattr(response, 'content') else str(response)

            steps = []
            try:
                import json
                match = re.search(r'(\[.*\])', content, re.DOTALL)
                if match: steps = json.loads(match.group(1))
            except Exception as e:
                logger.warning(f"Failed to parse task analysis JSON: {e}")
                steps = []

            if not steps:
                steps = [s for s in task_description.split('\n') if s.strip()]

            # 归一化（双保险）：
            # 1) 模型仍可能把多行合并进一个元素（内含 \n）→ 按行二次拆分；
            # 2) 递归去除每行开头的重复序号。
            cleaned_steps = []
            for s in steps:
                for line in str(s).split('\n'):
                    desc = line.strip()
                    if not desc:
                        continue
                    while True:
                        match = re.match(r'^\s*\d+[\.\s、:]+(.*)', desc)
                        if not match: break
                        desc = match.group(1).strip()
                    if desc:
                        cleaned_steps.append(desc)

            # 兜底：用户输入里的编号行就是用户明确写下的步骤，必须优先于模型输出。
            # 2026-11-16 事故：自然语言入口生成的计划把 5 个编号步骤 + 说明文字
            # 塞进 1 个任务，第 6 步填项目名就被 auto-mark 打勾 → 全程显示成功。
            numbered_lines = _numbered_task_lines(task_description)
            if len(numbered_lines) >= 2:
                if len(cleaned_steps) != len(numbered_lines):
                    logger.warning(
                        f"⚠️ Task analysis produced {len(cleaned_steps)} steps but input has "
                        f"{len(numbered_lines)} numbered lines; using input lines as authoritative steps.")
                cleaned_steps = numbered_lines

            return [{'id': i + 1, 'description': s, 'status': 'pending'} for i, s in enumerate(cleaned_steps)]
        except Exception:
            # LLM 调用失败时不能退化成"1 个大任务"——那样任何一次点击都会把它
            # 标完成，收尾看起来全绿。按用户编号行拆分才能保住明细粒度。
            numbered_lines = _numbered_task_lines(task_description)
            steps = numbered_lines if len(numbered_lines) >= 2 else [
                line.strip() for line in (task_description or '').splitlines() if line.strip()]
            return [{'id': i + 1, 'description': s, 'status': 'pending'} for i, s in enumerate(steps)]

    def _cleanup_zombie_chrome(self):
        """Clean up any existing Chrome processes on port 9222 (Linux only)"""
        import platform
        import psutil
        
        if platform.system() != 'Linux':
            return

        logger.info("🧹 Cleaning up zombie Chrome processes...")
        cleaned_count = 0
        try:
            for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
                try:
                    # Check for chrome/chromium
                    if proc.info['name'] and ('chrome' in proc.info['name'] or 'chromium' in proc.info['name']):
                        # Check command line for port 9222
                        cmdline = proc.info.get('cmdline', [])
                        if cmdline and any('9222' in str(arg) for arg in cmdline):
                            logger.info(f"Killing zombie chrome pid={proc.pid}")
                            proc.kill()
                            cleaned_count += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    pass
        except Exception as e:
            logger.warning(f"⚠️ Failed to cleanup zombie chrome: {e}")
        
        if cleaned_count > 0:
            logger.info(f"✅ Cleaned up {cleaned_count} zombie Chrome processes")

    def _create_browser_profile(self):
        # Default implementation, can be overridden
        chrome_path = None
        import platform

        system = platform.system()
        if system == 'Windows':
            paths = [
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                os.path.expanduser(r"~\AppData\Local\Google\Chrome\Application\chrome.exe")
            ]
            for p in paths:
                if os.path.exists(p):
                    chrome_path = p
                    break
        elif system == 'Linux':
            # Linux 系统常见的 Chrome 路径 - 优先使用我们预装的浏览器
            paths = [
                # 优先使用Docker容器中预装的Chromium
                '/usr/bin/chromium-browser',
                '/usr/bin/chromium',
                '/usr/bin/google-chrome',
                # 检查Playwright安装的浏览器
                '/ms-playwright/chromium-*/chromium-linux/chromium',
                '/root/.cache/ms-playwright/chromium-*/chromium-linux/chromium',
                # 备用路径
                '/usr/bin/google-chrome-stable',
                '/opt/google/chrome/chrome',
                '/snap/bin/chromium',
            ]
            for p in paths:
                # 支持通配符路径
                if '*' in p:
                    import glob
                    matches = glob.glob(p)
                    if matches:
                        for match in matches:
                            if os.path.exists(match) and os.access(match, os.X_OK):
                                chrome_path = match
                                logger.info(f"找到浏览器: {chrome_path}")
                                break
                        if chrome_path:
                            break
                elif os.path.exists(p) and os.access(p, os.X_OK):
                    chrome_path = p
                    logger.info(f"找到浏览器: {chrome_path}")
                    break
            
            # 如果还是没找到，尝试查找Playwright的默认路径或让browser-use自行安装
            if not chrome_path:
                import glob
                playwright_paths = glob.glob('/ms-playwright/**/chromium', recursive=True)
                playwright_paths.extend(glob.glob('/root/.cache/ms-playwright/**/chromium', recursive=True))
                playwright_paths.extend(glob.glob('/ms-playwright/**/chromium-linux/chromium', recursive=True))
                playwright_paths.extend(glob.glob('/root/.cache/ms-playwright/**/chromium-linux/chromium', recursive=True))
                for p in playwright_paths:
                    if os.path.exists(p) and os.access(p, os.X_OK):
                        chrome_path = p
                        logger.info(f"通过Playwright找到浏览器: {chrome_path}")
                        break
                
                # 最后的备用方案：让browser-use自行处理浏览器安装
                if not chrome_path:
                    logger.info("未找到预装浏览器，将让browser-use自动安装")
                    chrome_path = None  # 让browser-use处理

        # 基础性能优化参数
        extra_args = [
            '--disable-blink-features=AutomationControlled',
            '--disable-infobars', '--disable-notifications',
            '--disable-background-networking',
            '--disable-background-timer-throttling',
            '--disable-renderer-backgrounding',
            '--disable-backgrounding-occluded-windows',
            '--disable-extensions',
            '--disable-web-security',  # 允许跨域请求
        ]

        # 根据操作系统添加特定参数
        if system == 'Linux':
            # Linux 服务器环境（特别是无头环境）必需的参数
            extra_args.extend([
                '--no-sandbox',  # Linux 必需：禁用沙箱
                '--disable-setuid-sandbox',  # Linux 必需：禁用 setuid 沙箱
                '--disable-dev-shm-usage',  # Linux 必需：使用 /tmp 而不是 /dev/shm
                '--disable-gpu',  # 禁用 GPU 加速（服务器通常无 GPU）
                '--headless=new',  # Linux 服务器使用无头模式
                '--disable-software-rasterizer',  # 禁用软件光栅化器
                '--remote-debugging-port=9222',  # 使用固定端口，避免随机端口导致连接失败
                '--remote-debugging-address=0.0.0.0', # 允许远程连接，而不仅仅是 127.0.0.1
                '--no-zygote',  # 减少进程数
                '--single-process',  # 单进程模式，虽然不稳定但能解决某些 Docker 环境下的 PID 问题
            ])
        else:
            # macOS 和 Windows 使用显示模式
            extra_args.extend([
                '--no-sandbox',  # 兼容性
                '--disable-gpu',
                '--remote-debugging-port=9222',
            ])

        return BrowserProfile(
            headless=(system == 'Linux'),  # Linux 使用无头模式，其他系统使用显示模式
            disable_security=True,
            executable_path=chrome_path,
            args=extra_args,
            wait_for_network_idle_page_load_time=0.2,
            minimum_wait_page_load_time=0.05,
            wait_between_actions=0.1,
            enable_default_extensions=False
        )

    async def run_task(self, task_description: str, planned_tasks=None, callback=None, should_stop=None,
                       collect_page_text=False, collect_elements=False):
        # Cleanup potential zombie processes before starting
        self._cleanup_zombie_chrome()

        # 批次5：采集开关按次重置，避免同一实例多次 run_task 累积旧页面
        self.page_texts = []
        self.page_elements = []

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        controller = Controller()
        _task_was_done = False

        @controller.action('Done')
        async def done(success: bool = True, text: str = ""):
            nonlocal _task_was_done
            _task_was_done = True
            return f"Finished: {text}"

        @controller.action('mark_task_complete')
        async def mark_task_complete(task_id: int):
            logger.info(f"✅ Explicitly marking task {task_id} as completed")
            if callback:
                try:
                    data = {'task_id': int(task_id), 'status': 'completed', 'source': 'explicit'}
                    if asyncio.iscoroutinefunction(callback):
                        await callback(data)
                    else:
                        callback(data)
                except Exception as e:
                    logger.warning(f"Failed to execute mark_task_complete callback: {e}")
            return f"Task {task_id} marked completed"

        # 构建强化版 Prompt
        final_task = task_description
        if planned_tasks:
            final_task += "\n\nIMPORTANT INSTRUCTION:\n"
            final_task += "You have a list of sub-tasks. Execute strictly in order.\n"
            final_task += "CRITICAL: MUST call 'mark_task_complete(task_id=...)' IMMEDIATELY after verifying each sub-task completion. NEVER skip this step. For every action you take, there MUST be a corresponding mark_task_complete call.\n"
            final_task += "IMPORTANT: If a sub-task (like opening a URL) is already fulfilled by the initial state, YOU MUST mark it complete in your VERY FIRST STEP.\n"
            final_task += "Sub-tasks (Execute in order):\n"
            cleaned_tasks = []
            for t in planned_tasks:
                desc = t['description']
                # 递归去除所有层级的重复序号，例如 "1. 1. xxx" -> "xxx"
                while True:
                    match = re.match(r'^\s*\d+[\.\s、:]+(.*)', desc)
                    if not match: break
                    desc = match.group(1).strip()
                cleaned_tasks.append(f"{t['id']}. {desc}")
            final_task += "\n".join(cleaned_tasks)

        # 极限效率版标记指令
        from datetime import datetime
        final_task += f"\n\nCURRENT TIME: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        final_task += "\nCRITICAL PERFORMANCE & SYNC RULES:\n"
        final_task += "1. ACTION-TASK MAPPING: For EVERY sub-task that requires an action (click, input, select), you MUST call 'mark_task_complete(task_id=...)' in the SAME STEP as that action. DO NOT skip any task ID. Example: After clicking a button for task 8, immediately call mark_task_complete(task_id=8). IF YOU PERFORM MULTIPLE ACTIONS IN ONE STEP, YOU MUST CALL mark_task_complete FOR EACH CORRESPONDING TASK.\n"
        final_task += "2. NO JAVASCRIPT IN INPUT: When a task asks for a timestamp, YOU MUST compute the final string yourself (e.g., 'V8.01734892400').\n"
        final_task += "   - DO NOT output 'Date.now()' or '{{...}}' strings. Use the CURRENT TIME provided above to estimate a timestamp.\n"
        final_task += "3. DROPDOWN & MODAL ISOLATION: If an action (clicking a button/dropdown) triggers a UI change (modal opens/dropdown expands), YOU MUST STOP and WAIT for the next step to see the new elements. DO NOT attempt to interact with newly appeared elements (like dropdown options) in the same step as the click that opened them.\n"
        final_task += "4. ULTRALIGHT THINKING: Keep 'thinking' under 10 words. Just list next actions. Merge multiple INPUTS if they are on the same form, but NEVER merge a UI-opening click with its subsequent interaction. SPEED IS CRITICAL - respond as quickly as possible.\n"
        final_task += "5. RETRY LOGIC: If a previous 'save' or 'submit' failed (e.g., error toast), RE-VERIFY all fields. Re-select dropdowns and re-input text to ensure the form is complete. Often errors are caused by missing project selection.\n"
        final_task += "6. DO NOT REPEAT: If a task is complete, mark it and MOVE ON. Don't re-confirm unless the system requires it.\n"
        final_task += "7. VERIFICATION: Task 15/16 usually require checking the list. Ensure you are on the correct page and the new data is visible before marking complete.\n"

        if 'qwen' in self.model_name.lower() or 'deepseek' in self.model_name.lower():
            final_task += "8. EXTREMELY MINIMIZE output tokens for speed. Keep responses as short as possible while maintaining accuracy.\n"

        # 核心修复: 清理 task 长文本中的 URL，防止中文标点紧贴 URL 导致 browser-use 解析错误
        # 例如 "http://localhost:3000，" -> "http://localhost:3000 "
        try:
            # 在中文标点前加空格，避免它们成为 URL 的一部分
            final_task = re.sub(r'(https?://[^\s\u4e00-\u9fa5]+?)(?=[，；。、！])', r'\1 ', final_task)
            logger.info(f"🔧 Optimized task description for URL extraction")
        except Exception as e:
            logger.warning(f"Failed to clean task description URLs: {e}")

        # 浏览器配置：必须在使用前构建（此前直接引用未赋值的 browser_profile，导致
        # AI 智能模式在分析阶段之后抛 NameError: name 'browser_profile' is not defined）
        browser_profile = self._create_browser_profile()

        agent = Agent(
            task=final_task,
            llm=self.llm,
            controller=controller,
            browser_profile=browser_profile,
            use_vision=False,
            max_actions_per_step=10,  # 增加步进密度，减少总步骤数，降低超时风险
            max_retries=1,  # 减少重试次数以提高速度 (从2改为1)
            max_failures=5,  # 从2放宽到5：内网共享网关(new-api+27B)实测生成仅~16 tok/s、正常步已13~23s，
                             # 服务端一次波动就连续穿60s，2连败即判死整个run（2026-10-13两次AI流水线失败根因）
            llm_timeout=240,  # 从60放宽到240s：覆盖1536token输出上限(~96s)+大DOM预填充(~30s)+服务端波动余量
            step_timeout=300,  # 必须大于llm_timeout：一步=LLM调用+动作执行，留60s给动作
            generate_gif=self.enable_gif,  # 根据开关决定是否生成GIF
        )
        agent._task_was_done = False

        # Callback helper - 添加任务标记跟踪
        last_processed_step = 0
        last_marked_task_id = 0  # 跟踪上一次标记的任务ID

        async def on_step_end(agent_instance):
            nonlocal last_processed_step, last_marked_task_id

            # 批次5 修法 A：在 should_stop/done 的 raise 之前采集，保证最后一步所在页面也能被读到。
            if collect_page_text:
                captured = await capture_page_text(agent_instance)
                if captured:
                    self.page_texts.append(captured)

            # 2026-12-16：AI 页面识别链路顺手采集可交互元素（按 URL 去重，同页只采一次）。
            # 采集在 should_stop raise 之前，与 page_text 同等时机。
            if collect_elements:
                captured_el = await capture_interactive_elements(agent_instance)
                if captured_el and not any(
                        p.get('url') == captured_el.get('url') for p in self.page_elements):
                    self.page_elements.append(captured_el)

            if should_stop:
                do_stop = await should_stop() if asyncio.iscoroutinefunction(should_stop) else should_stop()
                if do_stop: raise KeyboardInterrupt("User requested stop")

            if _task_was_done:
                raise KeyboardInterrupt("Done")

            history = getattr(agent_instance, 'history', [])
            if hasattr(history, 'history'): history = history.history

            if len(history) > last_processed_step:
                for i in range(last_processed_step, len(history)):
                    step = history[i]
                    # Log logic here
                    try:
                        actions = []
                        if hasattr(step, 'model_output') and hasattr(step.model_output, 'action'):
                            raw = step.model_output.action
                            actions = raw if isinstance(raw, list) else [raw]

                        # 检查这一步是否调用了mark_task_complete
                        step_has_task_complete = False
                        step_marked_task_id = None
                        for action in actions:
                            action_dict = action.model_dump() if hasattr(action, 'model_dump') else getattr(action,
                                                                                                            '_action_dict',
                                                                                                            {})
                            if 'mark_task_complete' in action_dict:
                                step_has_task_complete = True
                                step_marked_task_id = action_dict['mark_task_complete'].get('task_id')
                                last_marked_task_id = step_marked_task_id
                                break

                        # 检查这一步是否有实际操作（非mark_task_complete的操作）
                        has_real_action = False
                        for action in actions:
                            action_dict = action.model_dump() if hasattr(action, 'model_dump') else getattr(action,
                                                                                                            '_action_dict',
                                                                                                            {})
                            for key in action_dict.keys():
                                if key not in ['mark_task_complete', 'done']:
                                    has_real_action = True
                                    break
                            if has_real_action:
                                break

                        action_str = " | ".join([self._format_action(a) for a in actions]) or "（本步无动作）"
                        log_content = f"\n[Step {i + 1}]\n执行: {action_str}\n"

                        if callback:
                            if asyncio.iscoroutinefunction(callback):
                                await callback({'type': 'log', 'content': log_content})
                            else:
                                callback({'type': 'log', 'content': log_content})

                        # 2026-11-16：自动补标已移除。
                        # 原逻辑"有动作就补标下一个任务"会把"填项目名"当成
                        # "登录+建项目+提交申请"全部完成，收尾按 planned 判定 passed。
                        # 任务完成只能来自显式 mark_task_complete 或 done(success=True)，
                        # 这里只留可追溯日志，不再修改任务状态。
                        if has_real_action and not step_has_task_complete and planned_tasks:
                            logger.info(
                                "ℹ️ Step %s had actions but no mark_task_complete; "
                                "task statuses remain unchanged", i + 1)

                    except Exception as e:
                        logger.warning(f"⚠️ Error in on_step_end processing: {e}")
                last_processed_step = len(history)

        try:
            # Try to pass callback
            import inspect
            sig = inspect.signature(agent.run)
            if 'on_step_end' in sig.parameters:
                await agent.run(max_steps=100, on_step_end=on_step_end)
            else:
                await agent.run(max_steps=100)
        except KeyboardInterrupt:
            pass
        except Exception as e:
            logger.error(f"Agent execution error: {e}")
            raise

        # 在任务结束时检查不一致的任务状态
        history = getattr(agent, 'history', [])
        if history:
            logger.info("🔍 Performing final task status consistency check")
            # 检查是否有任务执行了但未标记完成
            executed_tasks_info = self._find_executed_tasks(history)
            if executed_tasks_info and executed_tasks_info.get('unmarked_actions'):
                logger.warning(
                    f"⚠️ Found {executed_tasks_info['executed_actions']} executed actions, but only {len(executed_tasks_info['marked_tasks'])} tasks were explicitly marked complete")
                logger.warning(f"⚠️ Unmarked actions: {executed_tasks_info['unmarked_actions']}")
                logger.warning("⚠️ This indicates the AI agent did not follow the 'mark_task_complete' rule properly.")

        return history

    def _find_executed_tasks(self, history):
        """
        通过分析执行历史找出已执行但未标记完成的任务
        """
        if not history or not hasattr(history, 'steps'):
            return []

        executed_actions = {}  # 已执行的操作类型和索引，以及对应的步骤
        marked_tasks = set()  # 已标记完成的任务ID

        # 分析执行历史
        for step_idx, step in enumerate(getattr(history, 'steps', [])):
            # 检查每一步中的actions
            actions = getattr(step, 'actions', [])
            for action in actions:
                # 记录已执行的操作
                if hasattr(action, 'input'):
                    action_key = f"input_{action.input.index}"
                    executed_actions[action_key] = {
                        'step': step_idx,
                        'action': 'input',
                        'index': action.input.index
                    }
                elif hasattr(action, 'click'):
                    action_key = f"click_{action.click.index}"
                    executed_actions[action_key] = {
                        'step': step_idx,
                        'action': 'click',
                        'index': action.click.index
                    }
                elif hasattr(action, 'switch_tab'):
                    action_key = f"switch_tab_{action.switch_tab.tab_id}"
                    executed_actions[action_key] = {
                        'step': step_idx,
                        'action': 'switch_tab',
                        'tab_id': action.switch_tab.tab_id
                    }

                # 记录已标记完成的任务
                if hasattr(action, 'mark_task_complete'):
                    marked_tasks.add(action.mark_task_complete.task_id)

        # 理想情况下应该有一个映射机制来关联操作和任务，但由于我们没有这个映射，
        # 我们只能记录未标记完成的执行操作作为调试信息
        unmarked_actions = []
        for action_key, action_info in executed_actions.items():
            unmarked_actions.append({
                'action': action_info['action'],
                'step': action_info['step'],
                'details': action_key
            })

        return {
            'marked_tasks': list(marked_tasks),
            'executed_actions': len(executed_actions),
            'unmarked_actions': unmarked_actions
        }

    async def run_full_process(self, task_description: str, analysis_callback=None, step_callback=None,
                               should_stop=None, collect_page_text=False, collect_elements=False):
        planned_tasks = await self.analyze_task(task_description)
        if analysis_callback:
            if asyncio.iscoroutinefunction(analysis_callback):
                await analysis_callback(planned_tasks)
            else:
                analysis_callback(planned_tasks)

        return await self.run_task(task_description, planned_tasks, step_callback, should_stop,
                                  collect_page_text=collect_page_text, collect_elements=collect_elements)
