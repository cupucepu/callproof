#!/usr/bin/env python3
"""Offline tests for the CallProof CLI + MCP server (stdlib unittest).

Run:  python3 -m unittest discover -s tests -v
  or: python3 tests/test_cli.py
No network, no keys, no chain: hash parity, exact price conversion,
validation, dry-run commands, salt store permissions, MCP stdio.
"""
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "cli"))
import callproof  # noqa: E402

CLI = ROOT / "cli" / "callproof.py"
MCP = ROOT / "cli" / "mcp_server.py"
# Pinned parity vector: realm HashCall("XAUUSD","long",2650000000,
# 2640000000,2675000000,"s3cret") must equal this sha256.
PINNED = hashlib.sha256(
    b"callproof:v1|XAUUSD|long|2650000000|2640000000|2675000000|s3cret"
).hexdigest()


def run_cli(args, env_extra=None):
    env = dict(os.environ, **(env_extra or {}))
    return subprocess.run([sys.executable, str(CLI)] + args,
                          capture_output=True, text=True, env=env, timeout=60)


class TestMicro(unittest.TestCase):
    def test_exact_conversions(self):
        self.assertEqual(callproof.micro("2650"), 2650000000)
        self.assertEqual(callproof.micro("2650.25"), 2650250000)
        self.assertEqual(callproof.micro("0.000001"), 1)
        self.assertEqual(callproof.micro("97431.25"), 97431250000)

    def test_round_trip(self):
        for s in ("2650", "2650.25", "0.000001", "97431.25", "1.5"):
            self.assertEqual(callproof.from_micro(callproof.micro(s)), s)

    def test_rejects_inexact_or_junk(self):
        for bad in ("1.0000001", "1e3", "-5", "0", "0.0", "NaN", "inf",
                    "2,650", "", "abc", "2650.", ".5", "+5"):
            with self.assertRaises(callproof.CallError, msg=bad):
                callproof.micro(bad)


class TestCommitment(unittest.TestCase):
    def test_parity_with_realm_preimage(self):
        got = callproof.commitment(
            "XAUUSD", "long", 2650000000, 2640000000, 2675000000, "s3cret")
        self.assertEqual(got, PINNED)
        self.assertEqual(len(got), 64)

    def test_salt_changes_hash(self):
        a = callproof.commitment("XAUUSD", "long", 2650000000, 2640000000, 2675000000, "a")
        b = callproof.commitment("XAUUSD", "long", 2650000000, 2640000000, 2675000000, "b")
        self.assertNotEqual(a, b)


class TestValidation(unittest.TestCase):
    def test_long_short_geometry(self):
        callproof.validate_call("XAUUSD", "long", 2650, 2640, 2675, "s")
        callproof.validate_call("XAUUSD", "short", 2650, 2675, 2640, "s")
        for args in [("XAUUSD", "long", 2650, 2660, 2675, "s"),    # sl above entry
                     ("XAUUSD", "long", 2650, 2640, 2645, "s"),    # tp below entry
                     ("XAUUSD", "short", 2650, 2640, 2675, "s"),   # inverted short
                     ("XAUUSD", "up", 2650, 2640, 2675, "s"),      # bad dir
                     ("XA|UUSD", "long", 2650, 2640, 2675, "s"),   # pipe in pair
                     ("XAUUSD", "long", 2650, 2640, 2675, "a|b"),  # pipe in salt
                     ("XAUUSD", "long", 2650, 2640, 2675, "")]:    # empty salt
            with self.assertRaises(callproof.CallError, msg=str(args)):
                callproof.validate_call(*args)


class TestCliOffline(unittest.TestCase):
    def test_hash_command(self):
        r = run_cli(["hash", "--pair", "XAUUSD", "--dir", "long",
                     "--entry", "2650", "--sl", "2640", "--tp", "2675",
                     "--salt", "s3cret"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"commitment {PINNED}", r.stdout)
        self.assertIn("preimage   callproof:v1|XAUUSD|long|", r.stdout)

    def test_hash_generates_salt(self):
        r = run_cli(["hash", "--pair", "BTC/USD", "--dir", "short",
                     "--entry", "97431.25", "--sl", "98500", "--tp", "95000"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"salt       [0-9a-f]{32}")

    def test_bad_geometry_fails_clean(self):
        r = run_cli(["hash", "--pair", "XAUUSD", "--dir", "long",
                     "--entry", "2650", "--sl", "2660", "--tp", "2675",
                     "--salt", "s"])
        self.assertEqual(r.returncode, 2)
        self.assertIn("long needs sl < entry < tp", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_commit_dry_run_and_salt_store(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "calls.json"
            env = {"CALLPROOF_STATE": str(state)}
            r = run_cli(["commit", "--pair", "XAUUSD", "--dir", "long",
                         "--entry", "2650", "--sl", "2640", "--tp", "2675",
                         "--salt", "s3cret", "--expiry-height", "1600000",
                         "--dry-run"], env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("dry-run (nothing sent)", r.stdout)
            self.assertIn("maketx call", r.stdout)
            self.assertIn("-func Commit", r.stdout)
            self.assertIn(PINNED, r.stdout)
            self.assertNotIn("password", r.stdout.lower().replace(
                "insecure-password-stdin", ""))
            # salt store: exists, mode 600, holds the record
            self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o600)
            rec = json.loads(state.read_text())[PINNED]
            self.assertEqual(rec["salt"], "s3cret")
            # reveal --dry-run loads fields from the store by commitment
            r2 = run_cli(["reveal", "--id", "1", "--commitment", PINNED,
                          "--dry-run"], env)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertIn("-func Reveal", r2.stdout)
            self.assertIn("2650000000", r2.stdout)

    def test_query_dry_runs(self):
        for args, needle in [(["board", "--dry-run"], "vm/qrender"),
                             (["count", "--dry-run"], ".Count()"),
                             (["get", "--id", "1", "--dry-run"], ".GetCall(1)")]:
            r = run_cli(args)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(needle, r.stdout)


class TestMcp(unittest.TestCase):
    def rpc(self, msgs, env_extra=None):
        env = dict(os.environ, **(env_extra or {}))
        r = subprocess.run([sys.executable, str(MCP)],
                           input="\n".join(json.dumps(m) for m in msgs),
                           capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]

    def test_initialize_list_hash(self):
        lines = self.rpc([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "callproof_hash",
                "arguments": {"pair": "XAUUSD", "dir": "long", "entry": "2650",
                              "sl": "2640", "tp": "2675", "salt": "s3cret"}}},
        ])
        self.assertEqual(len(lines), 3)  # notification gets no reply
        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "callproof")
        names = [t["name"] for t in lines[1]["result"]["tools"]]
        self.assertEqual(names, ["callproof_hash", "callproof_commit",
                                 "callproof_reveal", "callproof_resolve",
                                 "callproof_board", "callproof_call"])
        text = lines[2]["result"]["content"][0]["text"]
        self.assertIn(PINNED, text)
        self.assertFalse(lines[2]["result"]["isError"])

    def test_commit_dry_run_via_mcp(self):
        with tempfile.TemporaryDirectory() as td:
            lines = self.rpc(
                [{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                    "name": "callproof_commit",
                    "arguments": {"pair": "XAUUSD", "dir": "long", "entry": "2650",
                                  "sl": "2640", "tp": "2675", "salt": "s3cret",
                                  "expiry_height": 1600000, "dry_run": True}}}],
                {"CALLPROOF_STATE": str(Path(td) / "calls.json")})
            text = lines[0]["result"]["content"][0]["text"]
            self.assertIn("dry-run (nothing sent)", text)
            self.assertIn(PINNED, text)

    def test_bad_args_are_tool_errors_not_crashes(self):
        lines = self.rpc([
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "callproof_commit", "arguments": {"pair": "XAUUSD"}}},
            {"jsonrpc": "2.0", "id": 2, "method": "nope"},
        ])
        self.assertTrue(lines[0]["result"]["isError"])
        self.assertIn("missing required argument", lines[0]["result"]["content"][0]["text"])
        self.assertEqual(lines[1]["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main(verbosity=2)
