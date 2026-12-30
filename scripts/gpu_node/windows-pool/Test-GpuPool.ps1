#requires -Version 7.4
# Offline tests. Neither wsl.exe nor Docker is started.
$ErrorActionPreference = 'Stop'
$companion = Join-Path $PSScriptRoot 'GpuPool.ps1'
. $companion -Distro Ubuntu-24.04
foreach ($operation in 'Check','Lend','Upgrade') {
    $blocked = $false
    try { [void](New-PoolProcessInfo $operation) } catch { $blocked = $true }
    if (!$blocked) { throw "Missing prerequisites allowed $operation" }
}
$invalid = $false
try { . $companion -Machine 'red;bad' } catch { $invalid = $true }
if (!$invalid) { throw 'Machine names must be validated.' }

$imageId = 'sha256:' + ('a' * 64)
. $companion -Distro Ubuntu-24.04 -ProbeImage $imageId -Machine sam-pc -Gpu 1 -Cpus 3 -Memory 6 -Accept 'sam,alex'
$info = New-PoolProcessInfo 'Lend'
if ($info.FileName -ne 'wsl.exe' -or $info.UseShellExecute) { throw 'Wrong launcher.' }
if (($info.ArgumentList[0..4] -join ' ') -ne '--distribution Ubuntu-24.04 --exec /bin/bash -c') {
    throw 'Unexpected WSL target.'
}
if (($info.ArgumentList[6..14] -join '|') -ne "gpu-pool|Lend|sam-pc|1|6|3|$imageId||sam,alex") {
    throw 'Lost a positional argument.'
}
if ($IsLinux) {
    $scratch = [System.IO.Directory]::CreateTempSubdirectory()
    try {
        $bin = Join-Path $scratch.FullName '.local/bin'
        [void][System.IO.Directory]::CreateDirectory($bin)
        $stub = Join-Path $bin 'gpu-pool'
        Set-Content -LiteralPath $stub -Value "#!/bin/sh`necho `"`$@`""
        & chmod 700 $stub
        foreach ($case in @{
            Machine='machine'; Pause='pause'; Pause30='pause --minutes 30'
            Login='login'; Drain='drain'; Resume='resume'; Unlend='unlend'
        }.GetEnumerator()) {
            $info = New-PoolProcessInfo $case.Key
            $info.FileName = (Get-Command bash).Source
            $info.Environment['HOME'] = $scratch.FullName
            for ($i = 0; $i -lt 4; $i++) { $info.ArgumentList.RemoveAt(0) }
            $info.RedirectStandardOutput = $true
            $proc = [System.Diagnostics.Process]::Start($info)
            $output = $proc.StandardOutput.ReadToEnd().Trim()
            $proc.WaitForExit()
            if ($proc.ExitCode -ne 0 -or $output -ne $case.Value) { throw "Unexpected dispatch for $($case.Key)" }
            $proc.Dispose()
        }
    } finally { $scratch.Delete($true) }
}
Write-Output 'Windows companion offline tests passed.'

$installer = Join-Path $PSScriptRoot 'Install-GpuPool.ps1'
$scratch = [System.IO.Directory]::CreateTempSubdirectory()
try {
    $destination = Join-Path $scratch.FullName 'GPU Pool'
    . $installer -Machine 'sam -LoadProfile' -ProbeImage $imageId
    $blocked = $false
    try { [void](Get-PoolShortcutArguments $destination) } catch { $blocked = $true }
    if (!$blocked) { throw 'Unexpected launcher argument accepted.' }
    . $installer -Machine 'sam-pc' -ProbeImage $imageId -Accept 'alex,sam'
    $arguments = Get-PoolShortcutArguments $destination
    if (!$arguments.Contains('-Accept alex,sam') -or !$arguments.Contains('GPU Pool')) {
        throw 'Lost shortcut settings.'
    }
    Install-PoolFiles $destination $false
    $launcher = Join-Path $destination 'GpuPool.ps1'
    . $launcher -AutoUpdate
    $info = New-PoolProcessInfo 'Machine'
    if ($info.ArgumentList[15] -ne '1') { throw 'Lost update opt-in.' }
    $other = Join-Path $destination 'notes'
    Set-Content -LiteralPath $other -Value 'keep'
    Install-PoolFiles $destination $true
    Install-PoolFiles $destination $true
    if ((Test-Path -LiteralPath $launcher) -or !(Test-Path -LiteralPath $other)) {
        throw 'Unexpected uninstall result.'
    }
} finally { $scratch.Delete($true) }
Write-Output 'Windows installer offline tests passed.'
