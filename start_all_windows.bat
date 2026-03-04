@echo off
chcp 65001 >nul
echo ==============================================
echo TestHub 智能测试管理平台启动脚本 (Windows)
echo ==============================================

:: 检查虚拟环境是否存在
if not exist "venv" (
    echo 错误：虚拟环境不存在
    echo 正在创建虚拟环境...
    python -m venv venv
    if %errorlevel% neq 0 (
        echo 错误：创建虚拟环境失败
        pause
        exit /b 1
    )
    echo 虚拟环境创建成功
)

:: 激活虚拟环境
echo 激活虚拟环境...
call venv\Scripts\activate.bat
if %errorlevel% neq 0 (
    echo 错误：激活虚拟环境失败
    pause
    exit /b 1
)
echo 虚拟环境激活成功

:: 检查依赖项
echo 检查关键依赖项...
pip list | findstr "Django" >nul
if %errorlevel% neq 0 (
    echo 安装依赖项...
    pip install -r requirements.txt
    if %errorlevel% neq 0 (
        echo 错误：安装依赖项失败
        pause
        exit /b 1
    )
    echo 依赖项安装成功
)
echo 依赖项检查通过

:: 检查npm是否可用
echo 检查前端依赖...
if exist "frontend\package.json" (
    npm --version >nul 2>&1
    if %errorlevel% neq 0 (
        echo 警告：npm不可用，前端服务将无法启动
        echo 请确保已安装Node.js并将其添加到系统路径
    ) else (
        cd frontend
        npm list >nul 2>&1
        if %errorlevel% neq 0 (
            echo 前端依赖未安装，正在安装...
            npm install
            if %errorlevel% neq 0 (
                echo 错误：安装前端依赖失败
                cd ..
                pause
                exit /b 1
            )
            echo 前端依赖安装成功
        )
        cd ..
    )
) else (
    echo 警告：前端package.json不存在，前端服务将无法启动
)

echo ==============================================
echo 开始启动服务...
echo ==============================================

:: 启动后端服务
echo 启动后端服务...
start "Django Server" cmd /k "call venv\Scripts\activate.bat ^&^& python manage.py runserver 0.0.0.0:8000"
timeout /t 5 /nobreak >nul

:: 启动前端服务
echo 启动前端服务...
npm --version >nul 2>&1
if %errorlevel% equ 0 (
    start "Vue Server" cmd /k "cd frontend ^&^& npm run dev"
    timeout /t 5 /nobreak >nul
) else (
    echo 跳过启动前端服务（npm不可用）
)

:: 启动定时任务
echo 启动定时任务...
start "Scheduled Tasks" cmd /k "call venv\Scripts\activate.bat ^&^& python manage.py run_all_scheduled_tasks --interval 60"
timeout /t 3 /nobreak >nul

:: 启动Celery服务（可选）
echo 启动Celery服务（可选）...
start "Celery Worker" cmd /k "call venv\Scripts\activate.bat ^&^& celery -A backend worker -l info"

echo ==============================================
echo 所有服务启动完成！
echo 访问地址：
echo 前端：http://localhost:3000
echo 后端API：http://localhost:8000
echo API文档：http://localhost:8000/api/docs/
echo Admin后台：http://localhost:8000/admin/
echo ==============================================
echo 注意：如果前端服务未启动，请检查Node.js是否已安装
 echo 按任意键退出...
pause
