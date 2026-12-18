#!/usr/bin/env python3
"""GDPR decisions vs configuration (MAIR-294, epic MAIR-284).

compliance/<org>/ holds the decisions of a mairie: register.yaml (processing record),
retention.yaml (periods), subprocessors.yaml, access.yaml, deadlines.yaml, service-levels.yaml. For every instance of
the org that retention.yaml applies to, this script renders the umbrella chart with the
instance's values (scripts/instance-values.sh, like CI and the instances AppSet) and fails when the
configuration does not follow the decisions:

- the periods the retention CronJob writes into retention_policies (retention.policies);
- the restic retention of the backup CronJob (backup.retention);
- every external host of the rendered manifests (URLs, *_HOST variables, SMTP hosts) is a
  declared subprocessor, every egress CIDR and every egress DNS name (toFQDNs) belongs to one;
- the register is complete (purpose, legal basis, data, retention, known subprocessors);
- the legal pages of the fronts (LEGAL_CONFIG, global.legal) show these periods,
  subprocessors and recovery objectives;
- service-levels.yaml (RPO / RTO): the backup CronJob runs at least once per RPO;
- technical logs at most their maximum (1 year), files well formed;
- infrastructure of the prod instances (MAIR-293): backups on with a bucket, egress restricted.
  An infrastructure gap fails unless compliance/<org>/accepted-gaps.yaml accepts it with its
  reason (tracked, never silent); an accepted gap no prod instance has any more fails too.

Decisions without `validated` are proposals of Mairie 360: reported as pending, blocking with
--strict. Usage: scripts/check-compliance.py [--strict] [--org <org>] [--rendered <org>/<env>=<file>]
(--rendered skips helm for that instance: tests). Exit 0 / 1 (a mismatch) / 2 (invalid input).
"""
import argparse
import fnmatch
import json
import ipaddress
import os
import re
import subprocess
import sys

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PERIOD = re.compile(r"^(\d+) (day|days|month|months|year|years)$")
URL_HOST = re.compile(r"(?:s3:)?https?://([A-Za-z0-9.-]+)")
REGISTRIES = {"ghcr.io", "docker.io", "quay.io", "registry.k8s.io", "gcr.io", "mcr.microsoft.com"}
FILES = ["register.yaml", "retention.yaml", "subprocessors.yaml", "access.yaml", "deadlines.yaml", "service-levels.yaml"]
HOURS = re.compile(r"^(\d+) hours?$")


class UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader refusing a repeated mapping key: yaml.safe_load keeps the last one silently, so a
    duplicated decision (tables.sessions twice, a gap accepted twice) would replace the first."""

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                raise yaml.constructor.ConstructorError(None, None, f"duplicate key {key!r}", key_node.start_mark)
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


INVALID = object()


def load_decisions(path, label, report):
    """A decision file, or INVALID (reported) when it is not valid YAML or repeats a key."""
    try:
        with open(path, encoding="utf-8") as handle:
            return yaml.load(handle, Loader=UniqueKeyLoader)
    except yaml.YAMLError as error:
        report.error(label, f"invalid YAML: {error}".replace("\n", " "))
        return INVALID


class Report:
    def __init__(self, strict):
        self.strict = strict
        self.errors = []
        self.pending = []
        self.accepted = []

    def error(self, where, message):
        self.errors.append(f"{where}: {message}")

    def unvalidated(self, where, entry):
        if not isinstance(entry, dict) or not entry.get("validated"):
            self.pending.append(where)
        elif not (isinstance(entry["validated"], dict) and entry["validated"].get("date") and entry["validated"].get("by")):
            self.error(where, "validated must be {date, by}")


def months_days(period):
    """'6 months' -> (6, 0), '1 year' -> (12, 0), '10 days' -> (0, 10); None if invalid."""
    match = PERIOD.match(str(period).strip())
    if not match:
        return None
    n, unit = int(match.group(1)), match.group(2)
    if unit.startswith("year"):
        return (12 * n, 0)
    if unit.startswith("month"):
        return (n, 0)
    return (0, n)


def render(org, env):
    instance = os.path.join("clusters", org, "instances", env)
    files = subprocess.run(["./scripts/instance-values.sh", instance], cwd=ROOT, check=True, capture_output=True, text=True).stdout.split()
    args = ["helm", "template", "r", "./charts/mairie360-stack"]
    for f in files:
        args += ["-f", f]
    return subprocess.run(args, cwd=ROOT, check=True, capture_output=True, text=True).stdout


def documents(text):
    return [d for d in yaml.safe_load_all(text) if isinstance(d, dict)]


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from strings(value)


def env_vars(node):
    if isinstance(node, dict):
        if "name" in node and "value" in node and isinstance(node.get("value"), str):
            yield node["name"], node["value"]
        for value in node.values():
            yield from env_vars(value)
    elif isinstance(node, list):
        for value in node:
            yield from env_vars(value)


def cronjob_script(docs, suffix):
    for doc in docs:
        if doc.get("kind") == "CronJob" and doc["metadata"]["name"].endswith(suffix):
            containers = doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"]
            return "\n".join(s for c in containers for s in (c.get("args") or []) + (c.get("command") or []))
    return None


def external_hosts(docs):
    own = set()
    for doc in docs:
        if doc.get("kind") == "Ingress":
            for rule in doc["spec"].get("rules", []):
                if rule.get("host"):
                    own.add(rule["host"].split(".", 1)[1] if "." in rule["host"] else rule["host"])
    hosts = set()
    for doc in docs:
        if doc.get("kind") in ("Ingress", "Certificate", "CiliumNetworkPolicy", "NetworkPolicy"):
            continue
        for text in strings(doc):
            hosts.update(URL_HOST.findall(text))
            hosts.update(re.findall(r'"host"\s*:\s*"([A-Za-z0-9.-]+)"', text))
        for name, value in env_vars(doc):
            if name.endswith("_HOST") and re.fullmatch(r"[A-Za-z0-9.-]+", value):
                hosts.add(value)
    def internal(host):
        if "." not in host or host == "localhost" or host.endswith((".svc", ".svc.cluster.local", ".cluster.local", ".local")):
            return True
        try:
            return ipaddress.ip_address(host).is_private
        except ValueError:
            pass
        return any(host == d or host.endswith("." + d) for d in own) or host in REGISTRIES
    return sorted(h.lower() for h in hosts if not internal(h.lower()))


def egress_cidrs(docs):
    cidrs = set()
    for doc in docs:
        if doc.get("kind") == "CiliumNetworkPolicy":
            for rule in (doc.get("spec") or {}).get("egress", []) or []:
                cidrs.update(rule.get("toCIDR", []) or [])
                cidrs.update(c.get("cidr") for c in rule.get("toCIDRSet", []) or [] if c.get("cidr"))
    return cidrs


def egress_fqdns(docs):
    """Names and patterns the CiliumNetworkPolicies open (toFQDNs)."""
    names = set()
    for doc in docs:
        if doc.get("kind") == "CiliumNetworkPolicy":
            for rule in (doc.get("spec") or {}).get("egress", []) or []:
                for entry in rule.get("toFQDNs", []) or []:
                    names.update(v.lower() for v in (entry.get("matchName"), entry.get("matchPattern")) if v)
    return names


def fqdn_declared(name, patterns):
    """A name or pattern is declared when a subprocessor host pattern covers it."""
    return any(name == p.lower() or fnmatch.fnmatch(name, p.lower()) for p in patterns)


def infrastructure_gaps(docs):
    """Gaps of a prod instance's manifests (MAIR-293): [(id, message)]."""
    gaps = []
    egress = False
    for doc in docs:
        if doc.get("kind") == "NetworkPolicy" and doc["metadata"]["name"].endswith("-default-deny"):
            egress = "Egress" in (doc["spec"].get("policyTypes") or [])
    if not egress:
        gaps.append(("egress-not-restricted", "egress is not denied by default (global.networkPolicy.egressDefaultDeny)"))
    repositories = [v for doc in docs if doc.get("kind") == "CronJob" for n, v in env_vars(doc) if n == "RESTIC_REPOSITORY"]
    if not repositories:
        gaps.append(("backups-off", "no backup CronJob with a RESTIC_REPOSITORY (backup.enabled)"))
    elif any(not re.search(r"https?://[^/]+/[^/]+", r) for r in repositories):
        gaps.append(("backups-no-bucket", "the backup repository names no bucket (backup.s3.bucket)"))
    return gaps


def hours(period):
    match = HOURS.match(str(period or ""))
    return int(match.group(1)) if match else None


def backup_gap_hours(schedule):
    """Longest gap, in hours, between two runs of a daily cron schedule ('M H * * *'), or None."""
    fields = str(schedule or "").split()
    if len(fields) != 5 or fields[2:] != ["*", "*", "*"] or not fields[0].isdigit():
        return None
    hour = fields[1]
    if hour == "*":
        return 1
    if re.fullmatch(r"\*/\d+", hour):
        step = int(hour[2:])
        runs = list(range(0, 24, step))
    elif re.fullmatch(r"\d+(,\d+)*", hour):
        runs = sorted({int(h) for h in hour.split(",")})
    else:
        return None
    if not runs or runs[-1] > 23:
        return None
    return max(b - a for a, b in zip(runs, runs[1:] + [runs[0] + 24]))


def cronjob_schedule(docs, suffix):
    for doc in docs:
        if doc.get("kind") == "CronJob" and doc["metadata"]["name"].endswith(suffix):
            return doc["spec"].get("schedule")
    return None


def legal_config(docs):
    for name, value in env_vars(docs):
        if name == "LEGAL_CONFIG":
            return value
    return None


def cockpit_logs_retention(docs):
    """(logs are sent to Cockpit, retention days declared on the collector or None) (MAIR-1363)."""
    sends = any("otlphttp/cockpit-logs" in (d.get("data") or {}).get("config.yaml", "") for d in docs if d.get("kind") == "ConfigMap")
    days = None
    for doc in docs:
        if doc.get("kind") == "Deployment":
            value = (doc["metadata"].get("annotations") or {}).get("mairie360.fr/cockpit-logs-retention-days")
            if value is not None:
                days = value
    return sends, days


def period_days(period):
    """A '<n> day(s)|month(s)|year(s)' period in days (a month is 30.4375 days), or None."""
    parsed = months_days(period)
    return None if parsed is None else round(parsed[0] * 30.4375) + parsed[1]


def check_cockpit_logs(label, docs, retention, report):
    """The logs kept by Cockpit must not outlive the technical logs decision (MAIR-1363)."""
    sends, days = cockpit_logs_retention(docs)
    if not sends:
        return
    if days is None or not str(days).isdigit() or int(days) < 1:
        report.error(label, "the collector sends logs to Cockpit without a valid observability.cockpit.logsRetentionDays "
                            "(the retention of the Cockpit logs data source, mairie360/Infra cockpit_retention_days.logs)")
        return
    decided = (retention.get("technical_logs") or {}).get("period")
    limit = period_days(decided)
    if limit is not None and int(days) > limit:
        report.error(label, f"Cockpit keeps the logs {days} days, retention.yaml decides {decided} for technical_logs")


def check_legal(label, docs, retention, subs, levels, report):
    """The legal pages (MAIR-292) show the periods and subprocessors decided here."""
    raw = legal_config(docs)
    if raw is None:
        report.error(label, "no front gets LEGAL_CONFIG (global.legal): the legal pages cannot show the decisions")
        return
    try:
        legal = json.loads(raw)
    except ValueError:
        report.error(label, "LEGAL_CONFIG is not JSON")
        return
    shown = legal.get("retention") or {}
    decided = {k: (retention.get(k) or {}).get("period") for k in ("technical_logs", "archived_accounts_anonymization")}
    decided.update({t: (e or {}).get("period") for t, e in (retention.get("tables") or {}).items()})
    for key, period in decided.items():
        if months_days(shown.get(key)) != months_days(period):
            report.error(label, f"global.legal.retention.{key} is {shown.get(key)}, retention.yaml decides {period}")
    for key in sorted(set(shown) - set(decided)):
        report.error(label, f"global.legal.retention.{key} is not decided in retention.yaml")
    shown_levels = legal.get("serviceLevels") or {}
    for key in ("rpo", "rto"):
        decided_period = (levels.get(key) or {}).get("period")
        if hours(shown_levels.get(key)) != hours(decided_period):
            report.error(label, f"global.legal.serviceLevels.{key} is {shown_levels.get(key)}, service-levels.yaml decides {decided_period}")
    want = sorted((s.get("name"), s.get("location"), s.get("purpose_fr")) for s in subs.get("subprocessors") or [])
    got = sorted((s.get("name"), s.get("location"), s.get("purpose")) for s in legal.get("subprocessors") or [])
    if want != got:
        report.error(label, "global.legal.subprocessors differ from subprocessors.yaml (name, location, purpose_fr)")


def check_org(org, report, rendered):
    base = os.path.join(ROOT, "compliance", org)
    data = {}
    for name in FILES:
        path = os.path.join(base, name)
        if not os.path.exists(path):
            report.error(f"compliance/{org}", f"{name} is missing")
            continue
        doc = load_decisions(path, f"compliance/{org}/{name}", report)
        if doc is INVALID:
            continue
        if not isinstance(doc, dict) or doc.get("version") != 1:
            report.error(f"compliance/{org}/{name}", "must be a mapping with version: 1")
            continue
        data[name] = doc
    if len(data) < len(FILES):
        return
    retention, subs, register = data["retention.yaml"], data["subprocessors.yaml"], data["register.yaml"]
    levels = data["service-levels.yaml"]
    where = f"compliance/{org}/retention.yaml"

    for key in ("rpo", "rto"):
        if hours((levels.get(key) or {}).get("period")) is None:
            report.error(f"compliance/{org}/service-levels.yaml", f"{key}.period must be '<n> hour(s)'")
        report.unvalidated(f"compliance/{org}/service-levels.yaml {key}", levels.get(key))
    if set(levels.get("applies_to") or []) != set(retention.get("applies_to") or []):
        report.error(f"compliance/{org}/service-levels.yaml", "applies_to must list the instances of retention.yaml")

    tech = retention.get("technical_logs") or {}
    period, maximum = months_days(tech.get("period")), months_days(tech.get("maximum"))
    if period is None or maximum is None:
        report.error(where, "technical_logs.period and maximum must be '<n> day(s)|month(s)|year(s)'")
    elif period > maximum or maximum > (12, 0):
        report.error(where, f"technical_logs: {tech['period']} exceeds its maximum ({tech['maximum']}, at most 1 year)")
    report.unvalidated(f"{where} technical_logs", tech)
    report.unvalidated(f"{where} security_logs", retention.get("security_logs"))
    report.unvalidated(f"{where} archived_accounts_anonymization", retention.get("archived_accounts_anonymization"))
    report.unvalidated(f"{where} backups", retention.get("backups"))
    tables = retention.get("tables") or {}
    for table, entry in tables.items():
        if months_days((entry or {}).get("period")) is None:
            report.error(where, f"tables.{table}.period must be '<n> day(s)|month(s)|year(s)'")
        report.unvalidated(f"{where} tables.{table}", entry)

    names = set()
    for i, sub in enumerate(subs.get("subprocessors") or []):
        label = f"compliance/{org}/subprocessors.yaml subprocessors[{i}]"
        for key in ("name", "purpose", "location"):
            if not isinstance(sub.get(key), str) or not sub[key].strip():
                report.error(label, f"{key} is required")
        names.add(sub.get("name"))
        report.unvalidated(f"{label} ({sub.get('name')})", sub)
    patterns = [h for sub in subs.get("subprocessors") or [] for h in sub.get("hosts") or []]
    declared_cidrs = {c for sub in subs.get("subprocessors") or [] for c in sub.get("cidrs") or []}

    for entry in register.get("processings") or []:
        label = f"compliance/{org}/register.yaml {entry.get('id', '?')}"
        for key in ("purpose", "legal_basis", "retention"):
            if not isinstance(entry.get(key), str) or not entry[key].strip():
                report.error(label, f"{key} is required")
        if not entry.get("data"):
            report.error(label, "data must list the data categories")
        for name in entry.get("subprocessors") or []:
            if name not in names:
                report.error(label, f"subprocessor {name} is not in subprocessors.yaml")
        report.unvalidated(label, entry)
    if not register.get("processings"):
        report.error(f"compliance/{org}/register.yaml", "processings must not be empty")

    deadlines = data["deadlines.yaml"].get("deadlines") or []
    for i, d in enumerate(deadlines):
        label = f"compliance/{org}/deadlines.yaml deadlines[{i}]"
        if not d.get("id") or not d.get("task") or months_days(d.get("every")) is None:
            report.error(label, "needs id, task and every ('<n> day(s)|month(s)|year(s)')")
    # The RTO of service-levels.yaml is a promise: a timed rebuild drill measures it every quarter.
    drill = next((d for d in deadlines if d.get("id") == "rebuild-drill"), None)
    every = months_days((drill or {}).get("every"))
    if drill is None or every is None or every > (3, 0):
        report.error(f"compliance/{org}/deadlines.yaml",
                     "a rebuild-drill deadline at least every 3 months is required (it measures the RTO of service-levels.yaml)")

    accepted_path = os.path.join(base, "accepted-gaps.yaml")
    accepted = {}
    if os.path.exists(accepted_path):
        doc = load_decisions(accepted_path, f"compliance/{org}/accepted-gaps.yaml", report)
        doc = {} if doc is INVALID else doc or {}
        for gap_id, entry in (doc.get("gaps") or {}).items():
            if not isinstance(entry, dict) or not str(entry.get("reason", "")).strip():
                report.error(f"compliance/{org}/accepted-gaps.yaml", f"{gap_id}: reason is required")
            else:
                accepted[gap_id] = entry
                report.unvalidated(f"compliance/{org}/accepted-gaps.yaml {gap_id}", entry)

    used_gaps, checked_prod = set(), False
    for env in retention.get("applies_to") or []:
        label = f"clusters/{org}/instances/{env}"
        key = f"{org}/{env}"
        try:
            if key in rendered:
                with open(rendered[key], encoding="utf-8") as handle:
                    text = handle.read()
            else:
                text = render(org, env)
        except (subprocess.CalledProcessError, OSError) as error:
            report.error(label, f"cannot render the instance: {getattr(error, 'stderr', error)}")
            continue
        docs = documents(text)
        script = cronjob_script(docs, "-retention")
        if script is None:
            report.error(label, "the retention CronJob is not rendered (retention.enabled) while retention.yaml decides periods")
        else:
            applied = dict((t, p) for p, t in re.findall(r"INTERVAL '([^']+)' WHERE table_name = '([a-z0-9_]+)'", script))
            for table, entry in tables.items():
                want = months_days((entry or {}).get("period"))
                if table not in applied:
                    report.error(label, f"retention.policies has no period for {table} (decided: {entry.get('period')})")
                elif months_days(applied[table]) != want:
                    report.error(label, f"retention.policies.{table} is {applied[table]}, retention.yaml decides {entry.get('period')}")
            for table in sorted(set(applied) - set(tables)):
                report.error(label, f"retention.policies.{table} is not decided in retention.yaml")
        backups = retention.get("backups") or {}
        script = cronjob_script(docs, "-backup")
        if script is None:
            report.error(label, "the backup CronJob is not rendered (backup.enabled) while retention.yaml decides backups")
        else:
            for flag, key_name in (("hourly", "keep_hourly"), ("daily", "keep_daily"), ("weekly", "keep_weekly"), ("monthly", "keep_monthly")):
                found = set(re.findall(rf"--keep-{flag} (\d+)", script))
                if found != {str(backups.get(key_name))}:
                    report.error(label, f"backup.retention keep {flag} is {', '.join(sorted(found)) or 'unset'}, retention.yaml decides {backups.get(key_name)}")
        rpo = hours((levels.get("rpo") or {}).get("period"))
        schedule = cronjob_schedule(docs, "-backup")
        gap = backup_gap_hours(schedule)
        if schedule is not None and gap is None:
            report.error(label, f"backup.schedule {schedule!r} cannot be checked against the RPO (use 'M H * * *')")
        elif gap is not None and rpo is not None and gap > rpo:
            report.error(label, f"backup.schedule {schedule!r} leaves {gap} h between two backups, service-levels.yaml decides an RPO of {rpo} h")
        check_legal(label, docs, retention, subs, levels, report)
        check_cockpit_logs(label, docs, retention, report)
        for host in external_hosts(docs):
            if not any(fnmatch.fnmatch(host, p.lower()) for p in patterns):
                report.error(label, f"external host {host} is not a declared subprocessor (subprocessors.yaml)")
        for cidr in sorted(egress_cidrs(docs) - declared_cidrs):
            report.error(label, f"egress rule to {cidr} belongs to no declared subprocessor")
        for name in sorted(egress_fqdns(docs)):
            if not fqdn_declared(name, patterns):
                report.error(label, f"egress rule to {name} belongs to no declared subprocessor (subprocessors.yaml)")
        if env == "prod":
            checked_prod = True
            for gap_id, message in infrastructure_gaps(docs):
                used_gaps.add(gap_id)
                if gap_id in accepted:
                    report.accepted.append(f"{label}: {gap_id} ({accepted[gap_id]['reason']})")
                else:
                    report.error(label, f"{gap_id}: {message} (fix it, or accept it in accepted-gaps.yaml with its reason)")
    # An accepted gap that is fixed must leave the file, or it would hide its return.
    if checked_prod:
        for gap_id in sorted(set(accepted) - used_gaps):
            report.error(f"compliance/{org}/accepted-gaps.yaml", f"{gap_id} is accepted but no prod instance has it any more: remove the entry")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--strict", action="store_true", help="pending validations are blocking")
    parser.add_argument("--org", action="append", help="only this org (repeatable)")
    parser.add_argument("--rendered", action="append", default=[], help="<org>/<env>=<rendered manifests file>")
    args = parser.parse_args(argv)
    rendered = dict(r.split("=", 1) for r in args.rendered)
    base = os.path.join(ROOT, "compliance")
    orgs = args.org or sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d)))
    missing = [o for o in sorted(os.listdir(os.path.join(ROOT, "clusters"))) if not o.startswith("_") and o not in os.listdir(base)]
    report = Report(args.strict)
    for org in missing if not args.org else []:
        report.error(f"clusters/{org}", f"no compliance/{org}/ decisions for this org")
    for org in orgs:
        check_org(org, report, rendered)
    for message in report.errors:
        print(f"::error title=GDPR compliance::{message}")
    level = "error" if args.strict else "warning"
    for where in report.pending:
        print(f"::{level} title=GDPR compliance::{where}: not validated by the mairie yet")
    for gap in report.accepted:
        print(f"::warning title=GDPR compliance::accepted gap {gap}")
    print(f"GDPR compliance: {len(report.errors)} mismatch(es), {len(report.accepted)} accepted gap(s), {len(report.pending)} decision(s) pending validation.")
    return 1 if report.errors or (args.strict and report.pending) else 0


if __name__ == "__main__":
    sys.exit(main())
