param(
    [Parameter(Mandatory)][string]$Distro,
    [Parameter(Mandatory)][string]$User,
    [Parameter(Mandatory)][string]$Repo
)
$ErrorActionPreference = 'Stop'
$runId = [guid]::NewGuid().ToString('N')
$label = "ccmux-test-$runId"
$driver = "$Repo/tests/windows_terminal/trial.py"
$bindings = @{}
$script:window = $null
$script:windowHandle = [IntPtr]::Zero

Add-Type -AssemblyName @('UIAutomationClient', 'UIAutomationTypes')
if (-not ('CcmuxIntegration.Window' -as [type])) {
    Add-Type -Namespace CcmuxIntegration -Name Window -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("user32.dll")]
public static extern System.IntPtr GetForegroundWindow();
'@
}
$tabCondition = [System.Windows.Automation.PropertyCondition]::new(
    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
    [System.Windows.Automation.ControlType]::TabItem)
$selection = [System.Windows.Automation.SelectionItemPattern]::Pattern

function Invoke-Trial {
    $json = & wsl.exe -d $Distro -u $User --exec /usr/bin/python3 -B $driver $runId @args
    if ($LASTEXITCODE -ne 0) { throw "WSL trial failed ($($args[0])). See the error above." }
    ($json -join [Environment]::NewLine) | ConvertFrom-Json
}

function Get-TestTabs($root) {
    $items = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $tabCondition)
    foreach ($item in $items) {
        if ($script:window -or $item.Current.Name -like "*$label*") {
            [pscustomobject]@{ Key = $item.GetRuntimeId() -join '.'; Pattern = $item.GetCurrentPattern($selection) }
        }
    }
}

function Get-BoundTab($id) {
    $found = @(Get-TestTabs $script:window | Where-Object { $_.Key -eq $bindings[$id] })
    if ($found.Count -ne 1) { throw 'Cannot identify the registered tab in the test window.' }
    $found[0]
}

function Open-TestTab($session, [string[]]$command) {
    $known = @($bindings.Values)
    & wt.exe -w $label new-tab --title $label --suppressApplicationTitle @command
    if (-not $?) { throw 'wt.exe could not open the test tab.' }
    $client = Invoke-Trial client $session
    if ($bindings.ContainsKey($client.id)) { throw 'The new client already has a registered tab.' }
    $timer = [Diagnostics.Stopwatch]::StartNew()
    do {
        $root = $script:window
        if (!$root) {
            $hwnd = [CcmuxIntegration.Window]::GetForegroundWindow()
            if ($hwnd -ne [IntPtr]::Zero) {
                $root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
            }
        }
        if ($root) {
            $tabs = @(Get-TestTabs $root)
            $new = @($tabs | Where-Object { $_.Key -notin $known })
            $present = @($tabs | ForEach-Object { $_.Key } | Sort-Object -Unique)
            if ($present.Count -eq $known.Count + 1 -and $new.Count -eq 1) {
                if (!$script:window) {
                    $script:window = $root
                    $script:windowHandle = $hwnd
                }
                $bindings[$client.id] = $new[0].Key
                return $client.id
            }
        }
        Start-Sleep -Milliseconds 150
    } while ($timer.Elapsed.TotalSeconds -lt 15)
    throw 'Could not pair exactly one new test tab with the new tmux client.'
}

function Select-BoundTab($id) {
    $tab = Get-BoundTab $id
    $tab.Pattern.Select()
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while (!$tab.Pattern.Current.IsSelected -and $timer.Elapsed.TotalSeconds -lt 2) {
        Start-Sleep -Milliseconds 50
    }
    if (!$tab.Pattern.Current.IsSelected) { throw 'Windows Terminal did not select the requested tab.' }
}

$fixture = Invoke-Trial prepare
$job = $null
$localHelper = Join-Path $env:TEMP ("ccmux-helper-$runId.ps1")
try {
    $sourceHelper = "\\wsl.localhost\$Distro" + $Repo.Replace('/', '\') + '\windows-terminal.ps1'
    Copy-Item -LiteralPath $sourceHelper -Destination $localHelper -ErrorAction Stop
    $a = Open-TestTab $fixture.A.session $fixture.A.attach
    $job = Start-Job -ScriptBlock {
        param($scriptPath, $distribution, $linuxUser, $entry, $targetWindow, $handle)
        & $scriptPath -Distro $distribution -User $linuxUser -JumpPath $entry -TargetWindow $targetWindow -TargetWindowHandle ([IntPtr]$handle)
    } -ArgumentList $localHelper, $Distro, $User, $fixture.entry, $label, $script:windowHandle.ToInt64()
    $null = Invoke-Trial ready
    $b = Open-TestTab $fixture.B.session $fixture.B.attach
    $source = Invoke-Trial client $fixture.A.session
    Select-BoundTab $a
    $null = Invoke-Trial jump $source.tty $fixture.C.pane
    $c = Invoke-Trial client $fixture.C.session
    $tabs = @(Get-TestTabs $script:window)
    $new = @($tabs | Where-Object { $_.Key -notin @($bindings.Values) })
    if ($tabs.Count -ne 3 -or $new.Count -ne 1 -or !$new[0].Pattern.Current.IsSelected) {
        throw 'The new tab was not selected in the original window.'
    }
    $bindings[$c.id] = $new[0].Key
    Select-BoundTab $a
    $null = Invoke-Trial jump $source.tty $fixture.C.pane
    if (!(Get-BoundTab $c.id).Pattern.Current.IsSelected) { throw 'The second jump did not reuse C.' }

    Select-BoundTab $a
    Write-Host 'Checking the normal tmux prefix, fzf refresh and Enter in A. Keep the test window in front.'
    $null = Invoke-Trial exercise-picker $source.tty $fixture.B.session $fixture.B.pane
    $after = Invoke-Trial client $fixture.A.session
    $tabs = @(Get-TestTabs $script:window)
    if ($after.id -ne $a -or $tabs.Count -ne 3 -or !(Get-BoundTab $b).Pattern.Current.IsSelected) {
        throw 'The normal picker did not preserve A and select the existing B tab.'
    }
    $receipt = Invoke-Trial finish PASS prefix-e opened-C reused-C selected-B preserved-A
    Write-Host "PASS  $receipt"
} catch {
    $message = $_.Exception.Message
    if ($job -and $job.State -eq 'Failed') { Receive-Job -Job $job -ErrorAction Continue }
    $receipt = Invoke-Trial finish FAIL $message
    Write-Host "FAIL  $receipt"
    throw $message
} finally {
    if ($job) { Stop-Job -Job $job; Remove-Job -Job $job }
    if (Test-Path -LiteralPath $localHelper) { Remove-Item -LiteralPath $localHelper }
}
