#!/usr/bin/env python3
"""Tell n8n which MAIR tickets a staging / prod promotion deployed, so it moves their REC tickets.

The `staging` and `prod` branches of this repo pin the image of every service (ADR 0002). When
one of them moves (a Promote, or an argocd-image-updater commit on `staging`), this script:

  1. reads the image tags of the mairie360 instance of that environment before and after
     (clusters/_base/<env>.yaml, values.yaml, images.yaml, merged like the instances AppSet);
  2. for every image whose tag changed, lists the commits of its repository between the two
     tags (GitHub compare API: `dev-<sha>` / `staging-<sha>` -> that commit, `X.Y.Z` -> `vX.Y.Z`,
     `X.Y.Z-dev.N` / `X.Y.Z-rc.N` -> the commit of the image's `org.opencontainers.image.revision`
     label, read from GHCR, MAIR-1272)
     and collects the MAIR-<n> keys of their messages;
  3. posts them to the n8n workflow "Recette Jira : synchro des promotions Deploiment"
     (webhook `recette-jira-sync`, header `X-Auth-Header` = N8N_WEBHOOK_SECRET, like
     mairie360/CICD's notify action). n8n holds the Jira credentials and moves the REC tickets
     of those keys forward, with a comment: the tickets linked to a MAIR key, and a MAIR ticket
     moved to REC itself (its former key still resolves, MAIR-1458). Staging: `A tester` ->
     `Staging`. Prod: only `Prêt` -> `En prod`; a delivered ticket still `A tester` or
     `Staging` stays where it is and is listed as delivered without validation. Never
     backwards, never a ticket labelled `obsolete`. Its answer (plan, moved, unvalidated...)
     is written to the summary.

    scripts/jira-recette-sync.py --env staging|prod --before <sha> --after <sha>
                                 [--run-url <url>] [--summary <file>] [--dry-run]

Environment: GH_TOKEN or GITHUB_TOKEN (the service repositories are public, the run's token is
enough), N8N_WEBHOOK_SECRET (without it nothing is sent: the summary lists the keys, with a
warning), N8N_RECETTE_URL (default the production webhook below).

A rollback (the new tag is behind the old one) or an image without a previous tag sends nothing.
Exit 0 (sent, or nothing to do) / 1 (a GitHub or n8n call failed) / 2 (usage or values error).
"""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER = "mairie360"
ORG = "mairie360"
DEFAULT_N8N_URL = "https://n8n.mairie360-eip.fr/webhook/recette-jira-sync"
ENVS = ("staging", "prod")

# GHCR image name -> repository of the code it is built from, one "<image> <repo>" per line
# (a table, not a dict literal: `"<x>-api": "<Repo>"` reads as an API key to Gitleaks' generic rule)
IMAGE_REPOS = dict(line.split() for line in """
    database              Database
    liquibase-migrations  Database
    auth-api              Auth_API
    mairie360-api         Mairie360_API
    compliance-api        Compliance_API
    core-api              Core_API
    project-api           Project_API
    calendar-api          Calendar_API
    message-api           Message_API
    elearning-api         ELearning_API
    bff-mairie360         Mairie360_BFF
    bff-user              BFF_user
    bff-project           BFF_Project
    bff-calendar          BFF_Calendar
    bff-message           BFF_Message
    bff-dashboard         BFF_Dashboard
    bff-settings          BFF_Settings
    bff-elearning         BFF_Elearning
    login-front           Login_Web_Service
    mairie360-front       Mairie360_Web_Service
    administrator-front   Administrator_Web_Service
    projects-front        Projects_Web_Service
    calendar-front        Calendars_Web_Service
    message-front         Messages_Web_Service
    elearning-front       Elearning_Web_Service
    dashboard-front       Dashboard_Web_Service
    settings-front        Settings_Web_Service
""".strip().splitlines())
# Values keys whose image block carries no repository (the chart sets it).
DEFAULT_IMAGES = {"database": "database", "liquibase": "liquibase-migrations"}

KEY = re.compile(r"\bMAIR-\d+\b")
# Conventional Commits type of a message's first line (`feat(scope)!: ...` -> feat).
COMMIT_TYPE = re.compile(r"^([a-z]+)(?:\([^)]*\))?!?:")
SHA_TAG = re.compile(r"^(?:dev|staging)-([0-9a-f]{7,40})$")
# MAIR-1270 / MAIR-1272: the semver prerelease tags of mairie360/CICD's current major carry no sha.
PRERELEASE_TAG = re.compile(r"^\d+\.\d+\.\d+-(?:dev|rc)\.\d+$")
REVISION_LABEL = "org.opencontainers.image.revision"
MANIFESTS = ", ".join((
    "application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json"))
SEMVER_TAG = re.compile(r"^v?(\d+\.\d+\.\d+)$")
NULL_SHA = re.compile(r"^0+$")


class Error(Exception):
    """A GitHub or n8n call failed."""


class UsageError(Exception):
    """Bad arguments or unreadable values."""


# ------------------------------------------------------------------ values

def deep_merge(base, override):
    """Helm's merge of two values files: maps merge, anything else is replaced."""
    if not isinstance(base, dict) or not isinstance(override, dict):
        return override
    merged = dict(base)
    for key, value in override.items():
        merged[key] = deep_merge(merged[key], value) if key in merged else value
    return merged


def git_show(rev, path):
    """Content of <path> at <rev>, None when the file does not exist there."""
    result = subprocess.run(["git", "-C", ROOT, "show", "{}:{}".format(rev, path)],
                            capture_output=True, text=True)
    if result.returncode != 0:
        return None
    return result.stdout


def values_at(rev, env, read=git_show):
    """Merged values of the mairie360 instance of <env> at <rev>, in the instances AppSet's order."""
    files = ["clusters/_base/{}.yaml".format(env),
             "clusters/{}/instances/{}/values.yaml".format(ORG, env),
             "clusters/{}/instances/{}/images.yaml".format(ORG, env)]
    merged = {}
    found = False
    for path in files:
        text = read(rev, path)
        if text is None:
            continue
        found = True
        try:
            data = yaml.safe_load(text) or {}
        except yaml.YAMLError as exc:
            raise UsageError("{} at {}: {}".format(path, rev, exc))
        merged = deep_merge(merged, data)
    if not found:
        raise UsageError("no values for {} at {}".format(env, rev))
    return merged


def image_blocks(values):
    """[(repository, tag)] of every image block of the values that names a tag."""
    found = []

    def walk(node, key):
        if isinstance(node, dict):
            image = node.get("image")
            if isinstance(image, dict) and image.get("tag") not in (None, ""):
                repository = image.get("repository") or DEFAULT_IMAGES.get(key)
                if repository:
                    found.append((str(repository), str(image["tag"])))
            for child_key, child in node.items():
                walk(child, child_key)
        elif isinstance(node, list):
            for child in node:
                walk(child, key)

    walk(values, None)
    return found


def images(values):
    """{image name: tag} of every image block of the values."""
    return {repository.rsplit("/", 1)[-1]: tag for repository, tag in image_blocks(values)}


def image_slots(values):
    """{values path: {repository, tag, enabled}} of every image block, tagged or not (MAIR-1459).

    The path names where the block sits ("APIs.instances.core-api", "retention"), so two instances
    of one image stay apart. repository / tag / enabled are the values' own, None when the block
    leaves them to the chart.
    """
    found = {}

    def walk(node, path):
        if isinstance(node, dict):
            image = node.get("image")
            if isinstance(image, dict):
                found[".".join(path)] = {
                    "repository": image.get("repository"),
                    "tag": None if image.get("tag") in (None, "") else str(image["tag"]),
                    "enabled": node.get("enabled"),
                }
            for child_key, child in node.items():
                walk(child, path + [str(child_key)])
        elif isinstance(node, list):
            for index, child in enumerate(node):
                walk(child, path + [str(index)])

    walk(values, [])
    return found


def changed_images(before, after):
    """[(image, old tag, new tag)] of the images whose tag moved (sorted)."""
    return sorted((name, before.get(name), tag) for name, tag in after.items()
                  if before.get(name) != tag)


class _NoAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """GHCR blobs redirect to a signed URL on another host: never send it the registry token."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlsplit(newurl).netloc != urllib.parse.urlsplit(req.full_url).netloc:
            new.remove_header("Authorization")
        return new


def image_revision(image, tag):
    """Commit an image was built from (its revision label on GHCR), None when unreadable.

    The mairie360 images are public: an anonymous pull token is enough.
    """
    opener = urllib.request.build_opener(_NoAuthOnRedirect)
    path = "{}/{}".format(OWNER, image)

    def get(url, headers=None):
        with opener.open(urllib.request.Request(url, headers=headers or {}), timeout=30) as response:
            return json.load(response)

    try:
        token = get("https://ghcr.io/token?" + urllib.parse.urlencode(
            {"service": "ghcr.io", "scope": "repository:{}:pull".format(path)}))["token"]
        auth = {"Authorization": "Bearer " + token, "Accept": MANIFESTS}
        manifest = get("https://ghcr.io/v2/{}/manifests/{}".format(path, urllib.parse.quote(tag)), auth)
        platforms = [m for m in manifest.get("manifests", [])
                     if (m.get("platform") or {}).get("os") != "unknown"]
        if platforms:
            manifest = get("https://ghcr.io/v2/{}/manifests/{}".format(path, platforms[0]["digest"]), auth)
        config = get("https://ghcr.io/v2/{}/blobs/{}".format(path, manifest["config"]["digest"]),
                     {"Authorization": auth["Authorization"]})
    except (urllib.error.URLError, KeyError, ValueError, IndexError):
        return None
    return ((config.get("config") or {}).get("Labels") or {}).get(REVISION_LABEL)


def git_ref(tag, image=None, revision=image_revision):
    """Commit-ish of a pinned tag: the sha of dev-/staging-<sha>, v<X.Y.Z> of a release, the
    revision label of a X.Y.Z-dev.N / X.Y.Z-rc.N image, else None."""
    if tag is None:
        return None
    if PRERELEASE_TAG.match(tag):
        return revision(image, tag) if image else None
    match = SHA_TAG.match(tag)
    if match:
        return match.group(1)
    match = SEMVER_TAG.match(tag)
    if match:
        return "v" + match.group(1)
    return None


def keys_of(messages):
    """Sorted MAIR keys found in commit messages."""
    keys = set()
    for message in messages:
        keys.update(KEY.findall(message or ""))
    return sorted(keys, key=lambda k: int(k.split("-")[1]))


def commit_type(message):
    """Conventional Commits type of a message (`fix`, `chore`...), `unknown` without one."""
    match = COMMIT_TYPE.match((message or "").lstrip())
    return match.group(1) if match else "unknown"


def key_types(messages):
    """{MAIR key: sorted commit types of the messages naming it} (MAIR-1459)."""
    found = {}
    for message in messages:
        for key in set(KEY.findall(message or "")):
            found.setdefault(key, set()).add(commit_type(message))
    return {key: sorted(types) for key, types in found.items()}


# ------------------------------------------------------------------ HTTP

def request(method, url, headers, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise Error("{} {}: HTTP {} {}".format(method, url, exc.code, detail))
    except urllib.error.URLError as exc:
        raise Error("{} {}: {}".format(method, url, exc.reason))


class GitHub:
    def __init__(self, token):
        self.headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            self.headers["Authorization"] = "Bearer " + token

    def compare(self, repo, base, head, per_page=100, max_pages=50):
        """(status, [commit messages], truncated) of base...head, every page of commits."""
        url = "https://api.github.com/repos/{}/{}/compare/{}...{}".format(
            OWNER, repo, urllib.parse.quote(base, safe=""), urllib.parse.quote(head, safe=""))
        messages, status, total = [], None, 0
        for page in range(1, max_pages + 1):
            data = request("GET", "{}?per_page={}&page={}".format(url, per_page, page), self.headers)
            status = data.get("status")
            total = data.get("total_commits", 0)
            commits = data.get("commits") or []
            messages += [c.get("commit", {}).get("message", "") for c in commits]
            if len(commits) < per_page or len(messages) >= total:
                break
        return status, messages, total > len(messages)


def send_to_n8n(url, secret, payload):
    """POST the promotion to the n8n workflow; its JSON answer (plan, moved, unmatched)."""
    return request("POST", url, {"X-Auth-Header": secret, "Accept": "application/json"}, payload)


# ------------------------------------------------------------------ sync

# Reason of the skipped images whose new tag delivers nothing: the only skip the prod gate accepts.
SAME_OR_BEHIND = "retour en arrière ou même commit"


def collect(env, before_rev, after_rev, github, read=git_show, revision=image_revision):
    """Images that moved, with the MAIR keys of their new commits.

    Returns (moves, skipped): moves = [{image, repo, old, new, keys, truncated}],
    skipped = [(image, reason)].
    """
    old = images(values_at(before_rev, env, read))
    new = images(values_at(after_rev, env, read))
    moves, skipped, seen = [], [], {}
    for name, old_tag, new_tag in changed_images(old, new):
        repo = IMAGE_REPOS.get(name)
        if repo is None:
            skipped.append((name, "image inconnue de IMAGE_REPOS"))
            continue
        base, head = git_ref(old_tag, name, revision), git_ref(new_tag, name, revision)
        if base is None or head is None:
            skipped.append((name, "tag sans commit ({} -> {})".format(old_tag, new_tag)))
            continue
        if (repo, base, head) in seen:
            # database and liquibase-migrations come from the same commit: compared once, and
            # the image is recorded with the comparison so that the gate knows its tags moved too
            first = seen[(repo, base, head)]
            if first is None:
                skipped.append((name, "{} ({} -> {})".format(SAME_OR_BEHIND, old_tag, new_tag)))
            else:
                first["images"].append((name, old_tag, new_tag))
            continue
        status, messages, truncated = github.compare(repo, base, head)
        if status in ("behind", "identical"):
            seen[(repo, base, head)] = None
            skipped.append((name, "{} ({} -> {})".format(SAME_OR_BEHIND, old_tag, new_tag)))
            continue
        move = {"image": name, "repo": repo, "old": old_tag, "new": new_tag,
                "images": [(name, old_tag, new_tag)],
                "keys": keys_of(messages), "types": key_types(messages), "truncated": truncated,
                "unkeyed": [(message or "").splitlines()[0] for message in messages
                            if message and not KEY.search(message)]}
        seen[(repo, base, head)] = move
        moves.append(move)
    return moves, skipped


def payload_of(env, moves, after, run_url, dry_run):
    """Body sent to n8n: the environment and every MAIR key the promotion deployed."""
    keys = sorted({k for move in moves for k in move["keys"]}, key=lambda k: int(k.split("-")[1]))
    return {"env": env, "keys": keys, "after": after, "run_url": run_url, "dry_run": dry_run}


def render_summary(env, moves, skipped, answer, note):
    lines = ["### Recette Jira : `{}`".format(env), ""]
    if note:
        lines += ["> {}".format(note), ""]
    if not moves:
        lines.append("Aucune image n'a changé de version : rien à synchroniser.")
    else:
        lines += ["| Image | Dépôt | Avant | Après | Tickets |", "| --- | --- | --- | --- | --- |"]
        for move in moves:
            keys = ", ".join(move["keys"]) or "—"
            if move["truncated"]:
                keys += " (plus de 5 000 commits : liste incomplète)"
            lines.append("| `{}` | {} | `{}` | `{}` | {} |".format(
                move["image"], move["repo"], move["old"], move["new"], keys))
    if answer:
        plan = answer.get("plan") or []
        moved = set(answer.get("moved") or [])
        if plan:
            verb = "avancés" if moved else "à avancer (simulation)" if answer.get("dryRun") else "prévus"
            lines += ["", "Tickets de recette {} par n8n :".format(verb), ""]
            for step in plan:
                done = "" if not moved or step.get("rec") in moved else " (non déplacé)"
                lines.append("- {} : {} → {} ({}){}".format(
                    step.get("rec"), step.get("from"), step.get("to"), ", ".join(step.get("dev") or []), done))
        else:
            lines += ["", "Aucun ticket de recette à avancer."]
        unvalidated = answer.get("unvalidated") or []
        if unvalidated:
            lines += ["", "> [!WARNING]", "> Livrés en prod sans validation de recette (laissés en place) : " + ", ".join(
                "{} ({} : {})".format(u.get("rec"), u.get("status"), ", ".join(u.get("dev") or []))
                for u in unvalidated)]
        ignored = answer.get("ignored") or []
        if ignored:
            lines += ["", "Laissés tels quels : " + ", ".join(
                "{} ({})".format(i.get("rec"), i.get("reason")) for i in ignored)]
        unmatched = answer.get("unmatched") or []
        if unmatched:
            lines += ["", "Sans ticket de recette (domaine exclu, ou recette pas encore créée) : "
                      + ", ".join(unmatched)]
    if skipped:
        lines += ["", "Ignorées :", ""] + ["- `{}` : {}".format(n, why) for n, why in skipped]
    return "\n".join(lines) + "\n"


def main(argv=None, post=send_to_n8n):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env", required=True, choices=ENVS)
    parser.add_argument("--before", required=True)
    parser.add_argument("--after", required=True)
    parser.add_argument("--run-url", default="")
    parser.add_argument("--summary")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    def write(text):
        sys.stdout.write(text)
        if args.summary:
            with open(args.summary, "a", encoding="utf-8") as f:
                f.write(text)

    if not args.before or NULL_SHA.match(args.before):
        write("### Recette Jira : `{}`\n\nPas de commit précédent (nouvelle branche) : rien à comparer.\n"
              .format(args.env))
        return 0

    github = GitHub(os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"))
    try:
        moves, skipped = collect(args.env, args.before, args.after, github)
    except UsageError as exc:
        print("::error title=Recette Jira::{}".format(exc))
        return 2
    except Error as exc:
        print("::error title=Recette Jira::{}".format(exc))
        return 1

    payload = payload_of(args.env, moves, args.after, args.run_url, args.dry_run)
    if not payload["keys"]:
        write(render_summary(args.env, moves, skipped, None, None))
        return 0
    secret = os.environ.get("N8N_WEBHOOK_SECRET")
    if not secret:
        print("::warning title=Recette Jira::N8N_WEBHOOK_SECRET absent : clés non envoyées à n8n")
        write(render_summary(args.env, moves, skipped, None,
                             "N8N_WEBHOOK_SECRET absent : clés listées, rien envoyé à n8n."))
        return 0
    try:
        answer = post(os.environ.get("N8N_RECETTE_URL") or DEFAULT_N8N_URL, secret, payload)
    except Error as exc:
        print("::error title=Recette Jira::n8n : {}".format(exc))
        write(render_summary(args.env, moves, skipped, None, "Appel à n8n en échec : réponse inconnue, vérifier l'exécution du workflow dans n8n (les tickets ont pu bouger)."))
        return 1
    write(render_summary(args.env, moves, skipped, answer if isinstance(answer, dict) else None,
                         "Simulation : aucun ticket modifié." if args.dry_run else None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
