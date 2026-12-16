"""需求分析 - 测试用例解析器

从 requirement_analysis/views.py 抽取的独立模块级函数，
供流水线 service 和 ViewSet 共同复用。
"""

import re
import logging

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────
# 用例内容解析（表格 / 文本格式）
# ──────────────────────────────────────────────

def parse_test_cases_content(content):
    """解析测试用例内容 - 支持表格和文本两种格式"""
    if not content:
        return []

    # 去除 markdown 加粗标记，保留纯净文本
    clean_content = re.sub(r'\*\*([^*]+)\*\*', r'\1', content)

    logger.info(f"开始解析测试用例内容，内容长度: {len(clean_content)}")

    # 尝试表格格式解析
    if '|' in clean_content:
        result = parse_table_format(clean_content)
        if result:
            return result

    # 尝试结构化文本格式解析
    return parse_text_format(clean_content)


def parse_table_format(content):
    """解析表格格式的测试用例"""
    lines = [line.strip() for line in content.split('\n') if line.strip()]
    test_cases = []
    table_data = []

    for line in lines:
        if '|' in line and not line.startswith('|-'):
            temp_placeholder = "___PIPE___"
            processed_line = line.replace(r'\|', temp_placeholder)

            if processed_line.startswith('|'):
                processed_line = processed_line[1:]
            if processed_line.endswith('|'):
                processed_line = processed_line[:-1]

            cells = []
            for cell in processed_line.split('|'):
                cell_content = cell.replace(temp_placeholder, '|').replace('&#124;', '|').strip()
                cells.append(cell_content)

            if len(cells) > 1:
                table_data.append(cells)

    if len(table_data) < 2:
        return []

    headers = [h.lower() for h in table_data[0]]
    logger.debug(f"表格标题: {headers}")

    for row in table_data[1:]:
        if len(row) < len(headers):
            continue

        test_case = {}
        for i, header in enumerate(headers):
            value = row[i] if i < len(row) else ''

            if any(keyword in header for keyword in ['编号', 'id', '序号', '用例id']):
                test_case['caseId'] = value
            elif any(keyword in header for keyword in ['场景', '标题', '名称', 'title', 'scenario', '测试目标']):
                test_case['scenario'] = value
            elif any(keyword in header for keyword in ['前置', '前提', 'precondition']):
                test_case['precondition'] = value
            elif any(keyword in header for keyword in ['步骤', 'step', '测试步骤', '操作步骤']):
                test_case['steps'] = value
            elif any(keyword in header for keyword in ['预期', '结果', 'expected', 'result']):
                test_case['expected'] = value
            elif any(keyword in header for keyword in ['优先级', 'priority']):
                test_case['priority'] = value
            elif any(keyword in header for keyword in ['设计方法', '测试设计', 'design_method', 'design']):
                # 2026-12-16 第 9 列「设计方法」（等价类/边界值/判定表/场景法/错误推测…），
                # 供前端覆盖统计与用例库 tags 溯源。
                test_case['design_method'] = value

        if test_case.get('scenario') or test_case.get('steps'):
            test_cases.append(test_case)
            logger.debug(f"解析出表格测试用例: {test_case}")

    return test_cases


def parse_text_format(content):
    """解析文本格式的测试用例"""
    lines = content.split('\n')
    test_cases = []
    current_case = {}

    for line in lines:
        line = line.strip()
        if not line:
            continue

        # 检测测试用例开始
        # 注意：要求「用例/测试用例/Test Case」出现在行首，避免正文里的
        # 「本测试用例验证登录」之类描述被误判为新用例起始（P2-3）
        is_case_start = (
            bool(re.match(r'^(?:测试用例|用例|Test Case)', line)) or
            line.startswith(('1.', '2.', '3.', '4.', '5.', '6.', '7.', '8.', '9.', '10.')) or
            line.startswith(('一、', '二、', '三、', '四、', '五、')) or
            bool(re.match(r'^\d+[\.\)、]', line))
        )

        if is_case_start:
            if current_case:
                test_cases.append(current_case)

            scenario = line
            scenario = scenario.replace('测试用例', '').replace('Test Case', '')
            scenario = scenario.replace(':', '').replace('：', '')
            scenario = re.sub(r'^\d+[\.\)、]\s*', '', scenario)
            scenario = scenario.strip()

            current_case = {'scenario': scenario}

        elif current_case:
            if any(keyword in line for keyword in ['前置条件', '前提条件', '前置', '前提']):
                current_case['precondition'] = extract_field_value(line)
            elif any(keyword in line for keyword in ['测试步骤', '操作步骤', '执行步骤', '步骤']):
                current_case['steps'] = extract_field_value(line)
            elif any(keyword in line for keyword in ['预期结果', '期望结果', '预期']):
                current_case['expected'] = extract_field_value(line)
            elif '优先级' in line:
                current_case['priority'] = extract_field_value(line)
            elif '设计方法' in line or '测试设计' in line:
                current_case['design_method'] = extract_field_value(line)

    if current_case:
        test_cases.append(current_case)

    logger.info(f"解析完成，共解析出 {len(test_cases)} 个测试用例")
    return test_cases


def extract_field_value(line):
    """提取字段值"""
    for sep in [':', '：', '】', '】:', '】：']:
        if sep in line:
            return line.split(sep, 1)[-1].strip()

    for prefix in ['前置条件', '测试步骤', '操作步骤', '预期结果', '优先级']:
        if line.startswith(prefix):
            return line[len(prefix):].strip()

    return line.strip()


# ──────────────────────────────────────────────
# 优先级映射
# ──────────────────────────────────────────────

def map_priority(priority_str):
    """映射优先级（中文/P级 → TestCase.priority 取值）"""
    priority_map = {
        '最高': 'critical',
        '高': 'high',
        '中': 'medium',
        '低': 'low',
        'P0': 'critical',
        'P1': 'high',
        'P2': 'medium',
        'P3': 'low',
        'critical': 'critical',
        'high': 'high',
        'medium': 'medium',
        'low': 'low',
    }
    return priority_map.get(priority_str, 'medium')


# ──────────────────────────────────────────────
# 步骤文本拆分（新增：将扁平步骤文本拆为结构化 (action, expected) 列表）
# ──────────────────────────────────────────────

def split_steps_text(steps_text):
    """将 AI 生成的扁平步骤文本拆分为结构化 (action, expected) 列表。

    支持的格式：
    1. 编号式：    "1. 打开登录页\n2. 输入账号 admin\n3. 点击登录按钮"
    2. 步骤N式：  "步骤1: 打开登录页\n步骤2: 输入账号 admin"
    3. 列表式：    "- 打开登录页\n- 输入账号 admin"
    4. 带预期：    "1. 打开登录页 → 显示登录表单"
    5. 混合式：    "1. 打开登录页\n预期: 显示登录表单\n2. 输入账号"

    返回: [{'step_number': 1, 'action': '打开登录页', 'expected': '显示登录表单'}, ...]
    """
    if not steps_text or not steps_text.strip():
        return []

    steps = []
    # AI 生成的步骤常被 <br>/<br/>/<br /> 连在同一行（HTML 换行），统一还原为真换行
    steps_text = re.sub(r'<br\s*/?>', '\n', steps_text, flags=re.IGNORECASE)
    lines = steps_text.strip().split('\n')
    step_num = 0

    # 逐行解析
    pending_expected = ''
    for line in lines:
        line = line.strip()
        if not line:
            continue

        # 检测是否是预期行（独立于步骤的 "预期:" 行）
        expected_match = re.match(
            r'^(?:预期结果|期望结果|预期|期望|expected)[:\s：]*(.+)',
            line, re.IGNORECASE
        )
        if expected_match:
            # 如果当前已有步骤，把预期追加到上一个步骤
            if steps:
                steps[-1]['expected'] = expected_match.group(1).strip()
            else:
                pending_expected = expected_match.group(1).strip()
            continue

        # 检测步骤行
        # 格式1: "1. xxx" / "1) xxx" / "1、xxx"
        numbered_match = re.match(r'^(\d+)[\.\)、\s：]+\s*(.+)', line)
        # 格式2: "步骤N: xxx" / "Step N: xxx"
        step_kw_match = re.match(r'^步骤\s*(\d+)[:\s：]+\s*(.+)|^Step\s*(\d+)[:\s：]+\s*(.+)', line, re.IGNORECASE)
        # 格式3: "- xxx" / "* xxx"
        bullet_match = re.match(r'^[-*]\s+(.+)', line)

        action_text = ''
        inline_expected = ''

        if numbered_match:
            step_num = int(numbered_match.group(1))
            rest = numbered_match.group(2)
        elif step_kw_match:
            # 步骤N / Step N 格式
            step_num = int(step_kw_match.group(1) or step_kw_match.group(3))
            rest = step_kw_match.group(2) or step_kw_match.group(4)
        elif bullet_match:
            step_num += 1
            rest = bullet_match.group(1)
        else:
            # 无法识别的行，当作连续步骤
            step_num += 1
            rest = line

        # 拆分行内预期：仅当「→」后紧跟预期类关键词时才视为「动作→预期」拆分，
        # 关键词一并纳入 expected（如「显示登录表单」），避免 action 本身含「→」
        # 的步骤（如「点击 菜单→子菜单」）被误拆（P2-4）
        inline_exp_patterns = [
            r'^(.+?)\s*[→➡]\s*((?:预期|期望|显示|返回|结果|看到|出现|提示).*)$',
            r'^(.+?)，\s*预期[结果：]*\s*(.+)$',  # ，预期
            r'^(.+?)，\s*期望[结果：]*\s*(.+)$',  # ，期望
            r'^(.+?)\s*[-—]\s*预期[:\s]*\s*(.+)$',  # - 预期
        ]
        for pattern in inline_exp_patterns:
            m = re.match(pattern, rest, re.IGNORECASE)
            if m:
                action_text = m.group(1).strip()
                inline_expected = m.group(2).strip()
                break

        if not action_text:
            action_text = rest.strip()

        expected_text = inline_expected or pending_expected or ''
        pending_expected = ''  # 用过就清

        steps.append({
            'step_number': step_num,
            'action': action_text,
            'expected': expected_text,
        })

    # 重新编号（确保连续）
    for i, s in enumerate(steps):
        s['step_number'] = i + 1

    return steps
