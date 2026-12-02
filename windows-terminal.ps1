param(
    [Parameter(Mandatory)][string]$Distro,
    [string]$User,
    [string]$JumpPath = '.local/bin/ccmux-jump'
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName @('UIAutomationClient', 'UIAutomationTypes')
if (-not ('CcmuxJump.Desktop' -as [type])) {
    Add-Type -Namespace CcmuxJump -Name Desktop -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("user32.dll")]
public static extern System.IntPtr GetForegroundWindow();
'@
}
$tabCondition = [System.Windows.Automation.PropertyCondition]::new(
    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
    [System.Windows.Automation.ControlType]::TabItem)
$selection = [System.Windows.Automation.SelectionItemPattern]::Pattern
$bindings = @{}
$window = $null
$windowHandle = [IntPtr]::Zero
$expected = $null

function Assert-Foreground {
    if ([CcmuxJump.Desktop]::GetForegroundWindow() -ne $script:windowHandle) {
        throw 'The foreground window changed. Reopen the picker in the source tab.'
    }
}

function Get-Tabs {
    Assert-Foreground
    $items = $script:window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $tabCondition)
    foreach ($item in $items) {
        [pscustomobject]@{ Key = $item.GetRuntimeId() -join '.'; Pattern = $item.GetCurrentPattern($selection) }
    }
}

function Get-Active($tabs) {
    $active = @($tabs | Where-Object { $_.Pattern.Current.IsSelected })
    if ($active.Count -ne 1) { throw 'Cannot identify a single selected tab in Windows Terminal.' }
    $active[0].Key
}

function Invoke-TabCommand($request) {
    if ($request.op -eq 'begin') {
        $handle = [CcmuxJump.Desktop]::GetForegroundWindow()
        if ($handle -eq [IntPtr]::Zero) { throw 'No foreground Windows Terminal window.' }
        $root = [System.Windows.Automation.AutomationElement]::FromHandle($handle)
        $processName = (Get-Process -Id $root.Current.ProcessId).ProcessName
        if ($processName -notin @('WindowsTerminal', 'WindowsTerminalPreview')) {
            throw 'Open the picker in the foreground Windows Terminal window.'
        }
        if ($handle -ne $script:windowHandle) { $bindings.Clear() }
        $script:windowHandle = $handle
        $script:window = $root
        $tabs = @(Get-Tabs)
        $script:expected = Get-Active $tabs
        $keys = @($tabs | ForEach-Object { $_.Key })
        foreach ($id in @($bindings.Keys)) {
            if ($bindings[$id] -notin $keys) { $bindings.Remove($id) }
        }
        $hint = if ($request.target) { $bindings[$request.target] }
        return @{ active = $script:expected; tabs = $keys; hint = $hint }
    }

    $tabs = @(Get-Tabs)
    if ((Get-Active $tabs) -ne $script:expected) { throw 'The selected tab changed during the jump.' }
    switch ($request.op) {
        'select' {
            $tab = @($tabs | Where-Object { $_.Key -eq $request.tab })
            if ($tab.Count -ne 1) { throw 'The requested tab no longer exists.' }
            if ($request.tab -ne $script:expected) {
                $tab[0].Pattern.Select()
                $timer = [Diagnostics.Stopwatch]::StartNew()
                while (!$tab[0].Pattern.Current.IsSelected -and $timer.Elapsed.TotalSeconds -lt 2) {
                    Start-Sleep -Milliseconds 35
                }
                Assert-Foreground
                if (!$tab[0].Pattern.Current.IsSelected) { throw 'Windows Terminal did not select the tab.' }
                $script:expected = $request.tab
            }
            return @{}
        }
        'verify' {
            if ($request.tab -ne $script:expected) { throw 'The destination has lost focus.' }
            $bindings[$request.target] = $request.tab
            return @{}
        }
        'open' {
            $argv = @($request.attach)
            if ($argv.Count -ne 12 -or $argv[0] -ne 'wsl.exe' -or $argv[1] -ne '--distribution' -or
                $argv[2] -ne $Distro -or $argv[3] -ne '--user' -or ($User -and $argv[4] -ne $User) -or
                $argv[5] -ne '--exec' -or $argv[6] -notmatch '^/(?:.*/)?tmux$' -or $argv[7] -ne '-S' -or
                $argv[8] -notmatch '^/' -or $argv[9] -ne 'attach-session' -or $argv[10] -ne '-t' -or
                $argv[11] -notmatch '^\$[0-9]+$') { throw 'Invalid WSL tmux attachment request.' }
            $old = @($tabs | ForEach-Object { $_.Key })
            # wt reserves semicolons as command delimiters even inside a command argument.
            $wslArgs = @($argv[1..11] | ForEach-Object { $_.Replace(';', '\;') })
            Assert-Foreground
            & wt.exe -w 0 new-tab wsl.exe @wslArgs | Out-Null
            if ($LASTEXITCODE -ne 0) { throw 'wt.exe could not open a new tab.' }
            $timer = [Diagnostics.Stopwatch]::StartNew()
            do {
                $now = @(Get-Tabs)
                $added = @($now | Where-Object { $_.Key -notin $old })
                if ($now.Count -eq $old.Count + 1 -and $added.Count -eq 1 -and $added[0].Pattern.Current.IsSelected) {
                    $script:expected = $added[0].Key
                    return @{ tab = $script:expected }
                }
                Start-Sleep -Milliseconds 75
            } while ($timer.Elapsed.TotalSeconds -lt 5)
            throw 'Could not confirm the new tab in the source window.'
        }
        default { throw 'Unknown Windows Terminal operation.' }
    }
}

function Get-WslCommandLine {
    param([string]$Distro, [string]$User, [string]$JumpPath)
    $arguments = @('--distribution', $Distro)
    if ($User) { $arguments += @('--user', $User) }
    $arguments += @('--cd', '~', '--exec', '/usr/bin/env', 'python3', $JumpPath, '--windows-terminal-host')

    # wsl.exe compares its switches against the raw command line. Quote only arguments that need it.
    ($arguments | ForEach-Object {
        if ($_.Length -gt 0 -and $_ -notmatch '[\s"]') { $_ }
        else { '"' + (($_ -replace '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1') + '"' }
    }) -join ' '
}

# Windows PowerShell 5.1 has ProcessStartInfo.Arguments but no ArgumentList.
$info = [Diagnostics.ProcessStartInfo]::new()
$info.FileName = 'wsl.exe'
$info.Arguments = Get-WslCommandLine $Distro $User $JumpPath
$info.UseShellExecute = $false
$info.CreateNoWindow = $true
$info.RedirectStandardInput = $true
$info.RedirectStandardOutput = $true
$info.RedirectStandardError = $true
$utf8 = [Text.UTF8Encoding]::new($false)
$info.StandardOutputEncoding = $utf8
$info.StandardErrorEncoding = $utf8
$bridge = [Diagnostics.Process]::Start($info)
$stderr = $bridge.StandardError.ReadToEndAsync()
$writer = [IO.StreamWriter]::new($bridge.StandardInput.BaseStream, $utf8)
$writer.AutoFlush = $true
try {
    Write-Host "Starting the ccmux-jump helper for $Distro. Leave this PowerShell open while using the tmux picker."
    while ($null -ne ($line = $bridge.StandardOutput.ReadLine())) {
        try { $reply = Invoke-TabCommand ($line | ConvertFrom-Json) }
        catch { $reply = @{ error = $_.Exception.Message } }
        $writer.WriteLine((ConvertTo-Json -InputObject $reply -Compress -Depth 4))
    }
    $bridge.WaitForExit()
    if ($bridge.ExitCode -ne 0) {
        throw ("The WSL helper exited with code {0}. {1}" -f $bridge.ExitCode, $stderr.Result.Trim()).TrimEnd()
    }
} finally {
    $writer.Close()
    $bridge.Dispose()
}
