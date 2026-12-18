"""Tests of scripts/check-compliance.py (MAIR-294): python3 -m unittest discover tests/compliance."""
import importlib.util
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
spec = importlib.util.spec_from_file_location("check_compliance", os.path.join(REPO, "scripts", "check-compliance.py"))
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def render(env="prod"):
    files = subprocess.run(["./scripts/instance-values.sh", f"clusters/mairie360/instances/{env}"], cwd=REPO, check=True, capture_output=True, text=True).stdout.split()
    args = ["helm", "template", "r", "./charts/mairie360-stack"]
    for f in files:
        args += ["-f", f]
    return subprocess.run(args, cwd=REPO, check=True, capture_output=True, text=True).stdout


class CheckComplianceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rendered = render()

    def setUp(self):
        self.root = tempfile.mkdtemp()
        shutil.copytree(os.path.join(REPO, "compliance", "mairie360"), os.path.join(self.root, "compliance", "mairie360"))
        os.makedirs(os.path.join(self.root, "clusters", "mairie360"))
        self.file = os.path.join(self.root, "prod.yaml")
        with open(self.file, "w", encoding="utf-8") as handle:
            handle.write(self.rendered)
        check.ROOT = self.root
        # Only prod is rendered here (once, setUpClass).
        self.edit("retention.yaml", "applies_to: [dev, staging, prod]", "applies_to: [prod]")
        self.edit("service-levels.yaml", "applies_to: [dev, staging, prod]", "applies_to: [prod]")

    def tearDown(self):
        shutil.rmtree(self.root)
        check.ROOT = REPO

    def edit(self, name, old, new):
        path = os.path.join(self.root, "compliance", "mairie360", name)
        text = open(path, encoding="utf-8").read()
        self.assertIn(old, text)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text.replace(old, new))

    def open_egress(self):
        """The rendered prod as if egress were not denied by default (default-deny without Egress)."""
        docs = self.rendered.split("\n---\n")
        for i, doc in enumerate(docs):
            if "kind: NetworkPolicy" in doc and "-default-deny\n" in doc:
                # Helm versions differ on the trailing newline of a document.
                body = doc.rstrip("\n")
                self.assertTrue(body.endswith("    - Ingress\n    - Egress"))
                docs[i] = body[: -len("\n    - Egress")] + doc[len(body):]
        with open(self.file, "w", encoding="utf-8") as handle:
            handle.write("\n---\n".join(docs))

    def accept(self, *gap_ids):
        path = os.path.join(self.root, "compliance", "mairie360", "accepted-gaps.yaml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("version: 1\ngaps:\n" + "".join(f"  {g}:\n    reason: test\n" for g in gap_ids))

    def run_check(self, strict=False):
        report = check.Report(strict)
        check.check_org("mairie360", report, {"mairie360/prod": self.file})
        return report

    def test_the_current_configuration_follows_the_decisions(self):
        report = self.run_check()
        self.assertEqual(report.errors, [])
        self.assertTrue(report.pending, "nothing is validated by a mairie yet")

    def test_a_period_not_applied_by_the_configuration_fails(self):
        self.edit("retention.yaml", 'sessions: {period: "6 months"', 'sessions: {period: "3 months"')
        self.assertIn("retention.policies.sessions is 6 months, retention.yaml decides 3 months", " ".join(self.run_check().errors))

    def test_a_backup_retention_not_applied_fails(self):
        self.edit("retention.yaml", "keep_daily: 7", "keep_daily: 30")
        self.assertIn("keep daily is 7, retention.yaml decides 30", " ".join(self.run_check().errors))

    def test_mair_630_hourly_backup_retention_not_applied_fails(self):
        self.edit("retention.yaml", "keep_hourly: 8", "keep_hourly: 4")
        self.assertIn("keep hourly is 8, retention.yaml decides 4", " ".join(self.run_check().errors))

    def test_mair_629_backups_rarer_than_the_rpo_fail(self):
        self.edit("service-levels.yaml", 'rpo: {period: "6 hours"', 'rpo: {period: "4 hours"')
        self.assertIn("backup.schedule '0 */6 * * *' leaves 6 h between two backups, service-levels.yaml decides an RPO of 4 h",
                      " ".join(self.run_check().errors))

    def test_mair_629_the_legal_pages_must_show_the_recovery_objectives(self):
        self.edit("service-levels.yaml", 'rto: {period: "2 hours"', 'rto: {period: "4 hours"')
        self.assertIn("global.legal.serviceLevels.rto is 2 hours, service-levels.yaml decides 4 hours",
                      " ".join(self.run_check().errors))

    def test_mair_629_a_missing_or_malformed_objective_fails(self):
        self.edit("service-levels.yaml", 'rpo: {period: "6 hours"', 'rpo: {period: "6 h"')
        self.assertIn("rpo.period must be '<n> hour(s)'", " ".join(self.run_check().errors))
        os.remove(os.path.join(self.root, "compliance", "mairie360", "service-levels.yaml"))
        self.assertIn("service-levels.yaml is missing", " ".join(self.run_check().errors))

    def test_mair_633_a_quarterly_rebuild_drill_is_required(self):
        self.edit("deadlines.yaml", "  - id: rebuild-drill\n", "  - id: other-drill\n")
        self.assertIn("a rebuild-drill deadline at least every 3 months is required", " ".join(self.run_check().errors))

    def test_mair_633_a_rebuild_drill_rarer_than_a_quarter_fails(self):
        path = os.path.join(self.root, "compliance", "mairie360", "deadlines.yaml")
        text = open(path, encoding="utf-8").read()
        start = text.index("  - id: rebuild-drill")
        end = text.index("  - id:", start + 1)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text[:start] + text[start:end].replace('every: "3 months"', 'every: "6 months"') + text[end:])
        self.assertIn("a rebuild-drill deadline at least every 3 months is required", " ".join(self.run_check().errors))

    def test_mair_629_backup_gap_of_a_schedule(self):
        self.assertEqual(check.backup_gap_hours("0 */6 * * *"), 6)
        self.assertEqual(check.backup_gap_hours("0 3 * * *"), 24)
        self.assertEqual(check.backup_gap_hours("0 1,13,15 * * *"), 12)
        self.assertEqual(check.backup_gap_hours("15 * * * *"), 1)
        self.assertIsNone(check.backup_gap_hours("0 3 * * 0"), "weekly: not a daily schedule")
        self.assertIsNone(check.backup_gap_hours("0 1-5 * * *"))

    def test_an_undeclared_external_host_fails(self):
        self.edit("subprocessors.yaml", 'hosts: [s3.fr-par.scw.cloud, "*.s3.fr-par.scw.cloud", api.scaleway.com]', "hosts: [api.scaleway.com]")
        errors = " ".join(self.run_check().errors)
        self.assertIn("external host s3.fr-par.scw.cloud is not a declared subprocessor", errors)
        self.assertIn("egress rule to *.s3.fr-par.scw.cloud belongs to no declared subprocessor", errors)

    def test_technical_logs_are_at_most_one_year(self):
        self.edit("retention.yaml", 'period: "1 year"\n  maximum: "1 year"', 'period: "2 years"\n  maximum: "2 years"')
        self.assertIn("exceeds its maximum", " ".join(self.run_check().errors))

    def test_an_incomplete_register_fails(self):
        self.edit("register.yaml", "    legal_basis: public task (GDPR art. 6.1.e), management of the town hall's staff\n", "")
        self.assertIn("accounts: legal_basis is required", " ".join(self.run_check().errors))

    def test_a_duplicated_decision_fails(self):
        self.edit("retention.yaml", '  sessions: {period: "6 months", validated: null}\n',
                  '  sessions: {period: "6 months", validated: null}\n  sessions: {period: "3 months", validated: null}\n')
        self.assertIn("duplicate key 'sessions'", " ".join(self.run_check().errors))

    def test_a_gap_accepted_twice_fails(self):
        self.accept("egress-not-restricted", "egress-not-restricted")
        self.assertIn("duplicate key 'egress-not-restricted'", " ".join(self.run_check().errors))

    def test_an_infrastructure_gap_fails_unless_accepted(self):
        self.open_egress()
        self.assertIn("egress-not-restricted", " ".join(self.run_check().errors))

    def test_an_accepted_gap_is_reported_not_failed(self):
        self.open_egress()
        self.accept("egress-not-restricted")
        report = self.run_check()
        self.assertEqual(report.errors, [])
        self.assertIn("egress-not-restricted", " ".join(report.accepted))

    def test_mair_1300_prod_denies_egress_without_accepted_gap(self):
        report = self.run_check()
        self.assertEqual(report.errors, [])
        self.assertEqual(report.accepted, [])
        self.assertEqual(check.infrastructure_gaps(check.documents(self.rendered)), [])

    def test_mair_1300_a_fixed_gap_left_accepted_fails(self):
        self.accept("egress-not-restricted")
        self.assertIn("egress-not-restricted is accepted but no prod instance has it any more", " ".join(self.run_check().errors))

    def test_mair_1300_every_egress_name_is_a_declared_subprocessor(self):
        self.assertTrue({"smtp.resend.com", "api.resend.com", "s3.fr-par.scw.cloud", "*.s3.fr-par.scw.cloud", "api.scaleway.com"}
                        <= check.egress_fqdns(check.documents(self.rendered)))
        self.edit("subprocessors.yaml", "hosts: [smtp.resend.com, api.resend.com]", "hosts: [smtp.resend.com]")
        self.assertIn("egress rule to api.resend.com belongs to no declared subprocessor", " ".join(self.run_check().errors))

    def test_mair_1300_an_egress_pattern_needs_a_pattern_covering_it(self):
        self.assertTrue(check.fqdn_declared("*.s3.fr-par.scw.cloud", ["*.s3.fr-par.scw.cloud"]))
        self.assertTrue(check.fqdn_declared("x.metrics.cockpit.fr-par.scw.cloud", ["*.cockpit.fr-par.scw.cloud"]))
        self.assertFalse(check.fqdn_declared("*.s3.fr-par.scw.cloud", ["s3.fr-par.scw.cloud"]))
        self.assertFalse(check.fqdn_declared("*", ["*.cockpit.fr-par.scw.cloud"]))

    def test_infrastructure_gaps_of_the_manifests(self):
        deny = {"kind": "NetworkPolicy", "metadata": {"name": "r-default-deny"}, "spec": {"policyTypes": ["Ingress", "Egress"]}}
        backup = {"kind": "CronJob", "metadata": {"name": "r-backup"}, "spec": {"env": [{"name": "RESTIC_REPOSITORY", "value": "s3:https://s3.fr-par.scw.cloud/bucket"}]}}
        self.assertEqual(check.infrastructure_gaps([deny, backup]), [])
        no_bucket = {"kind": "CronJob", "metadata": {"name": "r-backup"}, "spec": {"env": [{"name": "RESTIC_REPOSITORY", "value": "s3:https://s3.fr-par.scw.cloud/"}]}}
        self.assertEqual([g[0] for g in check.infrastructure_gaps([no_bucket])], ["egress-not-restricted", "backups-no-bucket"])
        self.assertEqual([g[0] for g in check.infrastructure_gaps([deny])], ["backups-off"])

    def test_the_legal_pages_must_show_the_decided_periods(self):
        self.edit("retention.yaml", 'connection_logs: {period: "1 year"', 'connection_logs: {period: "2 years"')
        errors = " ".join(self.run_check().errors)
        self.assertIn("global.legal.retention.connection_logs is 1 year, retention.yaml decides 2 years", errors)

    def test_mair_1427_the_new_tables_must_follow_the_decisions(self):
        # The retention CronJob and the legal pages carry the periods of the two MAIR-1427 tables.
        self.edit("retention.yaml", 'session_security_alerts: {period: "1 year"', 'session_security_alerts: {period: "2 years"')
        self.edit("retention.yaml", 'messaging_moderation_log: {period: "3 years"', 'messaging_moderation_log: {period: "5 years"')
        errors = " ".join(self.run_check().errors)
        self.assertIn("retention.policies.session_security_alerts is 1 year, retention.yaml decides 2 years", errors)
        self.assertIn("retention.policies.messaging_moderation_log is 3 years, retention.yaml decides 5 years", errors)
        self.assertIn("global.legal.retention.session_security_alerts is 1 year, retention.yaml decides 2 years", errors)
        self.assertIn("global.legal.retention.messaging_moderation_log is 3 years, retention.yaml decides 5 years", errors)

    def test_mair_1427_a_decided_table_without_a_period_in_the_cronjob_fails(self):
        self.edit("retention.yaml", '  users_audit_log: {period: "10 years", validated: null}\n',
                  '  users_audit_log: {period: "10 years", validated: null}\n  extra_table: {period: "1 year", validated: null}\n')
        self.assertIn("retention.policies has no period for extra_table", " ".join(self.run_check().errors))

    def test_the_legal_pages_must_list_the_subprocessors(self):
        self.edit("subprocessors.yaml", 'purpose_fr: "envoi des e-mails', 'purpose_fr: "envoi de tous les e-mails')
        self.assertIn("global.legal.subprocessors differ", " ".join(self.run_check().errors))

    # MAIR-1363: the logs Cockpit keeps follow the technical_logs decision.
    @staticmethod
    def collector(days, logs=True):
        annotations = {} if days is None else {"mairie360.fr/cockpit-logs-retention-days": days}
        return [
            {"kind": "ConfigMap", "data": {"config.yaml": "exporters:\n  otlphttp/cockpit-logs:\n" if logs else "exporters: {}\n"}},
            {"kind": "Deployment", "metadata": {"annotations": annotations}},
        ]

    def cockpit_errors(self, docs, period="1 year"):
        report = check.Report(False)
        check.check_cockpit_logs("lbl", docs, {"technical_logs": {"period": period}}, report)
        return " ".join(report.errors)

    def test_mair_1363_thirty_days_of_cockpit_logs_follow_a_one_year_decision(self):
        self.assertEqual(self.cockpit_errors(self.collector("30")), "")

    def test_mair_1363_cockpit_keeping_logs_longer_than_the_decision_fails(self):
        self.assertIn("Cockpit keeps the logs 400 days, retention.yaml decides 1 year", self.cockpit_errors(self.collector("400")))
        self.assertIn("Cockpit keeps the logs 30 days, retention.yaml decides 7 days", self.cockpit_errors(self.collector("30"), "7 days"))
        self.assertEqual(self.cockpit_errors(self.collector("365")), "")

    def test_mair_1363_logs_sent_without_a_declared_retention_fail(self):
        self.assertIn("without a valid observability.cockpit.logsRetentionDays", self.cockpit_errors(self.collector(None)))
        self.assertIn("without a valid observability.cockpit.logsRetentionDays", self.cockpit_errors(self.collector("soon")))

    def test_mair_1363_no_logs_sent_nothing_to_check(self):
        self.assertEqual(self.cockpit_errors(self.collector(None, logs=False)), "")

    def test_mair_1363_the_cockpit_purpose_names_the_logs_and_the_ip_addresses(self):
        text = open(os.path.join(REPO, "compliance", "mairie360", "subprocessors.yaml"), encoding="utf-8").read()
        self.assertIn("technical and security logs", text)
        self.assertIn("adresses IP", text)


if __name__ == "__main__":
    unittest.main()
