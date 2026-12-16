#!/usr/bin/env bash
# =============================================================================
# How the Promote workflow moves <target> to <sha> (MAIR-444).
#
#   ./scripts/promote-mode.sh <staging|prod> <sha> <current|""> [rollback]
#
# <current> is the target branch's head ("" when the branch does not exist
# yet), `rollback` asks to move it back to a commit already in its history.
# Prints "<mode> <changed>" on stdout:
#
#   fast-forward true   the branch moves to <sha> (or is created there)
#   merge true          staging only: <sha> is merged into staging, keeping
#                       the image tags argocd-image-updater committed there
#   rollback true       the branch is forced back to <sha>
#   none false          <sha> is already in the branch, nothing to do
#
# and fails (::error:: on stderr) on any other path. Staging may be ahead of
# main by argocd-image-updater commits only, i.e. commits that edit nothing
# but clusters/<org>/instances/staging/images.yaml, and nothing in it but
# image tags (scripts/check-image-tag-only.py), and main must never edit
# that file, so the merge cannot conflict. Prod only fast-forwards.
# Runs in a clone with both commits fetched.
# =============================================================================
set -euo pipefail

TARGET=$1 SHA=$2 CURRENT=${3:-} ROLLBACK=${4:-}
IMAGES_RE='^clusters/[^/]+/instances/staging/images\.yaml$'

err() { echo "::error::$*" >&2; exit 1; }

# MAIR-798: <target> holds commits that never went through the previous
# environment (a fix pushed straight onto prod on 2026-11-06). Name them and
# say how to bring them back, instead of a bare "not a fast-forward".
diverged() {
  local count
  count=$(git rev-list --count "$SHA..$CURRENT")
  {
    echo "Commits on '$TARGET' that are not in $SHA:"
    git log -n 20 --format='  %h %s' "$SHA..$CURRENT"
    [ "$count" -le 20 ] || echo "  ... and $((count - 20)) more"
  } >&2
  err "'$TARGET' ($CURRENT) is not an ancestor of $SHA: not a fast-forward. '$TARGET' holds $count commit(s) that were never promoted from main (listed above). Bring them back first: open a pull request that merges origin/$TARGET into main with a merge commit (not a squash, so the very same commits end up in main), then promote main to staging$([ "$TARGET" = prod ] && echo ", then staging to prod"). Never force-push '$TARGET' (docs/adr/0002-environment-promotion.md, MAIR-798)."
}

if [ "$ROLLBACK" = "rollback" ]; then
  [ -n "$CURRENT" ] || err "'$TARGET' does not exist, nothing to roll back."
  git merge-base --is-ancestor "$SHA" "$CURRENT" \
    || err "Rollback needs a commit that is already in '$TARGET' history."
  if [ "$SHA" = "$CURRENT" ]; then echo "none false"; else echo "rollback true"; fi
  exit 0
fi

if [ -z "$CURRENT" ]; then echo "fast-forward true"; exit 0; fi
# Already in the target (staging merged it, or it is its head).
if git merge-base --is-ancestor "$SHA" "$CURRENT"; then echo "none false"; exit 0; fi
if git merge-base --is-ancestor "$CURRENT" "$SHA"; then echo "fast-forward true"; exit 0; fi

BASE=$(git merge-base "$SHA" "$CURRENT")
# Every file touched by a commit that is only on the target, not just the
# final diff: a change made then reverted on staging is refused too. `--cc`
# lists what a merge commit changes against all its parents: a former promotion
# (it only brings main in) shows nothing, an edit hidden in a merge is seen.
touched() { git log --cc --format= --name-only "$1" | sed '/^$/d' | sort -u; }
OTHER=$(touched "$BASE..$CURRENT" | grep -vE "$IMAGES_RE" || true)
if [ "$TARGET" != "staging" ] || [ -n "$OTHER" ]; then
  [ -z "$OTHER" ] || echo "::error::Changed only on $TARGET: $(echo $OTHER)" >&2
  diverged
fi
# The file name is not enough, its content must be image tags only
# (argocd-image-updater's writes), or a commit pushed onto staging with the
# Deploiment token could slip any value into the merge.
"$(dirname "$0")/check-image-tag-only.py" "$BASE" "$CURRENT" "$IMAGES_RE" >/dev/null \
  || err "staging's images.yaml changes more than image tags since $BASE: review it by hand."
if touched "$BASE..$SHA" | grep -qE "$IMAGES_RE"; then
  err "$SHA edits a staging images.yaml on main: only argocd-image-updater writes it, on staging."
fi
echo "merge true"
