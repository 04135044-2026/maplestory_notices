param([string]$Root, [string]$Scenario)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../scripts/deploy-site.ps1') -Library
$script:calls = [System.Collections.Generic.List[string]]::new()
$script:head = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
$script:new = 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'
function Set-DeployTaskEnabled([bool]$Enabled) {
    $script:calls.Add("enabled:$Enabled")
    if ($Scenario -eq 'enablefail' -and $Enabled) { throw 'enable failed secret' }
}
function Stop-DeploySite($Root) {
    $script:calls.Add('stop')
    if ($Scenario -eq 'occupied') { throw 'Port remains occupied' }
}
function Assert($Condition, $Message) { if (-not $Condition) { throw $Message } }
function Invoke-DeployNative($Root, $Program, $Arguments) {
    $line = $Arguments -join ' '
    $script:calls.Add("$Program $line")
    if ($Program -eq 'git') {
        Assert ($Root -eq $TargetRoot -or $line -like 'clone *' -or $line -like 'rev-parse*') 'Development repository mutation'
        if ($line -like '*rev-parse*') {
            if ($line -like '*bbbb*') {
                if ($Scenario -eq 'missing') { throw 'missing' }
                return $script:new
            }
            return $script:head
        }
        if ($line -eq 'status --porcelain --untracked-files=all' -and $Scenario -eq 'dirty') { return ' M app.py' }
        if ($line -like 'checkout*') {
            Assert ($Scenario -eq 'prepare' -or $script:calls[-2] -eq 'stop') 'Checkout before stopping'
            Assert ($Scenario -eq 'prepare' -or $script:calls[-3] -eq 'enabled:False') 'Stop before disabling'
            if ($Scenario -eq 'checkout' -and $Arguments[-1] -eq $script:new) { throw 'checkout failed' } $script:head = $Arguments[-1] }
    }
    if ($Program -eq 'uv') {
        Assert ($line -eq 'sync --frozen --link-mode copy --extra retrieval --extra qa') 'Wrong extras'
        if ($script:head -eq $script:new -and $Scenario -in 'sync','rollback') { throw 'sync failed never-print-this' }
        if ($script:head -like 'aaaa*' -and $Scenario -eq 'rollback') { throw 'rollback failed' }
    }
    if ($Program -like '*python.exe') {
        Assert ($line -like '*import torch, langchain_huggingface, langchain_google_genai*') 'Missing import check'
        if ($Scenario -eq 'existingincomplete') { throw 'import failed never-print-this' }
        if ($script:head -eq $script:new -and $Scenario -eq 'imports') { throw 'imports failed' }
    }
}
function Assert-DeploySchema($Root, $Commit) {
    $script:calls.Add('schema')
    if ($Scenario -eq 'schema') { throw 'Alembic head differs; no migration performed.' }
}
function Get-DeployTaskRoot { return $TargetRoot }
function Restart-DeploySite($Root) { $script:calls.Add('restart'); Assert ($script:calls[-2] -eq 'enabled:True') 'Start before enable'; if ($Scenario -eq 'start' -and $script:head -eq $script:new) { throw 'start failed' } }
function Wait-DeployHealth {
    $script:calls.Add('health')
    if ($script:head -eq $script:new -and $Scenario -in 'health','rollback') { throw 'health failed' }
}
$TargetRoot = $Root
New-Item -ItemType Directory -Force (Join-Path $Root '.git') | Out-Null
New-Item -ItemType Directory -Force (Join-Path $Root '.venv/Scripts') | Out-Null
Set-Content (Join-Path $Root '.venv/Scripts/python.exe') 'fake'
$source = Join-Path (Split-Path $Root -Parent) 'separate-source'
New-Item -ItemType Directory $source | Out-Null
if ($Scenario -eq 'env') { Move-Item -LiteralPath (Join-Path $Root '.env') -Destination (Join-Path $Root 'saved-env') }
if ($Scenario -eq 'prepare') { $TargetRoot = Join-Path $Root 'new clone' }
Set-Content (Join-Path $Root '.git/maple-previous') 'previous-sentinel'
if ($Scenario -eq 'same') { $script:new = $script:head }
$failed = $false
$display = ''
try {
    $op = 'Deploy'
    if ($Scenario -in 'prepare','existing','existingincomplete') { $op = 'Prepare' }
    if ($Scenario -eq 'status') { $op = 'Status' }
    Invoke-SiteDeploy -Operation $op -SourceRoot $source -TargetRoot $TargetRoot -Revision $(if ($Scenario -in 'existing','existingincomplete') { $script:head } else { $script:new }) -WhatIf:($Scenario -eq 'whatif') | ForEach-Object { $display += $_ }
} catch { $failed = $true; $display += $_.Exception.Message }
if ($Scenario -in 'existing','existingincomplete') {
    Assert ($failed -eq ($Scenario -eq 'existingincomplete')) 'Existing environment validation incorrect'
    Assert (@($script:calls | Where-Object { $_ -like '*python.exe*' }).Count -eq 1) 'Existing environment imports not checked'
    Assert (-not ($script:calls -match 'checkout|restart|^uv|clone|enabled:|^stop$')) 'Existing Prepare mutated state'
    Assert ($script:head -like 'aaaa*') 'Existing HEAD changed'
    if ($failed) { Assert ($display -like '*incomplete*no overwrite*') 'Incomplete environment not explained' }
} elseif ($Scenario -in 'missing','dirty','env','schema') {
    Assert $failed 'Preflight accepted invalid state'
    Assert (-not ($script:calls -match 'checkout|restart|^uv')) 'Preflight changed running site'
} elseif ($Scenario -in 'sync','imports','health','rollback','checkout','start') {
    Assert $failed 'Failure reported success'
    Assert ($script:head -like 'aaaa*') 'Original commit not restored'
    if ($Scenario -eq 'rollback') { Assert ($display -like '*ROLLBACK FAILED*') 'Rollback failure hidden' }
    else { Assert ($script:calls -contains 'restart') 'Rollback did not restart' }
} elseif ($Scenario -in 'occupied','enablefail') {
    Assert $failed 'Failure swallowed'
    Assert ($script:calls[-1] -eq 'enabled:True') 'Enable restoration not attempted'
    if ($Scenario -eq 'occupied') { Assert (-not ($script:calls -match 'checkout')) 'Occupied port changed files' }
    else { Assert ($display -like '*restoration FAILED*') 'Enable failure hidden' }
} else {
    Assert (-not $failed) $display
    if ($Scenario -eq 'success') { Assert ($script:calls -contains 'health') 'Health not checked' }
    if ($Scenario -in 'existing','whatif','status') { Assert (-not ($script:calls -match 'checkout|restart|^uv|clone')) 'Read-only operation mutated state' }
}
Assert ($display -notlike '*never-print-this*') 'Secret leaked'
if ($Scenario -eq 'whatif') { Assert ($script:calls.Count -eq 0) 'WhatIf performed operations' }
Assert (-not ($script:calls -match 'push|worktree|reset')) 'Forbidden Git operation'
Assert (-not ($script:calls -match 'upgrade|downgrade')) 'Migration attempted'

if ($Scenario -in 'success','sync','imports','health','rollback','checkout','start','same') {
    Assert ($script:calls[-1] -eq 'enabled:True') 'Final task state not restored'
}
if ($Scenario -in 'sync','imports','health','checkout','start') {
    Assert ($display -like "*step $Scenario (exit *") 'Step or exit missing'
}
if ($Scenario -eq 'same') { Assert ((Get-Content (Join-Path $Root '.git/maple-previous')) -eq 'previous-sentinel') 'Previous overwritten' }
