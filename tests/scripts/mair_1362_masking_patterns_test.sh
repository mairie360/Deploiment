#!/usr/bin/env bash
# MAIR-1362: scripts/check-masking-patterns.py compares the collector's
# logMasking.patterns with Compliance_API's masking-patterns.yaml: a copy
# passes, a changed regex, a missing or an extra pattern and another order fail.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

python3 - "$ROOT" "$tmp" <<'PY'
import copy, pathlib, sys, yaml
root, tmp = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
chart = yaml.safe_load((root / "charts/mairie360-stack/charts/observability/values.yaml").read_text())["logMasking"]["patterns"]
def write(name, patterns):
    (tmp / name).write_text(yaml.safe_dump({"version": 1, "patterns": patterns}))
write("same.yaml", chart)
changed = copy.deepcopy(chart); changed[0]["regex"] += "x"; write("regex.yaml", changed)
write("missing.yaml", chart[1:])
extra = copy.deepcopy(chart) + [{"name": "iban", "regex": "FR[0-9]{25}", "replacement": "<iban>"}]; write("extra.yaml", extra)
write("order.yaml", list(reversed(chart)))
PY

failed=0
expect() { # <expected exit> <file> <label>
  local want="$1" file="$2" label="$3" got
  "$ROOT/scripts/check-masking-patterns.py" "$tmp/$file" >"$tmp/out" 2>&1
  got=$?
  if [ "$got" = "$want" ]; then echo "  OK    $label"; else echo "  FAIL  $label (exit $got, wanted $want)"; cat "$tmp/out"; failed=1; fi
}
expect 0 same.yaml "a copy passes"
expect 1 regex.yaml "a changed regex fails"
expect 1 missing.yaml "a pattern missing from Compliance_API fails"
expect 1 extra.yaml "a pattern missing from the chart fails"
expect 1 order.yaml "another order fails"
expect 2 nowhere.yaml "an unreadable reference is an input error"
exit "$failed"
