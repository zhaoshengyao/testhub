# ============================================================================
# Export TestHub MySQL(8.0) data -> dev.sqlite3 (SQLite)
# Run THIS script as ADMINISTRATOR in PowerShell (required to read MySQL Data dir).
# Safe: original 8.0 datadir is NEVER touched; we copy it to a temp replica,
#       upgrade ONLY the replica with the 8.4 binary, then Django-bridge the data.
# ============================================================================

# ---- 0. must run as admin (to read C:\ProgramData\MySQL\...\Data) ----
$id = [System.Security.Principal.WindowsIdentity]::GetCurrent()
$adm = ([System.Security.Principal.WindowsPrincipal]$id).IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $adm) {
    Write-Host "ERROR: please run this script as Administrator (right-click -> Run with PowerShell as admin)." -ForegroundColor Red
    exit 1
}

# ---- 1. config (edit if your paths differ) ----
$SrcData   = "C:\ProgramData\MySQL\MySQL Server 8.0\Data"      # original 8.0 datadir (READ ONLY source)
$Mysql84   = "C:\Program Files\MySQL\MySQL Server 8.4\bin\mysqld.exe"
$CopyDir   = "D:\mysql80_copy"                                 # replica workspace (safe to overwrite)
$CopyData  = "$CopyDir\Data"
$ProjRoot  = "D:\TestScript\testhub_platform-dev"
$Venv      = "$ProjRoot\venv312"
$Py        = "$Venv\Scripts\python.exe"
$DevSqlite = "$ProjRoot\dev.sqlite3"
$Apps = @('users','projects','testcases','testsuites','executions','reports','reviews','versions','requirement_analysis','assistant','api_testing','ui_automation','app_automation','mock_server','pipeline','core')

function Fail($m){ Write-Host "FAILED: $m" -ForegroundColor Red; exit 1 }

if (-not (Test-Path $SrcData))        { Fail "source datadir not found: $SrcData" }
if (-not (Test-Path $Mysql84))        { Fail "MySQL 8.4 binary not found: $Mysql84" }
if (-not (Test-Path $Venv))           { Fail "venv not found: $Venv" }

# ---- 2. copy 8.0 datadir -> replica (original untouched) ----
Write-Host "`n[1/6] Copying 8.0 datadir to replica $CopyData ..." -ForegroundColor Cyan
if (Test-Path $CopyDir) { Remove-Item $CopyDir -Recurse -Force }
New-Item -ItemType Directory -Path $CopyData -Force | Out-Null
robocopy "$SrcData" "$CopyData" /E /R:1 /W:1 /NP /NFL /NDL | Out-Null
if (-not (Test-Path "$CopyData\mysql")) { Fail "replica copy incomplete (no mysql system db)" }

# ---- 3. write my_copy.ini for the 8.4 replica ----
Write-Host "[2/6] Writing replica config (port 3307) ..." -ForegroundColor Cyan
$ini = @"
[mysqld]
basedir="C:/Program Files/MySQL/MySQL Server 8.4"
datadir="D:/mysql80_copy/Data"
port=3307
bind-address=127.0.0.1
server-id=1
"@
Set-Content -Path "$CopyDir\my_copy.ini" -Value $ini -Encoding UTF8

# ---- 4. start 8.4 replica (upgrades ONLY the replica in place) ----
Write-Host "[3/6] Starting 8.4 replica (will auto-upgrade the replica, this may take a while) ..." -ForegroundColor Cyan
$proc = Start-Process -FilePath $Mysql84 -ArgumentList "--defaults-file=$CopyDir\my_copy.ini" -PassThru -NoNewWindow `
        -RedirectStandardOutput "$CopyDir\mysql_out.log" -RedirectStandardError "$CopyDir\mysql_err.log"
$ready = $false
for ($i = 0; $i -lt 80; $i++) {
    Start-Sleep -Seconds 3
    $c = Test-NetConnection -ComputerName 127.0.0.1 -Port 3307 -InformationLevel Quiet -WarningAction SilentlyContinue
    if ($c) { $ready = $true; break }
    # bail out early if process died
    if ($proc.HasExited) { Write-Host "mysqld replica exited early. Tail of err log:" -ForegroundColor Yellow; Get-Content "$CopyDir\mysql_err.log" -Tail 20; Fail "replica mysqld died" }
}
if (-not $ready) { Write-Host "Replica did not come up in time. Check $CopyDir\mysql_err.log" -ForegroundColor Yellow; Fail "timeout waiting for replica" }
Write-Host "       replica is listening on 3307." -ForegroundColor Green

# ---- 5. ensure pymysql bridge driver, write bridge settings + launcher ----
Write-Host "[4/6] Preparing Django bridge (pymysql) ..." -ForegroundColor Cyan
& $Py -c "import pymysql" 2>$null
if ($LASTEXITCODE -ne 0) { Write-Host "       installing pymysql ..."; & "$Venv\Scripts\pip.exe" install pymysql | Out-Null }

$bridgeSettings = @"
from .settings import *
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.mysql',
        'NAME': 'testhub',
        'USER': 'root',
        'PASSWORD': config('DB_PASSWORD', default=''),
        'HOST': '127.0.0.1',
        'PORT': '3307',
        'OPTIONS': {'charset': 'utf8mb4'},
        'TEST': {},
    }
}
"@
Set-Content -Path "$ProjRoot\backend\settings_bridge.py" -Value $bridgeSettings -Encoding UTF8

$launcher = @"
import sys, os
import pymysql
pymysql.install_as_MySQLdb()
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings_bridge')
from django.core.management import execute_from_command_line
execute_from_command_line(sys.argv)
"@
Set-Content -Path "$ProjRoot\manage_bridge.py" -Value $launcher -Encoding UTF8

# ---- 6. dump from MySQL replica -> data.json, then load into SQLite ----
Write-Host "[5/6] Dumping data from MySQL replica (Django dumpdata) ..." -ForegroundColor Cyan
$env:PYTHONIOENCODING = "utf-8"
& $Py "$ProjRoot\manage_bridge.py" dumpdata --natural-foreign --indent 2 @Apps > "$ProjRoot\data.json" 2>"$CopyDir\dump_err.log"
if ($LASTEXITCODE -ne 0) { Write-Host "dumpdata failed. Tail:" -ForegroundColor Red; Get-Content "$CopyDir\dump_err.log" -Tail 20; Fail "dumpdata" }
Write-Host "       dumped to data.json ($([math]::Round((Get-Item "$ProjRoot\data.json").Length/1MB,1)) MB)." -ForegroundColor Green

Write-Host "[6/6] Loading into dev.sqlite3 (Django loaddata) ..." -ForegroundColor Cyan
& $Py "$ProjRoot\manage.py" loaddata "$ProjRoot\data.json" 2>"$CopyDir\load_err.log"
if ($LASTEXITCODE -ne 0) { Write-Host "loaddata failed. Tail:" -ForegroundColor Red; Get-Content "$CopyDir\load_err.log" -Tail 20; Fail "loaddata" }

# ---- 7. stop replica, report ----
Write-Host "Stopping 8.4 replica ..." -ForegroundColor Cyan
Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue

Write-Host "`n=================================================" -ForegroundColor Green
Write-Host " DONE. Data exported from MySQL -> dev.sqlite3" -ForegroundColor Green
Write-Host "=================================================" -ForegroundColor Green
Write-Host "Verify with:  venv312\Scripts\python.exe manage.py shell"
Write-Host "  >>> from apps.testcases.models import TestCase; print(TestCase.objects.count())"
Write-Host ""
Write-Host "Manual cleanup (safe, after you verify):" -ForegroundColor Yellow
Write-Host "  Remove-Item '$CopyDir' -Recurse -Force"
Write-Host "  Remove-Item '$ProjRoot\backend\settings_bridge.py','$ProjRoot\manage_bridge.py','$ProjRoot\data.json' -Force"
