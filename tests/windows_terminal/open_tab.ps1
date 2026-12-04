# Exercise the production open operation without opening a desktop window.
Add-Type -Namespace CcmuxJump -Name Desktop -MemberDefinition @'
public static int First = 16, Next = 16, Last = 16, Observed = 16;
public static System.IntPtr GetForegroundWindow() {
    Observed = First;
    First = Next;
    Next = Last;
    return (System.IntPtr)Observed;
}
'@
$script:windowHandle = [IntPtr]16
$script:targetWindowHandle = [IntPtr]16
$script:expected = 'A'
$Distro = 'ArchLinux'
$User = 'example-user'
$attach = @('wsl.exe', '--distribution', $Distro, '--user', $User, '--exec', '/usr/bin/tmux',
            '-S', '/tmp/a b;c', 'attach-session', '-t', '$2')
$request = @{ op = 'open'; attach = $attach }

function Get-Tabs {
    if ([CcmuxJump.Desktop]::Observed -ne 16) { throw 'Inspected tabs outside the source window.' }
    [pscustomobject]@{ Key = 'A'; Pattern = @{ Current = @{ IsSelected = !$script:launched } } }
    if ($script:launched) {
        [pscustomobject]@{ Key = 'C'; Pattern = @{ Current = @{ IsSelected = $true } } }
    }
}
function wt.exe { throw 'The helper invoked wt.exe through the PowerShell console.' }

$buildInfo = (Get-Command New-ProcessStartInfo).ScriptBlock
function New-ProcessStartInfo($fileName, [string[]]$arguments) {
    $info = & $buildInfo $fileName $arguments
    # The last-used window is the controller. The name and positive ID both address the source.
    $windows = @{ '0' = 32; 'ccmux test' = 16; '7' = 16 }
    if ($windows[$arguments[1]] -ne $script:windowHandle.ToInt64()) {
        throw "wt.exe would open C outside the source window (selector '$($arguments[1])')."
    }
    $selector = if ($TargetWindow -eq '7') { '7' } else { '"ccmux test"' }
    if ($info.FileName -ne 'wt.exe' -or $info.UseShellExecute -or !$info.CreateNoWindow -or
        $info.Arguments -cne ('-w ' + $selector + ' new-tab wsl.exe --distribution ArchLinux --user example-user --exec /usr/bin/tmux -S "/tmp/a b\;c" attach-session -t $2')) {
        throw 'Unexpected wt.exe launch options.'
    }
    $script:launched = $true
    # The last foreground check before launch sees A. The launcher then changes activation.
    [CcmuxJump.Desktop]::First = 16
    [CcmuxJump.Desktop]::Next = 32
    [CcmuxJump.Desktop]::Last = $script:afterLaunch
    & $buildInfo (Get-Process -Id $PID).Path @('-NoProfile', '-NonInteractive', '-Command', 'exit 0')
}

foreach ($case in @('ccmux test', 16), @('7', 16), @('ccmux test', 32)) {
    $TargetWindow, $afterLaunch = $case
    [CcmuxJump.Desktop]::First = 16
    [CcmuxJump.Desktop]::Next = 16
    [CcmuxJump.Desktop]::Last = 16
    $script:expected = 'A'
    $script:launched = $false
    if ($afterLaunch -eq 16) {
        (Invoke-TabCommand $request).tab
    } else {
        try { $null = Invoke-TabCommand $request }
        catch {
            if ($_.Exception.Message -notlike '*after requesting a new tab*' -or
                $_.Exception.Message -notlike '*0x20*' -or $script:expected -ne 'A') { throw }
            'refused other window'
        }
    }
}

[CcmuxJump.Desktop]::First = 16
[CcmuxJump.Desktop]::Next = 16
[CcmuxJump.Desktop]::Last = 16
$script:launched = $false
foreach ($case in @('', 0), @('ccmux test', 32)) {
    $TargetWindow = $case[0]
    $script:targetWindowHandle = [IntPtr]$case[1]
    try { $null = Invoke-TabCommand $request }
    catch {
        if ($script:launched -or $_.Exception.Message -notlike '*-TargetWindow*') { throw }
        'refused before launch'
        continue
    }
    throw 'Opened a tab without a matching source window registration.'
}
