[CmdletBinding()]
param(
    [ValidateSet('Install', 'Remove', 'Status', 'Restart', 'Definition')]
    [string]$Action = 'Status',
    [switch]$Library
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function New-SiteTaskXml {
    param(
        [string]$Root,
        [string]$Sid,
        [DateTimeOffset]$FirstCheck = ([DateTimeOffset]::Now.AddMinutes(5))
    )
    $escapedRoot = [System.Security.SecurityElement]::Escape($Root)
    $escapedSid = [System.Security.SecurityElement]::Escape($Sid)
    $startBoundary = $FirstCheck.ToString('o')
    @"
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Maple website at current-user logon</Description></RegistrationInfo>
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled><Delay>PT30S</Delay><UserId>$escapedSid</UserId></LogonTrigger>
    <TimeTrigger>
      <Repetition><Interval>PT5M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
      <StartBoundary>$startBoundary</StartBoundary><Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals><Principal id="SiteUser"><UserId>$escapedSid</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate><StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand><Enabled>true</Enabled><Hidden>true</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle><WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>PT1M</Interval><Count>3</Count></RestartOnFailure>
  </Settings>
  <Actions Context="SiteUser"><Exec><Command>$escapedRoot\.venv\Scripts\pythonw.exe</Command><Arguments>&quot;$escapedRoot\scripts\start_site.py&quot;</Arguments><WorkingDirectory>$escapedRoot</WorkingDirectory></Exec></Actions>
</Task>
"@
}

function Connect-SiteTaskFolder {
    $service = New-Object -ComObject 'Schedule.Service'
    $service.Connect()
    return $service.GetFolder('\')
}

function Get-SiteTask {
    param($Folder, [string]$Name)
    try { return $Folder.GetTask($Name) }
    catch {
        # File-not-found means no task. Do not treat denied access as absence.
        $cause = $_.Exception
        while ($cause) {
            if ($cause.HResult -eq -2147024894) { return $null }
            $cause = $cause.InnerException
        }
        throw
    }
}

function Assert-SiteTaskOwner {
    param($Task, [string]$Sid)
    [xml]$definition = $Task.Xml
    $ns = New-Object System.Xml.XmlNamespaceManager($definition.NameTable)
    $ns.AddNamespace('t', 'http://schemas.microsoft.com/windows/2004/02/mit/task')
    $principal = $definition.SelectSingleNode('/t:Task/t:Principals/t:Principal/t:UserId', $ns)
    if (-not $principal -or $principal.InnerText -ne $Sid) {
        throw 'Task does not belong to the current user; no change made.'
    }
}

function Invoke-SiteTask {
    param([string]$Operation, [string]$Root, [string]$Sid)
    $name = 'MapleNotice-' + $Sid
    if ($Operation -eq 'Definition') {
        return New-SiteTaskXml -Root $Root -Sid $Sid
    }
    $folder = Connect-SiteTaskFolder
    $existing = Get-SiteTask -Folder $folder -Name $name
    if ($Operation -eq 'Install') {
        if ($existing) {
            Write-Output ('Existing task: ' + $name)
            Write-Output $existing.Xml
            throw 'Task already exists; inspect its settings. No task was overwritten.'
        }
        if (-not (Test-Path -LiteralPath (Join-Path $Root '.venv/Scripts/pythonw.exe')) -or
            -not (Test-Path -LiteralPath (Join-Path $Root 'scripts/start_site.py'))) {
            throw 'Project .venv Python or startup script is missing; no task was created.'
        }
        $xml = New-SiteTaskXml -Root $Root -Sid $Sid
        # TASK_CREATE=2 refuses concurrent replacements; InteractiveToken=3 needs no password.
        $null = $folder.RegisterTask($name, $xml, 2, $Sid, $null, 3, $null)
        Write-Output ('Installed ' + $name + '. No immediate start requested; first periodic trigger is in 5 minutes, and logon is also enabled.')
        return
    }
    if (-not $existing) {
        if ($Operation -eq 'Restart') { throw 'Task is not installed.' }
        Write-Output ('Not installed: ' + $name)
        return
    }
    Assert-SiteTaskOwner -Task $existing -Sid $Sid
    switch ($Operation) {
        'Status' {
            Write-Output ('Task: ' + $name + '; State: ' + $existing.State + '; LastTaskResult: ' + $existing.LastTaskResult)
            Write-Output $existing.Xml
        }
        'Remove' {
            $folder.DeleteTask($name, 0)
            Write-Output ('Removed schedule ' + $name + '. No files deleted; an active instance is not stopped.')
        }
        'Restart' {
            if ($existing.State -in 2, 4) { $existing.Stop(0) }
            $deadline = (Get-Date).AddSeconds(30)
            while ($existing.State -in 2, 4) {
                if ((Get-Date) -ge $deadline) { throw 'Task did not stop; no new instance was requested.' }
                Start-Sleep -Milliseconds 250
            }
            $null = $existing.Run($null)
            Write-Output ('Requested restart: ' + $name)
        }
    }
}

if (-not $Library) {
    $projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
    $currentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    Invoke-SiteTask -Operation $Action -Root $projectRoot -Sid $currentSid
}
