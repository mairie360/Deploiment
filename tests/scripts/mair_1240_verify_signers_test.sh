#!/usr/bin/env bash
# MAIR-1240: scripts/verify.sh step 5b accepts every signing API of the merged
# platform (core-api and auth-api by default, SIGNING_APIS overrides the list),
# still fails on any other workload that reads JWT_PRIVATE_KEY, and checks
# JWT_PUBLIC_KEY on each signer. A fake kubectl answers the signer list from
# $SIGNERS and the Deployment of each signer, which has JWT_PUBLIC_KEY unless
# it is listed in $NO_PUBKEY. core-api is deployed when it is in $SIGNERS.
set -uo pipefail
# No pause between the tries of the Redis probe of step 6 (MAIR-1360).
export VERIFY_RETRY_DELAY=0
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"

cat > "$TMP/bin/kubectl" <<'SH'
#!/usr/bin/env bash
case "$*" in
  *"get deploy dev-core-api") case " $SIGNERS " in *" Deployment/dev-core-api "*) exit 0 ;; esac; exit 1 ;;
  *"get deploy,statefulset,cronjob -o go-template="*)
    for s in $SIGNERS; do printf '%s\n' "$s"; done; exit 0 ;;
  *"get deploy dev-"*" -o yaml")
    a="$*"; name="${a##*get deploy dev-}"; name="${name%% -o yaml}"
    case " ${NO_PUBKEY:-} " in *" $name "*) printf 'kind: Deployment\n' ;; *) printf 'kind: Deployment\n  - name: JWT_PUBLIC_KEY\n' ;; esac
    exit 0 ;;
esac
exit 1
SH
chmod +x "$TMP/bin/kubectl"

FAILED=0
check() { if eval "$2"; then echo "  OK    $1"; else echo "  FAIL  $1"; FAILED=1; fi; }

run() { # run <name> [VAR=value...]: verify.sh against the fake, without domain
  local name=$1; shift
  env PATH="$TMP/bin:$PATH" "$@" "$ROOT/scripts/verify.sh" fake dev > "$TMP/out.$name" 2>&1 || true
}
step5b() { sed -n '/^\[5b\]/,/^\[6\]/p' "$TMP/out.$1"; }

run both SIGNERS="Deployment/dev-core-api Deployment/dev-auth-api"
check "core-api and auth-api may both sign during the coexistence" \
  "step5b both | grep -q 'OK.*no workload but core-api auth-api reads JWT_PRIVATE_KEY'"
check "neither is reported as a leak" "! step5b both | grep -q 'FAIL.*reaches other workloads'"

run leak SIGNERS="Deployment/dev-core-api Deployment/dev-mairie360-api"
check "the business API reading the private key fails" \
  "step5b leak | grep -q 'FAIL.*reaches other workloads than core-api auth-api: Deployment/dev-mairie360-api'"

run prefix SIGNERS="Deployment/dev-auth-api-shadow"
check "a name that only starts like a signer is not one" \
  "step5b prefix | grep -q 'FAIL.*Deployment/dev-auth-api-shadow'"

run cutover SIGNERS="Deployment/dev-core-api Deployment/dev-auth-api" SIGNING_APIS=auth-api
check "after the cut-over (SIGNING_APIS=auth-api), core-api signing fails" \
  "step5b cutover | grep -q 'FAIL.*other workloads than auth-api: Deployment/dev-core-api'"

run merged SIGNERS="Deployment/dev-auth-api"
check "once core-api is gone, auth-api alone is the default signer" \
  "step5b merged | grep -q 'OK.*no workload but auth-api reads JWT_PRIVATE_KEY'"

run nopub SIGNERS="Deployment/dev-core-api Deployment/dev-auth-api" NO_PUBKEY=auth-api
check "a signer without JWT_PUBLIC_KEY fails, by name" \
  "step5b nopub | grep -q 'FAIL.*auth-api signs but has no JWT_PUBLIC_KEY'"
check "the other signer is not blamed" "! step5b nopub | grep -q 'core-api signs but has no JWT_PUBLIC_KEY'"

exit "$FAILED"
