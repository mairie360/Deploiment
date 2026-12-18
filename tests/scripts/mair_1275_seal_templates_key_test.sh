#!/usr/bin/env bash
# MAIR-1275: seal-secrets.sh seals the read-only key of the document templates
# bucket (TEMPLATES_S3_ACCESS_KEY / TEMPLATES_S3_SECRET_KEY of <env>-app-secrets,
# read by mairie360-api): taken from the environment, kept from the cluster on a
# re-run and by --rotate, left out when there is none (never sealed empty),
# refused when only half of it is given, and never dropped because the cluster
# could not be read.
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
*"env-app-secrets"*TEMPLATES_S3_SECRET_KEY*)
  if [ "${TEMPLATES_READ_FAIL:-}" = 1 ]; then echo "connection refused" >&2; exit 1; fi ;;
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

key_present() {
  awk -v n="name: $1" -v k="$2:" '$0 ~ n"$" { f = 1 } f && $1 == k { found = 1 } END { exit !found }' \
    "$WORK/root/clusters/org/instances/env/secrets.yaml"
}

echo "== without a key: left out, the run goes on"
rm -rf "$WORK/cluster"; mkdir -p "$WORK/cluster"
if run; then ok "seal-secrets.sh succeeds"; else fail "seal-secrets.sh failed: $(cat "$WORK/out")"; fi
if key_present env-app-secrets TEMPLATES_S3_ACCESS_KEY; then fail "an empty templates key was sealed"; else ok "no templates key sealed"; fi
if grep -q "keep global.templatesBucket empty" "$WORK/out"; then ok "the run says the bucket must stay empty"; else fail "no hint about global.templatesBucket"; fi

echo "== from the environment"
rm -f "$WORK/root/clusters/org/instances/env/secrets.yaml"
TEMPLATES_S3_ACCESS_KEY=SCWTPLREAD TEMPLATES_S3_SECRET_KEY=tpl-secret-value run
if [ "$(sealed env-app-secrets TEMPLATES_S3_ACCESS_KEY)" = SCWTPLREAD ] && [ "$(sealed env-app-secrets TEMPLATES_S3_SECRET_KEY)" = tpl-secret-value ]; then
  ok "the key pair is sealed"; else fail "the key pair was not sealed: $(cat "$WORK/out")"; fi
if grep -q "tpl-secret-value" "$WORK/out"; then fail "the secret key leaks to the output"; else ok "the secret key is never printed"; fi

echo "== kept from the cluster, also by --rotate"
mkdir -p "$WORK/cluster/env-app-secrets"
printf 'SCWKEPT' > "$WORK/cluster/env-app-secrets/TEMPLATES_S3_ACCESS_KEY"
printf 'kept-secret' > "$WORK/cluster/env-app-secrets/TEMPLATES_S3_SECRET_KEY"
for mode in "" --rotate; do
  rm -f "$WORK/root/clusters/org/instances/env/secrets.yaml"
  run $mode
  if [ "$(sealed env-app-secrets TEMPLATES_S3_ACCESS_KEY)" = SCWKEPT ] && [ "$(sealed env-app-secrets TEMPLATES_S3_SECRET_KEY)" = kept-secret ]; then
    ok "run ${mode:-(plain)}: the key of the cluster is sealed again"; else fail "run ${mode:-(plain)}: the key of the cluster was lost"; fi
done

echo "== a failed read of the cluster stops the run instead of dropping the key"
rm -f "$WORK/root/clusters/org/instances/env/secrets.yaml"
if TEMPLATES_READ_FAIL=1 run; then fail "a failed read was taken for an absent key"
elif grep -q "stopping before TEMPLATES_S3_SECRET_KEY is dropped" "$WORK/out"; then ok "a failed read stops the run"
else fail "a failed read stopped for another reason: $(tail -2 "$WORK/out")"; fi
if [ -f "$WORK/root/clusters/org/instances/env/secrets.yaml" ]; then fail "a secrets.yaml was written"; else ok "nothing is written"; fi

echo "== half a key pair is refused"
rm -f "$WORK/root/clusters/org/instances/env/secrets.yaml"
if TEMPLATES_S3_ACCESS_KEY=SCWONLY run; then fail "half a key pair was accepted"
elif grep -q "TEMPLATES_S3_ACCESS_KEY and TEMPLATES_S3_SECRET_KEY must be set together" "$WORK/out"; then ok "half a key pair is refused"
else fail "half a key pair failed for another reason: $(tail -2 "$WORK/out")"; fi

exit "$FAILED"
