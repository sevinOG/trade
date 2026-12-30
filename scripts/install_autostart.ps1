<#
.SYNOPSIS
  Register the standalone Trade server to start automatically at logon with no console window.
#>
param(
  [string]$TradeDir = "$env:USERPROFILE\Trade",
  [string]$PythonW = ""
)

$ErrorActionPreference = "Stop"
if (-not $PythonW) {
  $venvPyW = Join-Path $TradeDir ".venv\Scripts\pythonw.exe"
  if (Test-Path $venvPyW) { $PythonW = $venvPyW } else { $PythonW = (Get-Command pythonw.exe).Source }
}

$launcher = Join-Path $TradeDir "launch_trade_server.pyw"
if (-not (Test-Path $launcher)) {
  throw "Launcher not found: $launcher"
}

$action = New-ScheduledTaskAction -Execute $PythonW -Argument "`"$launcher`"" -WorkingDirectory $TradeDir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Days 0)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName "TradeStandaloneServer" -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
Write-Host "Registered TradeStandaloneServer (hidden, at logon) using $PythonW"
