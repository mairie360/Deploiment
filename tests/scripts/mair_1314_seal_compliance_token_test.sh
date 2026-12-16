#!/usr/bin/env bash
# MAIR-1314: seal-secrets.sh gives each instance one COMPLIANCE_API_TOKEN (the
# service token compliance-api requires and global.compliance.callers present
# to have an account erased) in <env>-app-secrets: generated when the cluster
# has none, kept on a re-run, replaced by --rotate, imposed by
# COMPLIANCE_API_TOKEN, refused under 32 characters, never printed.
# kubectl and kubeseal are stubbed like in mair_1240_seal_internal_token_test.sh.
set -uo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
FAILED=0
ok()   { echo "  OK    $1"; }
fail() { echo "  FAIL  $1"; FAILED=1; }

mkdir -p "$WORK/bin" "$WORK/root/scripts/lib" "$WORK/root/clusters/org/instances/env"
cp "$REPO/scripts/seal-secrets.sh" "$WORK/root/scripts/"
cp "$REPO/scripts/lib/secret-values.sh" "$WORK/root/scripts/lib/"
printf 'global:\n  domain: "env.example"\n' > "$WORK/root/clusters/org/instances/env/values.yaml"

cat > "$WORK/bin/kubectl" <<'EOF'
#!/usr/bin/env bash
# get secret NAME [--ignore-not-found] -o jsonpath={.data.KEY}
printf '%s\n' "$*" >> "$FAKE_CLUSTER.argv"
if [ "${KUBECTL_FAIL:-}" = 1 ]; then echo "connection refused" >&2; exit 1; fi
case "$*" in *"env-app-secrets"*COMPLIANCE_API_TOKEN*)
  if [ "${APP_SECRETS_FAIL:-}" = 1 ]; then echo "connection refused" >&2; exit 1; fi ;;
esac
args=("$@"); name=""; key=""; ignore=0; create=0; literals=()
for ((i = 0; i < ${#args[@]}; i++)); do
  a="${args[$i]}"
  case "$a" in
    get) ;;
    create) create=1 ;;
    secret) [ "$create" = 1 ] || name="${args[$((i + 1))]}" ;;
    --ignore-not-found) ignore=1 ;;
    jsonpath=*) key="${a#jsonpath=\{.data.}"; key="${key%\}}" ;;
    --from-literal=*) literals+=("${a#--from-literal=}") ;;
    --from-file=*) f="${a#--from-file=}"; literals+=("${f%%=*}=$(cat "${f#*=}")") ;;
  esac
done
if [ "$create" = 1 ]; then
  # create secret generic NAME ...: the name follows "generic"
  for ((i = 0; i < ${#args[@]}; i++)); do [ "${args[$i]}" = generic ] && name="${args[$((i + 1))]}"; done
  echo "kind: Secret"; echo "name: $name"
  for l in "${literals[@]}"; do echo "${l%%=*}: $(printf '%s' "${l#*=}" | base64 -w0)"; done
  exit 0
fi
f="$FAKE_CLUSTER/$name/$key"
if [ -f "$f" ]; then base64 -w0 < "$f"; exit 0; fi
[ -d "$FAKE_CLUSTER/$name" ] && exit 0
[ "$ignore" = 1 ] && exit 0
echo "Error from server (NotFound): secrets \"$name\" not found" >&2; exit 1
EOF
printf '#!/usr/bin/env bash\ncat\n' > "$WORK/bin/kubeseal"
chmod +x "$WORK/bin/kubectl" "$WORK/bin/kubeseal"

# Run seal-secrets.sh against the fake cluster; stdout+stderr in $WORK/out.
run() {
  (cd "$WORK/root" && PATH="$WORK/bin:$PATH" FAKE_CLUSTER="$WORK/cluster" \
    ADMIN_EMAIL=admin@example.org ADMIN_PASSWORD='$argon2id$v=19$m=19456,t=2,p=1$c2FsdA$aGFzaA' \
    RESTIC_PASSWORD=restic ./scripts/seal-secrets.sh ctx org env "$@") > "$WORK/out" 2>&1
}
# Value of KEY sealed in the Secret NAME of the last secrets.yaml, decoded.
sealed() {
  awk -v n="name: $1" -v k="$2:" '$0 ~ n"$" { f = 1 } f && $1 == k { print $2; exit }' \
    "$WORK/root/clusters/org/instances/env/secrets.yaml" | base64 -d
}

echo "== first sealing: a token is generated"
rm -rf "$WORK/cluster"; mkdir -p "$WORK/cluster"
if run; then ok "seal-secrets.sh succeeds"; else fail "seal-secrets.sh failed: $(cat "$WORK/out")"; fi
tok1="$(sealed env-app-secrets COMPLIANCE_API_TOKEN)"
if [ "${#tok1}" -ge 32 ]; then ok "app Secret holds a COMPLIANCE_API_TOKEN of ${#tok1} characters"; else fail "no valid COMPLIANCE_API_TOKEN sealed: '$tok1'"; fi
if grep -qF -- "$tok1" "$WORK/out"; then fail "the token leaks to the output"; else ok "the token is never printed"; fi
internal="$(sealed env-app-secrets INTERNAL_API_TOKEN)"
if [ "$internal" != "$tok1" ]; then ok "a token of its own, not the authentication API's"; else fail "both service tokens are the same"; fi

echo "== a re-run keeps the token of the cluster, --rotate replaces it"
mkdir -p "$WORK/cluster/env-app-secrets"
printf '%s' "$tok1" > "$WORK/cluster/env-app-secrets/COMPLIANCE_API_TOKEN"
rm -f "$WORK/root/clusters/org/instances/env/secrets.yaml"
run
if [ "$(sealed env-app-secrets COMPLIANCE_API_TOKEN)" = "$tok1" ]; then ok "re-run: same token sealed again"; else fail "re-run: the token was replaced"; fi
rm -f "$WORK/root/clusters/org/instances/env/secrets.yaml"
run --rotate
tok2="$(sealed env-app-secrets COMPLIANCE_API_TOKEN)"
if [ -n "$tok2" ] && [ "$tok2" != "$tok1" ]; then ok "--rotate: a new token is sealed"; else fail "--rotate kept the token"; fi

echo "== COMPLIANCE_API_TOKEN imposes a token, a short one is refused"
good="$(printf 'x%.0s' $(seq 40))"
rm -f "$WORK/root/clusters/org/instances/env/secrets.yaml"
COMPLIANCE_API_TOKEN="$good" run
if [ "$(sealed env-app-secrets COMPLIANCE_API_TOKEN)" = "$good" ]; then ok "the imposed token is sealed"; else fail "imposed token not used"; fi
rm -f "$WORK/root/clusters/org/instances/env/secrets.yaml"
if COMPLIANCE_API_TOKEN=short run; then fail "a short token was accepted"
elif grep -q "COMPLIANCE_API_TOKEN must hold at least 32 characters" "$WORK/out"; then ok "a short token is refused"
else fail "a short token failed for another reason: $(tail -2 "$WORK/out")"; fi

echo "== a failed read of the cluster stops instead of generating a new token"
rm -f "$WORK/root/clusters/org/instances/env/secrets.yaml"
if APP_SECRETS_FAIL=1 run; then fail "seal-secrets.sh went on after a failed read"
elif grep -q "stopping before a new COMPLIANCE_API_TOKEN replaces it" "$WORK/out"; then ok "a failed read of the app Secret stops the run"
else fail "a failed read stopped for another reason: $(tail -2 "$WORK/out")"; fi

exit "$FAILED"
