# -*- coding: utf-8 -*-
"""
统一通知服务

将分散在 api_testing / ui_automation / app_automation 中的 Webhook/邮件通知能力
收敛到此处，统一处理：
- 飞书 / 企微 / 钉钉 的消息格式与签名
- HTML 邮件发送
- 从 UnifiedNotificationConfig 读取启用的机器人并按业务域过滤

各业务模块仍负责：
- 判断是否满足通知条件（成功/失败/启用开关）
- 构造业务相关的通知内容
- 记录通知日志（NotificationLog / UiNotificationLog / AppNotificationLog）
"""
import base64
import hashlib
import hmac
import logging
import time
import urllib.parse
from typing import Any, Dict, List, Optional

import requests
from django.conf import settings
from django.core.mail import EmailMessage
from django.utils import timezone as tz
from django.utils.html import escape

from apps.core.security import validate_ssrf_url, UnsafeUrlScheme

logger = logging.getLogger(__name__)


class NotificationService:
    """统一通知服务"""

    SUPPORTED_BOT_TYPES = ('wechat', 'feishu', 'dingtalk')

    # 业务域过滤字段名，与 UnifiedNotificationConfig.get_webhook_bots 返回的字段保持一致
    SCOPE_FILTERS = {
        'api_testing': 'enable_api_testing',
        'ui_automation': 'enable_ui_automation',
        'app_automation': None,  # APP 模块不过滤业务域，启用即发送
    }

    @classmethod
    def get_active_bots(cls, scope: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        获取所有启用的 Webhook 机器人配置。

        Args:
            scope: 业务域，可选 'api_testing' / 'ui_automation' / 'app_automation'。
                   用于过滤 UnifiedNotificationConfig 中对应业务域未启用的机器人。
        """
        bots = []
        try:
            from apps.core.models import UnifiedNotificationConfig
            configs = UnifiedNotificationConfig.objects.filter(
                config_type__in=['webhook_wechat', 'webhook_feishu', 'webhook_dingtalk'],
                is_active=True
            )
        except Exception as e:
            logger.error(f"获取统一通知配置失败: {e}")
            return bots

        scope_field = cls.SCOPE_FILTERS.get(scope) if scope else None

        for config in configs:
            for bot in config.get_webhook_bots():
                if not bot.get('enabled', True):
                    continue
                if scope_field is not None and not bot.get(scope_field, True):
                    logger.debug(f"机器人 {bot.get('name')} 在 {scope} 域已禁用，跳过")
                    continue
                bots.append(bot)

        return bots

    @classmethod
    def build_webhook_payload(
        cls,
        bot_type: str,
        content: str,
        title: Optional[str] = None,
        is_success: Optional[bool] = None
    ) -> Dict[str, Any]:
        """
        构造平台特定的 Webhook 消息体。

        Args:
            bot_type: wechat / feishu / dingtalk
            content: 消息正文（Markdown 格式）
            title: 消息标题，飞书/钉钉卡片使用
            is_success: 成功状态，用于选择卡片颜色主题
        """
        title = title or '测试执行通知'

        if bot_type == 'wechat':
            return {
                "msgtype": "markdown",
                "markdown": {"content": content}
            }

        if bot_type == 'feishu':
            template = "green" if is_success is True else ("red" if is_success is False else "blue")
            return {
                "msg_type": "interactive",
                "card": {
                    "config": {"wide_screen_mode": True},
                    "header": {
                        "title": {"tag": "plain_text", "content": title},
                        "template": template
                    },
                    "elements": [
                        {
                            "tag": "div",
                            "text": {"tag": "lark_md", "content": content}
                        }
                    ]
                }
            }

        if bot_type == 'dingtalk':
            return {
                "msgtype": "markdown",
                "markdown": {
                    "title": title,
                    "text": content
                }
            }

        # 通用 fallback
        return {"text": content}

    @classmethod
    def _sign_feishu(cls, payload: Dict[str, Any], secret: str) -> Dict[str, Any]:
        """飞书机器人签名：timestamp + secret 做 HMAC-SHA256 Base64"""
        timestamp = str(int(time.time()))
        string_to_sign = f"{timestamp}\n{secret}"
        sign = base64.b64encode(
            hmac.new(secret.encode('utf-8'), string_to_sign.encode('utf-8'), hashlib.sha256).digest()
        ).decode('utf-8')
        payload = payload.copy()
        payload["timestamp"] = timestamp
        payload["sign"] = sign
        return payload

    @classmethod
    def _sign_dingtalk_url(cls, webhook_url: str, secret: str) -> str:
        """钉钉机器人签名：URL 追加 timestamp + sign（URL 编码后的 Base64 HMAC-SHA256）"""
        timestamp = str(round(time.time() * 1000))
        string_to_sign = f"{timestamp}\n{secret}"
        sign = urllib.parse.quote_plus(
            base64.b64encode(
                hmac.new(secret.encode('utf-8'), string_to_sign.encode('utf-8'), hashlib.sha256).digest()
            ).decode('utf-8')
        )
        sep = '&' if '?' in webhook_url else '?'
        return f"{webhook_url}{sep}timestamp={timestamp}&sign={sign}"

    @classmethod
    def send_webhook(
        cls,
        bot: Dict[str, Any],
        content: str,
        *,
        title: Optional[str] = None,
        is_success: Optional[bool] = None,
        timeout: int = 10
    ) -> Dict[str, Any]:
        """
        向单个机器人发送 Webhook 通知。

        Args:
            bot: 机器人配置字典，需包含 type / webhook_url，可选 secret / name
            content: Markdown 格式消息正文
            title: 卡片标题
            is_success: 状态主题色
            timeout: 请求超时（秒）

        Returns:
            {
                'success': bool,
                'status_code': int or None,
                'response_text': str,
                'error': str or None,
                'webhook_url': str,
                'signed_url': str,
                'message_data': dict,
            }
        """
        result = {
            'success': False,
            'status_code': None,
            'response_text': '',
            'error': None,
            'webhook_url': '',
            'signed_url': '',
            'message_data': {},
        }

        webhook_url = bot.get('webhook_url')
        bot_type = bot.get('type', 'unknown')
        result['webhook_url'] = webhook_url

        if not webhook_url:
            result['error'] = '机器人未配置 webhook_url'
            return result

        if bot_type not in cls.SUPPORTED_BOT_TYPES:
            result['error'] = f'不支持的机器人类型: {bot_type}'
            return result

        try:
            payload = cls.build_webhook_payload(bot_type, content, title=title, is_success=is_success)
            result['message_data'] = payload

            secret = bot.get('secret')
            signed_url = webhook_url

            if bot_type == 'feishu' and secret:
                payload = cls._sign_feishu(payload, secret)
                result['message_data'] = payload

            if bot_type == 'dingtalk' and secret:
                signed_url = cls._sign_dingtalk_url(webhook_url, secret)

            result['signed_url'] = signed_url

            # SSRF 校验（review P3-6）：webhook 允许内网机器人地址（allow_private=True），
            # 但与全站出站策略对齐屏蔽云元数据端点
            try:
                validate_ssrf_url(signed_url, allow_private=True)
            except UnsafeUrlScheme as exc:
                result['error'] = f'Webhook URL 被 SSRF 防护拦截: {exc}'
                logger.warning("Webhook URL 被 SSRF 防护拦截 (%s): %s", bot_type, exc)
                return result

            response = requests.post(
                signed_url,
                json=payload,
                headers={'Content-Type': 'application/json'},
                timeout=timeout
            )
            result['status_code'] = response.status_code
            result['response_text'] = response.text
            response.raise_for_status()
            result['success'] = True

        except requests.exceptions.RequestException as e:
            result['error'] = str(e)
            logger.error(f"Webhook 发送失败 ({bot_type}): {e}")
        except Exception as e:
            result['error'] = str(e)
            logger.error(f"Webhook 发送异常 ({bot_type}): {e}", exc_info=True)

        return result

    @classmethod
    def send_email(
        cls,
        subject: str,
        html_body: str,
        recipients: List[str],
        from_email: Optional[str] = None,
        fail_silently: bool = False
    ) -> Dict[str, Any]:
        """
        发送 HTML 邮件。

        Returns:
            {
                'success': bool,
                'recipients': List[str],
                'error': str or None,
                'from_email': str,
            }
        """
        result = {
            'success': False,
            'recipients': recipients,
            'error': None,
            'from_email': from_email or getattr(settings, 'DEFAULT_FROM_EMAIL', None),
        }

        if not recipients:
            result['error'] = '收件人列表为空'
            return result

        try:
            email = EmailMessage(
                subject=subject,
                body=html_body,
                from_email=result['from_email'],
                to=recipients
            )
            email.content_subtype = 'html'
            email.send(fail_silently=fail_silently)
            result['success'] = True
        except Exception as e:
            result['error'] = str(e)
            logger.error(f"发送邮件失败: {e}", exc_info=True)

        return result

    @classmethod
    def notify_by_webhook(
        cls,
        bots: List[Dict[str, Any]],
        content: str,
        *,
        title: Optional[str] = None,
        is_success: Optional[bool] = None,
        timeout: int = 10
    ) -> List[Dict[str, Any]]:
        """批量向多个机器人发送同一内容。"""
        results = []
        for bot in bots:
            if not bot.get('enabled', True) or not bot.get('webhook_url'):
                continue
            result = cls.send_webhook(bot, content, title=title, is_success=is_success, timeout=timeout)
            results.append(result)
        return results

    # ------------------------------------------------------------------
    # 任务执行邮件通知 — 统一 HTML 模板构建
    # ------------------------------------------------------------------

    _EMAIL_CSS = """
            <style>
                body { font-family: 'Microsoft YaHei', Arial, sans-serif; line-height: 1.6; color: #333; }
                .container { max-width: 800px; margin: 0 auto; padding: 20px; }
                .header { background-color: __HEADER_COLOR__; color: white; padding: 20px; text-align: center; border-radius: 5px 5px 0 0; }
                .header h1 { margin: 0; font-size: 24px; }
                .content { background-color: #f9f9f9; padding: 20px; border: 1px solid #ddd; border-radius: 0 0 5px 5px; }
                .section { margin-bottom: 20px; padding-bottom: 20px; border-bottom: 1px solid #eee; }
                .section:last-child { border-bottom: none; }
                .section-title { font-size: 18px; font-weight: bold; color: #555; margin-bottom: 10px; }
                .info-row { display: flex; margin-bottom: 8px; }
                .info-label { width: 120px; font-weight: bold; color: #666; }
                .info-value { flex: 1; color: #333; }
                .status-badge { display: inline-block; padding: 5px 15px; border-radius: 3px; color: white; font-weight: bold; }
                .status-success { background-color: #4CAF50; }
                .status-failed { background-color: #f44336; }
                .stats-table { width: 100%; border-collapse: collapse; margin-top: 10px; }
                .stats-table th { background-color: #f5f5f5; padding: 10px; text-align: left; border-bottom: 2px solid #ddd; }
                .stats-table td { padding: 10px; border-bottom: 1px solid #eee; }
                .stats-table tr:hover { background-color: #f9f9f9; }
                .success { color: #4CAF50; font-weight: bold; }
                .failed { color: #f44336; font-weight: bold; }
                .error-box { background-color: #ffebee; border-left: 4px solid #f44336; padding: 10px; margin-top: 10px; }
                .footer { text-align: center; color: #999; font-size: 12px; margin-top: 20px; }
            </style>
    """

    @classmethod
    def build_info_section(cls, title: str, rows: List[Dict[str, str]]) -> str:
        """
        构建通知邮件中的信息 section HTML 片段。

        Args:
            title: section 标题
            rows: 信息行列表，每项 {"label": "...", "value": "..."}

        Returns:
            HTML section 字符串
        """
        rows_html = "\n".join(
            f'                            <div class="info-row"><div class="info-label">{escape(row["label"])}</div><div class="info-value">{escape(row["value"])}</div></div>'
            for row in rows
        )
        return f'<div class="section">\n                            <div class="section-title">{escape(title)}</div>\n{rows_html}\n                        </div>'

    @staticmethod
    def _render_info_value(row: Dict[str, str]) -> str:
        """渲染信息行的值：默认转义防止 HTML 注入；携带 status 键时安全渲染状态徽标。

        Args:
            row: 信息行，形如 {"label": "...", "value": "..."} 或带 "status" 键的状态行
        """
        value = row.get("value", "")
        status = row.get("status")
        if status:
            # status_text 仅为 "成功"/"失败"，本身安全，仅此处置渲染徽标 HTML
            return f'<span class="status-badge {escape(status)}">{escape(value)}</span>'
        return escape(value)

    @classmethod
    def build_task_execution_email(
        cls,
        *,
        header_title: str,
        task_name: str,
        success: bool,
        execution_time: str,
        info_rows: List[Dict[str, str]],
        stats: Dict[str, Any],
        extra_sections: Optional[List[str]] = None,
        error_message: Optional[str] = None,
        send_time: Optional[str] = None,
    ) -> str:
        """
        构建任务执行通知的 HTML 邮件正文。

        Args:
            header_title: 头部标题，如 "定时任务执行成功" / "UI自动化定时任务执行失败"
            task_name: 任务名称
            success: 是否成功
            execution_time: 执行时间字符串
            info_rows: 基本信息行列表，每项 {"label": "...", "value": "..."}
            stats: 统计数据 {"total_count", "passed_count", "failed_count", "pass_rate"}
            extra_sections: 额外的 HTML section 字符串列表
            error_message: 错误信息（非空时显示错误信息区块）
            send_time: 发送时间字符串（默认取当前时间）

        Returns:
            HTML 格式的邮件正文
        """
        header_color = '#4CAF50' if success else '#f44336'
        status_class = 'status-success' if success else 'status-failed'
        status_text = '成功' if success else '失败'
        css = cls._EMAIL_CSS.replace('__HEADER_COLOR__', header_color)

        # 构建基本信息行
        base_rows = [
            {"label": "任务名称:", "value": task_name},
            {"label": "执行状态:", "value": status_text, "status": status_class},
            {"label": "执行时间:", "value": execution_time},
        ]
        base_rows.extend(info_rows)

        info_rows_html = "\n".join(
            f"""                            <div class="info-row">
                                <div class="info-label">{escape(row['label'])}</div>
                                <div class="info-value">{_render_info_value(row)}</div>
                            </div>"""
            for row in base_rows
        )

        # 构建统计表格
        stats_html = f"""
                        <div class="section">
                            <div class="section-title">执行统计</div>
                            <table class="stats-table">
                                <tr>
                                    <th>总用例数</th>
                                    <th>成功用例</th>
                                    <th>失败用例</th>
                                    <th>通过率</th>
                                </tr>
                                <tr>
                                    <td>{stats.get('total_count', 0)}</td>
                                    <td class="success">{stats.get('passed_count', 0)}</td>
                                    <td class="failed">{stats.get('failed_count', 0)}</td>
                                    <td>{stats.get('pass_rate', '0%')}</td>
                                </tr>
                            </table>
                        </div>"""

        # 构建额外 section
        extra_html = ""
        if extra_sections:
            extra_html = "\n".join(f"\n                        {section}" for section in extra_sections)

        # 构建失败用例详情
        failed_section = ""
        if stats.get('failed_count', 0) > 0:
            failed_html = stats.get('failed_cases_html', '<p>无失败用例</p>')
            failed_section = f"""
                        <div class="section">
                            <div class="section-title">失败用例详情</div>
                            {failed_html}
                        </div>"""

        # 构建错误信息
        error_section = ""
        if error_message:
            error_section = f"""
                        <div class="section">
                            <div class="section-title">错误信息</div>
                            <div class="error-box">
                                {escape(error_message)}
                            </div>
                        </div>"""

        send_time_str = send_time or tz.localtime(tz.now()).strftime('%Y-%m-%d %H:%M:%S')

        return f"""
        <html>
        <head>
            <meta charset="utf-8">
            {css}
        </head>
        <body>
            <div class="container">
                <div class="header">
                    <h1>{escape(header_title)}</h1>
                </div>
                <div class="content">
                    <div class="section">
                        <div class="section-title">基本信息</div>
{info_rows_html}
                    </div>
{stats_html}{extra_html}{failed_section}{error_section}
                    <div class="footer">
                        <p>此邮件由 TestHub 测试管理平台自动发送，请勿回复。</p>
                        <p>发送时间: {send_time_str}</p>
                    </div>
                </div>
            </div>
        </body>
        </html>
        """

    @classmethod
    def send_task_execution_notification(
        cls,
        *,
        subject: str,
        html_body: str,
        recipients: List[str],
        from_email: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        发送任务执行通知邮件，返回发送结果。

        Args:
            subject: 邮件主题
            html_body: HTML 邮件正文
            recipients: 收件人列表
            from_email: 发件人地址（可选）

        Returns:
            发送结果 dict: {'success', 'recipients', 'error', 'from_email'}
        """
        logger.info("=== 开始发送邮件通知 ===")

        # 去重收件人
        recipients = list(set(recipients))
        logger.info(f"最终收件人列表: {recipients}")

        if not recipients:
            logger.warning("没有找到任何邮件收件人")
            return {'success': False, 'recipients': [], 'error': '收件人列表为空', 'from_email': from_email or ''}

        result = cls.send_email(subject, html_body, recipients, from_email=from_email)
        if result['success']:
            logger.info("邮件发送成功")
        else:
            logger.error(f"邮件发送失败: {result['error']}")

        return result
