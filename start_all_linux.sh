#!/bin/bash
echo "=============================================="
echo "TestHub 智能测试管理平台启动脚本 (Linux)"
echo "=============================================="

# 检查虚拟环境是否存在
if [ ! -d "venv" ]; then
    echo "错误：虚拟环境不存在"
    echo "正在创建虚拟环境..."
    python3 -m venv venv
    if [ $? -ne 0 ]; then
        echo "错误：创建虚拟环境失败"
        read -n 1 -s
        exit 1
    fi
    echo "虚拟环境创建成功"
fi

# 激活虚拟环境
echo "激活虚拟环境..."
source venv/bin/activate
if [ $? -ne 0 ]; then
    echo "错误：激活虚拟环境失败"
    read -n 1 -s
    exit 1
fi
echo "虚拟环境激活成功"

# 检查依赖项
echo "检查关键依赖项..."
pip list | grep Django > /dev/null
if [ $? -ne 0 ]; then
    echo "安装依赖项..."
    pip install -r requirements.txt
    if [ $? -ne 0 ]; then
        echo "错误：安装依赖项失败"
        read -n 1 -s
        exit 1
    fi
    echo "依赖项安装成功"
fi
echo "依赖项检查通过"

# 检查npm是否可用
echo "检查前端依赖..."
if [ -f "frontend/package.json" ]; then
    npm --version > /dev/null 2>&1
    if [ $? -ne 0 ]; then
        echo "警告：npm不可用，前端服务将无法启动"
        echo "请确保已安装Node.js并将其添加到系统路径"
    else
        cd frontend
        npm list > /dev/null 2>&1
        if [ $? -ne 0 ]; then
            echo "前端依赖未安装，正在安装..."
            npm install
            if [ $? -ne 0 ]; then
                echo "错误：安装前端依赖失败"
                cd ..
                read -n 1 -s
                exit 1
            fi
            echo "前端依赖安装成功"
        fi
        cd ..
    fi
else
    echo "警告：前端package.json不存在，前端服务将无法启动"
fi

echo "=============================================="
echo "开始启动服务..."
echo "=============================================="

# 启动后端服务
echo "启动后端服务..."
gnome-terminal --title="Django Server" -- bash -c "source venv/bin/activate && python manage.py runserver 0.0.0.0:8000"
sleep 5

# 启动前端服务
echo "启动前端服务..."
npm --version > /dev/null 2>&1
if [ $? -eq 0 ]; then
    gnome-terminal --title="Vue Server" -- bash -c "cd frontend && npm run dev"
    sleep 5
else
    echo "跳过启动前端服务（npm不可用）"
fi

# 启动定时任务
echo "启动定时任务..."
gnome-terminal --title="Scheduled Tasks" -- bash -c "source venv/bin/activate && python manage.py run_all_scheduled_tasks --interval 60"
sleep 3

# 启动Celery服务（可选）
echo "启动Celery服务（可选）..."
gnome-terminal --title="Celery Worker" -- bash -c "source venv/bin/activate && celery -A backend worker -l info"

echo "=============================================="
echo "所有服务启动完成！"
echo "访问地址："
echo "前端：http://localhost:3000"
echo "后端API：http://localhost:8000"
echo "API文档：http://localhost:8000/api/docs/"
echo "Admin后台：http://localhost:8000/admin/"
echo "=============================================="
echo "注意：如果前端服务未启动，请检查Node.js是否已安装"
echo "按任意键退出..."
read -n 1 -s
