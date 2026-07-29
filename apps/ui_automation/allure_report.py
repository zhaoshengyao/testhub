"""
UI 自动化 Allure 报告生成器

不为 pytest 设计 — 手动生成 Allure result JSON，再通过 Allure CLI 渲染 HTML。
参考 Allure 结果 JSON schema：https://github.com/allure-framework/allure2
"""

import json
import logging
import os
import shutil
import subprocess
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from django.conf import settings

logger = logging.getLogger(__name__)

# Allure status 映射：TestExecutor result status → Allure status
ALLURE_STATUS_MAP = {
    "passed": "passed",
    "failed": "failed",
    "skipped": "skipped",
    "broken": "broken",
}

# Step status 映射
STEP_STATUS_MAP = {
    "passed": "passed",
    "failed": "failed",
    "skipped": "skipped",
}


class UIAllureReportGenerator:
    """手动生成 UI 自动化 Allure 报告的生成器。

    不依赖 allure-pytest，直接构造 Allure result JSON 文件。
    """

    def __init__(self, execution_id: int, output_dir: Optional[str] = None):
        self.execution_id = execution_id
        # 报告存放于 settings.REPORTS_ROOT（独立于 MEDIA_ROOT），不挂静态路由，
        # 仅经签名端点 ``/ui-automation/test-executions/<id>/report/`` 访问，
        # 避免报告被 MEDIA_URL 静态路由公开暴露。
        base = getattr(settings, 'REPORTS_ROOT', None) or settings.MEDIA_ROOT
        self.output_dir = output_dir or os.path.join(
            base, "ui-automation", "allure-reports", f"execution_{execution_id}"
        )
        self.results_dir = os.path.join(self.output_dir, "allure-results")
        os.makedirs(self.results_dir, exist_ok=True)

        self._case_count = 0
        self._passed = 0
        self._failed = 0

    # ------------------------------------------------------------------
    # 用例结果写入
    # ------------------------------------------------------------------

    def write_case_result(
        self,
        case_name: str,
        status: str,
        steps: Optional[List[Dict[str, Any]]] = None,
        attachments: Optional[List[Dict[str, str]]] = None,
        description: Optional[str] = None,
        start_time: Optional[int] = None,
        stop_time: Optional[int] = None,
        labels: Optional[List[Dict[str, str]]] = None,
    ) -> str:
        """生成单个用例的 Allure result JSON 并写入文件。

        Args:
            case_name: 用例名称
            status: 结果状态 (passed / failed / skipped / broken)
            steps: 步骤列表，每个步骤 dict 包含 name / status / start / stop
            attachments: 附件列表，每条 {"name": "...", "source": "xxx.png", "type": "image/png"}
            description: 用例描述
            start_time: 开始时间戳 (ms)
            stop_time: 结束时间戳 (ms)
            labels: Allure 标签列表

        Returns:
            写入的 JSON 文件路径
        """
        now = int(datetime.now().timestamp() * 1000)
        result_uuid = str(uuid.uuid4())

        result: Dict[str, Any] = {
            "uuid": result_uuid,
            "historyId": str(uuid.uuid5(uuid.NAMESPACE_DNS, case_name)),
            "name": case_name,
            "fullName": case_name,
            "status": ALLURE_STATUS_MAP.get(status, status),
            "stage": "finished",
            "start": start_time or now,
            "stop": stop_time or now,
        }

        if description:
            result["description"] = description

        # 步骤
        result["steps"] = self._normalize_steps(steps or [])

        # 附件（截图等）
        result["attachments"] = attachments or []

        # 标签
        result["labels"] = (labels or []) + [
            {"name": "language", "value": "python"},
            {"name": "framework", "value": "ui-automation"},
        ]

        self._case_count += 1
        if status == "passed":
            self._passed += 1
        elif status in ("failed", "broken"):
            self._failed += 1

        file_path = os.path.join(
            self.results_dir, f"{result_uuid}-result.json"
        )
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)

        return file_path

    def _normalize_steps(self, steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """规范化步骤格式为 Allure step 结构"""
        normalized = []
        for step in steps:
            name = step.get("name", step.get("description", "未命名步骤"))
            status = step.get("status", "passed")

            s: Dict[str, Any] = {
                "name": str(name),
                "status": STEP_STATUS_MAP.get(status, status),
                "stage": "finished",
                "parameters": step.get("parameters", []),
                "start": step.get("start_time", step.get("start", 0)),
                "stop": step.get("end_time", step.get("stop", 0)),
            }

            # 步骤级别附件
            if step.get("attachments"):
                s["attachments"] = step["attachments"]

            normalized.append(s)

        return normalized

    # ------------------------------------------------------------------
    # 截图附件
    # ------------------------------------------------------------------

    def copy_attachment(self, source_path: str) -> Optional[str]:
        """将截图复制到 allure-results 目录，返回相对文件名。

        Args:
            source_path: 源文件路径

        Returns:
            目标文件名（不含路径前缀），失败返回 None
        """
        if not source_path or not os.path.exists(source_path):
            return None

        ext = os.path.splitext(source_path)[1] or ".png"
        dest_name = f"{uuid.uuid4().hex}{ext}"
        dest_path = os.path.join(self.results_dir, dest_name)
        shutil.copy2(source_path, dest_path)
        return dest_name

    def build_attachment_entry(self, source_name: str, name: str = "截图") -> Dict[str, str]:
        """构建 Allure attachment 条目。

        Args:
            source_name: 附件文件名（已在 results_dir 中）
            name: 附件显示名

        Returns:
            符合 Allure schema 的 attachment dict
        """
        ext = os.path.splitext(source_name)[1].lower()
        mime_map = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".gif": "image/gif",
            ".webp": "image/webp",
            ".txt": "text/plain",
            ".json": "application/json",
            ".html": "text/html",
        }
        att_type = mime_map.get(ext, "application/octet-stream")
        return {"name": name, "source": source_name, "type": att_type}

    # ------------------------------------------------------------------
    # 统计 & 目录
    # ------------------------------------------------------------------

    @property
    def case_count(self) -> int:
        return self._case_count

    @property
    def passed(self) -> int:
        return self._passed

    @property
    def failed(self) -> int:
        return self._failed

    def get_results_dir(self) -> str:
        return self.results_dir

    # ------------------------------------------------------------------
    # 生成 HTML 报告
    # ------------------------------------------------------------------

    def generate_html(self) -> str:
        """调用 Allure CLI 生成 HTML 报告，返回 HTML 入口路径。

        Returns:
            index.html 的绝对路径；若 Allure CLI 不可用，返回简单报告路径
        """
        report_dir = os.path.join(self.output_dir, "report")
        os.makedirs(report_dir, exist_ok=True)

        # 定位 Allure CLI
        allure_cmd = self._find_allure_cmd()
        java_available = self._check_java()

        if allure_cmd and java_available:
            try:
                # 清理旧报告
                if os.path.exists(report_dir):
                    shutil.rmtree(report_dir, ignore_errors=True)

                cmd = [
                    str(allure_cmd),
                    "generate",
                    self.results_dir,
                    "-o", report_dir,
                    "--clean",
                ]
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                if result.returncode != 0:
                    logger.warning(
                        "Allure CLI 执行失败 (exit=%s): %s",
                        result.returncode,
                        result.stderr[:500],
                    )
                    return self._fallback_report(report_dir)
                return os.path.join(report_dir, "index.html")

            except subprocess.TimeoutExpired:
                logger.warning("Allure CLI 生成报告超时，降级为简单报告")
                return self._fallback_report(report_dir)
            except Exception as e:
                logger.exception("Allure CLI 报告生成异常: %s", e)
                return self._fallback_report(report_dir)
        else:
            logger.warning(
                "Allure (%s) 或 Java (%s) 不可用，使用简单报告",
                "OK" if allure_cmd else "MISSING",
                "OK" if java_available else "MISSING",
            )
            return self._fallback_report(report_dir)

    def _fallback_report(self, report_dir: str) -> str:
        """生成降级简单 HTML 报告（不依赖 Allure CLI）"""
        index_path = os.path.join(report_dir, "index.html")
        os.makedirs(report_dir, exist_ok=True)

        # 收集所有 result JSON
        case_summaries = []
        if os.path.isdir(self.results_dir):
            for fname in sorted(os.listdir(self.results_dir)):
                if not fname.endswith("-result.json"):
                    continue
                fpath = os.path.join(self.results_dir, fname)
                try:
                    with open(fpath, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    case_summaries.append({
                        "name": data.get("name", "?")[:80],
                        "status": data.get("status", "?"),
                        "steps_count": len(data.get("steps", [])),
                        "attachments_count": len(data.get("attachments", [])),
                    })
                except Exception as e:
                    logger.warning("读取用例结果文件失败 %s: %s", fpath, e)

        status_color = {"passed": "green", "failed": "red", "broken": "orange", "skipped": "gray"}

        html = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>UI 测试报告</title>
<style>
body{font-family:Arial,sans-serif;max-width:900px;margin:40px auto;padding:0 20px}
h1{color:#333;border-bottom:2px solid #eee;padding-bottom:10px}
table{width:100%;border-collapse:collapse;margin-top:20px}
th,td{padding:10px 12px;text-align:left;border-bottom:1px solid #eee}
th{background:#f5f5f5}
.summary{display:flex;gap:30px;margin:20px 0;flex-wrap:wrap}
.stat{padding:16px 24px;border-radius:8px;text-align:center;min-width:100px}
.stat .num{font-size:2em;font-weight:bold}
.stat .label{font-size:.85em;color:#666;margin-top:4px}
.passed{background:#e6ffe6;}.passed .num{color:green}
.failed{background:#ffe6e6;}.failed .num{color:red}
.skipped{background:#f0f0f0;}.skipped .num{color:gray}
.badge{padding:2px 8px;border-radius:4px;font-size:.85em;font-weight:bold;color:white}
</style>
</head>
<body>
<h1>UI 自动化测试报告</h1>
<p>执行 ID: """ + str(self.execution_id) + """</p>
<p>生成时间: """ + datetime.now().strftime("%Y-%m-%d %H:%M:%S") + """</p>
<div class="summary">
<div class="stat passed"><div class="num">""" + str(self._passed) + """</div><div class="label">通过</div></div>
<div class="stat failed"><div class="num">""" + str(self._failed) + """</div><div class="label">失败</div></div>
<div class="stat skipped"><div class="num">""" + str(self._case_count - self._passed - self._failed) + """</div><div class="label">跳过</div></div>
</div>
<table>
<tr><th>用例名</th><th>状态</th><th>步骤数</th><th>附件数</th></tr>
"""
        for case in case_summaries:
            color = status_color.get(case["status"], "gray")
            html += (
                f'<tr><td>{case["name"]}</td>'
                f'<td><span class="badge" style="background:{color}">{case["status"]}</span></td>'
                f'<td>{case["steps_count"]}</td>'
                f'<td>{case["attachments_count"]}</td></tr>\n'
            )

        html += "</table></body></html>"

        with open(index_path, "w", encoding="utf-8") as f:
            f.write(html)

        return index_path

    def get_report_url(self) -> str:
        """返回报告的逻辑标识（如 ``execution_42``）。

        实际可访问的 URL 由 ``TestExecutionSerializer.get_report_url`` 基于签名
        token 动态生成（报告文件存放于 REPORTS_ROOT，不暴露可猜测的静态路径）。
        此处仅用于落库标识，不再返回可被直接猜测访问的 media URL。
        """
        report_dir = os.path.join(self.output_dir, "report")
        index_path = os.path.join(report_dir, "index.html")
        if os.path.exists(index_path):
            return f'execution_{self.execution_id}'
        return ""

    # ------------------------------------------------------------------
    # 工具方法
    # ------------------------------------------------------------------

    @staticmethod
    def _find_allure_cmd() -> Optional[Path]:
        """定位 Allure CLI 可执行文件"""
        base_dir = Path(__file__).resolve().parent.parent.parent
        exe = "allure.bat" if os.name == "nt" else "allure"
        paths = [
            base_dir / "allure" / "bin" / exe,
            Path("/usr/local/bin/allure"),
            Path("/usr/bin/allure"),
        ]
        for p in paths:
            if p.exists() and os.access(p, os.X_OK):
                return p
        # Windows 下 .bat 不需要 X_OK
        for p in paths[:1]:
            if p.exists():
                return p
        return None

    @staticmethod
    def _check_java() -> bool:
        """检查 Java 是否可用"""
        try:
            result = subprocess.run(
                ["java", "-version"],
                capture_output=True, text=True, timeout=10,
            )
            return result.returncode == 0
        except Exception:
            return False
