#!/usr/bin/env bash
# MAIR-1240: scripts/verify.sh steps 8 and 9 probe the API the instance runs:
# core-api (any bff-labelled pod) while the former services are deployed,
# mairie360-api on its Service port once the instance is cut over, from a pod
# labelled like mairie360-bff (its allowFrom), and a generic bff pod must then
# be refused. A fake kubectl answers whether core-api exists ($CORE=1), the
# port of mairie360-api's Service, and logs every probe pod; a probe succeeds
# when its labels are in $REACHES (space-separated label sets).
set -uo pipefail
# No pause between the tries of the Redis probe of step 6 (MAIR-1360).
export VERIFY_RETRY_DELAY=0
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"

cat > "$TMP/bin/kubectl" <<'SH'
#!/usr/bin/env bash
a="$*"
case "$a" in
  *"get deploy dev-core-api") [ "${CORE:-0}" = 1 ]; exit ;;
  *"get svc dev-mairie360-api -o jsonpath="*) printf '3008'; exit 0 ;;
  *" run verify-probe-"*)
    labels=""; case "$a" in *--labels=*) labels="${a#*--labels=}"; labels="${labels%% *}" ;; esac
    url="${a##* }"
    printf '%s|%s|%s\n' "$(sed 's/.* run \(verify-probe-[a-z-]*\).*/\1/' <<<"$a")" "${labels:-none}" "$url" >> "$PROBES"
    case " ${REACHES:-} " in *" ${labels:-none} "*) exit 0 ;; esac
    exit 1 ;;
esac
exit 1
SH
chmod +x "$TMP/bin/kubectl"

FAILED=0
check() { if eval "$2"; then echo "  OK    $1"; else echo "  FAIL  $1"; FAILED=1; fi; }

run() { # run <name> [VAR=value...]: verify.sh against the fake, without domain
  local name=$1; shift
  : > "$TMP/probes.$name"
  env PATH="$TMP/bin:$PATH" PROBES="$TMP/probes.$name" "$@" "$ROOT/scripts/verify.sh" fake dev > "$TMP/out.$name" 2>&1 || true
}
steps() { sed -n '/^\[8\]/,/^\[10\]/p' "$TMP/out.$1"; }
probes() { cat "$TMP/probes.$1"; }

echo "== former services: core-api, any bff pod"
run legacy CORE=1 REACHES="app.kubernetes.io/component=bff"
check "the denied probe targets core-api:3000 without labels" \
  "probes legacy | grep -qx 'verify-probe-deny|none|http://dev-core-api:3000/health'"
check "the allowed probe is a generic bff pod" \
  "probes legacy | grep -qx 'verify-probe-allow|app.kubernetes.io/component=bff|http://dev-core-api:3000/health'"
check "no mairie360-bff-only check on the former services" "! probes legacy | grep -q deny-bff"
check "steps 8 and 9 pass" "! steps legacy | grep -q FAIL && steps legacy | grep -q 'OK.*authorised traffic accepted'"

echo "== cut over: mairie360-api, mairie360-bff only"
run merged CORE=0 REACHES="app=mairie360-bff,app.kubernetes.io/component=bff"
check "no probe targets the retired core-api" "! probes merged | grep -q core-api"
check "the allowed probe is labelled like mairie360-bff, on the Service port" \
  "probes merged | grep -qx 'verify-probe-allow|app=mairie360-bff,app.kubernetes.io/component=bff|http://dev-mairie360-api:3008/health'"
check "a generic bff pod is probed and refused" \
  "probes merged | grep -qx 'verify-probe-deny-bff|app.kubernetes.io/component=bff|http://dev-mairie360-api:3008/health' && steps merged | grep -q 'OK.*only mairie360-bff may call mairie360-api'"
check "steps 8 and 9 pass on a healthy cut-over instance" \
  "! steps merged | grep -q FAIL && steps merged | grep -q 'OK.*authorised traffic accepted'"

echo "== cut over, allowFrom not enforced: a generic bff pod gets through"
run open CORE=0 REACHES="app=mairie360-bff,app.kubernetes.io/component=bff app.kubernetes.io/component=bff"
check "it fails, naming the allowFrom" \
  "steps open | grep -q 'FAIL.*a bff pod other than mairie360-bff reaches mairie360-api'"

exit "$FAILED"
