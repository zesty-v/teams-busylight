$ErrorActionPreference = 'Stop'

# Ask the py launcher where Python lives: the install has moved before.
$python = & py -3 -c 'import sys; print(sys.executable)'
$pythonw = Join-Path (Split-Path $python) 'pythonw.exe'
if (-not (Test-Path $pythonw)) { throw "pythonw.exe not found at $pythonw" }

$action = New-ScheduledTaskAction `
    -Execute $pythonw `
    -Argument 'C:\Tools\teams-busylight\teams_light_bridge.py' `
    -WorkingDirectory 'C:\Tools\teams-busylight'

$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"

# ExecutionTimeLimit 0 = never kill the task (default would stop it after 3 days)
$settings = New-ScheduledTaskSettingsSet `
    -RestartCount 10 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew

Stop-ScheduledTask -TaskName 'TeamsBusyLight' -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName 'TeamsBusyLight' -Confirm:$false -ErrorAction SilentlyContinue

Register-ScheduledTask -TaskName 'TeamsBusyLight' `
    -Description 'Teams busy-light bridge: pushes Teams presence to the ESP8266 light' `
    -Action $action -Trigger $trigger -Settings $settings | Out-Null

Start-ScheduledTask -TaskName 'TeamsBusyLight'
Start-Sleep -Seconds 3
Get-ScheduledTask -TaskName 'TeamsBusyLight' | Select-Object TaskName, State | Format-List
Get-ScheduledTaskInfo -TaskName 'TeamsBusyLight' | Select-Object LastRunTime, LastTaskResult | Format-List
