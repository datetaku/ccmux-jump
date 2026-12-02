"""WSL side of the disposable Windows Terminal integration trial."""
import json
import os
from pathlib import Path
import re
import shlex
import socket as net
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
import ccmux_jump as jump


def trial_address(root):
    return "\0" + root.name


def prepare(root, socket):
    root.mkdir(mode=0o700)
    title = {"A": "A - source. Testing the normal tmux picker. Keep this window in the foreground.",
             "B": "B - existing tab", "C": "C - initially detached"}
    pane_command = ["/bin/sh", "-c", 'printf "%s\\n" "$1"; exec sleep 600', "trial"]
    sessions = {}
    try:
        for name, message in title.items():
            output = jump.run("tmux", "-f", "/dev/null", "-S", str(socket), "new-session",
                              "-dP", "-F", "#{session_id} #{pane_id}", "-s", name, *pane_command, message)
            session, pane = output.split()
            sessions[name] = dict(session=session, pane=pane, attach=jump.attach_command(session))
        # B starts on a different window so the trial also exercises tmux pane selection.
        sessions["B"]["pane"] = jump.tmux("new-window", "-dP", "-F", "#{pane_id}", "-t", "B:",
                                          *pane_command, "B - selected agent")
        rows = [dict(project="Target " + name, agentType="trial", status="waiting" if name == "B" else "idle",
                     tmuxPane=info["pane"], summary=title[name]) for name, info in sessions.items()]
        data = root / "agents.json"
        data.write_text(json.dumps(rows))
        fixture = root / "ccmux"
        fixture.write_text('#!/bin/sh\n[ "$#" = 2 ] && [ "$1" = show ] && [ "$2" = --json ] || exit 2\n'
                           + "printf x >> " + shlex.quote(str(root / "list-calls")) + "\n"
                           + "exec /bin/cat " + shlex.quote(str(data)) + "\n")
        fixture.chmod(0o700)
        jump.tmux("set-option", "-g", "default-shell", "/bin/sh")
        jump.tmux("set-environment", "-g", "PATH", str(root) + os.pathsep + os.environ["PATH"])
        jump.tmux("set-option", "-s", "focus-events", "on")
        # Keep the trial's helper separate from the user's installed helper. Navigation uses the normal CLI.
        entry = root / "ccmux-jump"
        entry.write_text(f"import sys\nsys.path.insert(0, {str(REPO)!r})\nimport ccmux_jump as jump\n"
                         f"jump.windows_socket_name = lambda: {trial_address(root)!r}\nsys.exit(jump.main())\n")
        picker = shlex.join([sys.executable, "-B", str(entry)])
        jump.tmux("bind-key", "e", "run-shell", "-C",
                  f'display-popup -EE -w 90% -h 80% "{picker} --client-tty #{{client_tty}}"')
        sessions["entry"] = str(entry)
        return sessions
    except Exception:
        if socket.exists():
            jump.tmux("kill-server")
        raise


def state():
    return [dict(tty=c["tty"], session=c["session"], id=jump.windows_terminal_id(c))
            for c in jump.clients()]


def wait_client(session):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        found = [c for c in state() if c["session"] == session]
        if len(found) == 1 and found[0]["id"]:
            return found[0]
        if len(found) > 1:
            raise RuntimeError("More than one client attached during registration.")
        time.sleep(0.1)
    raise RuntimeError("No tmux client with a Windows Terminal ID attached to " + session)


def request(root, source, pane=None):
    found = [c for c in state() if c["id"] == source]
    if len(found) != 1:
        raise RuntimeError("Cannot identify one live source client.")
    tty = found[0]["tty"]
    command = [sys.executable, "-B", str(REPO / "ccmux_jump.py"), "--windows-terminal-request", "--client-tty", tty]
    if pane is not None:
        return json.loads(jump.run(*command, "--jump", jump.valid_pane(pane)))
    with tempfile.NamedTemporaryFile(dir=root) as result:
        shell = shlex.join(command) + " >" + shlex.quote(result.name)
        # This Windows-initiated invocation waits for the real interactive picker in A.
        subprocess.run(["tmux", "-S", jump.socket_path(), "display-popup", "-EE", "-c", tty,
                        "-w", "90%", "-h", "80%", shell], check=True, timeout=240)
        data = result.read()
    if not data.strip():
        raise RuntimeError("Picker closed without a selection.")
    return json.loads(data)


def commit(source, target, session, pane):
    live = state()
    def one_client(wt_id):
        matches = [c for c in live if c["id"] == wt_id]
        if len(matches) != 1:
            raise RuntimeError("A registered client disconnected or became ambiguous.")
        return matches[0]
    before = one_client(source)
    if one_client(target)["session"] != session:
        raise RuntimeError("The target client changed sessions.")
    if jump.tmux("display-message", "-p", "-t", jump.valid_pane(pane), "#{session_id}") != session:
        raise RuntimeError("The selected pane changed sessions.")
    jump.select_target_pane(pane)
    if before not in state() or jump.tmux("display-message", "-p", "-t", session + ":", "#{pane_id}") != pane:
        raise RuntimeError("The source attachment or selected pane did not match.")
    return True


def main():
    run_id, action, *args = sys.argv[1:]
    if not re.fullmatch("[0-9a-f]{32}", run_id):
        raise ValueError("Invalid trial ID.")
    root = Path("/tmp") / f"ccmux-jump-wt-{os.getuid()}-{run_id}"
    socket = root / "tmux.sock"
    os.environ["TMUX"] = f"{socket},0,0"
    if action == "prepare":
        return prepare(root, socket)
    if not root.is_dir() or root.is_symlink() or root.stat().st_uid != os.getuid():
        raise RuntimeError("No such private trial.")
    if action == "client":
        client = wait_client(*args)
        # Closing the test tabs also closes this private server.
        jump.tmux("set-option", "-s", "exit-unattached", "on")
        return client
    if action == "ready":
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            with net.socket(net.AF_UNIX) as check:
                if check.connect_ex(trial_address(root)) == 0:
                    return True
            time.sleep(0.1)
        raise RuntimeError("The Windows helper did not start.")
    if action == "jump":
        tty, pane = args
        subprocess.run([sys.executable, "-B", str(root / "ccmux-jump"), "--client-tty", tty,
                        "--jump", jump.valid_pane(pane)], check=True, timeout=30)
        return True
    if action == "exercise-picker":
        tty, session, pane = args
        count = root / "list-calls"
        initial = count.stat().st_size if count.exists() else 0
        # The binding can keep this sender waiting until the popup closes.
        keys = ["tmux", "-S", jump.socket_path(), "send-keys", "-K", "-c", tty]
        with subprocess.Popen([*keys, "C-b", "e"]) as opener:
            try:
                # The second listing comes from fzf's own refresh.
                if not jump.wait_until(lambda: count.exists() and count.stat().st_size >= initial + 2, 15):
                    raise RuntimeError("The normal tmux binding did not open and refresh the picker.")
                jump.run(*keys, "Enter")
                if opener.wait(timeout=20):
                    raise RuntimeError("The tmux binding exited with an error.")
            finally:
                if opener.poll() is None:
                    opener.terminate()
        if not jump.wait_until(lambda: jump.tmux("display-message", "-p", "-t", session + ":",
                                                "#{pane_id}") == pane, 20):
            raise RuntimeError("The picker did not select B's agent pane.")
        return True
    if action == "request":
        return request(root, *args)
    if action == "commit":
        return commit(*args)
    if action == "finish" and args[0] in ("PASS", "FAIL"):
        receipt = root / "result.txt"
        receipt.write_text(" ".join(args) + "\n")
        if args[0] == "FAIL" and socket.exists():
            jump.tmux("kill-server")
        return str(receipt)
    raise ValueError("Unknown trial operation.")


if __name__ == "__main__":
    try:
        print(json.dumps(main()))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Windows Terminal trial: {error}")
