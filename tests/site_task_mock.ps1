param([string]$FixtureRoot, [string]$XmlOutput)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../scripts/site-task.ps1') -Library

function Assert-True($Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

$sid = 'S-1-5-21-111-222-333-1001'
$script:operations = [System.Collections.Generic.List[object]]::new()
$script:exists = $false
$script:denyRead = $false
$firstCheck = [DateTimeOffset]::Parse('2030-01-02T03:04:05+08:00')
$xml = New-SiteTaskXml -Root $FixtureRoot -Sid $sid -FirstCheck $firstCheck
$xml | Set-Content -LiteralPath $XmlOutput -Encoding UTF8
$script:fakeTask = [pscustomobject]@{ Xml = $xml; State = 3; LastTaskResult = 0 }
$script:fakeTask | Add-Member ScriptMethod Stop {
    param($Flags)
    $script:operations.Add('stop')
    $this.State = 3
}
$script:fakeTask | Add-Member ScriptMethod Run {
    param($Parameters)
    $script:operations.Add('run')
}
$script:fakeFolder = [pscustomobject]@{}
$script:fakeFolder | Add-Member ScriptMethod GetTask {
    param($Name)
    if ($script:denyRead) { throw [System.UnauthorizedAccessException]::new('Denied') }
    if (-not $script:exists) { throw [System.Runtime.InteropServices.COMException]::new('Missing', -2147024894) }
    return $script:fakeTask
}
$script:fakeFolder | Add-Member ScriptMethod RegisterTask {
    param($Name, $Xml, $Flags, $User, $Password, $Logon, $Security)
    $script:operations.Add([pscustomobject]@{ Name=$Name; Flags=$Flags; User=$User; Password=$Password; Logon=$Logon; Xml=$Xml })
}
$script:fakeFolder | Add-Member ScriptMethod DeleteTask {
    param($Name, $Flags)
    $script:operations.Add('delete-task-only')
}
# Every scheduler interaction below is in-memory; never create a COM service.
function Connect-SiteTaskFolder { return $script:fakeFolder }

$null = Invoke-SiteTask -Operation Definition -Root $FixtureRoot -Sid $sid
Assert-True ($script:operations.Count -eq 0) 'Definition changed the scheduler'
$beforeInstall = [DateTimeOffset]::Now
$null = Invoke-SiteTask -Operation Install -Root $FixtureRoot -Sid $sid
$afterInstall = [DateTimeOffset]::Now
Assert-True ($script:operations.Count -eq 1) 'Install must only register, not start'
$call = $script:operations[0]
Assert-True ($call.Name -eq ('MapleNotice-' + $sid)) 'Wrong current-user task name'
Assert-True ($call.Flags -eq 2) 'Registration must be create-only, never overwrite'
Assert-True ($call.User -eq $sid -and $null -eq $call.Password -and $call.Logon -eq 3) 'Unexpected credentials or privilege'
[xml]$installedXml = $call.Xml
$periodicStart = [DateTimeOffset]::Parse($installedXml.Task.Triggers.TimeTrigger.StartBoundary)
Assert-True ($periodicStart -ge $beforeInstall.AddMinutes(5) -and $periodicStart -le $afterInstall.AddMinutes(5)) 'First periodic trigger is not five minutes after install'
Assert-True ($installedXml.Task.Triggers.TimeTrigger.Repetition.Interval -eq 'PT5M') 'Registered definition lost the recovery trigger'

$script:operations.Clear()
$script:exists = $true
$script:display = ''
$failed = $false
try {
    Invoke-SiteTask -Operation Install -Root $FixtureRoot -Sid $sid | ForEach-Object { $script:display += $_ }
} catch { $failed = $true }
Assert-True ($failed -and $script:operations.Count -eq 0) 'Existing task was changed'
Assert-True ($script:display.Contains($xml)) 'Existing settings were not displayed'

$null = Invoke-SiteTask -Operation Remove -Root $FixtureRoot -Sid $sid
Assert-True ($script:operations.Count -eq 1 -and $script:operations[0] -eq 'delete-task-only') 'Remove stopped a process or changed files'
Assert-True (Test-Path -LiteralPath (Join-Path $FixtureRoot 'scripts/start_site.py')) 'Remove deleted a file'
$script:operations.Clear()
$script:fakeTask.State = 4
$null = Invoke-SiteTask -Operation Restart -Root $FixtureRoot -Sid $sid
Assert-True (($script:operations -join ',') -eq 'stop,run') 'Restart must stop before starting'
$script:operations.Clear()
$null = Invoke-SiteTask -Operation Restart -Root $FixtureRoot -Sid $sid
Assert-True (($script:operations -join ',') -eq 'run') 'Stopped task could not be started'
$script:operations.Clear()
$null = Invoke-SiteTask -Operation Status -Root $FixtureRoot -Sid $sid
Assert-True ($script:operations.Count -eq 0) 'Status changed the task'

$script:fakeTask.Xml = $xml.Replace($sid, 'S-1-5-21-999-1001')
$failed = $false
try { $null = Invoke-SiteTask -Operation Remove -Root $FixtureRoot -Sid $sid } catch { $failed = $true }
Assert-True ($failed -and $script:operations.Count -eq 0) 'Modified another user task'
$script:exists = $false
$null = Invoke-SiteTask -Operation Remove -Root $FixtureRoot -Sid $sid
Assert-True ($script:operations.Count -eq 0) 'Missing-task removal changed state'
$script:denyRead = $true
$failed = $false
try { $null = Invoke-SiteTask -Operation Install -Root $FixtureRoot -Sid $sid } catch { $failed = $true }
Assert-True ($failed -and $script:operations.Count -eq 0) 'Access denied was treated as an absent task'
$script:denyRead = $false
$failed = $false
try { $null = Invoke-SiteTask -Operation Install -Root (Join-Path $FixtureRoot 'missing') -Sid $sid } catch { $failed = $true }
Assert-True ($failed -and $script:operations.Count -eq 0) 'Missing interpreter still registered a task'
Write-Output 'PASS: XML, create-only install, duplicate display, owner guard, remove, status, restart; no real scheduler calls.'
