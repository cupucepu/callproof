#!/usr/bin/env python3
"""CallProof CLI — commit/reveal/resolve trading calls on the CallProof realm.

Stdlib only. Talks to the chain through the `gnokey` binary (signing stays
in gnokey's keybase; this script never sees a mnemonic). The key password
comes from CALLPROOF_KEY_PASSWORD (piped via stdin, never argv) or, when
unset, gnokey prompts on the terminal itself.

Configuration (environment):
  CALLPROOF_PKG       realm path   (default gno.land/r/<demo addr>/callproof)
  CALLPROOF_KEY       gnokey key name or address (default "callproof")
  CALLPROOF_HOME      gnokey home dir (default ./keys next to this repo)
  CALLPROOF_RPC       RPC endpoint (default https://rpc.onyx.testnets.gno.land)
  CALLPROOF_CHAIN     chain id     (default onyx-1)
  CALLPROOF_GNOKEY    gnokey binary path (default ./tools/gnokey)
  CALLPROOF_STATE     local salt store (default ./.callproof/calls.json, mode 600)
  CALLPROOF_GAS_FEE / CALLPROOF_GAS_WANTED

Examples:
  callproof.py hash    --pair XAUUSD --dir long --entry 2650 --sl 2640 --tp 2675
  callproof.py commit  --pair XAUUSD --dir long --entry 2650 --sl 2640 --tp 2675 --expiry-height 1600000
  callproof.py commit  ... --dry-run          # print the gnokey command, send nothing
  callproof.py reveal  --id 1 --commitment <hash from commit>   # fields loaded from salt store
  callproof.py resolve --id 1 --exit 2675
  callproof.py board [--author g1...]
  callproof.py count
  callproof.py get --id 1
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADDR = "g1x9wv6gj2rz7ezgpct0pk8yduv7ra00p9c57mee"
PKG = os.environ.get("CALLPROOF_PKG", f"gno.land/r/{ADDR}/callproof")
RPC = os.environ.get("CALLPROOF_RPC", "https://rpc.onyx.testnets.gno.land")
CHAIN = os.environ.get("CALLPROOF_CHAIN", "onyx-1")
GNOKEY = os.environ.get("CALLPROOF_GNOKEY", str(ROOT / "tools" / "gnokey"))
KEY_HOME = (os.environ.get("CALLPROOF_HOME")
            or os.environ.get("CALLPROOF_KEY_HOME")
            or str(ROOT / "keys"))
KEY_NAME = os.environ.get("CALLPROOF_KEY", "callproof")
STATE = Path(os.environ.get("CALLPROOF_STATE", str(ROOT / ".callproof" / "calls.json")))
GAS_FEE = os.environ.get("CALLPROOF_GAS_FEE", "1000000ugnot")
GAS_WANTED = os.environ.get("CALLPROOF_GAS_WANTED", "10000000")

_PRICE_RE = re.compile(r"^[0-9]+(\.[0-9]{1,6})?$")
_PAIR_RE = re.compile(r"^[A-Za-z0-9/_.\-]{1,24}$")


class CallError(ValueError):
    """User-facing validation error (no traceback)."""


def micro(price) -> int:
    """Decimal price string -> int64 micro-units (price * 1_000_000), exact.

    Rejects anything that cannot be represented exactly: more than 6
    decimal places, exponent notation, signs, NaN/Infinity, junk.
    """
    s = str(price).strip()
    if not _PRICE_RE.match(s):
        raise CallError(
            f"bad price {price!r}: use a plain decimal with at most 6 places, e.g. 2650.25")
    value = int(Decimal(s) * 1_000_000)
    if value <= 0:
        raise CallError("price must be positive")
    return value


def from_micro(value: int) -> str:
    """Micro-units -> canonical decimal string (inverse of micro())."""
    whole, frac = divmod(int(value), 1_000_000)
    if frac == 0:
        return str(whole)
    return f"{whole}.{frac:06d}".rstrip("0")


def validate_call(pair, direction, entry, sl, tp, salt):
    """Mirror the realm's Reveal() checks locally so bad calls fail fast,
    before anything is committed on-chain. Prices are micro-units."""
    if not _PAIR_RE.match(pair or "") or "|" in pair:
        raise CallError("pair must be 1-24 chars of A-Z 0-9 / _ . - (no '|')")
    if direction not in ("long", "short"):
        raise CallError("dir must be long or short")
    if entry <= 0 or sl <= 0 or tp <= 0:
        raise CallError("prices must be positive")
    if direction == "long" and not (sl < entry < tp):
        raise CallError("long needs sl < entry < tp")
    if direction == "short" and not (tp < entry < sl):
        raise CallError("short needs tp < entry < sl")
    if not salt or "|" in salt or any(c.isspace() for c in salt):
        raise CallError("salt must be non-empty, no whitespace, no '|'")


def preimage(pair, direction, entry, sl, tp, salt):
    return f"callproof:v1|{pair}|{direction}|{entry}|{sl}|{tp}|{salt}"


def commitment(pair, direction, entry, sl, tp, salt):
    return hashlib.sha256(
        preimage(pair, direction, entry, sl, tp, salt).encode()
    ).hexdigest()


# --- local salt store (mode 600; the salt is the only secret) -------------

def load_state() -> dict:
    if STATE.exists():
        try:
            return json.loads(STATE.read_text())
        except (ValueError, OSError) as e:
            raise CallError(f"salt store {STATE} unreadable: {e}")
    return {}


def save_record(record: dict) -> Path:
    state = load_state()
    state[record["commitment"]] = record
    STATE.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(STATE.parent, 0o700)
    tmp = STATE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(state, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, STATE)
    os.chmod(STATE, 0o600)
    return STATE


def record_for(pair, direction, entry, sl, tp, salt, expiry=None):
    h = commitment(pair, direction, entry, sl, tp, salt)
    return {
        "commitment": h, "pair": pair, "dir": direction,
        "entry": from_micro(entry), "sl": from_micro(sl), "tp": from_micro(tp),
        "salt": salt, "expiry_height": expiry, "saved_at": int(time.time()),
    }


# --- gnokey plumbing -------------------------------------------------------

def build_call_cmd(func, args):
    cmd = [GNOKEY, "maketx", "call",
           "-home", KEY_HOME,
           "-pkgpath", PKG, "-func", func,
           "-gas-fee", GAS_FEE, "-gas-wanted", GAS_WANTED,
           "-chainid", CHAIN, "-remote", RPC, "-broadcast"]
    for a in args:
        cmd += ["-args", str(a)]
    cmd.append(KEY_NAME)
    return cmd


def build_query_cmd(path, data):
    return [GNOKEY, "query", "-remote", RPC, "-data", data, path]


def _run(cmd, dry_run, sign=False):
    if dry_run:
        print("dry-run (nothing sent):")
        print("  " + shlex.join(cmd))
        return
    if not Path(cmd[0]).exists() and "/" in cmd[0]:
        raise CallError(f"gnokey not found at {cmd[0]} (set CALLPROOF_GNOKEY)")
    pw = os.environ.get("CALLPROOF_KEY_PASSWORD") if sign else None
    if sign and pw:
        cmd = cmd[:3] + ["-insecure-password-stdin"] + cmd[3:]
        r = subprocess.run(cmd, input=pw + "\n", capture_output=True, text=True)
        sys.stdout.write(r.stdout)
        sys.stderr.write(r.stderr)
    else:
        # No password in env: let gnokey prompt on the terminal itself.
        r = subprocess.run(cmd)
    if r.returncode != 0:
        raise SystemExit(r.returncode)


def gnokey_call(func, args, dry_run=False):
    _run(build_call_cmd(func, args), dry_run, sign=True)


def gnokey_query(path, data, dry_run=False):
    _run(build_query_cmd(path, data), dry_run)


# --- commands --------------------------------------------------------------

def call_fields(a, salt_required=False):
    salt = a.salt or (None if salt_required else secrets.token_hex(16))
    if not salt:
        raise CallError("--salt is required (or reveal via --commitment from the salt store)")
    pair, direction = a.pair, a.dir
    entry, sl, tp = micro(a.entry), micro(a.sl), micro(a.tp)
    validate_call(pair, direction, entry, sl, tp, salt)
    return pair, direction, entry, sl, tp, salt


def print_sealed(pair, direction, entry, sl, tp, salt):
    print(f"preimage   {preimage(pair, direction, entry, sl, tp, salt)}")
    print(f"salt       {salt}   (secret until reveal — keep it)")
    print(f"commitment {commitment(pair, direction, entry, sl, tp, salt)}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="callproof", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_call_args(sp, salt_help):
        sp.add_argument("--pair", required=True, help="e.g. XAUUSD, BTC/USD")
        sp.add_argument("--dir", required=True, choices=["long", "short"])
        sp.add_argument("--entry", required=True, help="decimal price, max 6 places")
        sp.add_argument("--sl", required=True, help="stop-loss price")
        sp.add_argument("--tp", required=True, help="take-profit price")
        sp.add_argument("--salt", help=salt_help)

    sp = sub.add_parser("hash", help="compute commitment offline (nothing sent)")
    add_call_args(sp, "secret until reveal; generated if omitted")
    sp.add_argument("--save", action="store_true",
                    help="also save fields+salt to the local salt store (600)")

    sp = sub.add_parser("commit", help="seal a call hash on-chain")
    add_call_args(sp, "secret until reveal; generated + saved if omitted")
    sp.add_argument("--expiry-height", required=True, type=int,
                    help="last block height at which reveal is accepted")
    sp.add_argument("--dry-run", action="store_true",
                    help="print the gnokey command, send nothing")

    sp = sub.add_parser("reveal", help="open a committed call")
    sp.add_argument("--id", required=True, type=int)
    sp.add_argument("--commitment",
                    help="load pair/dir/entry/sl/tp/salt from the salt store by hash")
    sp.add_argument("--pair"); sp.add_argument("--dir", choices=["long", "short"])
    sp.add_argument("--entry"); sp.add_argument("--sl"); sp.add_argument("--tp")
    sp.add_argument("--salt")
    sp.add_argument("--dry-run", action="store_true")

    sp = sub.add_parser("resolve", help="close a revealed call at exit price")
    sp.add_argument("--id", required=True, type=int)
    sp.add_argument("--exit", required=True, help="exit price (decimal)")
    sp.add_argument("--dry-run", action="store_true")

    sp = sub.add_parser("board", help="render leaderboard / one provider (qrender)")
    sp.add_argument("--author", help="bech32 address; omit for the leaderboard")
    sp.add_argument("--dry-run", action="store_true")

    sp = sub.add_parser("count", help="number of committed calls (qeval Count)")
    sp.add_argument("--dry-run", action="store_true")

    for name in ("get", "call"):
        sp = sub.add_parser(name, help="show one call record (qeval GetCall)")
        sp.add_argument("--id", required=True, type=int)
        sp.add_argument("--dry-run", action="store_true")

    a = p.parse_args(argv)
    try:
        if a.cmd == "hash":
            fields = call_fields(a)
            print_sealed(*fields)
            if a.save:
                print(f"saved      {save_record(record_for(*fields))} (mode 600)")
        elif a.cmd == "commit":
            if a.expiry_height <= 0:
                raise CallError("--expiry-height must be a future block height")
            fields = call_fields(a)
            print_sealed(*fields)
            path = save_record(record_for(*fields, expiry=a.expiry_height))
            print(f"saved      {path} (mode 600) — reveal with --commitment <hash>")
            gnokey_call("Commit", [commitment(*fields), a.expiry_height],
                        dry_run=a.dry_run)
        elif a.cmd == "reveal":
            if a.commitment:
                rec = load_state().get(a.commitment)
                if not rec:
                    raise CallError(f"commitment {a.commitment} not in salt store {STATE}")
                fields = (rec["pair"], rec["dir"], micro(rec["entry"]),
                          micro(rec["sl"]), micro(rec["tp"]), rec["salt"])
                if commitment(*fields) != a.commitment:
                    raise CallError("salt store record does not hash to that commitment")
            else:
                missing = [f for f in ("pair", "dir", "entry", "sl", "tp", "salt")
                           if not getattr(a, f)]
                if missing:
                    raise CallError("reveal needs --commitment, or all of "
                                    "--pair --dir --entry --sl --tp --salt "
                                    f"(missing: {', '.join(missing)})")
                fields = call_fields(a, salt_required=True)
            pair, direction, entry, sl, tp, salt = fields
            gnokey_call("Reveal", [a.id, pair, direction, entry, sl, tp, salt],
                        dry_run=a.dry_run)
        elif a.cmd == "resolve":
            gnokey_call("Resolve", [a.id, micro(a.exit)], dry_run=a.dry_run)
        elif a.cmd == "board":
            gnokey_query("vm/qrender", f"{PKG}:{a.author or ''}", dry_run=a.dry_run)
        elif a.cmd == "count":
            gnokey_query("vm/qeval", f"{PKG}.Count()", dry_run=a.dry_run)
        elif a.cmd in ("get", "call"):
            if a.id < 1:
                raise CallError("--id must be >= 1")
            gnokey_query("vm/qeval", f"{PKG}.GetCall({a.id})", dry_run=a.dry_run)
    except CallError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
