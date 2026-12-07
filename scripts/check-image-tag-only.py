#!/usr/bin/env python3
"""Refuses any change between two commits but image tags (MAIR-1295).

    ./scripts/check-image-tag-only.py <old-rev> <new-rev> <file-regex>

Every file changed from <old-rev> to <new-rev> must match <file-regex> (a dev
values.yaml for the image-updater pull requests, the staging images.yaml for
Promote), and inside each one only `<service>.image.tag` values may change, as
argocd-image-updater writes them. Its `<service>.image.repository` may only
hold a ghcr.io/mairie360 image. Anything else (another key, an added or
removed key, extraObjects, a deleted file) is refused: a human reviews it.

Compares the parsed YAML, not the text: comments and formatting may change.
Runs inside a clone holding both commits. Exit 0 = image tags only.
"""
import re
import subprocess
import sys

import yaml

REPOSITORY = re.compile(r"^ghcr\.io/mairie360/[a-z0-9][a-z0-9._-]*$")


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def load(rev, path):
    """The parsed file at <rev>, None when it does not exist there."""
    shown = subprocess.run(["git", "show", f"{rev}:{path}"], capture_output=True, text=True)
    if shown.returncode != 0:
        return None
    return yaml.safe_load(shown.stdout)


def leaves(node, path=()):
    """(path, value) of every leaf, empty maps and lists included."""
    if isinstance(node, dict) and node:
        for key, value in node.items():
            yield from leaves(value, path + (str(key),))
    elif isinstance(node, list) and node:
        for index, value in enumerate(node):
            yield from leaves(value, path + (index,))
    else:
        yield path, node


def problems(path, old, new):
    found = []
    before = dict(leaves(old)) if old is not None else {}
    after = dict(leaves(new)) if new is not None else {}
    if new is None:
        return [f"{path}: deleted"]
    if old is None:
        before = {}
    # A file that held nothing but comments parses to None: its only leaf is ((), None).
    before.pop((), None)
    after.pop((), None)
    for key in sorted(set(before) | set(after), key=str):
        was, now = before.get(key, "<absent>"), after.get(key, "<absent>")
        if was == now:
            continue
        name = ".".join(map(str, key))
        if len(key) >= 3 and key[-2:] == ("image", "tag") and isinstance(now, str) and now:
            continue
        if len(key) >= 3 and key[-2:] == ("image", "repository") and isinstance(now, str) and REPOSITORY.match(now):
            continue
        found.append(f"{path}: {name} changed ({was!r} -> {now!r})")
    return found


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    old_rev, new_rev, pattern = sys.argv[1:]
    allowed = re.compile(pattern)
    files = [f for f in git("diff", "--name-only", old_rev, new_rev).splitlines() if f]
    found = []
    for path in files:
        if not allowed.search(path):
            found.append(f"{path}: not an image tag file")
            continue
        try:
            found += problems(path, load(old_rev, path), load(new_rev, path))
        except yaml.YAMLError as error:
            found.append(f"{path}: not valid YAML ({error.__class__.__name__})")
    for line in found:
        print(f"::error::{line}", file=sys.stderr)
    if not files:
        print("no change")
    sys.exit(1 if found else 0)


if __name__ == "__main__":
    main()
