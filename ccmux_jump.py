#!/usr/bin/env python3
"""ccmux + fzf picker that focuses a WezTerm or Windows Terminal tab from WSL."""

import argparse
import json
import os
from pathlib import Path
import pwd
import re
import select
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import time
import uuid

def wezterm_executable():
    override = os.environ.get("CCMUX_JUMP_WEZTERM")
    if override:
        return override
    executable = shutil.which("wezterm.exe")
    if executable:
        return executable
    for candidate in ("/mnt/c/Program Files/WezTerm/wezterm.exe", "/mnt/c/WezTerm/wezterm.exe"):
        if Path(candidate).is_file():
            return candidate
    raise RuntimeError("Windows wezterm.exe not found. Set CCMUX_JUMP_WEZTERM to its WSL path.")


def run(*args):
    result = subprocess.run(args, text=True, capture_output=True, timeout=15)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"{args[0]}: exit {result.returncode}")
    return result.stdout.strip()


def socket_path():
    ambient = os.environ.get("TMUX", "")
    if not ambient:
        raise RuntimeError("Run ccmux-jump inside tmux.")
    return ambient.rsplit(",", 2)[0]


def tmux(*args):
    return run("tmux", "-S", socket_path(), *args)


def clients():
    lines = tmux("list-clients", "-F", "#{client_pid}|#{client_tty}|#{session_id}|#{client_activity}|#{client_flags}")
    result = []
    for line in lines.splitlines():
        pid, tty, session, activity, flags = line.split("|")
        result.append(dict(pid=int(pid), tty=tty, session=session, activity=int(activity),
                           focused="focused" in flags.split(",")))
    return result


def client_environment(client):
    # The CLIENT's environment identifies the outer terminal. The tmux server's
    # shared environment and an agent pane's WEZTERM_PANE may be stale or absent.
    try:
        entries = Path(f"/proc/{client['pid']}/environ").read_bytes().split(b"\0")
        return dict(entry.decode(errors="replace").split("=", 1) for entry in entries if b"=" in entry)
    except OSError:
        return {}


def is_wezterm(client):
    return client_environment(client).get("TERM_PROGRAM") == "WezTerm"


def windows_terminal_id(client):
    env = client_environment(client)
    if env.get("TERM_PROGRAM") == "WezTerm":
        return None
    try:
        session = uuid.UUID(env.get("WT_SESSION", ""))
    except ValueError:
        return None
    return str(session) if session.int else None


def valid_pane(pane):
    if not re.fullmatch(r"%[0-9]+", pane):
        raise RuntimeError("Invalid tmux pane ID.")
    return pane


def wezterm(*args):
    return run(wezterm_executable(), "cli", *args)


def locate(client):
    """Read the Windows launcher's pane ID through this client's WSL interop."""
    interop = client_environment(client).get("WSL_INTEROP")
    if not interop:
        raise RuntimeError("The target tmux client has no WSL_INTEROP socket.")
    # WEZTERM_PANE is absent on the Linux side here, but retained by the Windows
    # launcher. Use each client's interop socket, not the tmux server's socket.
    cmd = shutil.which("cmd.exe") or "/mnt/c/Windows/System32/cmd.exe"
    result = subprocess.run([
        cmd, "/d", "/c", "echo", "%WEZTERM_PANE%",
    ], env=dict(os.environ, WSL_INTEROP=interop), cwd=str(Path(cmd).parent), capture_output=True, timeout=15)
    pane_id = result.stdout.strip()
    if result.returncode or not pane_id.isdigit():
        raise RuntimeError("Could not read the target Windows WEZTERM_PANE.")
    panes = json.loads(wezterm("list", "--format", "json"))
    found = next((p for p in panes if p["pane_id"] == int(pane_id)), None)
    if found is None:
        raise RuntimeError("The target WezTerm pane no longer exists.")
    return found


def preferred_client(attached, session, source_tty, supports):
    candidates = (c for c in attached if c["session"] == session and supports(c))
    return max(candidates, key=lambda c: (c["tty"] == source_tty, c["activity"]), default=None)


def attach_command(session):
    distro = os.environ.get("WSL_DISTRO_NAME")
    if not distro:
        raise RuntimeError("WSL_DISTRO_NAME is required to open a new tab.")
    executable = shutil.which("tmux")
    if not executable:
        raise RuntimeError("tmux was not found in PATH.")
    return ["wsl.exe", "--distribution", distro, "--user", pwd.getpwuid(os.getuid()).pw_name,
            "--exec", executable, "-S", socket_path(), "attach-session", "-t", session]


def windows_terminal_request(pane, source_tty, attached=None):
    """Resolve a pick for the Windows-side host, before changing either terminal."""
    valid_pane(pane)
    if attached is None:
        attached = clients()
    ids = {c["tty"]: windows_terminal_id(c) for c in attached}
    if not ids.get(source_tty):
        raise RuntimeError("Cannot identify the source Windows Terminal client.")
    session = tmux("display-message", "-p", "-t", pane, "#{session_id}")
    target = preferred_client(attached, session, source_tty, lambda c: ids[c["tty"]])
    for identity in (ids[source_tty], ids[target["tty"]] if target else None):
        if identity and list(ids.values()).count(identity) > 1:
            raise RuntimeError("The Windows Terminal client ID is ambiguous.")
    request = dict(source=ids[source_tty], target=ids[target["tty"]] if target else None,
                   session=session, pane=pane)
    if target is None:
        request["attach"] = attach_command(session)
    return request


def select_target_pane(pane):
    tmux("select-window", "-t", pane)
    tmux("select-pane", "-t", pane)


def windows_socket_name():
    # Linux abstract sockets disappear when the Windows helper exits. Scope to this WSL root and user.
    return f"\0ccmux-jump.wt.{os.stat('/').st_dev}.{os.getuid()}"


def same_socket_user(channel):
    cred = channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", cred)[1] == os.getuid()


def windows_terminal_host():
    """Relay one picker at a time over the pipes opened by Windows PowerShell."""
    with socket.socket(socket.AF_UNIX) as listener:
        try:
            listener.bind(windows_socket_name())
        except OSError as error:
            raise RuntimeError(f"Cannot start a second Windows Terminal helper: {error}") from error
        listener.listen()
        while True:
            # Also stop if Windows closes its pipe while no picker is open.
            ready, _, _ = select.select([listener, sys.stdin.buffer], [], [])
            if sys.stdin.buffer in ready:
                return
            peer, _ = listener.accept()
            with peer, peer.makefile("rb") as requests:
                if not same_socket_user(peer):
                    continue
                try:
                    for line in requests:
                        sys.stdout.buffer.write(line)
                        sys.stdout.buffer.flush()
                        reply = sys.stdin.buffer.readline()
                        if not reply:
                            return
                        peer.sendall(reply)
                except (ConnectionResetError, BrokenPipeError):
                    continue


def windows_focus(request, source):
    """Read live focus and attachment, including a newly attached destination."""
    live = [(c, windows_terminal_id(c)) for c in clients()]
    origins = [c for c, identity in live if identity == request["source"]]
    if (len(origins) != 1 or origins[0]["pid"] != source["pid"] or
            origins[0]["tty"] != source["tty"] or origins[0]["session"] != source["session"]):
        raise RuntimeError("The source Windows Terminal client changed.")
    target = request["target"]
    matches = [(c, identity) for c, identity in live if identity and
               (identity == target if target else c["session"] == request["session"])]
    if len(matches) > 1 or (target and not matches):
        raise RuntimeError("The target Windows Terminal client disconnected or became ambiguous.")
    if not matches:
        return origins[0]["focused"], False, None
    client, identity = matches[0]
    if client["session"] != request["session"]:
        raise RuntimeError("The target Windows Terminal client changed tmux sessions.")
    return origins[0]["focused"], client["focused"], identity


def wait_until(probe, seconds):
    deadline = time.monotonic() + seconds
    while True:
        result = probe()
        if result or time.monotonic() >= deadline:
            return result
        time.sleep(0.04)


def navigate_windows(request, source, call):
    def source_focused():
        return windows_focus(request, source)[0]

    def target_focused():
        origin, destination, identity = windows_focus(request, source)
        return identity if destination and not origin else None

    def source_only():
        origin, destination, _ = windows_focus(request, source)
        return origin and not destination

    window = call("begin", target=request["target"])
    origin = window["active"]
    src_focus, dst_focus, target = windows_focus(request, source)
    if not src_focus:
        raise RuntimeError("The source Windows Terminal tab no longer has focus.")
    try:
        if target:
            request["target"] = target
            # A cached runtime ID is only a hint. Confirm each choice against the actual tmux client.
            order = dict.fromkeys([window["hint"], *window["tabs"]])
            for tab in order:
                if not tab or tab == origin or tab not in window["tabs"]:
                    continue
                call("select", tab=tab)
                if wait_until(target_focused, 0.45):
                    if not dst_focus:
                        break
                    # tmux initially marks newly attached clients focused. Prove a real transition.
                    call("select", tab=origin)
                    if wait_until(source_only, 0.45):
                        call("select", tab=tab)
                        if wait_until(target_focused, 1.5):
                            break
                call("select", tab=origin)
                if not wait_until(source_focused, 1.5):
                    raise RuntimeError("The source tab stopped reporting tmux focus.")
                dst_focus = windows_focus(request, source)[1]
            else:
                raise RuntimeError("Could not find the attached target in the foreground window. "
                                   "Use one Windows Terminal pane per tab and reattach after enabling focus-events.")
        else:
            tab = call("open", attach=request["attach"])["tab"]
            target = wait_until(target_focused, 12)
            if not target:
                raise RuntimeError("The new tab did not attach to the target session and report focus.")
            request["target"] = target
        call("verify", tab=tab, target=target)
        if (target_focused() != target or
                tmux("display-message", "-p", "-t", request["pane"], "#{session_id}") != request["session"]):
            raise RuntimeError("The selected pane or terminal client changed before the jump.")
        select_target_pane(request["pane"])
    except (OSError, ValueError, RuntimeError, KeyboardInterrupt):
        # Windows only restores our selection if it is still in the same foreground window.
        try:
            call("select", tab=origin)
        except (OSError, ValueError, RuntimeError):
            pass
        raise


def jump_windows(pane, source, attached):
    request = windows_terminal_request(pane, source["tty"], attached)
    if request["source"] == request["target"]:
        select_target_pane(pane)
        return
    if tmux("show-options", "-sv", "focus-events") != "on":
        raise RuntimeError("Set 'set -s focus-events on' in tmux and reattach the Windows Terminal clients.")
    with socket.socket(socket.AF_UNIX) as channel:
        channel.settimeout(20)
        try:
            channel.connect(windows_socket_name())
        except (FileNotFoundError, ConnectionRefusedError) as error:
            raise RuntimeError("Start windows-terminal.ps1 in Windows PowerShell for this WSL user.") from error
        if not same_socket_user(channel):
            raise RuntimeError("The Windows Terminal helper belongs to another WSL user.")
        with channel.makefile("rwb") as pipe:
            def call(op, **args):
                pipe.write(json.dumps(dict(op=op, **args)).encode() + b"\n")
                pipe.flush()
                line = pipe.readline()
                if not line:
                    raise RuntimeError("The Windows Terminal helper closed.")
                reply = json.loads(line)
                if "error" in reply:
                    raise RuntimeError(reply["error"])
                return reply
            navigate_windows(request, source, call)


def jump_to(pane, source_tty):
    valid_pane(pane)
    attached = clients()
    source = next((c for c in attached if c["tty"] == source_tty), None)
    if source is None:
        raise RuntimeError("The source tmux client was not found. Reopen the popup.")
    if not is_wezterm(source):
        if windows_terminal_id(source):
            return jump_windows(pane, source, attached)
        raise RuntimeError("Cannot identify WezTerm or Windows Terminal for the source tmux client.")
    # The tmux server may have inherited another tab's old interop socket.
    interop = client_environment(source).get("WSL_INTEROP")
    if interop:
        os.environ["WSL_INTEROP"] = interop

    session = tmux("display-message", "-p", "-t", pane, "#{session_id}")
    target = preferred_client(attached, session, source_tty, is_wezterm)
    terminal = locate(target or source)
    if target:
        action = ["activate-pane", "--pane-id", str(terminal["pane_id"])]
    else:
        action = ["spawn", "--window-id", str(terminal["window_id"]), "--domain-name", "local", "--",
                  *attach_command(session)]

    # Select only within the TARGET session. Never switch/detach any client.
    select_target_pane(pane)
    wezterm(*action)


def clean(value):
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(value or ""))


def rows():
    sessions = json.loads(run("ccmux", "show", "--json"))
    priority = {"waiting": 0, "working": 1, "idle": 2}
    labels = {"waiting": "Waiting", "working": "Working", "idle": "Idle"}
    attention = {"permission": "Approval", "question": "Question", "plan": "Review plan"}
    # Match ccmux's default status colors: red, peach, and muted gray.
    colors = {"waiting": "38;2;243;139;168", "working": "38;2;250;179;135", "idle": "38;2;108;112;134"}
    sessions.sort(key=lambda s: (priority.get(s.get("status"), 3), s.get("project", "")))
    result = []
    for s in sessions:
        pane = s.get("tmuxPane") or ""
        if not re.fullmatch(r"%[0-9]+", pane):
            continue
        status = labels.get(s.get("status"), clean(s.get("status")) or "Unknown")
        if s.get("status") == "waiting":
            status = attention.get(s.get("attentionType"), status)
        status = f"\x1b[{colors.get(s.get('status'), '39')}m[{status}]\x1b[0m"
        branch = f" ({clean(s['gitBranch'])})" if s.get("gitBranch") else ""
        label = (f"{status} {clean(s.get('agentType'))} | {clean(s.get('project'))}{branch}"
                 f" | {clean(s.get('summary') or s.get('paneTitle'))} | {clean(s.get('cwd'))}")
        result.append(f"{pane}\t{label}")
    return "\n".join(result)


def picker():
    command = shlex.join([sys.executable, str(Path(__file__).resolve())])
    env = dict(os.environ, FZF_DEFAULT_OPTS="", FZF_DEFAULT_OPTS_FILE="")
    result = subprocess.run([
        "fzf", "--ansi", "--delimiter", "\t", "--with-nth", "2..", "--no-multi", "--no-sort",
        "--color", "bg:-1,bg+:-1,preview-bg:-1,gutter:-1",
        "--layout=reverse", "--border", "--track", "--id-nth", "1", "--prompt", "Agents> ",
        "--header", "Enter: jump to tab  Esc: close  Ctrl-J/K: select  Ctrl-R: refresh (auto: 3s)",
        "--bind", f"every(3),ctrl-r:reload-sync({command} --list)",
        "--bind", "load:refresh-preview",
        "--preview", f"{command} --preview {{1}}",
        "--preview-window", "right:55%:wrap",
    ], input=rows(), stdout=subprocess.PIPE, text=True, env=env)
    if result.returncode in (1, 130):
        return None
    if result.returncode:
        raise RuntimeError(f"fzf: exit {result.returncode}")
    return result.stdout.split("\t", 1)[0].strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client-tty", help="tmux #{client_tty} of the client opening the popup")
    parser.add_argument("--windows-terminal-request", action="store_true",
                        help="print a JSON jump request for the Windows Terminal integration trial")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--windows-terminal-host", action="store_true", help="serve the Windows PowerShell helper")
    mode.add_argument("--list", action="store_true", help="print rows for the picker")
    mode.add_argument("--preview", metavar="PANE", help="print a tmux pane's visible output and recent history")
    mode.add_argument("--jump", metavar="PANE", help="jump to a tmux pane's terminal tab")
    args = parser.parse_args()
    try:
        if args.windows_terminal_host:
            windows_terminal_host()
        elif args.list:
            print(rows())
        elif args.preview:
            print(tmux("capture-pane", "-p", "-e", "-t", valid_pane(args.preview), "-S", "-100"))
        else:
            if not args.client_tty:
                raise RuntimeError("Open the configured tmux popup, or pass --client-tty.")
            pane = args.jump or picker()
            if pane:
                if args.windows_terminal_request:
                    print(json.dumps(windows_terminal_request(pane, args.client_tty)))
                else:
                    jump_to(pane, args.client_tty)
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"ccmux-jump: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
