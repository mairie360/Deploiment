"""MAIR keys of a staging / prod promotion, sent to n8n to move the REC tickets."""
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[2]
SCRIPT = ROOT / "scripts" / "jira-recette-sync.py"
spec = importlib.util.spec_from_file_location("jira_recette_sync", SCRIPT)
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

BASE_PROD = """
database:
  image: { tag: "4.0.0" }
liquibase:
  image: { tag: "4.0.0" }
APIs:
  instances:
    core-api:
      enabled: true
      image: { repository: ghcr.io/mairie360/core-api, tag: "3.0.0" }
Fronts:
  instances:
    login-front:
      image: { repository: ghcr.io/mairie360/login-front, tag: "1.0.0" }
"""


def reader(files):
    """read(rev, path) over {(rev, path): text}."""
    return lambda rev, path: files.get((rev, path))


class FakeGitHub:
    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def compare(self, repo, base, head):
        self.calls.append((repo, base, head))
        return self.answers[(repo, base, head)]


class ValuesTest(unittest.TestCase):
    def test_deep_merge_replaces_lists_and_merges_maps(self):
        merged = sync.deep_merge({"a": {"b": 1, "c": [1, 2]}, "d": 1}, {"a": {"c": [3]}, "e": 2})
        self.assertEqual(merged, {"a": {"b": 1, "c": [3]}, "d": 1, "e": 2})

    def test_images_reads_repository_or_chart_default(self):
        import yaml
        found = sync.images(yaml.safe_load(BASE_PROD))
        self.assertEqual(found, {"database": "4.0.0", "liquibase-migrations": "4.0.0",
                                 "core-api": "3.0.0", "login-front": "1.0.0"})

    def test_values_follow_the_appset_order(self):
        files = {
            ("r", "clusters/_base/staging.yaml"): None,
            ("r", "clusters/mairie360/instances/staging/values.yaml"):
                "APIs: {instances: {core-api: {image: {repository: ghcr.io/mairie360/core-api, tag: staging-aaaaaaa}}}}",
            ("r", "clusters/mairie360/instances/staging/images.yaml"):
                "APIs: {instances: {core-api: {image: {tag: staging-bbbbbbb}}}}",
        }
        values = sync.values_at("r", "staging", reader(files))
        self.assertEqual(sync.images(values), {"core-api": "staging-bbbbbbb"})

    def test_missing_values_is_a_usage_error(self):
        with self.assertRaises(sync.UsageError):
            sync.values_at("r", "prod", reader({}))


class RefsTest(unittest.TestCase):
    def test_git_ref(self):
        self.assertEqual(sync.git_ref("staging-99cb14d"), "99cb14d")
        self.assertEqual(sync.git_ref("dev-0123456789abcdef0123456789abcdef01234567"),
                         "0123456789abcdef0123456789abcdef01234567")
        self.assertEqual(sync.git_ref("3.0.0"), "v3.0.0")
        self.assertEqual(sync.git_ref("v1.2.3"), "v1.2.3")
        self.assertIsNone(sync.git_ref("latest"))
        self.assertIsNone(sync.git_ref(None))

    def test_git_ref_of_a_semver_prerelease_reads_the_image_revision(self):
        # MAIR-1272: X.Y.Z-dev.N / X.Y.Z-rc.N carry no sha, the image's revision label does.
        labels = {("core-api", "3.1.0-rc.4"): "a" * 40}
        revision = lambda image, tag: labels.get((image, tag))
        self.assertEqual(sync.git_ref("3.1.0-rc.4", "core-api", revision), "a" * 40)
        self.assertIsNone(sync.git_ref("3.1.0-dev.5", "core-api", revision))
        self.assertIsNone(sync.git_ref("3.1.0-rc.4"))
        self.assertEqual(sync.git_ref("3.1.0", "core-api", revision), "v3.1.0")

    def test_keys_of_dedupes_and_sorts_numerically(self):
        messages = ["feat: MAIR-1233 Merge (#5)", "fix: MAIR-99 and MAIR-1233", "chore(deps): bump", None]
        self.assertEqual(sync.keys_of(messages), ["MAIR-99", "MAIR-1233"])


class CollectTest(unittest.TestCase):
    def files(self, before_core, after_core, before_db="4.0.0", after_db="4.0.0"):
        def prod(core, db):
            return BASE_PROD.replace('tag: "3.0.0"', 'tag: "{}"'.format(core)).replace(
                '"4.0.0"', '"{}"'.format(db))
        return {
            ("old", "clusters/_base/prod.yaml"): prod(before_core, before_db),
            ("new", "clusters/_base/prod.yaml"): prod(after_core, after_db),
            ("old", "clusters/mairie360/instances/prod/values.yaml"): "global: {domain: x}",
            ("new", "clusters/mairie360/instances/prod/values.yaml"): "global: {domain: x}",
        }

    def test_keys_of_the_moved_images(self):
        github = FakeGitHub({("Core_API", "v3.0.0", "v3.1.0"): ("ahead", ["feat: MAIR-10 x", "fix: MAIR-11 y"], False)})
        moves, skipped = sync.collect("prod", "old", "new", github, reader(self.files("3.0.0", "3.1.0")))
        self.assertEqual(skipped, [])
        self.assertEqual([(m["repo"], m["keys"]) for m in moves], [("Core_API", ["MAIR-10", "MAIR-11"])])

    def test_prerelease_tags_compare_the_commits_of_their_images(self):
        old, new = "1" * 40, "2" * 40
        labels = {("core-api", "3.1.0-rc.4"): old, ("core-api", "3.1.0-rc.6"): new}
        github = FakeGitHub({("Core_API", old, new): ("ahead", ["fix: MAIR-12 z"], False)})
        moves, skipped = sync.collect("prod", "old", "new", github,
                                      reader(self.files("3.1.0-rc.4", "3.1.0-rc.6")),
                                      revision=lambda image, tag: labels.get((image, tag)))
        self.assertEqual(skipped, [])
        self.assertEqual([(m["repo"], m["keys"]) for m in moves], [("Core_API", ["MAIR-12"])])

    def test_database_and_liquibase_are_one_compare(self):
        github = FakeGitHub({("Database", "v4.0.0", "v4.1.0"): ("ahead", ["feat: MAIR-5 z"], False)})
        moves, _ = sync.collect("prod", "old", "new", github,
                                reader(self.files("3.0.0", "3.0.0", "4.0.0", "4.1.0")))
        self.assertEqual(github.calls, [("Database", "v4.0.0", "v4.1.0")])
        self.assertEqual(len(moves), 1)

    def test_rollback_moves_nothing(self):
        github = FakeGitHub({("Core_API", "v3.1.0", "v3.0.0"): ("behind", [], False)})
        moves, skipped = sync.collect("prod", "old", "new", github, reader(self.files("3.1.0", "3.0.0")))
        self.assertEqual(moves, [])
        self.assertEqual(skipped[0][0], "core-api")

    def test_new_image_without_previous_tag_is_skipped(self):
        files = self.files("3.0.0", "3.0.0")
        files[("new", "clusters/mairie360/instances/prod/values.yaml")] = (
            "APIs: {instances: {auth-api: {image: {repository: ghcr.io/mairie360/auth-api, tag: '1.0.0'}}}}")
        moves, skipped = sync.collect("prod", "old", "new", FakeGitHub({}), reader(files))
        self.assertEqual(moves, [])
        self.assertIn("auth-api", [name for name, _ in skipped])


class CompareTest(unittest.TestCase):
    def test_compare_reads_every_page(self):
        pages = {1: ["MAIR-1"] * 100, 2: ["MAIR-2"] * 100, 3: ["MAIR-3"] * 20}
        urls = []

        def fake(method, url, headers, body=None):
            urls.append(url)
            page = int(url.rsplit("page=", 1)[1])
            return {"status": "ahead", "total_commits": 220,
                    "commits": [{"commit": {"message": m}} for m in pages[page]]}

        orig, sync.request = sync.request, fake
        try:
            status, messages, truncated = sync.GitHub(None).compare("Core_API", "v1.0.0", "v1.1.0")
        finally:
            sync.request = orig
        self.assertEqual((status, len(messages), truncated), ("ahead", 220, False))
        self.assertEqual(len(urls), 3)
        self.assertEqual(sync.keys_of(messages), ["MAIR-1", "MAIR-2", "MAIR-3"])


class PayloadTest(unittest.TestCase):
    def test_payload_merges_and_sorts_the_keys(self):
        moves = [{"keys": ["MAIR-10", "MAIR-2"]}, {"keys": ["MAIR-2", "MAIR-1"]}]
        self.assertEqual(sync.payload_of("prod", moves, "abc", "https://x", False),
                         {"env": "prod", "keys": ["MAIR-1", "MAIR-2", "MAIR-10"], "after": "abc",
                          "run_url": "https://x", "dry_run": False})


class SummaryTest(unittest.TestCase):
    MOVES = [{"image": "core-api", "repo": "Core_API", "old": "3.0.0", "new": "3.1.0",
              "keys": ["MAIR-10"], "truncated": True}]

    def test_summary_lists_moves_and_the_answer_of_n8n(self):
        answer = {"plan": [{"rec": "REC-3", "from": "A tester", "to": "En prod", "dev": ["MAIR-10"]}],
                  "moved": ["REC-3"], "ignored": [{"rec": "REC-41", "reason": "obsolete"}],
                  "unmatched": ["MAIR-11"]}
        text = sync.render_summary("prod", self.MOVES, [("auth-api", "nouvelle")], answer, None)
        self.assertIn("| `core-api` | Core_API | `3.0.0` | `3.1.0` | MAIR-10 (plus de 5 000 commits", text)
        self.assertIn("avancés par n8n", text)
        self.assertIn("- REC-3 : A tester → En prod (MAIR-10)", text)
        self.assertIn("REC-41 (obsolete)", text)
        self.assertIn("MAIR-11", text)
        self.assertIn("`auth-api` : nouvelle", text)

    def test_summary_of_a_dry_run(self):
        answer = {"dryRun": True, "moved": [],
                  "plan": [{"rec": "REC-3", "from": "A tester", "to": "Staging", "dev": ["MAIR-10"]}]}
        text = sync.render_summary("staging", self.MOVES, [], answer, "Simulation : aucun ticket modifié.")
        self.assertIn("à avancer (simulation)", text)
        self.assertIn("> Simulation", text)


class MainTest(unittest.TestCase):
    def setUp(self):
        self.env = dict(sync.os.environ)
        self.files = {
            ("a", "clusters/_base/staging.yaml"): BASE_PROD,
            ("b", "clusters/_base/staging.yaml"): BASE_PROD.replace('tag: "3.0.0"', 'tag: "3.1.0"'),
        }
        self.orig_collect = sync.collect
        github = FakeGitHub({("Core_API", "v3.0.0", "v3.1.0"): ("ahead", ["feat: MAIR-5 x"], False)})
        sync.collect = lambda env, b, a, gh: self.orig_collect(env, b, a, github, reader(self.files))

    def tearDown(self):
        sync.collect = self.orig_collect
        sync.os.environ.clear()
        sync.os.environ.update(self.env)

    def test_new_branch_has_nothing_to_compare(self):
        self.assertEqual(sync.main(["--env", "staging", "--before", "0" * 40, "--after", "abc"]), 0)

    def test_posts_the_keys_with_the_secret(self):
        sync.os.environ["N8N_WEBHOOK_SECRET"] = "secret-de-test"
        sync.os.environ.pop("N8N_RECETTE_URL", None)
        calls = []

        def post(url, secret, payload):
            calls.append((url, secret, payload))
            return {"plan": [], "moved": []}

        self.assertEqual(sync.main(["--env", "staging", "--before", "a", "--after", "b", "--dry-run"],
                                   post=post), 0)
        self.assertEqual(calls, [(sync.DEFAULT_N8N_URL, "secret-de-test",
                                  {"env": "staging", "keys": ["MAIR-5"], "after": "b",
                                   "run_url": "", "dry_run": True})])

    def test_without_the_secret_nothing_is_sent(self):
        sync.os.environ.pop("N8N_WEBHOOK_SECRET", None)
        post = lambda *a: self.fail("posted without secret")
        self.assertEqual(sync.main(["--env", "staging", "--before", "a", "--after", "b"], post=post), 0)

    def test_n8n_failure_fails_the_job(self):
        sync.os.environ["N8N_WEBHOOK_SECRET"] = "secret-de-test"

        def post(*args):
            raise sync.Error("POST: HTTP 500")

        self.assertEqual(sync.main(["--env", "staging", "--before", "a", "--after", "b"], post=post), 1)


if __name__ == "__main__":
    unittest.main()
