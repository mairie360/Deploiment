#!/usr/bin/env bash
# MAIR-1272: mairie360/CICD MAIR-1270 tags the services X.Y.Z-dev.N on dev and
# X.Y.Z-rc.N on staging (same digest, same N). scripts/check-image-tags.sh must
# accept them, keep accepting the dev-<sha> / staging-<sha> tags of the
# previous CICD major while the service repos move, and still refuse a
# prerelease of the wrong environment, a mobile tag or a prerelease in prod.
# A fake helm prints the images; the real chart and registry are not needed.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"
cat > "$TMP/bin/helm" <<'SH'
#!/usr/bin/env bash
printf '          image: "%s"\n' $FAKE_IMAGES
SH
chmod +x "$TMP/bin/helm"
FAILED=0

check() {  # <expected exit> <env> <image...>
  local want=$1 env=$2 out code; shift 2
  out=$(cd "$ROOT" && PATH="$TMP/bin:$PATH" FAKE_IMAGES="$*" ./scripts/check-image-tags.sh --offline \
    "clusters/mairie360/instances/$env" 2>&1)
  code=$?
  if [ "$code" -ne "$want" ]; then
    echo "FAIL: $env $* -> exit $code, expected $want"; echo "$out" | sed 's/^/    /'; FAILED=1
  else
    echo "ok: $env $* -> exit $code"
  fi
}

I=ghcr.io/mairie360/mairie360-api
check 0 dev "$I:1.4.1-dev.12" "docker.io/library/redis:8.0.2"
check 0 dev "$I:dev-0123abc"
check 1 dev "$I:1.4.1-rc.12"
check 1 dev "$I:1.4.1"
check 1 dev "$I:dev"
check 1 dev "$I:1.4.1-dev"
check 0 staging "$I:1.4.1-rc.12"
check 0 staging "$I:staging-0123abc"
check 1 staging "$I:1.4.1-dev.12"
check 1 staging "$I:staging"
check 0 prod "$I:1.4.1"
check 1 prod "$I:1.4.1-rc.12"
check 1 prod "$I:latest"

[ "$FAILED" -eq 0 ] && echo "PASS" || { echo "FAILED"; exit 1; }
