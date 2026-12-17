import os
import json
import time
import uuid
import asyncio
import logging
from typing import List, Dict, Any, Optional
from datetime import datetime

try:
    from PyPDF2 import PdfReader
except ImportError:
    from PyPDF2 import PdfFileReader as PdfReader
    
try:
    import docx
except ImportError:
    docx = None
from django.conf import settings
from django.core.files.storage import default_storage

from .models import RequirementDocument, RequirementAnalysis, BusinessRequirement, GeneratedTestCase, AnalysisTask

logger = logging.getLogger(__name__)

# 浏览器探索总时间预算（秒）。
# ① 传给浏览器代理的 should_stop：到点后代理在下一步边界自行中止（on_step_end 抛 KeyboardInterrupt）；
# ② pipeline/services.py 的外层 wait_for 用同一常量 +60s 收尾余量，保证取消真正生效。
# 历史教训（2026-10-13 两次 AI 流水线失败）：原先 with ThreadPoolExecutor() 的 __exit__
# 会 shutdown(wait=True) 阻塞到代理线程自然结束，120s 外层超时到点后代理仍继续跑数分钟、
# 继续烧 LLM 调用，超时异常被拖到线程结束才抛出——盖子根本刹不停车。
BROWSER_EXPLORATION_TIME_BUDGET_SECONDS = 900


class DocumentProcessor:
    """文档处理服务 - 使用 DocumentParserEngine 智能解析"""
    
    @classmethod
    def extract_text(cls, document: RequirementDocument) -> str:
        """根据文档类型提取文本（使用智能解析引擎）"""
        from .document_parser import DocumentParserEngine
        
        try:
            file_path = document.file.path
            result = DocumentParserEngine.parse(file_path, document.document_type)
            
            # 更新文档解析元数据
            document.extracted_text = result['text']
            document.parse_method = result['method']
            document.ocr_used = result['ocr_used']
            document.page_count = result['page_count']
            
            if result['warnings']:
                logger.warning(f"文档解析警告 ({document.title}): {result['warnings']}")
            
            document.save(update_fields=['extracted_text', 'parse_method', 'ocr_used', 'page_count'])
            return result['text']
        except Exception as e:
            logger.error(f"文档解析失败: {e}")
            # 降级到原始解析方法
            return cls._extract_text_legacy(document)
    
    # ===== 保留原始方法作为降级方案 =====
    
    @staticmethod
    def extract_text_from_pdf(file_path: str) -> str:
        """从PDF文件提取文本（降级方法）"""
        try:
            text = ""
            with open(file_path, 'rb') as file:
                pdf_reader = PdfReader(file)
                for page in pdf_reader.pages:
                    text += page.extract_text() + "\n"
            return text.strip()
        except Exception as e:
            logger.error(f'PDF文本提取失败: {e}')
            return f'PDF文本提取失败: {str(e)}'
    
    @staticmethod
    def extract_text_from_docx(file_path: str) -> str:
        """从Word文档提取文本（降级方法）"""
        try:
            doc = docx.Document(file_path)
            text = ""
            for paragraph in doc.paragraphs:
                text += paragraph.text + "\n"
            return text.strip()
        except Exception as e:
            logger.error(f'Word文档文本提取失败: {e}')
            return f'Word文档文本提取失败: {str(e)}'
    
    @staticmethod
    def extract_text_from_txt(file_path: str) -> str:
        """从文本文件提取文本"""
        try:
            with open(file_path, 'r', encoding='utf-8') as file:
                return file.read().strip()
        except UnicodeDecodeError:
            try:
                with open(file_path, 'r', encoding='gbk') as file:
                    return file.read().strip()
            except Exception as e:
                logger.error(f'文本文件读取失败: {e}')
                return f'文本文件读取失败: {str(e)}'
        except Exception as e:
            logger.error(f'文本文件读取失败: {e}')
            return f'文本文件读取失败: {str(e)}'
    
    @classmethod
    def _extract_text_legacy(cls, document: RequirementDocument) -> str:
        """降级解析方法（原始逻辑）"""
        file_path = document.file.path
        
        if document.document_type == 'pdf':
            return cls.extract_text_from_pdf(file_path)
        elif document.document_type == 'docx':
            return cls.extract_text_from_docx(file_path)
        elif document.document_type in ('txt', 'md', 'csv', 'html', 'rtf'):
            return cls.extract_text_from_txt(file_path)
        else:
            return "不支持的文档类型"


class AIService:
    """AI服务类 - 模拟大模型调用"""
    
    @staticmethod
    async def access_and_analyze_page(
        url: str, instruction: str, credentials: dict | None = None,
        project=None, user=None,
    ) -> Dict[str, Any]:
        """
        访问页面并分析内容

        Args:
            url: 目标页面URL
            instruction: AI指令
            credentials: 可选登录凭据 {'account': ..., 'password': ...}。
                页面识别模式下 requirement_text 恒为空，若目标站点需登录，
                未注入凭据时 agent 只能看到登录页 → 生成的表层用例全是"账号/密码/记住我"校验。
                2026-11-23 起 pipeline 会把已加密落库的凭据解密后在内存中传进来，
                让 agent 先登录再读业务页面。默认 None 保持旧调用方兼容。

        Returns:
            Dict包含页面内容和分析结果
        """
        try:
            from apps.ui_automation.ai_agent import run_full_process_sync
            import concurrent.futures

            # 构建任务描述
            task_description = f"{instruction}\n\n请访问以下URL并分析页面内容：{url}"
            # 批次5（修法 B 附带）：页面正文由 run_task 的 on_step_end 钩子确定性采集（修法 A），
            # 这句只是零成本的补充提示，不是主路径。
            task_description += (
                "\n采集要求：每个业务页面到达后，如需记录页面内容请调用 extract_content 输出页面正文；"
                "重点浏览菜单、列表、表单、详情与状态流转页面。"
            )
            # 2026-12-17：凭据注入统一移入 _build_task()（覆盖校验补探索轮复用同一逻辑），
            # 语义不变：凭据只存在于内存中拼进 agent 任务描述，不写日志、不落产物。

            def run_browser_agent(task_desc, budget_seconds):
                """在线程池中运行浏览器代理

                2026-12-17：参数化任务描述与预算，供覆盖校验后的补探索轮复用。
                """
                # 时钟从线程真正启动时算起
                deadline = time.monotonic() + budget_seconds
                # 直接使用run_full_process_sync函数；
                # should_stop 绑定同一预算：到点后代理在下一步边界抛 KeyboardInterrupt 自行退出，
                # 使下方 executor.shutdown(wait=True) 有界（2026-10-13 修复）
                # 2026-11-23：return_structured=True 让 agent 回传抽取的页面文本，
                # 替代原先 str(history) 的动作日志（详见 ai_agent.extract_structured_page_content）
                return run_full_process_sync(
                    task_desc,
                    execution_mode='text',
                    enable_gif=False,
                    should_stop=lambda: time.monotonic() >= deadline,
                    return_structured=True,
                    collect_page_text=True,  # 批次5：确定性采集 DOM 正文
                    # 2026-12-16：顺手采集可交互元素（编排元素库沉淀，免重走流水线探索）。
                    # 仅在调用方给出 project+user 时开启（入库需要归属）。
                    collect_elements=bool(project is not None and user is not None),
                )

            def _build_task(desc):
                """组装含凭据注入的完整任务描述（两轮共用）。"""
                full = desc
                c = credentials or {}
                if c.get('account') or c.get('password'):
                    full += (
                        "\n\n【站点登录凭据】目标站点需要先登录才能看到业务页面。"
                        f"登录账号：{c.get('account', '')}；登录密码：{c.get('password', '')}。"
                        "请先用以上凭据完成登录；若跳转登录页，定位账号/密码输入框填入并提交，"
                        "登录成功后继续访问系统内部的业务页面（菜单、列表、表单、详情、状态流转），"
                        "再基于登录后的真实业务页面内容做分析。"
                        "不要只分析登录表单本身，不要把凭据写入任何输出文件或用例正文。"
                    )
                return full

            # 使用线程池执行器来运行同步/异步混合操作
            loop = asyncio.get_running_loop()
            # 关键修复（2026-10-13）：弃用 with ThreadPoolExecutor()。
            # with 块退出时的 shutdown(wait=True) 会无限期等待代理线程自然结束——
            # 外层 wait_for 到点后代理仍在跑并继续烧 LLM 调用，超时异常被拖到线程结束才抛出。
            # 现在代理到点自行中止，finally 里的 shutdown(wait=True) 通常数秒返回，
            # 最坏也只等多完一个在途 LLM 调用（受 llm_timeout=240 约束）。
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            try:
                result = await loop.run_in_executor(
                    executor, run_browser_agent, _build_task(task_description),
                    BROWSER_EXPLORATION_TIME_BUDGET_SECONDS)

                # ── 2026-12-17 页面覆盖硬校验（方案1）──
                # Agent 偶发"登录后只逛 1-2 页就收工"（12-16 TASK_EE719203 只识别登录页
                # +首页 → 生成仅 20 条用例）。识别页面数低于阈值时，带已访问清单补探索一轮。
                min_pages = int(getattr(settings, 'AI_MIN_EXPLORED_PAGES', 6))

                def _unique_urls(elems):
                    urls = set()
                    for snap in elems or []:
                        u = (snap or {}).get('url') if isinstance(snap, dict) else None
                        if u:
                            urls.add(u)
                    return urls

                first_urls = _unique_urls(
                    result.get('page_elements') if isinstance(result, dict) else None)
                if first_urls and len(first_urls) < min_pages:
                    logger.info(
                        f"[页面覆盖校验] 第一轮仅识别 {len(first_urls)} 页"
                        f"（阈值 {min_pages}），触发补探索一轮"
                    )
                    visited = '\n'.join(f'- {u}' for u in sorted(first_urls))
                    extra_task = (
                        f"{instruction}\n\n请访问以下URL并分析页面内容：{url}"
                        f"\n\n【补探索任务】前一轮仅访问了以下 {len(first_urls)} 个页面：\n"
                        f"{visited}\n覆盖不充分。请继续访问该系统中尚未访问的其他"
                        "菜单/业务页面（导航栏、左侧菜单逐个点开），"
                        f"至少再访问 {min_pages - len(first_urls) + 2} 个不同页面；"
                        "每个新页面到达后调用 extract_content 输出页面正文。"
                        "不要重复访问上面已列出的页面。"
                    )
                    extra_budget = int(getattr(
                        settings, 'AI_EXTRA_EXPLORATION_BUDGET_SECONDS',
                        BROWSER_EXPLORATION_TIME_BUDGET_SECONDS // 2))
                    try:
                        extra_result = await loop.run_in_executor(
                            executor, run_browser_agent, _build_task(extra_task),
                            extra_budget)
                        if isinstance(extra_result, dict) and isinstance(result, dict):
                            # 按 URL 去重合并两轮页面元素快照
                            by_url = {}
                            for snap in (result.get('page_elements') or []) + \
                                        (extra_result.get('page_elements') or []):
                                u = (snap or {}).get('url') if isinstance(snap, dict) else None
                                if u and u not in by_url:
                                    by_url[u] = snap
                            merged_pages = list(by_url.values())
                            merged_content = (
                                (result.get('page_content') or '') + '\n\n'
                                + (extra_result.get('page_content') or ''))
                            result = dict(result)
                            result['page_elements'] = merged_pages
                            result['page_content'] = merged_content
                            logger.info(
                                f"[页面覆盖校验] 补探索完成：页面 "
                                f"{len(first_urls)} → {len(merged_urls) if (merged_urls := _unique_urls(merged_pages)) else len(merged_pages)}，"
                                f"正文合并后 {len(merged_content)} 字符"
                            )
                    except Exception as extra_err:
                        # 补探索失败不致命：沿用第一轮结果继续生成
                        logger.warning(f"[页面覆盖校验] 补探索失败，沿用第一轮结果: {extra_err}")
            finally:
                executor.shutdown(wait=True)
            
            # 处理不同类型的返回值
            page_content = ''
            analysis_summary = ''

            # 2026-11-23：优先使用 AgentHistoryList 抽取的结构化页面文本。
            # 兜底仍是 str(history) 动作日志——业务价值低，故上限可调且默认收紧到 12000。
            content_limit = int(getattr(settings, 'AI_PAGE_CONTENT_LIMIT', 12000))
            if isinstance(result, dict) and 'extracted_count' in result:
                # 新结构化返回（ai_agent.extract_structured_page_content）
                page_content = (result.get('page_content') or '')[:content_limit]
                analysis_summary = result.get('summary') or ''
                if not page_content:
                    history = result.get('history')
                    if history is not None:
                        page_content = f"页面访问结果（兜底：浏览器动作日志，业务价值低）：{str(history)[:content_limit]}"
                    analysis_summary = analysis_summary or "页面访问成功，但未抽取到结构化页面内容"
                else:
                    logger.info(
                        f"结构化页面内容抽取成功：source={result.get('source', '')} "
                        f"page_texts={result.get('page_text_count', 0)} "
                        f"extracted={result.get('extracted_count', 0)} "
                        f"thoughts={result.get('thought_count', 0)} len={len(page_content)}"
                    )
            elif isinstance(result, dict):
                # 兼容历史 dict 返回（analysis.page_content）
                page_content = (result.get('analysis', {}).get('page_content', '') or '')[:content_limit]
                analysis_summary = result.get('analysis', {}).get('summary', '')
            else:
                # 兜底：直接返回 history（如旧版 mock / 其他调用方）
                try:
                    result_str = str(result)
                    if result_str:
                        page_content = f"页面访问结果（兜底：浏览器动作日志，业务价值低）：{result_str[:content_limit]}"
                        analysis_summary = "页面访问成功，已获取内容"
                except Exception as e:
                    logger.error(f"处理返回结果失败: {e}")
                    analysis_summary = f"页面访问成功，但无法解析结果: {str(e)}"
            
            # 构建分析结果
            analysis_result = {
                'url': url,
                'instruction': instruction,
                'page_content': page_content,
                'analysis_summary': analysis_summary,
                # 2026-12-16：Agent 逐步采集的可交互元素快照（编排元素库沉淀用）
                'page_elements': (result.get('page_elements') or [])
                                 if isinstance(result, dict) else [],
            }
            
            return analysis_result
            
        except Exception as e:
            logger.error(f"页面访问和分析失败: {e}")
            import traceback
            logger.error(f"详细错误: {traceback.format_exc()}")
            return {
                'url': url,
                'instruction': instruction,
                'page_content': '',
                'analysis_summary': f"访问页面失败: {str(e)}",
                'page_elements': [],
            }
    
    @staticmethod
    async def analyze_requirements(text: str, document_title: str = "") -> Dict[str, Any]:
        """
        先进的需求分析 - 使用新的智能分析引擎
        
        Args:
            text: 需求文档文本内容
            document_title: 文档标题
            
        Returns:
            Dict包含分析报告、结构化需求等信息
        """
        try:
            # 直接导入并使用先进分析器
            from apps.requirement_analysis.advanced_analyzer import advanced_analyzer
            
            logger.info(f"使用先进分析器分析需求，文档标题: {document_title}")
            
            # 使用先进分析器进行分析
            result = await advanced_analyzer.analyze_requirements_advanced(text, document_title)
            
            # 转换为原系统期望的格式
            analysis_report = result.get("analysis_report", "")
            structured_requirements = result.get("structured_requirements", {})
            requirements_list = structured_requirements.get("requirements", [])
            
            # 计算分析时间（模拟）
            import time
            analysis_time = time.time() % 10 + 2  # 2-12秒之间的模拟时间
            
            logger.info(f"先进需求分析完成，识别需求{len(requirements_list)}个")
            
            return {
                "analysis_report": analysis_report,
                "requirements": requirements_list,
                "requirements_count": len(requirements_list),
                "analysis_time": analysis_time,
                "quality_assessment": result.get("quality_assessment", {}),
                "risk_analysis": result.get("risk_analysis", {})
            }
            
        except Exception as e:
            logger.error(f"先进需求分析失败: {e}")
            logger.info("使用备用分析方法")
            # fallback到原来的分析逻辑
            return await AIService._fallback_analyze_requirements(text, document_title)
    
    @staticmethod
    async def _fallback_analyze_requirements(text: str, document_title: str = "") -> Dict[str, Any]:
        """备用需求分析方法"""
        # 模拟AI分析过程
        await asyncio.sleep(2)
        
        # 这里应该调用真实的大模型API
        # 现在返回改进的模拟数据
        analysis_report = f"""
# 需求分析报告

## 文档概述
基于提供的需求文档"{document_title}"，共识别出以下主要需求模块和功能点。

## 主要功能模块
1. 用户管理模块
2. 数据处理模块  
3. 报告生成模块
4. 系统配置模块

## 详细需求分析
基于文档内容分析，识别出以下具体需求：

### 功能需求
- 用户认证和权限管理
- 数据录入和维护功能
- 业务流程处理
- 报表和统计功能

### 非功能需求
- 系统性能要求：响应时间 < 3秒
- 安全性要求：数据加密存储
- 可用性要求：99.5%系统可用率
- 兼容性要求：支持主流浏览器

## 风险评估
- 技术实现风险：中等
- 进度风险：低
- 资源风险：低

## 建议
建议采用敏捷开发模式，分阶段实施各功能模块。

分析时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
        """
        
        # 生成基础的结构化需求
        requirements = [
            {
                "requirement_id": "REQ-001",
                "requirement_name": "用户认证管理", 
                "requirement_type": "functional",
                "parent_requirement": None,
                "module": "用户管理",
                "requirement_level": "high",
                "reviewer": "admin",
                "estimated_hours": 16,
                "description": "作为一名系统用户，我希望通过用户名和密码登录系统，这样可以确保系统安全性并获得个性化服务。",
                "acceptance_criteria": "用户能够使用有效凭证成功登录系统，无效凭证登录失败，系统记录登录日志。"
            },
            {
                "requirement_id": "REQ-002",
                "requirement_name": "数据管理功能",
                "requirement_type": "functional", 
                "parent_requirement": None,
                "module": "数据管理",
                "requirement_level": "high",
                "reviewer": "admin",
                "estimated_hours": 24,
                "description": "作为一名数据操作员，我希望能够对系统数据进行增删改查操作，这样可以有效管理业务信息。",
                "acceptance_criteria": "数据操作功能正常，数据完整性得到保证，操作权限控制有效。"
            },
            {
                "requirement_id": "REQ-003",
                "requirement_name": "报表统计功能",
                "requirement_type": "functional",
                "parent_requirement": None,
                "module": "报表管理",
                "requirement_level": "medium", 
                "reviewer": "admin",
                "estimated_hours": 20,
                "description": "作为一名管理人员，我希望能够生成各类业务报表和统计图表，这样可以直观了解业务数据和趋势。",
                "acceptance_criteria": "系统能够生成多种格式的报表，数据准确，支持导出功能。"
            }
        ]
        
        return {
            "analysis_report": analysis_report,
            "requirements": requirements,
            "requirements_count": len(requirements)
        }
    
    @staticmethod
    async def generate_test_cases(requirement: BusinessRequirement, test_level: str, test_priority: str, count: int) -> List[Dict[str, Any]]:
        """生成测试用例 - 大模型A"""
        # 模拟AI生成过程
        await asyncio.sleep(1)
        
        # 生成唯一case_id的辅助函数
        def generate_unique_case_id(req, base_index):
            """生成唯一的测试用例ID"""
            base_case_id = f"TC-{req.requirement_id}-{base_index:03d}"
            case_id = base_case_id
            counter = 1
            
            # 检查是否已存在，如果存在则添加后缀
            from .models import GeneratedTestCase
            while GeneratedTestCase.objects.filter(requirement=req, case_id=case_id).exists():
                case_id = f"{base_case_id}_{counter}"
                counter += 1
            
            return case_id
        
        # 获取该需求现有测试用例的数量，作为起始索引
        from .models import GeneratedTestCase
        existing_count = GeneratedTestCase.objects.filter(requirement=requirement).count()
        
        # 根据需求生成测试用例
        test_cases = []
        for i in range(count):
            case_id = generate_unique_case_id(requirement, existing_count + i + 1)
            
            # 根据需求类型生成不同的测试用例
            if "登录" in requirement.requirement_name:
                test_cases.append({
                    "case_id": case_id,
                    "title": f"验证用户使用有效凭证登录系统的认证流程和权限获取",
                    "priority": test_priority,
                    "precondition": "系统正常运行，测试用户账号已创建",
                    "test_steps": "1. 打开登录页面\n2. 输入有效的用户名和密码\n3. 点击登录按钮\n4. 检查登录结果和页面跳转",
                    "expected_result": "用户成功登录系统，跳转到主页面，显示用户信息和相应权限功能"
                })
            elif "数据" in requirement.requirement_name:
                test_cases.append({
                    "case_id": case_id,
                    "title": f"测试数据录入功能在各种输入场景下的验证机制和保存结果",
                    "priority": test_priority,
                    "precondition": "系统正常运行，用户已登录具备数据操作权限",
                    "test_steps": "1. 进入数据录入页面\n2. 填写必填字段信息\n3. 提交数据\n4. 验证数据保存结果",
                    "expected_result": "数据成功保存到数据库，页面显示保存成功提示，可以查询到新录入的数据"
                })
            elif "报告" in requirement.requirement_name:
                test_cases.append({
                    "case_id": case_id,
                    "title": f"验证报告生成功能在不同格式和数据量下的处理能力和输出质量",
                    "priority": test_priority, 
                    "precondition": "系统正常运行，存在可用于生成报告的数据",
                    "test_steps": "1. 进入报告生成页面\n2. 选择报告类型和参数\n3. 点击生成报告\n4. 检查生成的报告内容和格式",
                    "expected_result": "报告成功生成，内容准确完整，格式符合要求，可以正常下载"
                })
            else:
                test_cases.append({
                    "case_id": case_id,
                    "title": f"验证{requirement.requirement_name}功能的基本操作流程和预期结果",
                    "priority": test_priority,
                    "precondition": "系统正常运行，用户已登录",
                    "test_steps": f"1. 访问{requirement.requirement_name}功能\n2. 执行主要操作步骤\n3. 验证操作结果",
                    "expected_result": f"{requirement.requirement_name}功能正常工作，操作结果符合预期"
                })
        
        return test_cases
    
    @staticmethod
    async def review_test_cases(test_cases: List[GeneratedTestCase], review_criteria: str) -> Dict[str, Any]:
        """评审测试用例 - 大模型B"""
        # 模拟AI评审过程
        await asyncio.sleep(1.5)
        
        reviewed_cases = []
        for test_case in test_cases:
            # 模拟评审逻辑
            review_score = 85  # 模拟评分
            
            review_comments = f"""
评审意见:
1. 测试用例标题清晰明确，能够准确描述测试目的
2. 测试步骤详细具体，具有良好的可执行性
3. 预期结果明确，便于验证
4. 建议补充异常场景的测试覆盖

评审分数: {review_score}/100
评审状态: 通过
"""
            
            reviewed_cases.append({
                "test_case_id": test_case.id,
                "review_score": review_score,
                "review_comments": review_comments.strip(),
                "status": "reviewed" if review_score >= 80 else "rejected"
            })
        
        return {
            "reviewed_cases": reviewed_cases,
            "overall_score": sum(case["review_score"] for case in reviewed_cases) / len(reviewed_cases),
            "pass_rate": len([case for case in reviewed_cases if case["status"] == "reviewed"]) / len(reviewed_cases) * 100
        }


class RequirementAnalysisService:
    """需求分析服务"""
    
    @classmethod
    def create_analysis_task(cls, document: RequirementDocument, task_type: str) -> AnalysisTask:
        """创建分析任务"""
        task_id = f"{task_type}_{uuid.uuid4().hex[:8]}"
        
        task = AnalysisTask.objects.create(
            task_id=task_id,
            task_type=task_type,
            document=document,
            status='pending'
        )
        
        return task
    
    @classmethod
    async def process_document_analysis(cls, document: RequirementDocument) -> RequirementAnalysis:
        """处理文档分析"""
        # 创建分析任务
        task = cls.create_analysis_task(document, 'requirement_analysis')
        
        try:
            # 更新任务状态
            task.status = 'running'
            task.started_at = datetime.now()
            task.progress = 10
            task.save()
            
            # 提取文档文本
            if not document.extracted_text:
                document.extracted_text = DocumentProcessor.extract_text(document)
                document.save()
            
            task.progress = 30
            task.save()
            
            # 调用AI分析
            start_time = time.time()
            analysis_result = await AIService.analyze_requirements(
                document.extracted_text, 
                document.title
            )
            analysis_time = time.time() - start_time
            
            task.progress = 70
            task.save()
            
            # 创建分析记录
            analysis = RequirementAnalysis.objects.create(
                document=document,
                analysis_report=analysis_result['analysis_report'],
                requirements_count=analysis_result['requirements_count'],
                analysis_time=analysis_time
            )
            
            # 保存需求数据
            for req_data in analysis_result['requirements']:
                BusinessRequirement.objects.create(
                    analysis=analysis,
                    **req_data
                )
            
            # 更新文档状态
            document.status = 'analyzed'
            document.save()
            
            # 完成任务
            task.status = 'completed'
            task.completed_at = datetime.now()
            task.progress = 100
            task.result = analysis_result
            task.save()
            
            return analysis
            
        except Exception as e:
            logger.error(f"文档分析失败: {e}")
            
            # 更新任务状态
            task.status = 'failed'
            task.error_message = str(e)
            task.completed_at = datetime.now()
            task.save()
            
            # 更新文档状态
            document.status = 'failed'
            document.save()
            
            raise e
    
    @classmethod
    async def generate_test_cases_for_requirements(cls, requirement_ids: List[int], test_level: str, test_priority: str, test_case_count: int) -> List[GeneratedTestCase]:
        """为需求生成测试用例"""
        generated_cases = []
        
        for req_id in requirement_ids:
            try:
                requirement = BusinessRequirement.objects.get(id=req_id)
                
                # 调用AI生成测试用例
                test_cases_data = await AIService.generate_test_cases(
                    requirement, test_level, test_priority, test_case_count
                )
                
                # 保存生成的测试用例
                for case_data in test_cases_data:
                    test_case = GeneratedTestCase.objects.create(
                        requirement=requirement,
                        case_id=case_data['case_id'],
                        title=case_data['title'],
                        priority=case_data['priority'],
                        precondition=case_data['precondition'],
                        test_steps=case_data['test_steps'],
                        expected_result=case_data['expected_result'],
                        generated_by_ai='AI-A'
                    )
                    generated_cases.append(test_case)
                    
            except BusinessRequirement.DoesNotExist:
                logger.error(f"需求ID {req_id} 不存在")
                continue
            except Exception as e:
                logger.error(f"为需求 {req_id} 生成测试用例失败: {e}")
                continue
        
        return generated_cases
    
    @classmethod
    async def review_test_cases(cls, test_case_ids: List[int], review_criteria: str) -> Dict[str, Any]:
        """评审测试用例"""
        test_cases = GeneratedTestCase.objects.filter(id__in=test_case_ids)
        
        # 调用AI评审
        review_result = await AIService.review_test_cases(list(test_cases), review_criteria)
        
        # 更新测试用例状态
        for case_review in review_result['reviewed_cases']:
            try:
                test_case = GeneratedTestCase.objects.get(id=case_review['test_case_id'])
                test_case.status = case_review['status']
                test_case.review_comments = case_review['review_comments']
                test_case.reviewed_by_ai = 'AI-B'
                test_case.save()
            except GeneratedTestCase.DoesNotExist:
                logger.error(f"测试用例ID {case_review['test_case_id']} 不存在")
                continue
        
        return review_result