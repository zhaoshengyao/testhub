# kill_celery.ps1 - Force-kill all celery worker processes for the TestHub backend.
# Compatible with Windows PowerShell 5.1.
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File "D:\TestScript\testhub_platform-dev\kill_celery.ps1"

# NOTE: avoid the variable name `$pid` - it's a read-only built-in (current PID).

$stopped = New-Object System.Collections.Generic.List[int]
$failed  = New-Object System.Collections.Generic.List[int]

$candidates = Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -and (
        $_.CommandLine -match 'celery.*backend' -or
        $_.CommandLine -match 'celery\s+-A\s+backend' -or
        $_.CommandLine -match 'celery_app'
    )
} | Select-Object -ExpandProperty ProcessId

if (-not $candidates) {
    Write-Host 'no celery worker is running'
    exit 0
}

Write-Host ('Found celery worker PIDs: ' + ($candidates -join ', '))

foreach ($workerPid in $candidates) {
    try {
        $cmdLine = (Get-CimInstance Win32_Process -Filter ('ProcessId=' + $workerPid)).CommandLine
        Write-Host ('About to kill worker PID ' + $workerPid + ' | CommandLine: ' + $cmdLine)
        Stop-Process -Id $workerPid -Force -ErrorAction Stop
        $stopped.Add($workerPid)
        Write-Host ('killed PID ' + $workerPid)
    } catch {
        Write-Host ('failed to kill PID ' + $workerPid + ' | reason: ' + $_.Exception.Message)
        $failed.Add($workerPid)
    }
}

Write-Host '--- summary ---'
Write-Host ('killed: ' + ($stopped -join ', '))
if ($failed.Count -gt 0) {
    Write-Host ('failed: ' + ($failed -join ', '))
} else {
    Write-Host 'failed: (none)'
}

Write-Host '--- post-kill check ---'
$remaining = Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -and $_.CommandLine -match 'celery.*backend'
}
if ($remaining) {
    $liveIds = ($remaining | Select-Object -ExpandProperty ProcessId) -join ', '
    Write-Host ('still alive: ' + $liveIds)
} else {
    Write-Host 'no celery worker left - safe to start fresh'
}
