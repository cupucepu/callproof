#!/usr/bin/env bash
# Deploy CallProof realm to Onyx testnet (chainid onyx-1). TESTNET ONLY.
# Prerequisite: funded key. Faucet (hCaptcha, user click):
#   https://faucet.gno.land -> Onyx Faucet -> paste address below -> claim ~100 GNOT.
#
# RPC note (verified 12 Dec 2026 from the build VM):
# - Official https://rpc.onyx.testnets.gno.land times out from this VM
#   (gnokey query + curl /status, with and without :443).
# - Public alternative https://gnoland-onyx-rpc.hazennetworksolutions.com
#   answers onyx-1 (height checked, catching_up=false) and gnokey query
#   works in ~1s ONLY without an explicit :443 port (with :443 gnokey hangs).
# - The tx is signed locally; the RPC only relays it. Verify the result on
#   official gnoweb afterwards. Override with CALLPROOF_RPC if official RPC
#   becomes reachable.
set -euo pipefail
cd "$(dirname "$0")"
ADDR="g1x9wv6gj2rz7ezgpct0pk8yduv7ra00p9c57mee"
PKG="gno.land/r/$ADDR/callproof"
RPC="${CALLPROOF_RPC:-https://gnoland-onyx-rpc.hazennetworksolutions.com}"

echo "RPC: $RPC (chainid onyx-1)"
echo "Balance check for $ADDR:"
BAL="$(timeout 30 ./tools/gnokey query -remote "$RPC" "bank/balances/$ADDR")"
echo "$BAL"
if printf '%s' "$BAL" | grep -q 'data: ""'; then
  echo "STOP: balance is empty — account not funded yet. No deploy attempted." >&2
  echo "Faucet: https://faucet.gno.land -> Onyx Faucet -> paste $ADDR -> solve hCaptcha -> claim (~100 GNOT), then re-run ./deploy.sh" >&2
  exit 2
fi

# Password goes to gnokey via stdin only; never printed, never in argv.
PW="$(cat keys/.password)"
printf '%s\n' "$PW" | timeout 300 ./tools/gnokey maketx addpkg \
  -home "$PWD/keys" -insecure-password-stdin \
  -pkgpath "$PKG" -pkgdir ./realm \
  -gas-fee 1000000ugnot -gas-wanted 30000000 \
  -chainid onyx-1 -remote "$RPC" -broadcast \
  callproof
unset PW

echo "Broadcast done. Verify on official gnoweb (approval may lag):"
echo "  https://onyx.testnets.gno.land/r/$ADDR/callproof"
echo "Next: seed demo calls via CLI (needs CALLPROOF_KEY_PASSWORD exported),"
echo "verify commit/reveal/resolve/board live, fill [DEPLOY-LINK] in README."
