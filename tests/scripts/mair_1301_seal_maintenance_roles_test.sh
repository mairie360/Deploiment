#!/usr/bin/env bash
# MAIR-1301: seal-secrets.sh seals a password for the login roles of the
# Postgres exporter (METRICS_EXPORTER_PASSWORD) and of the retention CronJob
# (RETENTION_JOB_PASSWORD) in <env>-database-secret: hex, kept on a re-run,
# replaced by --rotate-roles. kubectl and kubeseal are stubbed like in
# mair_1240_seal_internal_token_test.sh.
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
case "$*" in *"env-app-secrets"*INTERNAL_API_TOKEN*)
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
sealed() {
  awk -v n="name: $1" -v k="$2:" '$0 ~ n"$" { f = 1 } f && $1 == k { print $2; exit }' \
    "$WORK/root/clusters/org/instances/env/secrets.yaml" | base64 -d
}
KEYS="METRICS_EXPORTER_PASSWORD RETENTION_JOB_PASSWORD"

echo "== first sealing: both passwords are generated, hex"
rm -rf "$WORK/cluster"; mkdir -p "$WORK/cluster"
if run; then ok "seal-secrets.sh succeeds"; else fail "seal-secrets.sh failed: $(cat "$WORK/out")"; fi
declare -A first
for k in $KEYS; do
  first[$k]="$(sealed env-database-secret "$k")"
  if grep -Eq '^[0-9a-f]{32,}$' <<< "${first[$k]}"; then ok "$k sealed, hex"; else fail "$k missing or not hex: '${first[$k]}'"; fi
done
if [ "${first[METRICS_EXPORTER_PASSWORD]}" != "${first[RETENTION_JOB_PASSWORD]}" ]; then ok "the two roles get different passwords"; else fail "both roles share one password"; fi

echo "== a re-run keeps them, --rotate-roles replaces them"
mkdir -p "$WORK/cluster/env-database-secret"
for k in $KEYS; do printf '%s' "${first[$k]}" > "$WORK/cluster/env-database-secret/$k"; done
rm -f "$WORK/root/clusters/org/instances/env/secrets.yaml"
run
for k in $KEYS; do
  if [ "$(sealed env-database-secret "$k")" = "${first[$k]}" ]; then ok "re-run keeps $k"; else fail "re-run replaced $k"; fi
done
rm -f "$WORK/root/clusters/org/instances/env/secrets.yaml"
run --rotate-roles
for k in $KEYS; do
  v="$(sealed env-database-secret "$k")"
  if [ -n "$v" ] && [ "$v" != "${first[$k]}" ]; then ok "--rotate-roles replaces $k"; else fail "--rotate-roles kept $k"; fi
done

echo "== the chart's maintenance roles and the script agree"
for role in metrics-exporter retention-job; do
  if grep -q "^DB_ROLES=.*\b$role\b" "$REPO/scripts/seal-secrets.sh"; then ok "DB_ROLES lists $role"; else fail "DB_ROLES misses $role"; fi
  if grep -q "\"$role\"" "$REPO/charts/mairie360-stack/charts/liquibase/templates/job.yaml"; then ok "the migration passes the $role password"; else fail "the migration does not know $role"; fi
done

exit "$FAILED"
