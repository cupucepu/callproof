#!/usr/bin/env python3
"""CallProof MCP server (stdio, JSON-RPC 2.0, stdlib only).

Lets an AI agent commit/reveal/resolve trading calls and read the public
leaderboard. Tools shell out to callproof.py, which signs via gnokey —
the agent never handles key material. Write tools need
CALLPROOF_KEY_PASSWORD in this server's environment (there is no terminal
to prompt on); read tools and hashing work without it. Pass
"dry_run": true to any tool to see the exact gnokey command instead of
sending it.

Run:  python3 cli/mcp_server.py
"""
import json
import subprocess
import sys
from pathlib import Path

CLI = Path(__file__).resolve().parent / "callproof.py"

_CALL_PROPS = {
    "pair": {"type": "string", "description": "e.g. XAUUSD"},
    "dir": {"type": "string", "enum": ["long", "short"]},
    "entry": {"type": "string", "description": "decimal price, max 6 places"},
    "sl": {"type": "string", "description": "stop-loss price"},
    "tp": {"type": "string", "description": "take-profit price"},
    "salt": {"type": "string",
             "description": "secret until reveal; generated + saved locally if omitted"},
}
_DRY = {"dry_run": {"type": "boolean",
                    "description": "print the gnokey command, send nothing"}}

TOOLS = [
    {
        "name": "callproof_hash",
        "description": "Compute the commitment hash for a trade call (offline, nothing sent).",
        "inputSchema": {"type": "object", "properties": dict(_CALL_PROPS),
                        "required": ["pair", "dir", "entry", "sl", "tp"]},
    },
    {
        "name": "callproof_commit",
        "description": "Seal a trade call hash on-chain before price moves. "
                       "Salt is saved to the local store (mode 600); reveal later "
                       "with the returned commitment hash.",
        "inputSchema": {"type": "object",
                        "properties": {**_CALL_PROPS,
                                       "expiry_height": {"type": "integer",
                                                         "description": "last block height at which reveal is accepted"},
                                       **_DRY},
                        "required": ["pair", "dir", "entry", "sl", "tp", "expiry_height"]},
    },
    {
        "name": "callproof_reveal",
        "description": "Reveal a committed call: pass id + commitment (fields loaded "
                       "from the local salt store), or id + all call fields + salt.",
        "inputSchema": {"type": "object",
                        "properties": {"id": {"type": "integer"},
                                       "commitment": {"type": "string"},
                                       **_CALL_PROPS, **_DRY},
                        "required": ["id"]},
    },
    {
        "name": "callproof_resolve",
        "description": "Resolve a revealed call at an exit price; the realm scores it in R-multiples.",
        "inputSchema": {"type": "object",
                        "properties": {"id": {"type": "integer"},
                                       "exit": {"type": "string"}, **_DRY},
                        "required": ["id", "exit"]},
    },
    {
        "name": "callproof_board",
        "description": "Read the public leaderboard and latest calls (Markdown). "
                       "Optional author address lists one provider's calls.",
        "inputSchema": {"type": "object",
                        "properties": {"author": {"type": "string"}, **_DRY}},
    },
    {
        "name": "callproof_call",
        "description": "Read one call record by id (pipe-separated fields).",
        "inputSchema": {"type": "object",
                        "properties": {"id": {"type": "integer"}, **_DRY},
                        "required": ["id"]},
    },
]


def run_cli(args):
    try:
        r = subprocess.run([sys.executable, str(CLI)] + args,
                           stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return "callproof CLI timed out after 180s", True
    out = (r.stdout + r.stderr).strip()
    return out or f"(exit {r.returncode}, no output)", r.returncode != 0


def _call_args(a):
    args = ["--pair", str(a["pair"]), "--dir", str(a["dir"]),
            "--entry", str(a["entry"]), "--sl", str(a["sl"]), "--tp", str(a["tp"])]
    if a.get("salt"):
        args += ["--salt", str(a["salt"])]
    return args


def dispatch(name, a):
    if not isinstance(a, dict):
        return "arguments must be an object", True
    dry = ["--dry-run"] if a.get("dry_run") else []
    try:
        if name == "callproof_hash":
            return run_cli(["hash"] + _call_args(a))
        if name == "callproof_commit":
            return run_cli(["commit"] + _call_args(a) +
                           ["--expiry-height", str(int(a["expiry_height"]))] + dry)
        if name == "callproof_reveal":
            args = ["reveal", "--id", str(int(a["id"]))]
            if a.get("commitment"):
                args += ["--commitment", str(a["commitment"])]
            else:
                args += _call_args(a)
            return run_cli(args + dry)
        if name == "callproof_resolve":
            return run_cli(["resolve", "--id", str(int(a["id"])),
                            "--exit", str(a["exit"])] + dry)
        if name == "callproof_board":
            args = ["board"]
            if a.get("author"):
                args += ["--author", str(a["author"])]
            return run_cli(args + dry)
        if name == "callproof_call":
            return run_cli(["get", "--id", str(int(a["id"]))] + dry)
    except KeyError as e:
        return f"missing required argument: {e.args[0]}", True
    except (TypeError, ValueError) as e:
        return f"bad argument: {e}", True
    return f"unknown tool {name}", True


def handle(req):
    """Return a response dict, or None for notifications."""
    method, rid = req.get("method"), req.get("id")
    params = req.get("params") or {}
    if method == "initialize":
        result = {
            "protocolVersion": params.get("protocolVersion", "2024-11-05"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "callproof", "version": "0.2.0"},
        }
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        text, is_err = dispatch(params.get("name"), params.get("arguments", {}))
        result = {"content": [{"type": "text", "text": text}], "isError": is_err}
    elif method == "ping":
        result = {}
    elif rid is None:
        return None  # notification (e.g. notifications/initialized)
    else:
        return {"jsonrpc": "2.0", "id": rid,
                "error": {"code": -32601, "message": f"method not found: {method}"}}
    if rid is None:
        return None
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            print(json.dumps({"jsonrpc": "2.0", "id": None,
                              "error": {"code": -32700, "message": "parse error"}}),
                  flush=True)
            continue
        resp = handle(req)
        if resp is not None:
            print(json.dumps(resp), flush=True)


if __name__ == "__main__":
    main()
