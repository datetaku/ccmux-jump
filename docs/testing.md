# Testing

## Automated tests

From the repository root:

```sh
python3 -m unittest discover -s tests -v
```

These tests mock command execution; they do not connect to a tmux server or
activate terminal tabs. They cover client selection, session preservation,
opening a new tab, Windows Terminal focus verification and stale tab IDs, WezTerm pane lookup,
executable discovery, and list formatting. When PowerShell is on `PATH`, they also check the raw
WSL launcher arguments, including a Linux script path with spaces.

## WezTerm/WSL smoke test

Use disposable tmux sessions and agents you can safely leave idle. Run the same
ccmux setup used for normal work. Do not point tests at ongoing agent tasks.

1. Open two WezTerm tabs attached to different tmux sessions on the same server,
   called A and B. Start a ccmux-visible agent in B.
2. From A, open the popup. Confirm that searching works, the right-hand preview
   matches B, and both update after three seconds. Esc should close the popup.
   Check that waiting/working/idle status labels are red/peach/gray, including
   after a refresh. Colored code or diff output in B should retain its colors
   in the preview. The list and preview backgrounds should remain transparent.
3. Open it again and choose B. Check that WezTerm selects B's existing tab, and
   A's tab remains attached to A. Compare `tmux list-clients -F
   '#{client_tty}:#{session_id}'` before and after.
4. Create a third session C with a ccmux-visible agent and detach its client.
   Select C from A. A new tab should attach C, leaving A and B unchanged.
5. Return to A and select C again. It should reuse the new tab.
6. If a session has multiple tmux windows/panes, select an agent in a different
   window/pane and verify that it becomes active within the target session.
7. Confirm that explicit terminal titles have not changed. Close only the test
   agents/sessions/tabs created for this check.

To test only navigation without creating agents, use a known disposable tmux
pane ID and source **client tty** (from `tmux list-clients`):

```sh
python3 ccmux_jump.py --client-tty /dev/pts/EXAMPLE --jump %EXAMPLE
```

Replace both placeholders. The client tty is the terminal outside tmux, not
the value of `tty` in a tmux pane. This bypasses fzf and ccmux listing only.

## Windows Terminal/WSL integration trial

The trial opens ordinary WSL tabs A and B with the same title and leaves C detached on a private tmux server. It registers A's window handle and its unique Windows Terminal name with the real Windows helper. C must open in that window while the controller runs in a separate window. The trial uses the normal picker binding and real pane previews. Only the agent list is fixed. The test helper and tmux server are isolated from your running setup.

1. In **Windows PowerShell or PowerShell on Windows**, set the distribution, Linux username and absolute WSL checkout path. Copy the controller to a local file and run it under the current execution policy.

   ```powershell
   $distro = 'ArchLinux'
   $user = 'your-linux-user'
   $repo = '/home/your-linux-user/path/to/ccmux-jump'
   $src = "\\wsl.localhost\$distro" + $repo.Replace('/', '\') + '\tests\windows_terminal\trial.ps1'
   $local = Join-Path $env:TEMP ('ccmux-wt-{0}.ps1' -f [guid]::NewGuid())
   Copy-Item -LiteralPath $src -Destination $local -ErrorAction Stop
   & $local -Distro $distro -User $user -Repo $repo
   ```

2. Keep the newly opened window in front. The trial opens C, returns to A, reuses C and then sends the normal **Ctrl+B → e** binding to the private A client. After the real fzf list refreshes, the trial triggers its Enter binding to select B.
3. B should display `B - selected agent`. The launching PowerShell prints `PASS` and the WSL path to a receipt containing `prefix-e opened-C reused-C selected-B preserved-A`. You can then close the test window.
