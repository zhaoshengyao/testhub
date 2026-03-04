import requests
import json

# 测试手动输入需求描述生成用例
def test_manual_input():
    print("测试手动输入需求描述生成用例...")
    url = "http://localhost:8000/api/requirement-analysis/testcase-generation/generate/"
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer <token>"  # 替换为实际的token
    }
    data = {
        "title": "测试手动输入",
        "task_type": "text",
        "requirement_text": "测试需求描述",
        "use_writer_model": True,
        "use_reviewer_model": True,
        "output_mode": "stream"
    }
    response = requests.post(url, headers=headers, data=json.dumps(data))
    print(f"响应状态码: {response.status_code}")
    print(f"响应内容: {response.json()}")
    print()

# 测试AI识别生成用例
def test_ai_recognition():
    print("测试AI识别生成用例...")
    url = "http://localhost:8000/api/requirement-analysis/testcase-generation/generate/"
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer <token>"  # 替换为实际的token
    }
    data = {
        "title": "测试AI识别",
        "task_type": "ai_recognition",
        "requirement_text": "AI识别任务",
        "ai_instruction": "分析页面并生成测试用例",
        "target_url": "https://www.example.com",
        "use_writer_model": True,
        "use_reviewer_model": True,
        "output_mode": "stream"
    }
    response = requests.post(url, headers=headers, data=json.dumps(data))
    print(f"响应状态码: {response.status_code}")
    print(f"响应内容: {response.json()}")
    print()

if __name__ == "__main__":
    test_manual_input()
    test_ai_recognition()
