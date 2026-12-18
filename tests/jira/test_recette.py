"""Prod gate on the acceptance (MAIR-1459) and the prod feature flags (MAIR-1460)."""
import importlib.util
import io
import os
import tempfile
import shutil
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).parents[2]
spec = importlib.util.spec_from_file_location("recette", ROOT / "scripts" / "recette.py")
recette = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recette)
sync = recette.sync

PROD = """
global:
  features:
    allForbidden: true
    # BEGIN features.enabled (scripts/recette.py)
    enabled: {enabled}
    # END features.enabled
APIs:
  instances:
    mairie360-api:
      image: {{ repository: ghcr.io/mairie360/mairie360-api, tag: "{tag}" }}
"""

REGISTRY = """
features:
  budget-tracking:
    description: Budget des projets
    tickets: [MAIR-20, MAIR-21]
"""


def status(key, *rec, labels=(), found=True):
    """A ticket of n8n's status answer; rec = ("REC-1", "Prêt"[, labels])."""
    return {"key": key, "found": found, "labels": list(labels),
            "rec": [{"key": r[0], "status": r[1], "labels": list(r[2]) if len(r) > 2 else []} for r in rec]}


class FakeGitHub:
    def __init__(self, messages, status="ahead", truncated=False):
        self.messages, self.status, self.truncated = messages, status, truncated

    def compare(self, repo, base, head):
        return self.status, self.messages, self.truncated


class Args:
    def __init__(self, exception=""):
        self.current, self.promoted, self.exception, self.run_url = "old", "new", exception, ""
        self.out = []

    def write(self, text):
        self.out.append(text)


class GateTest(unittest.TestCase):
    def setUp(self):
        self.env = dict(os.environ)
        os.environ["N8N_WEBHOOK_SECRET"] = "secret-de-test"
        os.environ.pop("N8N_RECETTE_URL", None)
        self.files = {
            ("old", "clusters/_base/prod.yaml"): PROD.format(enabled="[]", tag="1.0.0"),
            ("new", "clusters/_base/prod.yaml"): PROD.format(enabled="[]", tag="1.1.0"),
            ("new", "features.yaml"): REGISTRY,
        }
        # The Helm render of each commit (rendered_images): nothing unless a test adds it.
        self.renders = {"old": {}, "new": {}}
        self.calls = []

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)

    def run_gate(self, messages, tickets, exception="", fail=None, github=None, current="old"):
        def post(url, secret, payload):
            self.calls.append(payload)
            if fail:
                raise sync.Error(fail)
            return {"tickets": [t for t in tickets if t["key"] in payload["keys"]]}

        args = Args(exception)
        args.current = current
        with redirect_stdout(io.StringIO()) as out:
            code = recette.gate(args, github or FakeGitHub(messages), post,
                                lambda rev, path: self.files.get((rev, path)), lambda rev: self.renders[rev])
        return code, "".join(args.out), out.getvalue()

    def test_a_delivered_ticket_not_validated_blocks(self):
        code, summary, log = self.run_gate(["feat: MAIR-10 thing"], [status("MAIR-10", ("REC-5", "Staging"))])
        self.assertEqual(code, 1)
        self.assertIn("| MAIR-10 | REC-5 : Staging | **bloquant** |", summary)
        self.assertIn("Promotion refusée : MAIR-10", summary)
        self.assertIn("::error title=Recette::tickets livrés non validés : MAIR-10", log)
        self.assertEqual(self.calls[0]["mode"], "status")
        self.assertTrue(self.calls[0]["dry_run"], "an older workflow must move nothing")

    def test_a_ticket_not_moved_to_rec_counts_as_not_validated(self):
        code, summary, _ = self.run_gate(["fix: MAIR-11 bug"], [status("MAIR-11")])
        self.assertEqual(code, 1)
        self.assertIn("pas de ticket de recette (REC)", summary)

    def test_validated_tickets_pass(self):
        code, summary, _ = self.run_gate(["feat: MAIR-10 a", "fix: MAIR-11 b"], [
            status("MAIR-10", ("REC-5", "Prêt")), status("MAIR-11", ("REC-6", "En prod"))])
        self.assertEqual(code, 0)
        self.assertIn("| MAIR-10 | REC-5 : Prêt | validé |", summary)

    def test_a_moved_ticket_is_its_own_rec_ticket(self):
        code, _, _ = self.run_gate(["feat: MAIR-1411 qa"], [status("MAIR-1411", ("REC-50", "Prêt"))])
        self.assertEqual(code, 0)

    def test_obsolete_rec_tickets_are_left_out(self):
        code, summary, _ = self.run_gate(["feat: MAIR-10 a"], [
            status("MAIR-10", ("REC-5", "A tester", ["obsolete"]), ("REC-9", "Prêt"))])
        self.assertEqual(code, 0)
        code, _, _ = self.run_gate(["feat: MAIR-10 a"], [status("MAIR-10", ("REC-5", "Prêt", ["obsolete"]))])
        self.assertEqual(code, 1)

    def test_technical_commits_are_exempt_without_asking_jira(self):
        code, summary, _ = self.run_gate(
            ["ci: MAIR-30 pipeline", "test: MAIR-30 more", "chore(deps): MAIR-31 bump", "docs: MAIR-32 readme"], [])
        self.assertEqual(code, 0)
        self.assertEqual(self.calls, [], "no status needed")
        self.assertIn("| MAIR-30 | — | exempté (commits ci, test) |", summary)

    def test_one_functional_commit_is_enough_to_need_the_acceptance(self):
        code, _, _ = self.run_gate(["chore: MAIR-30 a", "fix: MAIR-30 b"], [status("MAIR-30", ("REC-1", "A tester"))])
        self.assertEqual(code, 1)

    def test_a_commit_without_type_is_not_exempt(self):
        code, _, _ = self.run_gate(["Merge MAIR-33"], [status("MAIR-33")])
        self.assertEqual(code, 1)

    def test_the_hors_recette_label_exempts(self):
        code, summary, _ = self.run_gate(["fix: MAIR-12 align"], [status("MAIR-12", labels=["hors-recette"])])
        self.assertEqual(code, 0)
        self.assertIn("exempté (label `hors-recette`)", summary)
        code, _, _ = self.run_gate(["fix: MAIR-12 align"], [status("MAIR-12", ("REC-3", "A tester", ["hors-recette"]))])
        self.assertEqual(code, 0)

    def test_an_exception_turns_the_refusal_into_a_warning(self):
        code, summary, log = self.run_gate(["fix: MAIR-10 hotfix"], [status("MAIR-10", ("REC-5", "A tester"))],
                                           exception="correctif urgent, recette MAIR-99")
        self.assertEqual(code, 0)
        self.assertIn("**Exception**", summary)
        self.assertIn("correctif urgent, recette MAIR-99", summary)
        self.assertIn("::warning title=Recette::", log)

    def test_jira_unreachable_refuses_even_with_an_exception(self):
        code, summary, log = self.run_gate(["feat: MAIR-10 a"], [], exception="urgent", fail="POST: HTTP 500")
        self.assertEqual(code, 1)
        self.assertIn("Statuts REC illisibles", summary)

    def test_without_the_n8n_secret_the_gate_refuses(self):
        os.environ.pop("N8N_WEBHOOK_SECRET")
        code, _, log = self.run_gate(["feat: MAIR-10 a"], [])
        self.assertEqual(code, 1)
        self.assertIn("N8N_WEBHOOK_SECRET", log)

    def test_an_older_workflow_without_status_mode_is_refused(self):
        def post(url, secret, payload):
            return {"plan": [], "moved": []}

        with redirect_stdout(io.StringIO()):
            with self.assertRaises(sync.Error):
                recette.read_statuses({"MAIR-10"}, post)

    def test_a_ticket_behind_a_flag_off_in_prod_does_not_block(self):
        code, summary, _ = self.run_gate(["feat: MAIR-20 budget"], [])
        self.assertEqual(code, 0)
        self.assertIn("derrière le flag `budget-tracking` (désactivé en prod)", summary)
        self.assertEqual(self.calls, [])

    def test_a_flag_turned_on_in_prod_needs_all_its_tickets_validated(self):
        self.files[("new", "clusters/_base/prod.yaml")] = PROD.format(enabled="[budget-tracking]", tag="1.1.0")
        tickets = [status("MAIR-20", ("REC-7", "Prêt")), status("MAIR-21", ("REC-8", "Staging"))]
        code, summary, log = self.run_gate(["feat: MAIR-20 budget"], tickets, exception="ne couvre pas les flags")
        self.assertEqual(code, 1)
        self.assertIn("flag `budget-tracking` activé en prod mais pas validé : MAIR-21 (REC-8 : Staging)", summary)
        tickets[1] = status("MAIR-21", ("REC-8", "En prod"))
        code, _, _ = self.run_gate(["feat: MAIR-20 budget"], tickets)
        self.assertEqual(code, 0)

    def test_an_unknown_flag_in_the_prod_list_is_refused(self):
        self.files[("new", "clusters/_base/prod.yaml")] = PROD.format(enabled="[ghost]", tag="1.1.0")
        code, summary, _ = self.run_gate(["chore: MAIR-1 x"], [])
        self.assertEqual(code, 1)
        self.assertIn("`ghost` of the prod list is not declared", summary)


    def test_a_truncated_comparison_is_refused(self):
        # Only a `chore` is visible: the commits GitHub left out could hold the `fix` of MAIR-10.
        github = FakeGitHub(["chore: MAIR-10 deps"], truncated=True)
        code, summary, log = self.run_gate(None, [], github=github)
        self.assertEqual(code, 1)
        self.assertIn("`mairie360-api` : comparaison tronquée (1.0.0 -> 1.1.0)", summary)
        self.assertIn("::error title=Recette::livraisons non évaluées", log)

    def test_a_new_image_is_not_assessed_and_refused(self):
        self.files[("old", "clusters/_base/prod.yaml")] = "global: {features: {allForbidden: true, enabled: []}}\n"
        code, summary, _ = self.run_gate(["feat: MAIR-10 a"], [])
        self.assertEqual(code, 1)
        self.assertIn("Livraisons non évaluées", summary)
        self.assertIn("tag sans commit (None -> 1.1.0)", summary)

    def test_a_moved_image_repository_is_not_assessed_and_refused(self):
        # Same name and tag, another registry path: the cluster would run another artifact.
        self.files[("new", "clusters/_base/prod.yaml")] = PROD.format(enabled="[]", tag="1.0.0").replace(
            "ghcr.io/mairie360/mairie360-api", "ghcr.io/someone-else/mairie360-api")
        code, summary, log = self.run_gate([], [])
        self.assertEqual(code, 1)
        self.assertIn("`APIs.instances.mairie360-api` : dépôt d'image changé (ghcr.io/mairie360/mairie360-api -> "
                      "ghcr.io/someone-else/mairie360-api)", summary)
        self.assertIn("::error title=Recette::livraisons non évaluées", log)
        code, _, _ = self.run_gate([], [], exception="registre déplacé, image vérifiée à la main")
        self.assertEqual(code, 0)

    def test_a_repository_without_a_tag_of_its_own_is_compared_too(self):
        # retention takes its tag from the chart: setting only its repository runs another image.
        old = PROD.format(enabled="[]", tag="1.0.0")
        self.files[("old", "clusters/_base/prod.yaml")] = old + "retention:\n  image: {}\n"
        self.files[("new", "clusters/_base/prod.yaml")] = old + "retention:\n  image: {repository: docker.io/x/postgres}\n"
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 1)
        self.assertIn("`retention` : dépôt d'image changé (défaut du chart -> docker.io/x/postgres)", summary)

    def test_a_repository_only_block_added_where_the_chart_default_ran(self):
        base = PROD.format(enabled="[]", tag="1.0.0")
        self.files[("new", "clusters/_base/prod.yaml")] = base + "retention:\n  image: {repository: docker.io/x/postgres}\n"
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 1)
        self.assertIn("`retention` : dépôt d'image changé (défaut du chart -> docker.io/x/postgres)", summary)
        code, _, _ = self.run_gate([], [], exception="image retention vérifiée à la main")
        self.assertEqual(code, 0)

    def test_an_instance_turned_on_is_not_assessed(self):
        base = PROD.format(enabled="[]", tag="1.0.0")
        extra = "BFFs:\n  instances:\n    old-bff:\n      enabled: {}\n" \
                "      image: {{ repository: ghcr.io/mairie360/old-bff, tag: \"2.0.0\" }}\n"
        self.files[("old", "clusters/_base/prod.yaml")] = base + extra.format("false")
        self.files[("new", "clusters/_base/prod.yaml")] = base + extra.format("true")
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 1)
        self.assertIn("`BFFs.instances.old-bff` : instance activée", summary)

    def test_a_tag_hidden_behind_another_instance_of_the_same_image_is_not_assessed(self):
        def values(first, second):
            return ("global: {{features: {{allForbidden: true, enabled: []}}}}\nAPIs:\n  instances:\n"
                    "    a: {{ image: {{ repository: ghcr.io/mairie360/mairie360-api, tag: \"{}\" }} }}\n"
                    "    b: {{ image: {{ repository: ghcr.io/mairie360/mairie360-api, tag: \"{}\" }} }}\n"
                    ).format(first, second)
        self.files[("old", "clusters/_base/prod.yaml")] = values("1.0.0", "1.0.0")
        self.files[("new", "clusters/_base/prod.yaml")] = values("1.1.0", "1.0.0")
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 1)
        self.assertIn("`APIs.instances.a` : l'image `mairie360-api` sert aussi une autre instance", summary)

    def test_an_instance_added_behind_another_of_the_same_image_is_not_assessed(self):
        one = ("global: {features: {allForbidden: true, enabled: []}}\nAPIs:\n  instances:\n"
               "    b: { image: { repository: ghcr.io/mairie360/mairie360-api, tag: \"1.0.0\" } }\n")
        two = ("global: {features: {allForbidden: true, enabled: []}}\nAPIs:\n  instances:\n"
               "    a: { image: { repository: ghcr.io/mairie360/mairie360-api, tag: \"1.1.0\" } }\n"
               "    b: { image: { repository: ghcr.io/mairie360/mairie360-api, tag: \"1.0.0\" } }\n")
        self.files[("old", "clusters/_base/prod.yaml")] = one
        self.files[("new", "clusters/_base/prod.yaml")] = two
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 1)
        self.assertIn("`APIs.instances.a` : l'image `mairie360-api` sert aussi une autre instance", summary)

    def test_a_new_instance_from_another_registry_is_not_assessed(self):
        one = ("global: {features: {allForbidden: true, enabled: []}}\nAPIs:\n  instances:\n"
               "    b: { image: { repository: ghcr.io/mairie360/mairie360-api, tag: \"1.0.0\" } }\n")
        two = one + "    c: { image: { repository: ghcr.io/other/mairie360-api, tag: \"1.0.0\" } }\n"
        self.files[("old", "clusters/_base/prod.yaml")] = one
        self.files[("new", "clusters/_base/prod.yaml")] = two
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 1)
        self.assertIn("`APIs.instances.c` : nouvelle instance d'un dépôt qui ne tournait pas "
                      "(ghcr.io/other/mairie360-api)", summary)
        # A second instance of an image that already runs, at the same tag, delivers nothing new.
        self.files[("new", "clusters/_base/prod.yaml")] = one + (
            "    d: { image: { repository: ghcr.io/mairie360/mairie360-api, tag: \"1.0.0\" } }\n")
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 0)

    def test_a_disabled_instance_is_no_evidence_that_its_image_ran(self):
        one = ("global: {features: {allForbidden: true, enabled: []}}\nAPIs:\n  instances:\n"
               "    old: { enabled: false, image: { repository: ghcr.io/other/mairie360-api, tag: \"1.0.0\" } }\n"
               "    b: { image: { repository: ghcr.io/mairie360/mairie360-api, tag: \"1.0.0\" } }\n")
        two = one + "    c: { enabled: true, image: { repository: ghcr.io/other/mairie360-api, tag: \"1.0.0\" } }\n"
        self.files[("old", "clusters/_base/prod.yaml")] = one
        self.files[("new", "clusters/_base/prod.yaml")] = two
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 1)
        self.assertIn("`APIs.instances.c` : nouvelle instance d'un dépôt qui ne tournait pas "
                      "(ghcr.io/other/mairie360-api)", summary)

    def test_an_image_override_removed_runs_the_chart_default(self):
        base = PROD.format(enabled="[]", tag="1.0.0")
        self.files[("old", "clusters/_base/prod.yaml")] = base + (
            "retention:\n  image: {repository: postgres, tag: 18.6-alpine}\n")
        self.files[("new", "clusters/_base/prod.yaml")] = base
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 1)
        self.assertIn("`retention` : surcharge d'image retirée (postgres:18.6-alpine -> défaut du chart)", summary)
        # Turning the CronJob off with it runs nothing new.
        self.files[("new", "clusters/_base/prod.yaml")] = base + "retention:\n  enabled: false\n"
        code, _, _ = self.run_gate([], [])
        self.assertEqual(code, 0)

    def test_an_instance_removed_with_its_image_runs_nothing_new(self):
        one = ("global: {features: {allForbidden: true, enabled: []}}\nAPIs:\n  instances:\n"
               "    b: { image: { repository: ghcr.io/mairie360/mairie360-api, tag: \"1.0.0\" } }\n")
        self.files[("old", "clusters/_base/prod.yaml")] = one + (
            "    gone: { image: { repository: ghcr.io/mairie360/core-api, tag: \"3.0.0\" } }\n")
        self.files[("new", "clusters/_base/prod.yaml")] = one
        code, summary, _ = self.run_gate([], [])
        self.assertNotIn("surcharge d'image retirée", summary)
        self.assertEqual(code, 0)

    def test_an_explicit_tag_removed_runs_the_chart_tag(self):
        base = PROD.format(enabled="[]", tag="1.0.0")
        self.files[("old", "clusters/_base/prod.yaml")] = base + (
            "retention:\n  image: {repository: postgres, tag: 18.6-alpine}\n")
        self.files[("new", "clusters/_base/prod.yaml")] = base + "retention:\n  image: {repository: postgres}\n"
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 1)
        self.assertIn("`retention` : tag retiré, le chart fournit le sien (18.6-alpine -> défaut du chart)", summary)

    def test_a_removed_override_or_tag_that_names_the_chart_image_delivers_nothing(self):
        base = PROD.format(enabled="[]", tag="1.0.0")
        chart = "image:\n  repository: postgres\n  tag: \"18.7-alpine\"\n"
        for rev in ("old", "new"):
            self.files[(rev, "charts/mairie360-stack/charts/retention/values.yaml")] = chart
        self.files[("old", "clusters/_base/prod.yaml")] = base + (
            "retention:\n  image: {repository: postgres, tag: 18.7-alpine}\n")
        for after in (base, base + "retention:\n  image: {repository: postgres}\n", base + "retention:\n  image: {}\n",
                      base + "retention:\n  image: {tag: 18.7-alpine}\n"):
            self.files[("new", "clusters/_base/prod.yaml")] = after
            code, summary, _ = self.run_gate([], [])
            self.assertEqual(code, 0, summary)
        # The chart's own tag differs: the image that runs changes.
        self.files[("new", "charts/mairie360-stack/charts/retention/values.yaml")] = chart.replace("18.7", "18.8")
        self.files[("new", "clusters/_base/prod.yaml")] = base + "retention:\n  image: {repository: postgres}\n"
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 1)
        self.assertIn("`retention` : tag retiré, le chart fournit le sien", summary)

    def render(self, rev, *workloads):
        """Fake Helm render of <rev>: (workload, container path, image) triples."""
        self.renders[rev] = {}
        for workload, path, image in workloads:
            self.renders[rev][workload] = None
            self.renders[rev]["{} {}".format(workload, path)] = image

    def test_a_chart_image_bumped_without_an_override_is_not_assessed(self):
        retention = ("CronJob/prod-retention", "spec.jobTemplate.spec.template.spec.containers.retention.image")
        self.render("old", retention + ("postgres:18.7-alpine",))
        self.render("new", retention + ("postgres:18.8-alpine",))
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 1)
        self.assertIn("`CronJob/prod-retention spec.jobTemplate.spec.template.spec.containers.retention.image` : "
                      "image rendue changée (postgres:18.7-alpine -> postgres:18.8-alpine)", summary)
        # The same rendered image at both revisions delivers nothing.
        self.render("new", retention + ("postgres:18.7-alpine",))
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 0, summary)

    def test_an_image_field_not_named_image_is_compared(self):
        # liquibase.waitImage renders as the wait-for-db init container of the migration Job.
        job = ("Job/prod-liquibase", "spec.template.spec.initContainers.wait-for-db.image")
        self.render("old", job + ("postgres:18.7-alpine",))
        self.render("new", job + ("postgres:18.8-alpine",))
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 1)
        self.assertIn("`Job/prod-liquibase spec.template.spec.initContainers.wait-for-db.image` : image rendue "
                      "changée", summary)

    def test_a_workload_the_chart_starts_rendering_is_not_assessed(self):
        # A global switch (observability) or a removed `enabled: false` starts it: the render shows it.
        collector = ("Deployment/prod-otel-collector", "spec.template.spec.containers.otel.image",
                     "otel/opentelemetry-collector-k8s:0.165.0")
        self.render("old")
        self.render("new", collector)
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 1)
        self.assertIn("`Deployment/prod-otel-collector` : charge de travail ajoutée au rendu", summary)
        # Still rendered at both commits: nothing new runs.
        self.render("old", collector)
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 0, summary)

    def test_a_database_tag_from_the_mairie360_registry_of_the_chart_is_compared(self):
        def values(tag):
            return ("global: {{features: {{allForbidden: true, enabled: []}}}}\n"
                    "database:\n  image: {{ tag: \"{}\" }}\n").format(tag)
        for rev in ("old", "new"):
            self.files[(rev, "charts/mairie360-stack/charts/database/values.yaml")] = (
                "image: {repository: ghcr.io/mairie360/database, tag: \"1.0.0\"}\n")
        database = ("StatefulSet/prod-database", "spec.template.spec.containers.database.image")
        self.files[("old", "clusters/_base/prod.yaml")] = values("4.1.0")
        self.files[("new", "clusters/_base/prod.yaml")] = values("4.1.1")
        self.render("old", database + ("ghcr.io/mairie360/database:4.1.0",))
        self.render("new", database + ("ghcr.io/mairie360/database:4.1.1",))
        code, summary, _ = self.run_gate(["feat: MAIR-10 a"], [status("MAIR-10", ("REC-5", "Prêt"))])
        self.assertNotIn("image hors de", summary)
        self.assertEqual(code, 0, summary)
        # The chart moves the repository under the pinned tag: the collector cannot see it.
        self.files[("old", "clusters/_base/prod.yaml")] = values("4.1.1")
        self.render("old", database + ("ghcr.io/mairie360/database:4.1.1",))
        self.render("new", database + ("ghcr.io/other/database:4.1.1",))
        code, summary, _ = self.run_gate([], [])
        self.assertEqual(code, 1)
        self.assertIn("image rendue changée (ghcr.io/mairie360/database:4.1.1 -> ghcr.io/other/database:4.1.1)",
                      summary)

    def test_a_rendered_image_must_move_between_the_compared_tags(self):
        # The collector compares database 4.1.0 -> 4.1.1; an image of the same name the values do not
        # list (backup.sealing.inventoryImage) moving to another tag was not assessed.
        def values(tag):
            return ("global: {{features: {{allForbidden: true, enabled: []}}}}\n"
                    "database:\n  image: {{ tag: \"{}\" }}\n").format(tag)
        for rev in ("old", "new"):
            self.files[(rev, "charts/mairie360-stack/charts/database/values.yaml")] = (
                "image: {repository: ghcr.io/mairie360/database, tag: \"1.0.0\"}\n")
        self.files[("old", "clusters/_base/prod.yaml")] = values("4.1.0")
        self.files[("new", "clusters/_base/prod.yaml")] = values("4.1.1")
        database = ("StatefulSet/prod-database", "spec.template.spec.containers.database.image")
        inventory = ("CronJob/prod-backup", "spec.jobTemplate.spec.template.spec.initContainers.inventory.image")
        self.render("old", database + ("ghcr.io/mairie360/database:4.1.0",),
                    inventory + ("ghcr.io/mairie360/database:4.1.0",))
        self.render("new", database + ("ghcr.io/mairie360/database:4.1.1",),
                    inventory + ("ghcr.io/mairie360/database:4.1.2",))
        tickets = [status("MAIR-10", ("REC-5", "Prêt"))]
        code, summary, _ = self.run_gate(["feat: MAIR-10 a"], tickets)
        self.assertEqual(code, 1)
        self.assertIn("`CronJob/prod-backup spec.jobTemplate.spec.template.spec.initContainers.inventory.image` : "
                      "image rendue changée (ghcr.io/mairie360/database:4.1.0 -> ghcr.io/mairie360/database:4.1.2)",
                      summary)
        self.assertNotIn("StatefulSet/prod-database", summary)
        # Both move between the compared tags: assessed.
        self.render("new", database + ("ghcr.io/mairie360/database:4.1.1",),
                    inventory + ("ghcr.io/mairie360/database:4.1.1",))
        code, summary, _ = self.run_gate(["feat: MAIR-10 a"], tickets)
        self.assertEqual(code, 0, summary)

    def test_an_image_compared_with_another_one_keeps_its_own_tags(self):
        # database and liquibase-migrations come from one commit: compared once, both recorded.
        def values(tag):
            return ("global: {{features: {{allForbidden: true, enabled: []}}}}\n"
                    "database:\n  image: {{ tag: \"{0}\" }}\n"
                    "liquibase:\n  image: {{ tag: \"{0}\" }}\n").format(tag)
        for rev in ("old", "new"):
            self.files[(rev, "charts/mairie360-stack/charts/database/values.yaml")] = (
                "image: {repository: ghcr.io/mairie360/database, tag: \"1.0.0\"}\n")
            self.files[(rev, "charts/mairie360-stack/charts/liquibase/values.yaml")] = (
                "image: {repository: ghcr.io/mairie360/liquibase-migrations, tag: \"1.0.0\"}\n")
        self.files[("old", "clusters/_base/prod.yaml")] = values("4.1.0")
        self.files[("new", "clusters/_base/prod.yaml")] = values("4.1.1")
        job = ("Job/prod-liquibase", "spec.template.spec.containers.liquibase.image")
        self.render("old", job + ("ghcr.io/mairie360/liquibase-migrations:4.1.0",))
        self.render("new", job + ("ghcr.io/mairie360/liquibase-migrations:4.1.1",))
        code, summary, _ = self.run_gate(["feat: MAIR-10 a"], [status("MAIR-10", ("REC-5", "Prêt"))])
        self.assertEqual(code, 0, summary)

    def test_a_chart_that_cannot_be_rendered_is_not_assessed(self):
        for rev in ("old", "new"):
            kept = self.renders[rev]
            self.renders[rev] = None
            code, summary, _ = self.run_gate(["feat: MAIR-10 a"], [status("MAIR-10", ("REC-5", "Prêt"))])
            self.assertEqual(code, 1, rev)
            self.assertIn("`charts/mairie360-stack` : rendu Helm impossible", summary)
            self.renders[rev] = kept

    def test_a_tag_moved_outside_the_mairie360_registry_is_not_assessed(self):
        # After an exception moved the image, its tags no longer describe the GitHub repository.
        def values(tag):
            return PROD.format(enabled="[]", tag=tag).replace(
                "ghcr.io/mairie360/mairie360-api", "ghcr.io/someone-else/mairie360-api")
        self.files[("old", "clusters/_base/prod.yaml")] = values("1.0.0")
        self.files[("new", "clusters/_base/prod.yaml")] = values("1.1.0")
        code, summary, _ = self.run_gate(["feat: MAIR-10 a"], [status("MAIR-10", ("REC-5", "Prêt"))])
        self.assertEqual(code, 1)
        self.assertIn("`APIs.instances.mairie360-api` : image hors de ghcr.io/mairie360, ses commits ne sont pas "
                      "ceux de Mairie360_API (1.0.0 -> 1.1.0)", summary)

    def test_commits_without_a_ticket_are_listed_for_the_approver(self):
        code, summary, log = self.run_gate(["fix: something without a ticket", "chore(deps): bump"], [])
        self.assertEqual(code, 0)
        self.assertIn("Commits sans ticket MAIR", summary)
        self.assertIn("`mairie360-api` : fix: something without a ticket", summary)
        self.assertNotIn("chore(deps): bump", summary)
        self.assertIn("::warning title=Recette::1 commit(s) sans ticket MAIR", log)

    def test_an_exception_accepts_deliveries_not_assessed(self):
        github = FakeGitHub(["feat: MAIR-10 a"], truncated=True)
        code, summary, log = self.run_gate(None, [status("MAIR-10", ("REC-5", "Prêt"))], github=github,
                                           exception="historique vérifié à la main")
        self.assertEqual(code, 0)
        self.assertIn("livraisons non évaluées acceptées", summary)
        self.assertIn("::warning title=Recette::livraisons non évaluées", log)

    def test_an_identical_or_backward_move_is_safe(self):
        code, summary, _ = self.run_gate([], [], github=FakeGitHub([], status="behind"))
        self.assertEqual(code, 0)
        self.assertIn("Images ignorées", summary)
        self.assertNotIn("Livraisons non évaluées", summary)

    def test_the_first_prod_promotion_still_checks_the_flags(self):
        self.files[("new", "clusters/_base/prod.yaml")] = PROD.format(enabled="[budget-tracking]", tag="1.1.0")
        tickets = [status("MAIR-20", ("REC-7", "Prêt")), status("MAIR-21", ("REC-8", "Staging"))]
        code, summary, _ = self.run_gate([], tickets, current="", exception="création de la branche prod")
        self.assertEqual(code, 1)
        self.assertIn("pas validé : MAIR-21", summary)
        self.assertEqual(sorted(self.calls[0]["keys"]), ["MAIR-20", "MAIR-21"])

    def test_the_first_prod_promotion_needs_an_exception(self):
        code, summary, _ = self.run_gate([], [], current="0" * 40)
        self.assertEqual(code, 1)
        self.assertIn("pas de commit `prod` précédent", summary)
        code, _, _ = self.run_gate([], [], current="", exception="création de la branche prod")
        self.assertEqual(code, 0)


class RegistryTest(unittest.TestCase):
    def test_registry(self):
        registry = recette.load_registry(REGISTRY)
        self.assertEqual(registry["budget-tracking"]["tickets"], ["MAIR-20", "MAIR-21"])
        self.assertEqual(recette.load_registry("features: {}"), {})

    def test_bad_registries(self):
        for text in ["features: {mair-12: {description: x, tickets: [MAIR-12]}}",
                     "features: {Budget: {description: x, tickets: [MAIR-12]}}",
                     "features: {budget: {description: x, tickets: []}}",
                     "features: {budget: {description: x, tickets: [REC-1]}}",
                     "features: {budget: {tickets: [MAIR-1]}}",
                     "features: {budget: {description: x, tickets: [MAIR-1], prod: true}}",
                     "features: [budget]",
                     # a key written twice: the last one would silently drop tickets
                     "features: {budget: {description: x, tickets: [MAIR-1, MAIR-2], tickets: [MAIR-1]}}",
                     "features:\n  budget: {description: x, tickets: [MAIR-1]}\n  budget: {description: y, tickets: [MAIR-2]}\n"]:
            with self.assertRaises(recette.Refused, msg=text):
                recette.load_registry(text)

    def test_the_repository_registry_and_prod_list_are_consistent(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(recette.main(["check-features"]), 0)

    def test_write_prod_list_keeps_the_rest_of_the_file(self):
        text = PROD.format(enabled="[]", tag="1.0.0")
        written = recette.write_prod_list(text, ["b-flag", "a-flag"])
        self.assertIn("    enabled: [a-flag, b-flag]\n    # END", written)
        self.assertEqual(written.replace("[a-flag, b-flag]", "[]"), text)
        with self.assertRaises(recette.Refused):
            recette.write_prod_list("global: {}", [])

    def test_a_prod_instance_cannot_override_the_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            prod = Path(tmp, "org", "instances", "prod")
            prod.mkdir(parents=True)
            prod.joinpath("values.yaml").write_text("global:\n  domain: example.org\n")
            pattern = str(Path(tmp, "*", "instances", "prod"))
            self.assertEqual(recette.instance_overrides(pattern), [])
            prod.joinpath("values.yaml").write_text("global:\n  features:\n    enabled: [budget-tracking]\n")
            self.assertEqual(len(recette.instance_overrides(pattern)), 1)
            # secrets.yaml is layered last by the instances AppSet: it cannot override the list either.
            prod.joinpath("values.yaml").write_text("global:\n  domain: example.org\n")
            prod.joinpath("secrets.yaml").write_text("global:\n  features:\n    enabled: [budget-tracking]\n")
            self.assertEqual(len(recette.instance_overrides(pattern)), 1)
            # Nor can an image: the gate compares the images of the base only.
            prod.joinpath("secrets.yaml").write_text("extraObjects: []\n")
            prod.joinpath("values.yaml").write_text(
                "APIs:\n  instances:\n    core-api:\n      image: {tag: 9.9.9}\n")
            self.assertEqual(len(recette.instance_overrides(pattern)), 1)
            # Nor turn a workload on: the gate reads the workloads of the base only.
            prod.joinpath("values.yaml").write_text("BFFs:\n  instances:\n    old-bff: {enabled: true}\n")
            self.assertEqual(len(recette.instance_overrides(pattern)), 1)
            prod.joinpath("values.yaml").write_text("global:\n  jwt: {signing: {enabled: true}}\n")
            self.assertEqual(recette.instance_overrides(pattern), [])
            # A YAML merge key is read as SafeLoader reads it, not as a duplicate.
            prod.joinpath("values.yaml").write_text(
                "base: &base {domain: example.org}\nglobal:\n  <<: *base\n  domain: other.org\n")
            self.assertEqual(recette.instance_overrides(pattern), [])
            # Nor when the merged mapping itself holds a merge (PyYAML rewrites it while expanding).
            prod.joinpath("values.yaml").write_text(
                "global:\n  auth:\n    base: &base {domain: example.org}\n"
                "    override: &override {<<: *base, domain: other.org}\n  <<: *override\n")
            self.assertEqual(recette.instance_overrides(pattern), [])

    def test_a_key_written_twice_is_refused(self):
        with self.assertRaises(recette.yaml.YAMLError):
            recette.load_unique("a: 1\nb: {c: 1, c: 2}\n")
        with self.assertRaises(recette.yaml.YAMLError):
            recette.load_unique("base: &b {x: 1}\nm: {<<: *b, y: 1, y: 2}\n")
        self.assertEqual(recette.load_unique("base: &b {x: 1}\nm: {<<: *b, x: 2}\n")["m"], {"x": 2})

    def test_prod_never_turns_every_flag_on(self):
        with self.assertRaises(recette.Refused):
            recette.prod_flags({"global": {"features": {"all": True}}})


class ComputeTest(unittest.TestCase):
    def test_only_fully_validated_flags_are_turned_on(self):
        registry = recette.load_registry("""
features:
  budget-tracking: {description: a, tickets: [MAIR-20, MAIR-21]}
  reactions: {description: b, tickets: [MAIR-30]}
  milestones: {description: c, tickets: [MAIR-40]}
""")
        statuses = {"MAIR-20": status("MAIR-20", ("REC-1", "Prêt")), "MAIR-21": status("MAIR-21", ("REC-2", "En prod")),
                    "MAIR-30": status("MAIR-30", ("REC-3", "A tester")), "MAIR-40": status("MAIR-40", ("REC-4", "En prod"))}
        enabled, done, pending = recette.compute(registry, statuses, current=["milestones"])
        self.assertEqual(enabled, ["budget-tracking", "milestones"])
        self.assertEqual(done, ["milestones"])
        # « En prod » only says the image shipped: a flag never turned on is not proposed for removal.
        self.assertEqual(recette.compute(registry, statuses)[1], [])
        self.assertEqual(pending, {"reactions": ["MAIR-30"]})
        text = recette.render_compute(enabled, done, pending, statuses, [])
        self.assertIn("`[budget-tracking, milestones]`", text)
        self.assertIn("retirer ces flags du code", text)

    def test_compute_features_writes_the_prod_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry, values = os.path.join(tmp, "features.yaml"), os.path.join(tmp, "prod.yaml")
            Path(registry).write_text(REGISTRY)
            Path(values).write_text(PROD.format(enabled="[]", tag="1.0.0"))
            orig = recette.REGISTRY, recette.PROD_VALUES, dict(os.environ)
            recette.REGISTRY, recette.PROD_VALUES = registry, values
            os.environ["N8N_WEBHOOK_SECRET"] = "secret-de-test"
            post = lambda url, secret, payload: {"tickets": [
                status("MAIR-20", ("REC-1", "Prêt")), status("MAIR-21", ("REC-2", "Prêt"))]}
            try:
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(recette.main(["compute-features", "--write"], post=post, deployed=lambda: None), 0)
            finally:
                recette.REGISTRY, recette.PROD_VALUES = orig[0], orig[1]
                os.environ.clear()
                os.environ.update(orig[2])
            self.assertIn("enabled: [budget-tracking]", Path(values).read_text())

    def test_removal_is_proposed_from_the_deployed_prod_list_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry, values = os.path.join(tmp, "features.yaml"), os.path.join(tmp, "prod.yaml")
            Path(registry).write_text(REGISTRY)
            # A previous --write already turned the flag on in the working tree, prod does not run it yet.
            Path(values).write_text(PROD.format(enabled="[budget-tracking]", tag="1.0.0"))
            orig = recette.REGISTRY, recette.PROD_VALUES, dict(os.environ)
            recette.REGISTRY, recette.PROD_VALUES = registry, values
            os.environ["N8N_WEBHOOK_SECRET"] = "secret-de-test"
            post = lambda url, secret, payload: {"tickets": [
                status("MAIR-20", ("REC-1", "En prod")), status("MAIR-21", ("REC-2", "En prod"))]}
            try:
                for deployed, proposed in ((lambda: [], False), (lambda: None, False),
                                           (lambda: ["budget-tracking"], True)):
                    out = io.StringIO()
                    with redirect_stdout(out):
                        self.assertEqual(recette.main(["compute-features"], post=post, deployed=deployed), 0)
                    self.assertEqual("retirer ces flags du code" in out.getvalue(), proposed)
            finally:
                recette.REGISTRY, recette.PROD_VALUES = orig[0], orig[1]
                os.environ.clear()
                os.environ.update(orig[2])

    def test_reading_the_deployed_list_never_makes_a_full_clone_shallow(self):
        import subprocess

        def git(*cmd, cwd):
            return subprocess.run(["git", *cmd], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp, "work")
            work.mkdir()
            git("init", "-q", "-b", "main", cwd=work)
            git("config", "user.email", "t@example.invalid", cwd=work)
            git("config", "user.name", "t", cwd=work)
            values = work / "clusters" / "_base" / "prod.yaml"
            values.parent.mkdir(parents=True)
            for n in range(3):
                values.write_text(PROD.format(enabled='["budget-tracking"]' if n else "[]", tag="1.0.{}".format(n)))
                git("add", "-A", cwd=work)
                git("commit", "-qm", "c{}".format(n), cwd=work)
                if n == 1:
                    git("branch", "prod", cwd=work)
            git("clone", "-q", "--bare", str(work), str(Path(tmp, "origin.git")), cwd=tmp)
            clone = Path(tmp, "clone")
            git("clone", "-q", str(Path(tmp, "origin.git")), str(clone), cwd=tmp)
            saved = recette.ROOT, recette.PROD_VALUES
            recette.ROOT, recette.PROD_VALUES = str(clone), str(clone / "clusters" / "_base" / "prod.yaml")
            try:
                self.assertEqual(recette.deployed_prod_flags(), ["budget-tracking"])
            finally:
                recette.ROOT, recette.PROD_VALUES = saved
            self.assertEqual(git("rev-parse", "--is-shallow-repository", cwd=clone), "false")
            self.assertEqual(git("rev-list", "--count", "main", cwd=clone), "3")

    def test_compute_features_keeps_the_file_when_the_markers_are_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry, values = os.path.join(tmp, "features.yaml"), os.path.join(tmp, "prod.yaml")
            Path(registry).write_text(REGISTRY)
            original = "global:\n  features:\n    enabled: []\n# local, uncommitted\n"
            Path(values).write_text(original)
            orig = recette.REGISTRY, recette.PROD_VALUES, dict(os.environ)
            recette.REGISTRY, recette.PROD_VALUES = registry, values
            os.environ["N8N_WEBHOOK_SECRET"] = "secret-de-test"
            post = lambda url, secret, payload: {"tickets": [
                status("MAIR-20", ("REC-1", "Prêt")), status("MAIR-21", ("REC-2", "Prêt"))]}
            try:
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(recette.main(["compute-features", "--write"], post=post, deployed=lambda: None), 2)
            finally:
                recette.REGISTRY, recette.PROD_VALUES = orig[0], orig[1]
                os.environ.clear()
                os.environ.update(orig[2])
            self.assertEqual(Path(values).read_text(), original)


class SyncSummaryTest(unittest.TestCase):
    def test_the_sync_lists_what_prod_got_without_validation(self):
        moves = [{"image": "mairie360-api", "repo": "Mairie360_API", "old": "1.0.0", "new": "1.1.0",
                  "keys": ["MAIR-10"], "truncated": False}]
        answer = {"plan": [], "moved": [], "unvalidated": [{"rec": "REC-5", "status": "Staging", "dev": ["MAIR-10"]}]}
        text = sync.render_summary("prod", moves, [], answer, None)
        self.assertIn("Livrés en prod sans validation de recette (laissés en place) : REC-5 (Staging : MAIR-10)", text)

    def test_commit_types_per_key(self):
        self.assertEqual(sync.key_types(["feat(api)!: MAIR-1 x", "chore: MAIR-1 and MAIR-2", "Revert MAIR-3"]),
                         {"MAIR-1": ["chore", "feat"], "MAIR-2": ["chore"], "MAIR-3": ["unknown"]})


class RenderTest(unittest.TestCase):
    def test_images_of_reads_every_image_field_by_container_name(self):
        manifests = """
kind: Job
metadata: {name: prod-liquibase}
spec:
  template:
    spec:
      initContainers: [{name: wait-for-db, image: "postgres:18.7-alpine"}]
      containers: [{name: liquibase, image: "ghcr.io/mairie360/liquibase-migrations:4.1.1"}]
---
kind: Cluster
metadata: {name: prod-database-g1}
spec: {imageName: "ghcr.io/cloudnative-pg/postgresql:18.1"}
---
kind: ConfigMap
metadata: {name: prod-x}
data: {image: not-a-workload}
"""
        found = recette.images_of(manifests)
        self.assertEqual(found["Job/prod-liquibase spec.template.spec.initContainers.wait-for-db.image"],
                         "postgres:18.7-alpine")
        self.assertEqual(found["Cluster/prod-database-g1 spec.imageName"], "ghcr.io/cloudnative-pg/postgresql:18.1")
        self.assertIn("Job/prod-liquibase", found)
        self.assertNotIn("ConfigMap/prod-x", found)

    def test_split_image(self):
        self.assertEqual(recette.split_image("ghcr.io/mairie360/database:4.1.1"), ("ghcr.io/mairie360/database", "4.1.1"))
        self.assertEqual(recette.split_image("localhost:5000/x"), ("localhost:5000/x", None))
        self.assertEqual(recette.split_image("redis:8@sha256:ab"), ("redis", "8@sha256:ab"))

    @unittest.skipUnless(shutil.which("helm"), "helm is not installed")
    def test_the_prod_instance_renders_at_head(self):
        found = recette.rendered_images("HEAD")
        self.assertIsNotNone(found)
        self.assertIn("mairie360 StatefulSet/prod-database", found)
        # Every prod instance with its whole values stack, without the Helm test hooks.
        self.assertIn("client-example StatefulSet/prod-database", found)
        self.assertNotIn("mairie360 Pod/prod-database-test", found)
        self.assertTrue(any(image and image.startswith("ghcr.io/mairie360/") for image in found.values()))


if __name__ == "__main__":
    unittest.main()
