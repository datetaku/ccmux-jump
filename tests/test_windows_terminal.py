import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

import ccmux_jump as jump


class WindowsRequestTests(unittest.TestCase):
    def setUp(self):
        self.a_id = "24a63310-a036-4041-b6fd-262726a6bc79"
        self.b_id = "67921362-5e13-4307-a514-709daba0e74d"
        self.a = dict(pid=10, tty="/dev/pts/1", session="$1", activity=10)
        self.b = dict(pid=20, tty="/dev/pts/2", session="$2", activity=20)
        self.wez = dict(pid=30, tty="/dev/pts/3", session="$2", activity=999)
        self.env = {10: {"WT_SESSION": self.a_id}, 20: {"WT_SESSION": self.b_id.upper()},
                    30: {"TERM_PROGRAM": "WezTerm", "WT_SESSION": self.b_id}}
        for mocked in (
            patch.object(jump, "clients", return_value=[self.a, self.b, self.wez]),
            patch.object(jump, "client_environment", side_effect=lambda c: self.env[c["pid"]]),
            patch.dict(os.environ, TMUX="/tmp/probe/sock,42,1", WSL_DISTRO_NAME="ExampleLinux"),
        ):
            self.addCleanup(mocked.stop)
            mocked.start()

    def test_picker_hands_the_existing_windows_client_to_its_host(self):
        output = io.StringIO()
        with patch("sys.argv", ["ccmux-jump", "--client-tty", self.a["tty"], "--windows-terminal-request"]), \
             patch.object(jump, "picker", return_value="%42"), \
             patch.object(jump, "tmux", return_value="$2") as tmux, contextlib.redirect_stdout(output):
            self.assertEqual(jump.main(), 0)
        action = json.loads(output.getvalue())
        self.assertEqual(action, dict(source=self.a_id, target=self.b_id, pane="%42", session="$2"))
        tmux.assert_called_once_with("display-message", "-p", "-t", "%42", "#{session_id}")

    def test_source_wins_if_it_is_already_attached(self):
        self.b["session"] = "$1"
        with patch.object(jump, "tmux", return_value="$1"):
            self.assertEqual(jump.windows_terminal_request("%42", self.a["tty"])["target"], self.a_id)

    def test_detached_target_uses_same_user_distribution_and_socket(self):
        with patch.object(jump, "tmux", return_value="$3"), \
             patch.object(jump.shutil, "which", return_value="/usr/bin/tmux"):
            action = jump.windows_terminal_request("%42", self.a["tty"])
        self.assertIsNone(action["target"])
        self.assertEqual(action["attach"], [
            "wsl.exe", "--distribution", "ExampleLinux", "--user", jump.pwd.getpwuid(os.getuid()).pw_name,
            "--exec", "/usr/bin/tmux", "-S", "/tmp/probe/sock", "attach-session", "-t", "$3",
        ])

    def test_invalid_or_ambiguous_source_stops_before_any_tmux_action(self):
        for marker in ({}, {"WT_SESSION": "invalid"}, self.env[30]):
            self.env[self.a["pid"]] = marker
            with self.subTest(marker=marker), patch.object(jump, "tmux") as tmux:
                with self.assertRaises(RuntimeError):
                    jump.windows_terminal_request("%42", self.a["tty"])
                tmux.assert_not_called()

    def test_normal_picker_dispatches_by_the_source_client(self):
        with patch("sys.argv", ["ccmux-jump", "--client-tty", self.a["tty"]]), \
             patch.dict(os.environ, TERM_PROGRAM="WezTerm"), patch.object(jump, "picker", return_value="%42"), \
             patch.object(jump, "jump_windows") as windows, patch.object(jump, "wezterm") as wez:
            self.assertEqual(jump.main(), 0)
        windows.assert_called_once_with("%42", self.a, [self.a, self.b, self.wez])
        wez.assert_not_called()

    def test_same_windows_client_can_select_its_pane_without_the_helper(self):
        with patch.object(jump, "tmux", return_value="$1") as tmux, patch.object(jump, "socket") as sock:
            jump.jump_to("%42", self.a["tty"])
        self.assertEqual([call.args[0] for call in tmux.call_args_list],
                         ["display-message", "select-window", "select-pane"])
        sock.socket.assert_not_called()

    def test_duplicate_ids_are_not_used_to_activate_a_tab(self):
        self.env[20]["WT_SESSION"] = self.a_id
        with patch.object(jump, "tmux", return_value="$2"), patch.object(jump, "select_target_pane") as select:
            with self.assertRaisesRegex(RuntimeError, "ambiguous"):
                jump.jump_to("%42", self.a["tty"])
            select.assert_not_called()

    def test_request_requires_the_same_live_client_and_session(self):
        request = dict(source=self.a_id, target=self.b_id, session="$2", pane="%42")
        self.a["focused"] = True
        self.b["focused"] = False
        self.assertEqual(jump.windows_focus(request, self.a), (True, False, self.b_id))
        self.b["session"] = "$3"
        with self.assertRaises(RuntimeError):
            jump.windows_focus(request, self.a)

    def test_unknown_tab_or_changed_focus_never_selects_a_tmux_pane(self):
        req = dict(source=self.a_id, target=self.b_id, session="$2", pane="%42")
        actions = []
        def call(op, **data):
            actions.append((op, data))
            if op == "begin":
                return dict(active="A", tabs=["A", "D"], hint=None)
            return {}
        with patch.object(jump, "windows_focus", return_value=(True, False, self.b_id)), \
             patch.object(jump, "wait_until", side_effect=lambda probe, seconds: probe()), \
             patch.object(jump, "select_target_pane") as select:
            with self.assertRaisesRegex(RuntimeError, "foreground window"):
                jump.navigate_windows(req, self.a, call)
        self.assertIn(("select", {"tab": "D"}), actions)
        self.assertEqual(actions[-1], ("select", {"tab": "A"}))
        select.assert_not_called()

    def test_navigation_checks_a_stale_hint_and_selects_only_the_confirmed_pane(self):
        request = dict(source=self.a_id, target=self.b_id, session="$2", pane="%42")
        self.a["focused"], self.b["focused"] = True, False
        visited = []
        def call(op, **data):
            if op == "begin":
                return dict(active="source", tabs=["target", "other", "source"], hint="other")
            if op == "select":
                tab = data["tab"]
                visited.append(tab)
                self.a["focused"], self.b["focused"] = tab == "source", tab == "target"
            if op == "verify":
                self.assertEqual(data, dict(tab="target", target=self.b_id))
            return {}
        with patch.object(jump, "wait_until", side_effect=lambda probe, seconds: probe()), \
             patch.object(jump, "tmux", return_value="$2") as tmux:
            jump.navigate_windows(request, self.a, call)
        self.assertEqual(visited, ["other", "source", "target"])
        self.assertEqual([c.args[0] for c in tmux.call_args_list], ["display-message", "select-window", "select-pane"])

    def test_new_tab_must_attach_to_the_requested_session_before_selecting_a_pane(self):
        request = dict(source=self.a_id, target=None, session="$3", pane="%42", attach=["specific", "argv"])
        self.a["focused"], self.b["focused"] = True, False
        operations = []
        def call(op, **data):
            operations.append(op)
            if op == "begin":
                return dict(active="A", tabs=["A"], hint=None)
            if op == "open":
                self.assertEqual(data["attach"], request["attach"])
                self.b["session"] = "$3"
                self.a["focused"], self.b["focused"] = False, True
                return dict(tab="new")
            self.assertEqual(data, dict(tab="new", target=self.b_id))
            return {}
        with patch.object(jump, "tmux", return_value="$3"), patch.object(jump, "select_target_pane") as select:
            jump.navigate_windows(request, self.a, call)
        self.assertEqual(operations, ["begin", "open", "verify"])
        select.assert_called_once_with("%42")

    def test_pane_moved_during_ui_selection_restores_the_source(self):
        req = dict(source=self.a_id, target=self.b_id, session="$2", pane="%42")
        self.a["focused"], self.b["focused"] = True, False
        visited = []
        def call(op, **data):
            if op == "begin":
                return dict(active="A", tabs=["A", "B"], hint="B")
            if op == "select":
                visited.append(data["tab"])
                self.a["focused"], self.b["focused"] = data["tab"] == "A", data["tab"] == "B"
            return {}
        with patch.object(jump, "tmux", return_value="$9"), patch.object(jump, "select_target_pane") as select:
            with self.assertRaisesRegex(RuntimeError, "changed"):
                jump.navigate_windows(req, self.a, call)
        self.assertEqual(visited, ["B", "A"])
        select.assert_not_called()


class WindowsLauncherTests(unittest.TestCase):
    def run_helper(self, script):
        powershell = shutil.which("pwsh") or shutil.which("powershell")
        if powershell is None:
            self.skipTest("PowerShell is required")
        preamble = r"""
$ErrorActionPreference = 'Stop'
$ast = (Get-Command ./windows-terminal.ps1).ScriptBlock.Ast
foreach ($function in $ast.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst]
}, $false)) {
    . ([scriptblock]::Create($function.Extent.Text))
}
"""
        result = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", preamble + script],
                                cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def test_raw_wsl_command_line_keeps_options_bare_and_quotes_linux_paths(self):
        lines = self.run_helper(r"""
(Get-WslStartInfo 'ArchLinux' '' '.local/bin/ccmux-jump').Arguments
(Get-WslStartInfo 'ArchLinux' 'example-user' '/tmp/ccmux jump/"test"\').Arguments
""")
        expected = []
        for user, path in (("", ".local/bin/ccmux-jump"), ("example-user", '/tmp/ccmux jump/"test"\\')):
            args = ["--distribution", "ArchLinux"]
            if user:
                args += ["--user", user]
            args += ["--cd", "~", "--exec", "/usr/bin/env", "python3", path, "--windows-terminal-host"]
            expected.append(subprocess.list2cmdline(args))
        self.assertEqual(lines, expected)

    def test_temporary_absence_of_foreground_and_a_real_window_switch(self):
        lines = self.run_helper(r"""
Add-Type -Namespace CcmuxJump -Name Desktop -MemberDefinition @'
public static int First, Next;
public static System.IntPtr GetForegroundWindow() {
    int result = First;
    First = Next;
    return (System.IntPtr)result;
}
'@
$script:windowHandle = [IntPtr]16
[CcmuxJump.Desktop]::First = 0
[CcmuxJump.Desktop]::Next = 16
Assert-Foreground 'before select'
[CcmuxJump.Desktop]::First = 32
try { Assert-Foreground 'before select' } catch { $_.Exception.Message }

$script:expected = 'A'
$a = @{ Key = 'A'; Pattern = @{ Current = @{ IsSelected = $true } } }
$b = @{ Key = 'B'; Pattern = [pscustomobject]@{ Current = @{ IsSelected = $false } } }
$b.Pattern | Add-Member -MemberType ScriptMethod -Name Select -Value {
    $this.Current.IsSelected = $true
    [CcmuxJump.Desktop]::First = 32
}
function Get-Tabs { $a; $b }
$null = Invoke-TabCommand @{ op = 'select'; tab = 'B' }
if ($script:expected -ne 'B') { throw 'Did not confirm B after activation.' }
""")
        self.assertEqual(len(lines), 1)
        self.assertIn("before select", lines[0])
        self.assertIn("0x20", lines[0])

    def test_open_addresses_the_registered_window_and_confirms_the_new_tab_there(self):
        lines = self.run_helper(". ./tests/windows_terminal/open_tab.ps1")
        self.assertEqual(lines, ["C", "C", "refused other window", "refused before launch", "refused before launch"])

    def test_window_selectors_that_can_open_another_window_are_rejected(self):
        lines = self.run_helper(r"""
$bind = [scriptblock]::Create($ast.ParamBlock.Extent.Text + [Environment]::NewLine + '$TargetWindow')
foreach ($target in '0', '00', '+0', '-1', 'new', 'LAST', ' ', 'ccmux;new-tab') {
    try { & $bind -Distro ArchLinux -TargetWindow $target }
    catch {
        if ($_.FullyQualifiedErrorId -notlike 'ParameterArgumentValidationError*') { throw }
        'rejected'
    }
}
& $bind -Distro ArchLinux -TargetWindow 'ccmux work'
& $bind -Distro ArchLinux -TargetWindow '7'
""")
        self.assertEqual(lines, ["rejected"] * 8 + ["ccmux work", "7"])
