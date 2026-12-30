<#
.SYNOPSIS
  Remove the TradeStandaloneServer logon task.
#>
Unregister-ScheduledTask -TaskName "TradeStandaloneServer" -Confirm:$false -ErrorAction SilentlyContinue
Write-Host "Removed TradeStandaloneServer task (if present)."
