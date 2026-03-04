@echo off
chcp 65001 >nul
echo ==============================================
echo TestHub 环境验证脚本 (Windows)
echo ==============================================

:: 检查虚拟环境是否存在
echo 检查虚拟环境...
if exist "venv" (
    echo 虚拟环境存在
) else (
    echo 错误：虚拟环境不存在，请先创建虚拟环境
    echo 可以使用以下命令创建：python -m venv venv
    goto end
)

:: 检查pip是否可用
echo 检查pip是否可用...
call venv\Scripts\activate.bat
pip --version >nul 2>&1
if %errorlevel% equ 0 (
    echo pip可用
) else (
    echo 错误：pip不可用
    goto end
)

:: 检查关键依赖项
echo 检查关键依赖项...
pip list | findstr "Django" >nul
if %errorlevel% equ 0 (
    echo Django已安装
) else (
    echo 错误：Django未安装
    goto end
)

pip list | findstr "celery" >nul
if %errorlevel% equ 0 (
    echo Celery已安装
) else (
    echo 错误：Celery未安装
    goto end
)

:: 检查前端依赖
echo 检查前端依赖...
if exist "frontend\package.json" (
    echo 前端package.json存在
    cd frontend
    npm --version >nul 2>&1
    if %errorlevel% equ 0 (
        echo npm可用
    ) else (
        echo 错误：npm不可用
        cd ..
        goto end
    )
    cd ..
) else (
    echo 错误：前端package.json不存在
    goto end
)

echo ==============================================
echo 环境验证完成！
echo 所有依赖项检查通过，可以运行启动脚本
echo ==============================================

:end
echo 按任意键退出...
pause