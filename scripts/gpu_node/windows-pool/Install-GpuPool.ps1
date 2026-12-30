#requires -Version 7.4
[CmdletBinding()]
param(
    [string]$Distro = 'Ubuntu',
    [string]$Machine,
    [int]$Gpu = 0,
    [int]$Memory = 4,
    [int]$Cpus = 2,
    [string]$ProbeImage,
    [string]$Hours,
    [string]$Accept,
    [switch]$AutoUpdate,
    [switch]$Uninstall
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-PoolShortcutArguments([string]$Destination) {
    if (!$Machine -or !$ProbeImage) { throw 'Specify -Machine and -ProbeImage.' }
    $settings = @{
        Machine=$Machine; ProbeImage=$ProbeImage; Distro=$Distro
        Gpu=$Gpu; Memory=$Memory; Cpus=$Cpus
    }
    if ($Hours) { $settings.Hours = $Hours }
    if ($Accept) { $settings.Accept = $Accept }
    # Reuse the launcher's argument validators before building the shortcut.
    . (Join-Path $PSScriptRoot 'GpuPool.ps1') @settings
    $target = Join-Path $Destination 'GpuPool.ps1'
    $parts = @('-NoProfile', '-File', ('"' + $target + '"'))
    foreach ($key in ($settings.Keys | Sort-Object)) {
        $value = [string]$settings[$key]
        if ($value -match '\s') { throw 'Unexpected whitespace in setting.' }
        $parts += @("-$key", $value)
    }
    return ($parts -join ' ')
}

function Install-PoolFiles([string]$Destination, [bool]$Remove) {
    if (!$Remove) { [void][System.IO.Directory]::CreateDirectory($Destination) }
    foreach ($file in 'GpuPool.ps1','worker.sh') {
        $path = Join-Path $Destination $file
        if ($Remove) {
            if (Test-Path -LiteralPath $path -PathType Leaf) { Remove-Item -LiteralPath $path }
        } else {
            Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination $path -Force
        }
    }
}

if ($MyInvocation.InvocationName -eq '.') { return }
if (!$IsWindows) { throw 'Run on Windows using PowerShell 7.4+.' }
$directory = Join-Path $env:LOCALAPPDATA 'GpuPool'
$link = Join-Path ([Environment]::GetFolderPath('Programs')) 'GPU Pool (WSL).lnk'
if ($Uninstall) {
    Install-PoolFiles $directory $true
    if (Test-Path -LiteralPath $link -PathType Leaf) { Remove-Item -LiteralPath $link }
    Write-Output 'Removed the Windows controls. Any Linux helper remains installed.'
    return
}
$command = Get-PoolShortcutArguments $directory
if ($AutoUpdate) { $command += ' -AutoUpdate' }
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($link)
$shortcut.TargetPath = Join-Path $PSHOME 'pwsh.exe'
$shortcut.Arguments = $command
$shortcut.WorkingDirectory = $directory
Install-PoolFiles $directory $false
$shortcut.Save()
Write-Output 'Open GPU Pool (WSL) from Start. Run Check before lending.'
