@echo off
chcp 65001 >nul
echo ==============================================
echo TestHub 智能测试管理平台一键部署脚本
echo ==============================================
echo 本脚本将自动完成以下操作：
echo 1. 检查并安装必要的依赖
echo 2. 配置环境变量
echo 3. 初始化数据库
echo 4. 启动后端服务
echo 5. 启动前端服务
echo 6. 启动定时任务
echo ==============================================
echo 按任意键开始部署...
pause >nul

rem 检查Python是否安装
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo 错误：未安装Python！请先安装Python 3.12版本。
    echo 下载地址：https://www.python.org/downloads/
    pause
    exit /b 1
)

echo ✅ Python已安装

rem 检查Node.js是否安装
npm --version >nul 2>&1
if %errorlevel% neq 0 (
    echo 错误：未安装Node.js！请先安装Node.js 18+版本。
    echo 下载地址：https://nodejs.org/en/download/
    pause
    exit /b 1
)

echo ✅ Node.js已安装

rem 检查MySQL是否安装
mysql --version >nul 2>&1
if %errorlevel% neq 0 (
    echo 错误：未安装MySQL！请先安装MySQL 8.0+版本。
    echo 下载地址：https://dev.mysql.com/downloads/installer/
    pause
    exit /b 1
)

echo ✅ MySQL已安装

rem 检查Java是否安装
java --version >nul 2>&1
if %errorlevel% neq 0 (
    echo 警告：未安装Java！部分功能（如Allure报告）可能无法使用。
    echo 建议安装Java 17+版本。
    echo 下载地址：https://www.oracle.com/java/technologies/downloads/
    pause
)

echo ✅ 环境检查完成

rem 检查虚拟环境是否存在
if not exist "venv" (
    echo 创建Python虚拟环境...
    python -m venv venv
    if %errorlevel% neq 0 (
        echo 错误：创建虚拟环境失败！
        pause
        exit /b 1
    )
    echo ✅ 虚拟环境创建成功
)

rem 激活虚拟环境
echo 激活虚拟环境...
call venv\Scripts\activate.bat
if %errorlevel% neq 0 (
    echo 错误：激活虚拟环境失败！
    pause
    exit /b 1
)
echo ✅ 虚拟环境激活成功

rem 升级pip
echo 升级pip...
pip install --upgrade pip >nul 2>&1
echo ✅ pip升级完成

rem 安装Python依赖
echo 安装Python依赖...
pip install -r requirements.txt
if %errorlevel% neq 0 (
    echo 错误：安装Python依赖失败！
    pause
    exit /b 1
)
echo ✅ Python依赖安装完成

rem 检查.env文件是否存在
if not exist ".env" (
    echo 配置环境变量...
    if exist ".env.example" (
        copy .env.example .env >nul
        echo 已从.env.example复制创建.env文件
        echo 请根据您的实际情况修改.env文件中的配置
        echo 特别是数据库连接信息
        pause
    ) else (
        echo 错误：未找到.env.example文件！
        pause
        exit /b 1
    )
)
echo ✅ 环境变量配置完成

rem 初始化数据库
echo 初始化数据库...
echo 请输入MySQL root用户密码：
set /p mysql_password=

rem 创建数据库
echo 创建数据库...
mysql -u root -p%mysql_password% -e "CREATE DATABASE IF NOT EXISTS testhub CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;" >nul 2>&1
if %errorlevel% neq 0 (
    echo 错误：创建数据库失败！请检查MySQL密码是否正确。
    pause
    exit /b 1
)
echo ✅ 数据库创建成功

rem 执行数据库迁移
echo 执行数据库迁移...
python manage.py makemigrations
if %errorlevel% neq 0 (
    echo 错误：创建迁移文件失败！
    pause
    exit /b 1
)

python manage.py migrate
if %errorlevel% neq 0 (
    echo 错误：执行数据库迁移失败！
    pause
    exit /b 1
)
echo ✅ 数据库迁移完成

rem 创建超级用户
echo 创建超级用户...
python manage.py createsuperuser
if %errorlevel% neq 0 (
    echo 错误：创建超级用户失败！
    pause
    exit /b 1
)
echo ✅ 超级用户创建成功

rem 初始化UI自动化测试定位策略
echo 初始化UI自动化测试定位策略...
python manage.py init_locator_strategies
if %errorlevel% neq 0 (
    echo 错误：初始化定位策略失败！
    pause
    exit /b 1
)
echo ✅ UI自动化定位策略初始化完成

rem 初始化app自动化组件库
echo 初始化app自动化组件库...
python manage.py load_component_pack
if %errorlevel% neq 0 (
    echo 错误：初始化组件库失败！
    pause
    exit /b 1
)
echo ✅ APP自动化组件库初始化完成

rem 初始化数据工厂模块
echo 初始化数据工厂模块...
python manage.py makemigrations data_factory >nul 2>&1
python manage.py migrate data_factory >nul 2>&1
echo ✅ 数据工厂模块初始化完成

rem 安装前端依赖
echo 安装前端依赖...
cd frontend
npm install
if %errorlevel% neq 0 (
    echo 错误：安装前端依赖失败！
    pause
    exit /b 1
)
echo ✅ 前端依赖安装完成
cd ..

rem 创建启动脚本
echo 创建启动脚本...
echo @echo off > start_all.bat
echo chcp 65001 ^>nul >> start_all.bat
echo echo ============================================== >> start_all.bat
echo echo TestHub 智能测试管理平台启动脚本 >> start_all.bat
echo echo ============================================== >> start_all.bat
echo echo 启动后端服务... >> start_all.bat
echo start "Django Server" cmd /k "call venv\Scripts\activate.bat ^&^& python manage.py runserver 0.0.0.0:8000" >> start_all.bat
echo timeout /t 3 /nobreak >nul >> start_all.bat
echo echo 启动前端服务... >> start_all.bat
echo start "Vue Server" cmd /k "cd frontend ^&^& npm run dev" >> start_all.bat
echo timeout /t 3 /nobreak >nul >> start_all.bat
echo echo 启动定时任务... >> start_all.bat
echo start "Scheduled Tasks" cmd /k "call venv\Scripts\activate.bat ^&^& python manage.py run_all_scheduled_tasks --interval 60" >> start_all.bat
echo timeout /t 3 /nobreak >nul >> start_all.bat
echo echo 启动Celery服务（可选）... >> start_all.bat
echo start "Celery Worker" cmd /k "call venv\Scripts\activate.bat ^&^& celery -A backend worker -l info" >> start_all.bat
echo echo ============================================== >> start_all.bat
echo echo 所有服务已启动！ >> start_all.bat
echo echo 访问地址： >> start_all.bat
echo echo 前端：http://localhost:3000 >> start_all.bat
echo echo 后端API：http://localhost:8000 >> start_all.bat
echo echo API文档：http://localhost:8000/api/docs/ >> start_all.bat
echo echo Admin后台：http://localhost:8000/admin/ >> start_all.bat
echo echo ============================================== >> start_all.bat
echo echo 按任意键退出... >> start_all.bat
echo pause >> start_all.bat

echo ✅ 启动脚本创建完成

rem 显示部署完成信息
echo ==============================================
echo 🎉 部署完成！
echo ==============================================
echo 您可以通过以下方式启动项目：
echo 1. 双击运行 start_all.bat 启动所有服务
echo 2. 访问以下地址：
echo    - 前端：http://localhost:3000
echo    - 后端API：http://localhost:8000
echo    - API文档：http://localhost:8000/api/docs/
echo    - Admin后台：http://localhost:8000/admin/
echo ==============================================
echo 注意事项：
echo 1. 首次访问需要使用创建的超级用户登录
echo 2. 确保8000和3000端口未被占用
echo 3. 如需停止服务，请关闭对应的命令窗口
echo ==============================================
echo 按任意键退出...
pause >nul
