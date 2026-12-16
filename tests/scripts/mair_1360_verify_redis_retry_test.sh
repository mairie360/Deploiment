#!/usr/bin/env bash
# MAIR-1360: step 6 of scripts/verify.sh retries the unauthenticated Redis
# probe (a slow probe pod on a loaded DEV1-M got no answer while Redis was up),
# but never retries away a PONG. A fake kubectl answers the redis probes from
# $ANSWERS (one word per try: none, noauth, pong) and logs them.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"

cat > "$TMP/bin/kubectl" <<'SH'
#!/usr/bin/env bash
a="$*"
case "$a" in
  *" run verify-probe-redis-"*)
    echo "$a" | sed 's/.* run \(verify-probe-redis-[0-9]*\).*/\1/' >> "$PROBES"
    n=$(wc -l < "$PROBES")
    # shellcheck disable=SC2086 # one word per try
    set -- $ANSWERS
    answer=$(eval "echo \${$n:-none}")
    case "$answer" in
      noauth) echo "-NOAUTH Authentication required." ;;
      pong)   echo "+PONG" ;;
      *)      exit 28 ;;
    esac
    exit 0 ;;
esac
exit 1
SH
chmod +x "$TMP/bin/kubectl"

FAILED=0
check() { if eval "$2"; then echo "  OK    $1"; else echo "  FAIL  $1"; FAILED=1; fi; }

run() { # run <name> <answers>
  : > "$TMP/probes.$1"
  env PATH="$TMP/bin:$PATH" PROBES="$TMP/probes.$1" ANSWERS="$2" VERIFY_RETRY_DELAY=0 \
    "$ROOT/scripts/verify.sh" fake dev > "$TMP/out.$1" 2>&1 || true
}
step6() { sed -n '/^\[6\]/,/^\[7\]/p' "$TMP/out.$1"; }
tries() { wc -l < "$TMP/probes.$1" | tr -d ' '; }

echo "== no answer twice, then NOAUTH"
run slow "none none noauth"
check "three probes, each in a fresh pod" \
  "[ \"\$(tries slow)\" = 3 ] && [ \"\$(sort -u "$TMP/probes.slow" | wc -l | tr -d ' ')\" = 3 ]"
check "step 6 passes" "step6 slow | grep -q 'OK.*Redis refuses unauthenticated connections' && ! step6 slow | grep -q FAIL"

echo "== NOAUTH at once"
run fast "noauth"
check "one probe only" "[ \"\$(tries fast)\" = 1 ]"

echo "== never an answer"
run down "none none none"
check "three probes, then no answer" \
  "[ \"\$(tries down)\" = 3 ] && step6 down | grep -q 'FAIL.*no answer from dev-redis:6379'"

echo "== PONG is never retried away"
run open "pong noauth"
check "one probe, step 6 fails" \
  "[ \"\$(tries open)\" = 1 ] && step6 open | grep -q 'FAIL.*Redis answers WITHOUT authentication'"

exit "$FAILED"
