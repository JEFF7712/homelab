#requires -Version 7.4
[CmdletBinding()]
param(
    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$')]
    [string]$Distro = 'Ubuntu',
    [ValidateSet('Desktop','Check','Login','Lend','Machine','Pause','Pause30','Drain','Resume','Upgrade','Unlend')]
    [string]$Action = 'Desktop',
    [ValidatePattern('^[a-z][a-z0-9-]{1,23}$')]
    [string]$Machine,
    [ValidateRange(0, 63)][int]$Gpu = 0,
    [ValidateRange(1, 4096)][int]$Memory = 4,
    [ValidateRange(1, 128)][int]$Cpus = 2,
    [ValidatePattern('^sha256:[0-9a-f]{64}$')][string]$ProbeImage,
    [ValidatePattern('^([01][0-9]|2[0-3]):[0-5][0-9]-([01][0-9]|2[0-3]):[0-5][0-9]$')]
    [string]$Hours,
    [ValidatePattern('^[a-z][a-z0-9-]{1,23}(,[a-z][a-z0-9-]{1,23})*$')]
    [string]$Accept,
    [switch]$AutoUpdate
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function New-PoolProcessInfo([string]$Operation) {
    if ($Operation -eq 'Lend' -and !$Machine) { throw 'Set -Machine before lending.' }
    if ($Operation -in 'Check','Lend','Upgrade' -and !$ProbeImage) {
        throw 'Set -ProbeImage to the full local image ID of a trusted CUDA image.'
    }
    $runner = (Get-Content -LiteralPath (Join-Path $PSScriptRoot 'worker.sh') -Raw).Replace("`r`n", "`n")
    $info = [System.Diagnostics.ProcessStartInfo]::new()
    $info.FileName = 'wsl.exe'
    $info.UseShellExecute = $false
    # Each setting stays one positional argument, including empty fields.
    foreach ($item in @('--distribution', $Distro, '--exec', '/bin/bash', '-c', $runner, 'gpu-pool',
            $Operation, $Machine, $Gpu, $Memory, $Cpus, $ProbeImage, $Hours, $Accept, [int]$AutoUpdate.IsPresent)) {
        $info.ArgumentList.Add([string]$item)
    }
    $info.RedirectStandardOutput = $Operation -eq 'Machine'
    return $info
}

function Start-PoolDesktop {
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.Application]::EnableVisualStyles()
    $window = [System.Windows.Forms.Form]::new()
    $window.Text = 'GPU pool / WSL 2'
    $window.AutoSize = $true
    $window.AutoSizeMode = 'GrowAndShrink'
    $window.FormBorderStyle = 'FixedDialog'
    $window.StartPosition = 'CenterScreen'
    $window.MaximizeBox = $false
    $panel = [System.Windows.Forms.FlowLayoutPanel]::new()
    $panel.AutoSize = $true
    $panel.WrapContents = $false
    $panel.FlowDirection = 'TopDown'
    $panel.Padding = [System.Windows.Forms.Padding]::new(16)
    $window.Controls.Add($panel)
    $heading = [System.Windows.Forms.Label]::new()
    $heading.AutoSize = $true
    $audience = if ($Accept) { $Accept } else { 'all trusted pool members' }
    $heading.Text = "$Distro / $Machine / GPU $Gpu / $Memory GiB / $Cpus CPUs`nLend to $audience`nUse the PowerShell console for prompts and details."
    $panel.Controls.Add($heading)
    $status = [System.Windows.Forms.Label]::new()
    $status.Width = 440
    $status.Height = 55
    $status.Text = 'Choose Check to test WSL or Status to inspect your helper.'
    $panel.Controls.Add($status)
    $buttons = [System.Windows.Forms.FlowLayoutPanel]::new()
    $buttons.Width = 450
    $buttons.Height = 176
    $panel.Controls.Add($buttons)
    $timer = [System.Windows.Forms.Timer]::new()
    $timer.Interval = 300
    $controls = @{}
    foreach ($item in ([ordered]@{
        Check = 'Check'; Login = 'Login'; Lend = 'Start lending'
        Machine = 'Status'; Pause = 'Pause'; Pause30 = 'Pause 30 min'
        Drain = 'Drain'; Resume = 'Resume'; Upgrade = 'Upgrade'
        Unlend = 'Uninstall'
    }).GetEnumerator()) {
        $button = [System.Windows.Forms.Button]::new()
        $button.Text = $item.Value
        $button.Tag = $item.Key
        $button.Width = 140
        $button.Height = 35
        $button.Add_Click({
            $op = $this.Tag
            if ($op -in 'Lend','Unlend','Upgrade') {
                $question = "Run $op in $Distro? This changes the Linux helper installation."
                if ([System.Windows.Forms.MessageBox]::Show($question, 'Confirm', 'YesNo') -ne 'Yes') { return }
            }
            try {
                $info = New-PoolProcessInfo $op
                $window.Tag = [System.Diagnostics.Process]::Start($info)
                $buttons.Enabled = $false
                $status.Text = "Running $op. Check your terminal for prompts."
                $timer.Start()
            } catch { $status.Text = $_.Exception.Message }
        })
        $buttons.Controls.Add($button)
        $controls[$item.Key] = $button
    }
    $timer.Add_Tick({
        $child = $window.Tag
        if (!$child.HasExited) { return }
        $timer.Stop()
        if ($child.ExitCode -ne 0) {
            $status.Text = "Command failed ($($child.ExitCode)). See the terminal."
        } elseif ($child.StartInfo.RedirectStandardOutput) {
            $status.Text = $child.StandardOutput.ReadToEnd().Trim()
        } else {
            $status.Text = 'Command completed. Choose Status to refresh.'
        }
        $child.Dispose()
        $window.Tag = $null
        $buttons.Enabled = $true
    })
    $window.Add_FormClosing({ if ($window.Tag) { $_.Cancel = $true } })
    $tray = [System.Windows.Forms.NotifyIcon]::new()
    $menu = [System.Windows.Forms.ContextMenuStrip]::new()
    $restore = {
        $window.Show()
        $window.WindowState = 'Normal'
        $window.Activate()
    }
    try {
        $tray.Icon = [System.Drawing.SystemIcons]::Application
        $tray.Text = "GPU pool / $Machine"
        $tray.ContextMenuStrip = $menu
        $tray.Add_DoubleClick($restore)
        $menu.Items.Add('Show controls').Add_Click($restore)
        foreach ($name in 'Machine','Pause','Pause30','Drain','Resume') {
            $entry = $menu.Items.Add($controls[$name].Text)
            $entry.Tag = $name
            $entry.Add_Click({
                $operation = $this.Tag
                & $restore
                if ($buttons.Enabled) { $controls[$operation].PerformClick() }
            })
        }
        $menu.Items.Add('Exit controls (leave helper running)').Add_Click({ $window.Close() })
        $tray.Visible = $true
        $window.Add_Resize({ if ($window.WindowState -eq 'Minimized') { $window.Hide() } })
        [System.Windows.Forms.Application]::Run($window)
    } finally {
        $tray.Visible = $false
        $tray.Dispose()
        $menu.Dispose()
        $timer.Dispose()
        $window.Dispose()
    }
}

if ($MyInvocation.InvocationName -eq '.') { return }
if (!$IsWindows) { throw 'Run on Windows with PowerShell 7.4+ and WSL 2.' }
if ($Action -eq 'Desktop') {
    Start-PoolDesktop
} else {
    $proc = [System.Diagnostics.Process]::Start((New-PoolProcessInfo $Action))
    if ($proc.StartInfo.RedirectStandardOutput) { Write-Output $proc.StandardOutput.ReadToEnd().Trim() }
    $proc.WaitForExit()
    $code = $proc.ExitCode
    $proc.Dispose()
    exit $code
}
