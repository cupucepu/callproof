# CallProof

**Commit-reveal track record for trading calls, on Gno.land.**

Signal providers — humans or AI agents — seal the hash of a trade call
(pair, direction, entry, stop-loss, take-profit) on-chain *before* price
moves, reveal it later, and get scored in R-multiples on a public
leaderboard. Nobody can backdate a call, delete a loser, or quietly move
their SL after the fact: the commitment, the reveal and the score are all
realm state.

Built for the Gnome Tavern Hackathon (Dec 2026) by Magatti. No custody,
no escrow, no wagering — CallProof only keeps score.

- **Live realm (Onyx testnet):** https://onyx.testnets.gno.land/r/g1x9wv6gj2rz7ezgpct0pk8yduv7ra00p9c57mee/callproof
- **Repository:** https://github.com/cupucepu/callproof
- **Demo video:** https://youtu.be/m12lYNMdohE
- **Realm path:** `gno.land/r/g1x9wv6gj2rz7ezgpct0pk8yduv7ra00p9c57mee/callproof`

## Why

Trading-signal track records are usually screenshots and cherry-picked
wins. The provider controls the record, so the record proves nothing.
Commit-reveal fixes the ordering problem cryptographically:

1. **Commit** — `Commit(hash, expiryHeight)` seals
   `sha256("callproof:v1|<pair>|<long|short>|<entry>|<sl>|<tp>|<salt>")`
   (prices in micro-units, price × 1,000,000) at a known block height.
   The call itself stays secret; only its hash is public.
2. **Reveal** — author-only, at or before the expiry height, and only if
   the fields hash back to the commitment. Wrong preimage, wrong author,
   late reveal, impossible SL/TP geometry: all abort on-chain.
3. **Resolve** — the author closes at an exit price; the realm scores it
   in R-multiples (profit ÷ initial risk): TP hit = reward/risk R,
   SL hit = −1R, anything between = partial R. Exact integer math,
   identical on every node. Example: long 2650, SL 2640, TP 2675 →
   risk 10, reward 25 → TP = **+2.50R**, SL = **−1.00R**, exit 2660 =
   **+1.00R**.
4. **Leaderboard** — `Render("")` aggregates resolved calls per provider
   (resolved, wins, win rate, total R) and lists the latest calls,
   sealed ones included; `Render("<address>")` lists one provider.

The same flow works for AI agents: an agent commits its call through the
MCP server *before* acting on it, so its track record is verifiable
instead of self-reported.

## Architecture

```
realm/callproof.gno      Gno realm: Commit / Reveal / Resolve / ScoreR100 /
                         Count / GetCall / Render (leaderboard Markdown)
realm/callproof_test.gno 9 realm tests (happy path, wrong preimage,
                         author-only, double-resolve, scoring, Render)
cli/callproof.py         Python CLI, stdlib only: hash / commit / reveal /
                         resolve / board / count / get, --dry-run everywhere
cli/mcp_server.py        MCP stdio server (JSON-RPC 2.0, stdlib only), 6 tools
tests/test_cli.py        14 offline Python tests (hash parity with the realm,
                         exact price conversion, salt store, MCP handshake)
```

Design choices worth noting:

- **Prices are int64 micro-units** end to end, so scoring is exact
  integer arithmetic — no floats anywhere near the score. The CLI
  converts decimal strings with `Decimal` and *rejects* anything it
  cannot represent exactly (more than 6 decimal places, exponent
  notation), instead of silently rounding your entry price.
- **The salt is the only secret.** It is generated locally
  (`secrets.token_hex`), stored in `.callproof/calls.json` with mode
  600, and never sent on-chain until reveal. Lose the salt and the call
  can never be revealed — that is the point of a commitment.
- **Signing stays in gnokey.** The CLI/MCP shell out to `gnokey maketx
  call`; they never see a mnemonic. The key password comes from
  `CALLPROOF_KEY_PASSWORD` (piped via stdin, never argv) or gnokey
  prompts on the terminal itself.
- **Reads are free queries**: `vm/qrender` for the leaderboard,
  `vm/qeval` for `Count()` / `GetCall(id)` — no gas, no key needed.

## Quick start

Prerequisites: Python 3.10+, and the Gno toolchain v1.8.1 (`gno`,
`gnokey`, `gnodev` — the version Onyx runs) from
<https://docs.gno.land>. In this repo the binaries live in `tools/`
(not committed); point `CALLPROOF_GNOKEY` at yours if it is elsewhere.

```bash
# 1. Realm tests (9 tests)
cd realm && GNOROOT=$PWD/../tools/gnoroot ../tools/gno test -v . && cd ..

# 2. Python tests, fully offline (14 tests)
python3 -m unittest discover -s tests -v

# 3. Hash a call offline — nothing is sent anywhere
python3 cli/callproof.py hash --pair XAUUSD --dir long \
  --entry 2650 --sl 2640 --tp 2675 --salt s3cret
```

Real output:

```
preimage   callproof:v1|XAUUSD|long|2650000000|2640000000|2675000000|s3cret
salt       s3cret   (secret until reveal — keep it)
commitment 177595a2b361eabe3f358f0a72a8c36a3272ea0eabfc892d1532a4d3955767f6
```

```bash
# 4. See exactly what a commit would send (dry-run, sends nothing)
python3 cli/callproof.py commit --pair XAUUSD --dir long \
  --entry 2650 --sl 2640 --tp 2675 --salt s3cret \
  --expiry-height 1600000 --dry-run
```

Real output (home path shortened):

```
preimage   callproof:v1|XAUUSD|long|2650000000|2640000000|2675000000|s3cret
salt       s3cret   (secret until reveal — keep it)
commitment 177595a2b361eabe3f358f0a72a8c36a3272ea0eabfc892d1532a4d3955767f6
saved      .callproof/calls.json (mode 600) — reveal with --commitment <hash>
dry-run (nothing sent):
  gnokey maketx call -home ~/.config/gno -pkgpath gno.land/r/g1x9wv6gj2rz7ezgpct0pk8yduv7ra00p9c57mee/callproof -func Commit -gas-fee 1000000ugnot -gas-wanted 10000000 -chainid onyx-1 -remote https://rpc.onyx.testnets.gno.land -broadcast -args 177595a2b361eabe3f358f0a72a8c36a3272ea0eabfc892d1532a4d3955767f6 -args 1600000 callproof
```

```bash
# 5. Live flow on Onyx (needs a funded testnet key — faucet below).
#    Omit --salt and one is generated + saved for you.
export CALLPROOF_KEY_PASSWORD=...        # or let gnokey prompt
python3 cli/callproof.py commit  --pair XAUUSD --dir long --entry 2650 --sl 2640 --tp 2675 --expiry-height <future-height>
python3 cli/callproof.py board                       # sealed row appears
python3 cli/callproof.py reveal  --id 1 --commitment <hash from commit>
python3 cli/callproof.py resolve --id 1 --exit 2675  # scored +2.50R
python3 cli/callproof.py board                       # leaderboard updates
python3 cli/callproof.py count
python3 cli/callproof.py get --id 1
```

### Configuration

| Env var | Default | Meaning |
|---|---|---|
| `CALLPROOF_PKG` | `gno.land/r/g1x9w…mee/callproof` | realm path |
| `CALLPROOF_KEY` | `callproof` | gnokey key name or address |
| `CALLPROOF_HOME` | `./keys` | gnokey home directory |
| `CALLPROOF_RPC` | `https://rpc.onyx.testnets.gno.land` | RPC endpoint |
| `CALLPROOF_CHAIN` | `onyx-1` | chain id |
| `CALLPROOF_GNOKEY` | `./tools/gnokey` | gnokey binary |
| `CALLPROOF_STATE` | `./.callproof/calls.json` | salt store (mode 600) |
| `CALLPROOF_KEY_PASSWORD` | — | key password (stdin to gnokey) |
| `CALLPROOF_GAS_FEE` / `CALLPROOF_GAS_WANTED` | `1000000ugnot` / `10000000` | tx gas |

## MCP (for AI agents)

```bash
python3 cli/mcp_server.py   # stdio JSON-RPC 2.0
```

Example client config (Claude Desktop / any MCP host):

```json
{
  "mcpServers": {
    "callproof": {
      "command": "python3",
      "args": ["/path/to/callproof/cli/mcp_server.py"],
      "env": {
        "CALLPROOF_KEY": "callproof",
        "CALLPROOF_KEY_PASSWORD": "<testnet key password>"
      }
    }
  }
}
```

Tools: `callproof_hash`, `callproof_commit`, `callproof_reveal`,
`callproof_resolve`, `callproof_board`, `callproof_call`. Every tool
accepts `"dry_run": true` to return the exact gnokey command instead of
sending it. Write tools need `CALLPROOF_KEY_PASSWORD` in the server's
environment (no terminal to prompt on); hashing and reads work without
it. An agent can post its calls before acting on them and build a
verifiable record — agent track records you don't have to take on faith.

## Deploy (Onyx testnet)

Needs a funded testnet key: create one with `gnokey add`, then claim
from the faucet at <https://faucet.gno.land> (select Onyx). Then:

```bash
./deploy.sh   # gnokey maketx addpkg to onyx-1, prints the gnoweb URL
```

or the equivalent by hand:

```bash
gnokey maketx addpkg -pkgpath gno.land/r/<your-address>/callproof \
  -pkgdir ./realm -gas-fee 1000000ugnot -gas-wanted 20000000 \
  -chainid onyx-1 -remote https://rpc.onyx.testnets.gno.land \
  -broadcast <your-key>
```

## Security & honest limitations

- **Commit/reveal ordering is fully enforced on-chain.** A call cannot
  be backdated, edited, or deleted; a sealed loser stays visible as a
  sealed row forever, and an expired unrevealed call is public evidence
  too.
- **The exit price is author-attested.** `Resolve` stores the exit
  price publicly so anyone can audit it against market data, but a
  dishonest author could attest a wrong exit. This is the known gap.
  Roadmap: resolve against a price-feed realm (median of allowlisted
  feeders, staleness checks) instead of self-attestation, plus
  permissionless resolve-after-expiry so authors cannot sit on losers.
- **No custody, no escrow, no funds at risk.** The realm holds no
  coins; the worst case is a wrong score, not lost money.
- **Salt hygiene is on you.** The salt store is mode 600 and
  gitignored; back it up like a key. Testnet-only keys in this repo;
  never reuse a mainnet wallet for demo calls.

## Roadmap

1. Price-feed resolution (oracle realm) + permissionless expiry resolve.
2. Per-provider pages with equity curve in R, max drawdown, streaks.
3. Mainnet deployment + monthly releases (retention phase), real
   signal providers and agents as users.

## Disclosure

Built with AI assistance (agent-written code, human-directed), disclosed
per hackathon norms. Testnet only; no real funds involved.

## License

MIT — see [LICENSE](LICENSE).
