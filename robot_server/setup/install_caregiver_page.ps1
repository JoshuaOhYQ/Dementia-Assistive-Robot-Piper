# Makes the PIPER caregiver page run by itself, hidden, every time you sign in
# to Windows - whether PIPER is running or not - and serves it securely over
# HTTPS to other devices through Tailscale. Double-click
# install_caregiver_page.bat rather than running this directly.
#
#   Remove:  install_caregiver_page.bat -Remove
#   Stop:    Stop-ScheduledTask  -TaskName "PIPER caregiver page"
#   Start:   Start-ScheduledTask -TaskName "PIPER caregiver page"

param([switch]$Remove)

$TaskName = "PIPER caregiver page"
$Port = 5050
$Folder = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)  # robot_server
$Ts = (Get-Command tailscale.exe -ErrorAction SilentlyContinue).Source
if (-not $Ts -and (Test-Path "C:\Program Files\Tailscale\tailscale.exe")) { $Ts = "C:\Program Files\Tailscale\tailscale.exe" }

function Stop-OldPage {
    Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
}

# The page no longer listens on the Wi-Fi (plain HTTP), so the old rules go
Remove-NetFirewallRule -DisplayName "PIPER caregiver page (port 5050)" -ErrorAction SilentlyContinue
Remove-NetFirewallRule -DisplayName "PIPER caregiver page (Tailscale)" -ErrorAction SilentlyContinue

if ($Remove) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    if ($Ts) { & $Ts serve --https=443 off 2>$null }
    Stop-OldPage
    Write-Host "The caregiver page will no longer start by itself."
    exit
}

$Py = $null
foreach ($p in "venv", ".venv", "..\venv", "..\.venv") {
    $c = Join-Path $Folder "$p\Scripts\pythonw.exe"
    if (Test-Path $c) { $Py = (Resolve-Path $c).Path; break }
}
if (-not $Py) { $Py = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source }
if (-not $Py) { throw "pythonw.exe not found. Is the project's Python environment set up?" }

$Action = New-ScheduledTaskAction -Execute $Py -Argument "caregiver_page.py" -WorkingDirectory $Folder
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Trigger.Delay = "PT20S"
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
$Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive
Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger `
    -Settings $Settings -Principal $Principal -Force | Out-Null

Stop-OldPage
Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 4

Write-Host ""
Write-Host "Done. The caregiver page runs by itself at every sign-in, even when PIPER is off."
Write-Host "On this laptop:  http://localhost:$Port"

# HTTPS for every other device, through Tailscale (kept after restarts)
if ($Ts) {
    Write-Host ""
    Write-Host "Turning on secure HTTPS access through Tailscale..."
    Write-Host "(If a login.tailscale.com link appears, open it and allow HTTPS, then run this again.)"
    & $Ts serve --bg --https=443 "http://127.0.0.1:$Port"
} else {
    Write-Host ""
    Write-Host "Tailscale is not installed: other devices cannot open the page yet."
    Write-Host "Install it from tailscale.com, sign in, then run install_caregiver_page.bat again."
}
