# Makes PIPER start by itself every time you log in to Windows.
#
#   Install:   powershell -ExecutionPolicy Bypass -File install_autostart.ps1
#   Remove:    powershell -ExecutionPolicy Bypass -File install_autostart.ps1 -Remove
#   Stop now:  Stop-ScheduledTask -TaskName "PIPER robot"
#   Start now: Start-ScheduledTask -TaskName "PIPER robot"

param([switch]$Remove)

$TaskName = "PIPER robot"

if ($Remove) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "PIPER will no longer start at log-in."
    exit
}

$Folder = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)  # robot_server
$Bat = Join-Path $Folder "start_piper.bat"
if (-not (Test-Path $Bat)) { throw "start_piper.bat not found next to this script." }

# Opens a minimised "PIPER" window on the taskbar; close it to stop PIPER.
# The log file in logs\ shows what PIPER is doing.
$Action = New-ScheduledTaskAction -Execute "cmd.exe" `
    -Argument "/c start `"PIPER`" /min `"$Bat`"" -WorkingDirectory $Folder
# 30 s after log-in, so Wi-Fi and OneDrive are up first
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Trigger.Delay = "PT30S"
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew
$Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger `
    -Settings $Settings -Principal $Principal -Force | Out-Null

Write-Host "Done. PIPER will start by itself about 30 s after you log in."
Write-Host "Log files: $Folder\logs"
Write-Host "To start it now without logging out: Start-ScheduledTask -TaskName `"$TaskName`""
