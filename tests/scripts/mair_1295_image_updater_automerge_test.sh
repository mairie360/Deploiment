#!/usr/bin/env bash
# MAIR-1295: scripts/check-image-tag-only.py refuses any change but image tags
# (used by promote-mode.sh for staging's images.yaml). Checked on a scratch
# repository. The auto-merge workflow it also guarded is gone: dev's image-updater
# now commits straight onto main.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
CHECK="$ROOT/scripts/check-image-tag-only.py"
DEV='^clusters/[^/]+/instances/dev/values\.yaml$'
VALUES=clusters/mairie360/instances/dev/values.yaml

REPO=$(mktemp -d)
trap 'rm -rf "$REPO"' EXIT
cd "$REPO" || exit 1
git init -q -b main
git config user.email test@example.invalid
git config user.name test
write() { # write <file> <yaml>: commit it on a branch from main, print the commit
  git checkout -q main; git checkout -q -B "case-$RANDOM"
  mkdir -p "$(dirname "$1")"; printf '%s\n' "$2" > "$1"; git add -A; git commit -qm case; git rev-parse HEAD
}
mkdir -p clusters/mairie360/instances/dev
cat > "$VALUES" <<'YAML'
# dev values
global: {domain: dev.example.invalid}
core-api:
  image: {repository: ghcr.io/mairie360/core-api, tag: dev-aaa}
  replicaCount: 1
extraObjects: []
YAML
git add -A; git commit -qm base; BASE=$(git rev-parse HEAD)

FAILED=0
expect() { # expect <ok|fail> <description> <head>
  local got=ok
  "$CHECK" "$BASE" "$3" "$DEV" >/dev/null 2>&1 || got=fail
  if [ "$got" = "$1" ]; then echo "  OK    $2"; else echo "  FAIL  $2: expected $1, got $got"; FAILED=1; fi
}
ORIGINAL=$(cat "$VALUES")
same() { printf '%s' "${ORIGINAL//"$1"/"$2"}"; } # same <from> <to>: the base values with one literal replaced

expect ok   "a dev image tag bumped"            "$(write "$VALUES" "$(same dev-aaa dev-bbb)")"
expect ok   "comments and layout rewritten"     "$(write "$VALUES" "$(same 'tag: dev-aaa}' 'tag: dev-ccc}  # bumped' | sed 's/^# dev values$/# rewritten by argocd-image-updater/')")"
expect fail "another key changed"               "$(write "$VALUES" "$(same 'replicaCount: 1' 'replicaCount: 0')")"
expect fail "an extraObjects item added"        "$(write "$VALUES" "$(same 'extraObjects: []' 'extraObjects: [{kind: ClusterRoleBinding}]')")"
expect fail "image moved to another registry"   "$(write "$VALUES" "$(same ghcr.io/mairie360/core-api docker.io/evil/core-api)")"
expect ok   "repository kept on ghcr mairie360" "$(write "$VALUES" "$(same ghcr.io/mairie360/core-api ghcr.io/mairie360/core-api-v2)")"
expect fail "an empty tag"                      "$(write "$VALUES" "$(same 'tag: dev-aaa' 'tag: ""')")"
expect fail "staging values touched"            "$(write clusters/mairie360/instances/staging/values.yaml "x: 1")"
expect fail "a workflow touched"                "$(write .github/workflows/evil.yaml "on: push")"
expect fail "invalid YAML"                      "$(write "$VALUES" "core-api: [unclosed")"
git checkout -q main; git checkout -q -b deleted; git rm -q "$VALUES"; git commit -qm del
expect fail "values.yaml deleted"               "$(git rev-parse HEAD)"

exit "$FAILED"
