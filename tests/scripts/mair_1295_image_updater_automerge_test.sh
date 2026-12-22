#!/usr/bin/env bash
# MAIR-1295: the image-updater pull requests are auto-merged only when they come
# from the image-updater account and change nothing but dev image tags. Checks
# scripts/check-image-tag-only.py on a scratch repository and the guards of
# .github/workflows/image-updater-automerge.yaml.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
CHECK="$ROOT/scripts/check-image-tag-only.py"
WORKFLOW="$ROOT/.github/workflows/image-updater-automerge.yaml"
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

# Workflow guards: the checker runs from main (pull_request_target on the base
# sha), only for the image-updater account, and merges the checked commit only.
python3 - "$WORKFLOW" <<'PY' || FAILED=1
import sys, yaml
wf = yaml.safe_load(open(sys.argv[1]))
on = wf.get("on", wf.get(True))
job = wf["jobs"]["automerge"]
steps = job["steps"]
GUARD = (
    "startsWith(github.head_ref, 'image-updater-')"
    " && github.event.pull_request.head.repo.full_name == github.repository"
    " && vars.IMAGE_UPDATER_LOGIN != ''"
    " && github.event.pull_request.user.login == vars.IMAGE_UPDATER_LOGIN"
)
checks = {
    "triggered by pull_request_target": "pull_request_target" in on,
    # The whole condition, not its parts: an added `||` would open the merge to other PRs.
    "branch, same repository, variable set and author all required": " ".join(job["if"].split()) == GUARD,
    "a newer run cancels the stale one of the same PR": wf.get("concurrency") == {
        "group": "image-updater-automerge-${{ github.event.pull_request.number }}",
        "cancel-in-progress": True,
    },
    "checkout of the base sha": steps[0]["with"]["ref"] == "${{ github.event.pull_request.base.sha }}",
    "no credentials kept": steps[0]["with"].get("persist-credentials") is False,
    "checker before merge": any("check-image-tag-only.py" in s.get("run", "") for s in steps[:2]),
    "merge pinned to the checked head": "--match-head-commit" in steps[2]["run"],
}
bad = [name for name, ok in checks.items() if not ok]
for name, ok in checks.items():
    print(f"  {'OK  ' if ok else 'FAIL'}  workflow: {name}")
sys.exit(1 if bad else 0)
PY
exit "$FAILED"
