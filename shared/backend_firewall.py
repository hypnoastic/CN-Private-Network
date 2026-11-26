"""Temporarily restrict a backend port through a dedicated macOS PF anchor."""
import re

from env_loader import ROOT
from render_config import write_atomic

ANCHOR = "com.apple/cn-course-backend"
PF = ["sudo", "/sbin/pfctl"]


def state_path(role):
    directory = "mac3_backend_a" if role == 3 else "mac4_backend_b_client"
    return ROOT / directory / "runtime/pf-reference.txt"


def rules_for(interface, destination, port, edge):
    if not re.fullmatch(r"[a-z]+[0-9]+", interface):
        raise ValueError(f"Unexpected LAN interface: {interface!r}")
    return (f"block drop in quick on {interface} inet proto tcp "
            f"from ! {edge} to {destination} port {port}\n")


def restore(role, command):
    state = state_path(role)
    if not state.exists():
        return
    token = state.read_text().strip()
    if not token.isdecimal():
        raise ValueError(f"Invalid PF reference in {state}; check sudo pfctl -s References")
    command([*PF, "-a", ANCHOR, "-F", "rules"])
    command([*PF, "-a", ANCHOR, "-sr"])
    result = command([*PF, "-X", token], check=False)
    if result.returncode and re.search(rf"\b{token}\b", command([*PF, "-s", "References"]).stdout):
        raise ValueError(f"PF reference is still active; retry cleanup using {state}")
    state.unlink()
    print("Project PF rules removed and enable reference released.")


def enable(role, env, interface, evidence, command):
    state = state_path(role)
    if state.exists():
        raise ValueError("Restore the previous project PF session before applying again.")
    root = command([*PF, "-sr"]).stdout
    if not re.search(r'^anchor\s+"com\.apple/\*"', root, re.M):
        raise ValueError('The active PF ruleset has no com.apple/* filter anchor. Ask your instructor how to apply the rule on this Mac.')
    current = command([*PF, "-a", ANCHOR, "-sr"]).stdout
    # pfctl may print ALTQ notices even for an empty anchor.
    if any(not line.startswith(("No ALTQ", "ALTQ related")) for line in current.splitlines() if line.strip()):
        raise ValueError("The project PF anchor already contains rules. Inspect it before continuing.")
    (evidence / "pf-before.txt").write_text(root)
    port = env["BACKEND_A_PORT" if role == 3 else "BACKEND_B_PORT"]
    rules = evidence / "backend.pf.conf"
    rules.write_text(rules_for(interface, env[f"MAC{role}_IP"], port, env["EDGE_IP"]))
    command([*PF, "-n", "-a", ANCHOR, "-f", rules])
    state.parent.mkdir(parents=True, exist_ok=True)
    result = command([*PF, "-E"])
    token = re.search(r"Token\s*:\s*(\d+)", result.stdout, re.I)
    if not token:
        raise ValueError("PF did not report its enable token. See the saved command output and sudo pfctl -s References.")
    write_atomic(state, token[1] + "\n")
    try:
        command([*PF, "-a", ANCHOR, "-f", rules])
        command([*PF, "-a", ANCHOR, "-sr"])
    except (Exception, KeyboardInterrupt):
        restore(role, command)
        raise
    print(f"Project PF rule enabled for TCP {port} on {interface}. Rollback reference: {state}")
