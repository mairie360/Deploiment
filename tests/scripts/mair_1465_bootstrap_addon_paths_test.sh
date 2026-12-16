#!/usr/bin/env bash
# MAIR-1465: every machine runs Traefik and ingress-nginx is gone. Guards:
#  - every `path: bootstrap/...` read by a bootstrap AppSet exists in the repo
#    (an AppSet left pointing at a deleted wrapper chart renders an
#    Application that never syncs);
#  - no bootstrap AppSet or AppProject brings ingress-nginx back.
set -euo pipefail
cd "$(dirname "$0")/../.."

fail=0
check() { # dir-of-bootstrap-files
  local dir=$1 rc=0 p
  for p in $(grep -hoE 'path: bootstrap/[A-Za-z0-9_/-]+' "$dir"/appsets/*.yaml | sed 's/path: //' | sort -u); do
    [ -d "$p" ] || [ -d "$dir/${p#bootstrap/}" ] || { echo "  FAIL  $p is read by an AppSet but does not exist"; rc=1; }
  done
  # Comments may still tell the history; only manifest lines count.
  local hits
  hits=$(grep -nE '^[^#]*ingress-nginx' "$dir"/appsets/*.yaml || true)
  [ -z "$hits" ] || { echo "  FAIL  ingress-nginx referenced: $hits"; rc=1; }
  return $rc
}

if check bootstrap; then echo "  OK    bootstrap AppSets read existing paths, no ingress-nginx"; else fail=1; fi

# The guard catches the old layout: an AppSet reading a removed chart.
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
cp -r bootstrap/appsets "$tmp/appsets"
cat > "$tmp/appsets/ingress-nginx-appset.yaml" <<'YAML'
spec:
  template:
    spec:
      source:
        path: bootstrap/addons/ingress-nginx
YAML
if check "$tmp" >/dev/null; then echo "  FAIL  the old ingress-nginx AppSet was not caught"; fail=1
else echo "  OK    an AppSet reading the removed ingress-nginx chart is caught"; fi

exit $fail
