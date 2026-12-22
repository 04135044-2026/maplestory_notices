[CmdletBinding(SupportsShouldProcess=$true)]
param(
    [ValidateSet('Prepare','Deploy','Status')][string]$Action = 'Status',
    [string]$Commit,
    [string]$SourceRoot,
    [string]$TargetRoot = (Join-Path $env:USERPROFILE 'maple-site'),
    [switch]$Library
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$script:DeployExit = 'n/a'
if (-not $SourceRoot) { $SourceRoot = Split-Path $PSScriptRoot -Parent }

function Invoke-DeployNative($Root, $Program, $Arguments) {
    Push-Location -LiteralPath $Root
    $code = $null
    try {
        $ErrorActionPreference = 'Continue'
        $result = & $Program @Arguments 2>&1
        $code = $LASTEXITCODE
        $script:DeployExit = $code
        $ErrorActionPreference = 'Stop'
        if ($code -ne 0) { throw 'Native failure' }
        return $result | ForEach-Object { "$_" }
    } catch { throw "Native invocation failed (exit $code); output withheld." }
    finally { $ErrorActionPreference = 'Stop'; Pop-Location }
}
function Get-DeployTaskRoot {
    $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $service = New-Object -ComObject 'Schedule.Service'
    $service.Connect()
    [xml]$xml = $service.GetFolder('\').GetTask(('MapleNotice-' + $sid)).Xml
    return [string]$xml.Task.Actions.Exec.WorkingDirectory
}
function Get-DeployTask {
    . (Join-Path $PSScriptRoot 'site-task.ps1') -Library
    $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $task = Get-SiteTask (Connect-SiteTaskFolder) ('MapleNotice-' + $sid)
    if (-not $task) { throw 'Target task is missing.' }
    Assert-SiteTaskOwner $task $sid
    return $task
}
function Set-DeployTaskEnabled([bool]$Enabled) {
    $task = Get-DeployTask
    $task.Enabled = $Enabled
    if ($task.Enabled -ne $Enabled) { throw 'Task enable state did not change.' }
}
function Stop-DeploySite($Root) {
    $task = Get-DeployTask
    $task.Stop(0)
    $deadline = (Get-Date).AddSeconds(30)
    while ($task.State -in 2,4) {
        if ((Get-Date) -ge $deadline) { throw 'Target task did not stop.' }
        Start-Sleep -Milliseconds 250
    }
    $deadline = (Get-Date).AddSeconds(15)
    while (Get-NetTCPConnection -LocalPort 3221 -State Listen -ErrorAction SilentlyContinue) {
        if ((Get-Date) -ge $deadline) {
            throw 'Port 3221 remains occupied after 15 seconds; no process was forcibly terminated.'
        }
        Start-Sleep -Milliseconds 250
    }
}
function Restart-DeploySite($Root) {
    $task = Get-DeployTask
    $null = $task.Run($null)
}
function Wait-DeployHealth([int]$TimeoutSeconds = 360) {
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $timeoutMessage = 'HTTP readiness timed out; four endpoints must return 200.'
    # Reserve each request timeout within the shared budget.
    do {
        if (((Get-Date).AddSeconds(3)) -gt $deadline) { throw $timeoutMessage }
        $ready = $false
        try {
            $response = Invoke-WebRequest -Uri 'http://127.0.0.1:3221/api/health' -UseBasicParsing -TimeoutSec 3
            $ready = $response.StatusCode -eq 200
        } catch {}
        if ($ready) { break }
        if (((Get-Date).AddMilliseconds(500)) -gt $deadline) { throw $timeoutMessage }
        Start-Sleep -Milliseconds 500
    } while ($true)
    foreach ($path in '/','/qa','/calendar') {
        $remaining = [int][Math]::Floor(($deadline - (Get-Date)).TotalSeconds)
        if ($remaining -le 0) { throw $timeoutMessage }
        # Synchronous single attempts; do not retry timed-out warm-ups.
        try {
            $null = Invoke-WebRequest -Uri ('http://127.0.0.1:3221' + $path) -UseBasicParsing -TimeoutSec ([Math]::Min(60, $remaining))
        } catch {}
    }
    do {
        $ok = $true
        foreach ($path in '/api/health','/','/qa','/calendar') {
            if (((Get-Date).AddSeconds(3)) -gt $deadline) { throw $timeoutMessage }
            try {
                $response = Invoke-WebRequest -Uri ('http://127.0.0.1:3221' + $path) -UseBasicParsing -TimeoutSec 3
                if ($response.StatusCode -ne 200) { $ok = $false }
            } catch { $ok = $false }
        }
        if ($ok) { return }
        if ((Get-Date) -ge $deadline) { throw $timeoutMessage }
        if (((Get-Date).AddMilliseconds(500)) -gt $deadline) { throw $timeoutMessage }
        Start-Sleep -Milliseconds 500
    } while ($true)
}
function Assert-DeploySchema($Root, $Commit) {
    $code = @'
import ast,json,subprocess,sys
commit=sys.argv[1]
def git(*args):
    return subprocess.check_output(['git',*args],stderr=subprocess.DEVNULL,text=True,encoding='utf-8')
revisions=set(); parents=set()
for path in git('ls-tree','-r','--name-only',commit,'migrations/versions').splitlines():
    if not path.endswith('.py'): continue
    tree=ast.parse(git('show',commit+':'+path))
    for node in tree.body:
        names=[t.id for t in node.targets if isinstance(t,ast.Name)] if isinstance(node,ast.Assign) else [node.target.id] if isinstance(node,ast.AnnAssign) and isinstance(node.target,ast.Name) else []
        for name in names:
            if name not in ('revision','down_revision'): continue
            value=ast.literal_eval(node.value)
            if name=='revision': revisions.add(value)
            elif value: parents.update([value] if isinstance(value,str) else value)
print(json.dumps(sorted(revisions-parents)))
'@
    $python = Join-Path $Root '.venv/Scripts/python.exe'
    $expected = (Invoke-DeployNative $Root $python @('-c',$code,$Commit) | Out-String).Trim()
    $currentCode = @'
import json
from alembic.runtime.migration import MigrationContext
from app.config import Settings,postgres_url
from app.db import create_database
s=Settings(); db=create_database(postgres_url(s.maple_py_database_url,'maple_py'))
try:
    with db.engine.connect() as c:
        print(json.dumps(sorted(MigrationContext.configure(c).get_current_heads())))
finally: db.close()
'@
    $actual = (Invoke-DeployNative $Root $python @('-c',$currentCode) | Out-String).Trim()
    if (-not $expected -or $expected -eq '[]' -or $expected -ne $actual) {
        throw 'Alembic head differs from database; no migration performed.'
    }
}
function Sync-DeployEnvironment($Root) {
    $script:DeployExit = 'n/a'
    $script:DeployStep = 'sync'
    Invoke-DeployNative $Root uv @('sync','--frozen','--link-mode','copy','--extra','retrieval','--extra','qa') | Out-Null
    Assert-DeployImports $Root
}
function Assert-DeployImports($Root) {
    $script:DeployExit = 'n/a'
    $script:DeployStep = 'imports'
    Invoke-DeployNative $Root (Join-Path $Root '.venv/Scripts/python.exe') @('-c','import torch, langchain_huggingface, langchain_google_genai') | Out-Null
}
function Invoke-SiteDeploy {
    [CmdletBinding(SupportsShouldProcess=$true)]
    param([string]$Operation, [string]$SourceRoot, [string]$TargetRoot, [string]$Revision)
    $SourceRoot = [IO.Path]::GetFullPath($SourceRoot).TrimEnd('\')
    $TargetRoot = [IO.Path]::GetFullPath($TargetRoot).TrimEnd('\')
    if ($SourceRoot -eq $TargetRoot -or $SourceRoot.StartsWith($TargetRoot + '\',[StringComparison]::OrdinalIgnoreCase) -or $TargetRoot.StartsWith($SourceRoot + '\',[StringComparison]::OrdinalIgnoreCase)) { throw 'Source and target must be separate directories.' }
    if (-not $PSCmdlet.ShouldProcess($TargetRoot, "$Operation approved commit $Revision (sync, restart and readiness check for Deploy)")) { return }
    $state = Join-Path $TargetRoot '.git/maple-previous'
    if ($Operation -eq 'Status') {
        $head = Invoke-DeployNative $TargetRoot git @('rev-parse','HEAD')
        $previous = if (Test-Path -LiteralPath $state) { Get-Content -LiteralPath $state } else { '(none)' }
        return "Current: $head; Previous: $previous; Task root: $(Get-DeployTaskRoot)"
    }
    if ($Revision -notmatch '^[0-9a-fA-F]{40}$') { throw 'An approved full 40-character commit SHA is required.' }
    if ($Operation -eq 'Prepare' -and -not (Test-Path -LiteralPath $TargetRoot)) {
        Invoke-DeployNative $SourceRoot git @('rev-parse','--verify',($Revision + '^{commit}')) | Out-Null
        Invoke-DeployNative $SourceRoot git @('clone','--no-hardlinks','--no-checkout','--',$SourceRoot,$TargetRoot) | Out-Null
        Invoke-DeployNative $TargetRoot git @('checkout','--detach',$Revision) | Out-Null
        Sync-DeployEnvironment $TargetRoot
        return 'Prepared. Copy the approved .env separately before deployment.'
    }
    if (-not (Test-Path -LiteralPath (Join-Path $TargetRoot '.git') -PathType Container)) { throw 'Target must be an independent clone.' }
    if (Invoke-DeployNative $TargetRoot git @('status','--porcelain','--untracked-files=all')) { throw 'Target has uncommitted files; no change made.' }
    $old = Invoke-DeployNative $TargetRoot git @('rev-parse','HEAD')
    if ($Operation -eq 'Prepare') {
        Invoke-DeployNative $TargetRoot git @('rev-parse','--verify',($Revision + '^{commit}')) | Out-Null
        if ($old -ne $Revision -or -not (Test-Path -LiteralPath (Join-Path $TargetRoot '.venv/Scripts/python.exe'))) { throw 'Existing target does not match prepared revision/environment; no overwrite.' }
        try { Assert-DeployImports $TargetRoot }
        catch { throw 'Existing target environment is incomplete; import check failed; no overwrite. Diagnostic output withheld.' }
        return 'Existing target verified; no changes.'
    }
    if (-not (Test-Path -LiteralPath (Join-Path $TargetRoot '.env') -PathType Leaf)) { throw 'Target .env missing; no change made.' }
    if ((Get-DeployTaskRoot) -ne $TargetRoot) { throw 'Scheduled task points elsewhere; no change made.' }
    Invoke-DeployNative $TargetRoot git @('fetch','--no-tags','--',$SourceRoot,$Revision) | Out-Null
    Invoke-DeployNative $TargetRoot git @('rev-parse','--verify',($Revision + '^{commit}')) | Out-Null
    Assert-DeploySchema $TargetRoot $Revision
    $script:DeployExit = 'n/a'
    $script:DeployStep = 'disable'
    try {
        Set-DeployTaskEnabled $false
        $script:DeployExit = 'n/a'
        $script:DeployStep = 'stop'
        Stop-DeploySite $TargetRoot
        $script:DeployExit = 'n/a'
        $script:DeployStep = 'checkout'
        Invoke-DeployNative $TargetRoot git @('checkout','--detach',$Revision) | Out-Null
        Sync-DeployEnvironment $TargetRoot
        $script:DeployExit = 'n/a'
        $script:DeployStep = 'enable'
        Set-DeployTaskEnabled $true
        $script:DeployExit = 'n/a'
        $script:DeployStep = 'start'
        Restart-DeploySite $TargetRoot
        $script:DeployExit = 'n/a'
        $script:DeployStep = 'health'
        Wait-DeployHealth
        if ($old -ne $Revision) { Set-Content -LiteralPath $state -Value $old -Encoding ASCII }
        return "Deployed: $Revision"
    } catch {
        $failedStep = $script:DeployStep
        $failedCode = $script:DeployExit
        try {
            $script:DeployExit = 'n/a'
            $script:DeployStep = 'disable'
            Set-DeployTaskEnabled $false
            $script:DeployExit = 'n/a'
            $script:DeployStep = 'stop'
            Stop-DeploySite $TargetRoot
            $script:DeployExit = 'n/a'
            $script:DeployStep = 'checkout'
            Invoke-DeployNative $TargetRoot git @('checkout','--detach',$old) | Out-Null
            Sync-DeployEnvironment $TargetRoot
            $script:DeployExit = 'n/a'
            $script:DeployStep = 'enable'
            Set-DeployTaskEnabled $true
            $script:DeployExit = 'n/a'
            $script:DeployStep = 'start'
            Restart-DeploySite $TargetRoot
            $script:DeployExit = 'n/a'
            $script:DeployStep = 'health'
            Wait-DeployHealth
        } catch {
            $rollbackStep = $script:DeployStep
            $rollbackCode = $script:DeployExit
            $current = '(unavailable)'
            try { $current = Invoke-DeployNative $TargetRoot git @('rev-parse','HEAD') } catch {}
            throw "ROLLBACK FAILED at step $rollbackStep (exit $rollbackCode); deployment step $failedStep (exit $failedCode). Current commit: $current; original: $old. Diagnostic output withheld."
        }
        throw "Deployment failed at step $failedStep (exit $failedCode); restored $old and readiness passed. Diagnostic output withheld."
    } finally {
        try { Set-DeployTaskEnabled $true }
        catch { throw "Task enable restoration FAILED at step $script:DeployStep; inspect task manually. Diagnostic output withheld." }
    }
}
if (-not $Library) {
    try { Invoke-SiteDeploy -Operation $Action -SourceRoot $SourceRoot -TargetRoot $TargetRoot -Revision $Commit -WhatIf:$WhatIfPreference }
    catch { Write-Error $_.Exception.Message; exit 1 }
}
