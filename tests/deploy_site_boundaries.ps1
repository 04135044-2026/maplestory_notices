param([string]$Root, [string]$Scenario)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../scripts/deploy-site.ps1') -Library
function Assert($Condition, $Message) { if (-not $Condition) { throw $Message } }
New-Item -ItemType Directory -Path $Root | Out-Null
if ($Scenario -in 'lifecycle','portbusy','portrelease') {
    $script:task = [pscustomobject]@{ Enabled=$true; State=4; Stopped=0; Started=0 }
    $script:task | Add-Member ScriptMethod Stop { param($flags) $this.Stopped++; $this.State=3 }
    $script:task | Add-Member ScriptMethod Run { param($args) $this.Started++; $this.State=4 }
    function Get-DeployTask { return $script:task }
    $script:elapsed = 0
    $script:queries = 0
    function Get-Date { return ([datetime]'2026-01-01').AddMilliseconds($script:elapsed) }
    function Start-Sleep { param($Milliseconds) $script:elapsed += $Milliseconds }
    function Get-NetTCPConnection { param($LocalPort,$State,$ErrorAction)
        Assert ($LocalPort -eq 3221 -and $State -eq 'Listen') 'Incorrect port query'
        $script:queries++
        if ($Scenario -eq 'portrelease' -and $script:elapsed -lt 1600) { return @{OwningProcess=123} }
        if ($Scenario -eq 'portbusy') { return @{OwningProcess=123} }
    }
    Set-DeployTaskEnabled $false
    Assert (-not $script:task.Enabled) 'Disable failed'
    $failed = $false
    try { Stop-DeploySite $Root } catch { $failed = $true }
    Assert ($failed -eq ($Scenario -eq 'portbusy')) 'Port check failed'
    if ($Scenario -eq 'portrelease') { Assert ($script:elapsed -ge 1600 -and $script:elapsed -le 15000) 'Did not wait for release' }
    if ($Scenario -eq 'portbusy') { Assert ($script:elapsed -eq 15000 -and $script:queries -gt 1) 'Incorrect port timeout' }
    Assert ($script:task.Stopped -eq 1) 'Target task not stopped'
    Set-DeployTaskEnabled $true
    Assert $script:task.Enabled 'Enable failed'
    if (-not $failed) { Restart-DeploySite $Root; Assert ($script:task.Started -eq 1) 'Target not started' }
} elseif ($Scenario -eq 'native') {
    $failed = $false
    try { Invoke-DeployNative $Root 'cmd.exe' @('/c', 'echo never-print-this & exit /b 17') } catch {
        $failed = $true
        Assert ($_.Exception.Message -like '*17*') 'Exit code lost'
        Assert ($_.Exception.Message -notlike '*never-print-this*') 'Native output leaked'
    }
    Assert $failed 'Nonzero exit swallowed'
} elseif ($Scenario -like 'schema*') {
    function Invoke-DeployNative($Root, $Program, $Arguments) {
        if ($Arguments[1] -like '*ls-tree*') { return '["head-a"]' }
        if ($Scenario -eq 'schemaequal') { return '["head-a"]' }
        return '["head-b"]'
    }
    $failed = $false
    try { Assert-DeploySchema $Root ('a' * 40) } catch { $failed = $true }
    Assert ($failed -eq ($Scenario -eq 'schemadifferent')) 'Schema comparison incorrect'
} elseif ($Scenario -like 'http*') {
    $script:paths = @()
    function Invoke-WebRequest($Uri, [switch]$UseBasicParsing, $TimeoutSec) {
        $script:paths += $Uri
        if ($Scenario -eq 'httptimeout') { throw 'timeout never-print-this' }
        $code = 200
        if ($Scenario -eq 'httpstatus') { $code = 503 }
        return @{StatusCode=$code}
    }
    $failed = $false
    try { Wait-DeployHealth -TimeoutSeconds 0 } catch { $failed = $true }
    Assert ($failed -eq ($Scenario -ne 'httpok')) 'HTTP result incorrect'
    if (-not $failed) { Assert ($script:paths.Count -eq 4) 'Not all endpoints checked' }
} else {
    $source = Join-Path $Root 'dev'
    $target = Join-Path $Root 'site'
    New-Item -ItemType Directory -Path $source | Out-Null
    Invoke-DeployNative $source git @('init') | Out-Null
    Invoke-DeployNative $source git @('config','user.email','test@example.invalid')
    Invoke-DeployNative $source git @('config','user.name','Test')
    Set-Content (Join-Path $source '.gitignore') '.env'
    New-Item -ItemType Directory -Path (Join-Path $source 'migrations/versions') -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $source 'migrations/versions/one.py'), "# $([char]0x4e2d)$([char]0x6587)`nrevision: str = 'first'`ndown_revision = None", (New-Object Text.UTF8Encoding($false)))
    Set-Content (Join-Path $source 'migrations/versions/two.py') "revision = 'second'`ndown_revision = 'first'"
    Set-Content (Join-Path $source 'tracked.txt') 'first'
    Invoke-DeployNative $source git @('add','tracked.txt','.gitignore','migrations')
    Invoke-DeployNative $source git @('commit','-m','First') | Out-Null
    $first = Invoke-DeployNative $source git @('rev-parse','HEAD')
    Set-Content (Join-Path $source 'tracked.txt') 'second'
    Invoke-DeployNative $source git @('commit','-am','Second') | Out-Null
    $second = Invoke-DeployNative $source git @('rev-parse','HEAD')
    Set-Content (Join-Path $source 'tracked.txt') 'dirty development'
    $branch = Invoke-DeployNative $source git @('symbolic-ref','HEAD')
    $native = ${function:Invoke-DeployNative}
    function Invoke-DeployNative($Root, $Program, $Arguments) {
        if ($Program -eq 'git') { return & $native $Root $Program $Arguments }
        if ($Arguments[1] -like '*ls-tree*') {
            return & $native $Root (Join-Path $PSScriptRoot '../.venv/Scripts/python.exe') $Arguments
        }
        if ($Arguments[1] -like '*MigrationContext*') { return '["second"]' }
    }
    Assert-DeploySchema $source $first
    function Assert-DeploySchema {}
    function Get-DeployTaskRoot { return $target }
    function Set-DeployTaskEnabled([bool]$Enabled) {}
    function Stop-DeploySite($Root) {}
    function Restart-DeploySite {}
    $script:failHealth = $false
    function Wait-DeployHealth { if ($script:failHealth) { $script:failHealth = $false; throw 'failed' } }
    Invoke-SiteDeploy Prepare $source $target $first
    Set-Content (Join-Path $target '.env') 'SECRET=never-print-this'
    Invoke-SiteDeploy Deploy $source $target $second
    Assert ((& $native $target git @('rev-parse','HEAD')) -eq $second) 'Deployment failed'
    $script:failHealth = $true
    try { Invoke-SiteDeploy Deploy $source $target $first; throw 'Expected failure' } catch {
        Assert ($_.Exception.Message -like '*Deployment failed*') 'Wrong failure'
    }
    Assert ((& $native $target git @('rev-parse','HEAD')) -eq $second) 'Rollback failed'
    Assert ((& $native $source git @('rev-parse','HEAD')) -eq $second) 'Source HEAD changed'
    Assert ((& $native $source git @('symbolic-ref','HEAD')) -eq $branch) 'Source branch changed'
    Assert ((Get-Content (Join-Path $source 'tracked.txt')) -eq 'dirty development') 'Source file changed'
}
