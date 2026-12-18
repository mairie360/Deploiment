#!/usr/bin/env python3
"""MAIR-1362: the log masking patterns of the collector are those of Compliance_API.

charts/mairie360-stack/charts/observability/values.yaml (`logMasking.patterns`) is a
copy of mairie360/Compliance_API `masking-patterns.yaml`: the collector masks what the
compliance service scans for. Exit 1 when the two differ (name, regex, replacement or
order), 2 when a file cannot be read.

    scripts/check-masking-patterns.py <masking-patterns.yaml or https URL>
"""
import pathlib
import sys
import urllib.request

import yaml

VALUES = pathlib.Path(__file__).resolve().parent.parent / "charts/mairie360-stack/charts/observability/values.yaml"
FIELDS = ("name", "regex", "replacement")


def load(source):
    if source.startswith("https://"):
        with urllib.request.urlopen(source, timeout=30) as response:  # noqa: S310 (https only)
            return response.read().decode()
    return pathlib.Path(source).read_text()


def patterns(document, where):
    patterns = document if isinstance(document, list) else document.get("patterns")
    if not isinstance(patterns, list) or not patterns:
        raise ValueError(f"{where}: no pattern list")
    for entry in patterns:
        missing = [f for f in FIELDS if not isinstance(entry.get(f), str)]
        if missing:
            raise ValueError(f"{where}: pattern {entry.get('name')!r} lacks {', '.join(missing)}")
    return [{f: entry[f] for f in FIELDS} for entry in patterns]


def differences(chart, reference):
    out = []
    chart_by_name = {p["name"]: p for p in chart}
    reference_by_name = {p["name"]: p for p in reference}
    for name in reference_by_name.keys() - chart_by_name.keys():
        out.append(f"{name}: in Compliance_API, missing from the chart")
    for name in chart_by_name.keys() - reference_by_name.keys():
        out.append(f"{name}: in the chart, unknown to Compliance_API")
    for name in reference_by_name.keys() & chart_by_name.keys():
        for field in ("regex", "replacement"):
            if chart_by_name[name][field] != reference_by_name[name][field]:
                out.append(f"{name}: {field} differs\n    chart:          {chart_by_name[name][field]}\n"
                           f"    Compliance_API: {reference_by_name[name][field]}")
    if not out and [p["name"] for p in chart] != [p["name"] for p in reference]:
        out.append("same patterns, other order (the first match masks first)")
    return out


def main(argv):
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        chart = patterns((yaml.safe_load(VALUES.read_text()).get("logMasking") or {}), str(VALUES))
        reference = patterns(yaml.safe_load(load(argv[1])), argv[1])
    except (OSError, ValueError, yaml.YAMLError) as error:
        print(f"::error::{error}", file=sys.stderr)
        return 2
    found = differences(chart, reference)
    for line in found:
        print(f"::error::logMasking.patterns: {line}")
    if found:
        print("Copy `patterns` of Compliance_API masking-patterns.yaml into logMasking.patterns "
              "(or the other way round) in the same change.")
        return 1
    print(f"logMasking.patterns: {len(chart)} patterns, same as Compliance_API")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
