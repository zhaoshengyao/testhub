"""Allure 报告构建：从一次 TestExecution 生成 Allure 报告（含降级 HTML）。

提取自 TestExecutionViewSet，供『执行采集集合 → Allure』等场景复用，
避免重复实现。与原有 generate_allure_report action 行为保持一致。
"""
import json
import logging
import os
import shutil
import subprocess
import time
import traceback
from pathlib import Path

from django.conf import settings
from django.template.loader import render_to_string
from django.utils import timezone

logger = logging.getLogger(__name__)


def _prepare_allure_dirs(execution):
    """创建 Allure 报告目录，返回 (results_dir, report_output_dir)。

    报告存放于 settings.REPORTS_ROOT（独立于 MEDIA_ROOT），不挂静态路由，
    仅经签名端点 ``/api-testing/test-executions/<id>/report/`` 访问。
    """
    base = getattr(settings, 'REPORTS_ROOT', settings.MEDIA_ROOT)
    results_dir = os.path.join(base, 'api-testing', 'allure-results', f'execution_{execution.id}')
    os.makedirs(results_dir, exist_ok=True)
    report_output_dir = os.path.join(base, 'api-testing', 'allure-reports', f'execution_{execution.id}')
    os.makedirs(report_output_dir, exist_ok=True)
    return results_dir, report_output_dir


def _find_allure_executable():
    """查找 Allure 命令行工具路径，返回 Path 或 None"""
    base_dir = Path(__file__).resolve().parent.parent.parent
    allure_executable = 'allure.bat' if os.name == 'nt' else 'allure'
    allure_cmd = base_dir / 'allure' / 'bin' / allure_executable

    if not allure_cmd.exists():
        logger.warning(f"Allure command not found at: {allure_cmd}, trying system paths")
        possible_paths = [Path('/usr/local/bin/allure'), Path('/usr/bin/allure')]
        allure_cmd = None
        for path in possible_paths:
            if path.exists():
                allure_cmd = path
                break
    return allure_cmd


def _run_allure_generate(results_dir, report_output_dir, allure_cmd):
    """
    执行 Allure generate 命令（含 3 次重试）。
    返回 (success: bool, error_detail: str)
    """
    try:
        for attempt in range(3):
            try:
                # 清理旧报告目录
                if os.path.exists(report_output_dir):
                    try:
                        shutil.rmtree(report_output_dir)
                    except PermissionError:
                        logger.warning(f"无法删除目录（权限不足）：{report_output_dir}，尝试清理内容")
                        for item in os.listdir(report_output_dir):
                            item_path = os.path.join(report_output_dir, item)
                            try:
                                if os.path.isdir(item_path):
                                    shutil.rmtree(item_path)
                                else:
                                    os.remove(item_path)
                            except Exception:
                                logger.warning("无法删除文件: %s", item_path, exc_info=True)

                # 构建命令
                if os.name == 'nt':
                    cmd_list = ['cmd', '/c', str(allure_cmd), 'generate',
                                str(Path(results_dir)), '--clean',
                                '--output', str(Path(report_output_dir))]
                else:
                    cmd_list = [str(allure_cmd), 'generate',
                                str(Path(results_dir)), '--clean',
                                '--output', str(Path(report_output_dir))]

                result = subprocess.run(cmd_list, check=True, capture_output=True, text=True, timeout=30)
                logger.info(f"Allure 报告生成成功: {result.stdout}")
                return True, ''
            except subprocess.TimeoutExpired:
                if attempt == 2:
                    raise
                logger.warning(f"Allure 命令超时，第 {attempt + 1} 次重试...")
                time.sleep(1)
                continue
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired) as e:
        error_detail = str(e)
        if hasattr(e, 'stderr') and e.stderr:
            error_detail = f"{error_detail}\nStderr: {e.stderr}"
        logger.error(f"Allure 命令执行失败: {error_detail}")
        return False, error_detail
    return False, 'Unknown error'


def _generate_fallback_report(execution, report_output_dir):
    """当 Allure/Java 不可用时，生成简单的 HTML 报告"""
    os.makedirs(report_output_dir, exist_ok=True)
    fallback_html = f"""
<!DOCTYPE html>
<html>
<head>
    <title>测试报告 - {execution.test_suite.name}</title>
</head>
<body>
    <h1>测试报告</h1>
    <p>测试套件: {execution.test_suite.name}</p>
    <p>状态: {execution.get_status_display()}</p>
    <p>总请求数: {execution.total_requests}</p>
    <p>通过: {execution.passed_requests}</p>
    <p>失败: {execution.failed_requests}</p>
</body>
</html>
"""
    with open(os.path.join(report_output_dir, 'index.html'), 'w', encoding='utf-8') as f:
        f.write(fallback_html)


def _generate_summary_html(execution, report_output_dir):
    """生成自定义的 summary.html 报告概览页面（使用 Django 模板）"""
    status_class = "status-passed" if execution.status == "COMPLETED" else "status-failed"

    # 构建测试结果列表
    results_data = []
    if execution.results:
        for i, result in enumerate(execution.results):
            results_data.append({
                'result_class': 'passed' if result.get('passed', False) else 'failed',
                'method_class': f"method-{result.get('method', 'GET').lower()}",
                'method': result.get('method', 'GET'),
                'name': result.get('name', f'测试请求 {i + 1}'),
                'url': result.get('url', ''),
                'status_text': '通过' if result.get('passed', False) else '失败',
                'error': result.get('error', ''),
            })

    execution_time = (timezone.localtime(execution.created_at).strftime('%Y-%m-%d %H:%M:%S')
                      if execution.created_at else 'N/A')

    context = {
        'suite_name': execution.test_suite.name,
        'project_name': execution.test_suite.project.name,
        'status_class': status_class,
        'status_display': execution.get_status_display(),
        'execution_time': execution_time,
        'total_requests': execution.total_requests or 0,
        'passed_requests': execution.passed_requests or 0,
        'failed_requests': execution.failed_requests or 0,
        'results': results_data,
        'report_time': execution_time,
    }

    index_content = render_to_string('api_testing/allure_summary.html', context)

    summary_file = os.path.join(report_output_dir, 'summary.html')
    with open(summary_file, 'w', encoding='utf-8') as f:
        f.write(index_content)


def _check_java_environment():
    """检查 Java 运行环境是否可用"""
    try:
        java_home = os.environ.get('JAVA_HOME')
        if java_home:
            logger.info(f"检测到 JAVA_HOME: {java_home}")

        result = subprocess.run(
            ['java', '-version'],
            capture_output=True,
            text=True,
            timeout=5
        )

        if result.returncode == 0:
            java_version = result.stderr.split('\n')[0] if result.stderr else 'Unknown'
            logger.info(f"Java 环境可用: {java_version}")
            return True
        else:
            logger.warning(f"Java 命令执行失败: {result.stderr}")
            return False
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired) as e:
        logger.warning(f"Java 环境检查失败: {str(e)}")
        return False


def _generate_test_result_files(execution, report_dir):
    """生成 Allure 测试结果 JSON 文件（从 execution.results 取数据）。"""
    try:
        if not execution.results:
            logger.warning(f"执行记录 {execution.id} 没有结果数据")
            return

        container_data = {
            "uuid": str(execution.id),
            "name": execution.test_suite.name,
            "children": []
        }
        for i, result in enumerate(execution.results):
            container_data["children"].append(f"{execution.id}-{i}")

        container_file_path = os.path.join(report_dir, f'{execution.id}-container.json')
        with open(container_file_path, 'w', encoding='utf-8') as f:
            json.dump(container_data, f, ensure_ascii=False, indent=2)

        for i, result in enumerate(execution.results):
            request_result = {
                "uuid": f"{execution.id}-{i}",
                "name": result.get('name', f'测试请求 {i+1}'),
                "status": "passed" if result.get('passed', False) else "failed",
                "stage": "finished",
                "start": int(time.time() * 1000) - 1000,
                "stop": int(time.time() * 1000),
                "description": f"Method: {result.get('method', 'GET')}\nURL: {result.get('url', '')}",
                "historyId": f"{execution.test_suite.id}-{i}",
                "fullName": f"{execution.test_suite.name} / {result.get('name', f'请求 {i+1}')}",
                "links": [],
                "labels": [
                    {"name": "suite", "value": execution.test_suite.name},
                    {"name": "testClass", "value": execution.test_suite.name},
                    {"name": "package", "value": "api_testing"},
                    {"name": "project", "value": execution.test_suite.project.name}
                ],
                "parameters": [
                    {"name": "method", "value": result.get('method', 'GET')},
                    {"name": "url", "value": result.get('url', '')}
                ],
                "steps": [
                    {
                        "name": "发送请求",
                        "status": "passed",
                        "stage": "finished",
                        "start": int(time.time() * 1000) - 1000,
                        "stop": int(time.time() * 1000) - 500,
                        "steps": []
                    },
                    {
                        "name": "验证响应",
                        "status": "passed" if result.get('passed', False) else "failed",
                        "stage": "finished",
                        "start": int(time.time() * 1000) - 500,
                        "stop": int(time.time() * 1000),
                        "steps": []
                    }
                ]
            }

            if result.get('error'):
                request_result["statusDetails"] = {
                    "message": result.get('error'),
                    "trace": ""
                }

            request_file_path = os.path.join(report_dir, f'{execution.id}-{i}-result.json')
            with open(request_file_path, 'w', encoding='utf-8') as f:
                json.dump(request_result, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"生成测试结果文件失败: {str(e)}\n{traceback.format_exc()}")
        raise


def build_allure_report(execution) -> str:
    """为一次 TestExecution 生成 Allure 报告，返回 report_url（summary.html 路径）。

    优先用 Allure CLI（需 Java + allure 工具）；不可用时降级为简单 HTML 报告 + summary 模板。
    """
    results_dir, report_output_dir = _prepare_allure_dirs(execution)
    _generate_test_result_files(execution, results_dir)

    java_available = _check_java_environment()
    if not java_available:
        logger.warning("Java 环境未配置，将使用简单报告")

    allure_cmd = _find_allure_executable()

    if allure_cmd and java_available:
        success, error_detail = _run_allure_generate(results_dir, report_output_dir, allure_cmd)
        if not success:
            logger.warning(f"Allure 报告生成失败，转降级报告: {error_detail}")
            _generate_fallback_report(execution, report_output_dir)
    else:
        logger.warning("Allure 工具或 Java 环境不可用，生成简单报告")
        _generate_fallback_report(execution, report_output_dir)

    _generate_summary_html(execution, report_output_dir)

    # 返回逻辑标识（报告文件存放于 REPORTS_ROOT，不暴露可猜测的静态路径）。
    # 实际可访问 URL 由 TestExecutionSerializer.get_report_url 基于签名 token 生成。
    return f'execution_{execution.id}'
