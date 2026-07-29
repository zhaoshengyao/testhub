# -*- coding: utf-8 -*-
"""
通知消息模板

提供常用通知场景的 Markdown 内容渲染，保持各业务模块通知文案风格一致。
模板变量通过 str.format 替换，调用方负责传入完整 context。
"""


class MessageTemplates:
    """消息模板集合"""

    # ==================== API 测试 ====================
    API_EXECUTION_SUCCESS = """**API 定时任务执行成功**

**任务名称**: {task_name}
**任务类型**: {task_type}
**执行时间**: {run_time}
**执行时长**: {duration:.2f} 秒

**执行统计**:
- 总用例数: {total}
- 成功用例: {passed}
- 失败用例: {failed}
- 通过率: {pass_rate}

{extra}
*此消息由 TestHub 测试管理平台自动发送*"""

    API_EXECUTION_FAILURE = """**API 定时任务执行失败**

**任务名称**: {task_name}
**任务类型**: {task_type}
**执行时间**: {run_time}
**执行时长**: {duration:.2f} 秒

**执行统计**:
- 总用例数: {total}
- 成功用例: {passed}
- 失败用例: {failed}
- 通过率: {pass_rate}

**错误信息**: {error_message}

{extra}
*此消息由 TestHub 测试管理平台自动发送*"""

    # ==================== UI 自动化 ====================
    UI_EXECUTION_SUCCESS = """**UI 自动化定时任务执行成功**

**任务名称**: {task_name}
**执行时间**: {run_time}
**执行引擎**: {engine}
**浏览器**: {browser}
**执行时长**: {duration}

**执行统计**:
- 总用例数: {total}
- 成功用例: {passed}
- 失败用例: {failed}
- 通过率: {pass_rate}

{extra}
*此消息由 TestHub 测试管理平台自动发送*"""

    UI_EXECUTION_FAILURE = """**UI 自动化定时任务执行失败**

**任务名称**: {task_name}
**执行时间**: {run_time}
**执行引擎**: {engine}
**浏览器**: {browser}
**执行时长**: {duration}

**执行统计**:
- 总用例数: {total}
- 成功用例: {passed}
- 失败用例: {failed}
- 通过率: {pass_rate}

**错误信息**: {error_message}

{extra}
*此消息由 TestHub 测试管理平台自动发送*"""

    # ==================== APP 自动化 ====================
    APP_EXECUTION_SUCCESS = """**APP 自动化定时任务执行成功**

**任务名称**: {task_name}
**任务类型**: {task_type}
**执行时间**: {run_time}
**执行设备**: {device}

{extra}
*此消息由 TestHub 测试管理平台自动发送*"""

    APP_EXECUTION_FAILURE = """**APP 自动化定时任务执行失败**

**任务名称**: {task_name}
**任务类型**: {task_type}
**执行时间**: {run_time}
**执行设备**: {device}

**错误信息**: {error_message}

{extra}
*此消息由 TestHub 测试管理平台自动发送*"""

    @classmethod
    def render(cls, template_name: str, context: dict) -> str:
        """渲染指定模板。"""
        template = getattr(cls, template_name, None)
        if not template:
            raise ValueError(f"未知消息模板: {template_name}")
        return template.format(**context)
