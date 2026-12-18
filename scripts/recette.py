#!/usr/bin/env python3
"""Keep prod aligned with the acceptance (REC board): Promote gate and prod feature flags.

Epic MAIR-1457. Images are built once and promoted, so the code of a ticket still under
acceptance reaches prod with the promotion that carries it. Two safeguards:

  gate (MAIR-1459, job `recette` of Promote, target prod): lists the MAIR tickets the
      promotion delivers (the commits behind every image tag that moves between the current
      `prod` and the promoted commit, like scripts/jira-recette-sync.py) and asks n8n their
      REC status (workflow "Recette Jira : synchro des promotions Deploiment", `mode: status`,
      read-only). Refused while a delivered ticket is neither « Prêt » nor « En prod » (a
      ticket not moved to REC yet counts as not validated), unless:
        - every commit naming it is `ci`, `test`, `docs` or `chore`;
        - it carries the label `hors-recette` (on the MAIR ticket or its REC ticket);
        - it belongs to a flag of features.yaml that prod keeps off.
      An exception given with its reason (`--exception`) turns those refusals into a warning.
      Also refused, exception or not: a flag of the prod list (global.features.enabled of
      clusters/_base/prod.yaml) unknown to features.yaml or whose tickets are not all « Prêt »
      or « En prod » (MAIR-1460), and n8n or Jira unreachable.

  check-features (CI, offline): features.yaml is well formed and the prod list only names
      flags it declares.

  compute-features (MAIR-1460): the flags of features.yaml whose tickets are all « Prêt » or
      « En prod », i.e. the prod list; `--write` puts it between the markers of
      clusters/_base/prod.yaml (commit it on main, then promote).

    scripts/recette.py gate --current <sha> --promoted <sha> [--exception <why>]
                            [--run-url <url>] [--summary <file>]
    scripts/recette.py check-features
    scripts/recette.py compute-features [--write] [--summary <file>]

Environment: GH_TOKEN / GITHUB_TOKEN (compares of the public service repositories),
N8N_WEBHOOK_SECRET (required as soon as a status must be read), N8N_RECETTE_URL (default the
production webhook of scripts/jira-recette-sync.py).
Exit 0 (allowed) / 1 (refused, or n8n / Jira / GitHub unreachable) / 2 (usage or files error).
"""
import argparse
import glob
import importlib.util
import os
import re
import subprocess
import sys

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REGISTRY = os.path.join(ROOT, "features.yaml")
PROD_VALUES = os.path.join(ROOT, "clusters", "_base", "prod.yaml")
PROD_INSTANCES = os.path.join(ROOT, "clusters", "*", "instances", "prod")

_spec = importlib.util.spec_from_file_location("jira_recette_sync", os.path.join(ROOT, "scripts", "jira-recette-sync.py"))
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)

FLAG_NAME = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
TICKET_AS_NAME = re.compile(r"^mair-\d+$")
TICKET = re.compile(r"^MAIR-\d+$")
# Commit types that never change what a user sees (MAIR-1459).
EXEMPT_TYPES = {"ci", "test", "docs", "chore"}
EXEMPT_LABEL = "hors-recette"
# Images built by mairie360/CICD from the GitHub repositories of IMAGE_REPOS (MAIR-1459).
TRUSTED_REGISTRY = "ghcr.io/mairie360/"
VALIDATED = {"Prêt", "En prod"}
BEGIN = "# BEGIN features.enabled (scripts/recette.py)"
END = "# END features.enabled"


class Refused(Exception):
    """A file this script reads is unusable."""


def num(key):
    return int(key.split("-")[1])


# ------------------------------------------------------------------ registry

class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader refusing a key written twice in one mapping (the last one would silently win).

    The keys are checked on the composed nodes, before any construction: expanding a merge
    (`<<: *anchor`) rewrites the merged mapping nodes in place, and an inherited key would then
    look written twice. Merge keys themselves are skipped: an explicit key may override them.
    """

    def construct_document(self, node):
        _check_unique_keys(node, set())
        return super().construct_document(node)


def _check_unique_keys(node, visited):
    if id(node) in visited:
        return
    visited.add(id(node))
    if isinstance(node, yaml.MappingNode):
        seen = set()
        for key_node, value_node in node.value:
            if key_node.tag != "tag:yaml.org,2002:merge" and isinstance(key_node, yaml.ScalarNode):
                key = (key_node.tag, key_node.value)
                if key in seen:
                    raise yaml.constructor.ConstructorError(
                        None, None, "duplicate key {!r}".format(key_node.value), key_node.start_mark)
                seen.add(key)
            _check_unique_keys(key_node, visited)
            _check_unique_keys(value_node, visited)
    elif isinstance(node, yaml.SequenceNode):
        for item in node.value:
            _check_unique_keys(item, visited)


def load_unique(text):
    """yaml.safe_load, refusing duplicate keys."""
    return yaml.load(text, Loader=_UniqueKeyLoader)  # noqa: S506 (a SafeLoader subclass)


def load_registry(text):
    """{flag: {description, tickets}} of features.yaml; Refused listing every problem."""
    try:
        data = load_unique(text) or {}
    except yaml.YAMLError as exc:
        raise Refused("features.yaml: {}".format(exc))
    features = data.get("features") if isinstance(data, dict) else None
    if features is None:
        features = {}
    if not isinstance(features, dict):
        raise Refused("features.yaml: `features` must be a mapping of flag names")
    problems = []
    registry = {}
    for name, entry in features.items():
        name = str(name)
        if not FLAG_NAME.match(name) or TICKET_AS_NAME.match(name):
            problems.append("{!r}: a flag is named after its feature, in kebab case, never a ticket".format(name))
            continue
        if not isinstance(entry, dict):
            problems.append("{}: expected `description` and `tickets`".format(name))
            continue
        unknown = set(entry) - {"description", "tickets"}
        if unknown:
            problems.append("{}: unknown keys {}".format(name, ", ".join(sorted(unknown))))
        description = entry.get("description")
        if not isinstance(description, str) or not description.strip():
            problems.append("{}: `description` is required".format(name))
        tickets = entry.get("tickets")
        if not isinstance(tickets, list) or not tickets:
            problems.append("{}: `tickets` lists the MAIR tickets of the feature".format(name))
            continue
        bad = [t for t in tickets if not isinstance(t, str) or not TICKET.match(t)]
        if bad:
            problems.append("{}: not MAIR keys: {}".format(name, ", ".join(map(str, bad))))
            continue
        registry[name] = {"description": description, "tickets": sorted(set(tickets), key=num)}
    if problems:
        raise Refused("features.yaml:\n  - " + "\n  - ".join(problems))
    return registry


def prod_flags(values):
    """global.features.enabled of the prod values (a list of names)."""
    features = ((values or {}).get("global") or {}).get("features") or {}
    if features.get("all"):
        raise Refused("global.features.all is set for prod: prod only lists validated flags")
    enabled = features.get("enabled") or []
    if not isinstance(enabled, list):
        raise Refused("global.features.enabled must be a list")
    return [str(name) for name in enabled]


def check_prod_list(registry, enabled):
    """Problems of the prod list against the registry."""
    problems = []
    for name in enabled:
        if name not in registry:
            problems.append("flag `{}` of the prod list is not declared in features.yaml".format(name))
    if len(set(enabled)) != len(enabled):
        problems.append("the prod list names a flag twice")
    return problems


def write_prod_list(text, enabled):
    """clusters/_base/prod.yaml with the list between its markers replaced."""
    pattern = re.compile(r"^(?P<indent>[ \t]*){}\n(?P<body>.*?)^[ \t]*{}$".format(re.escape(BEGIN), re.escape(END)),
                         re.M | re.S)
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        raise Refused("clusters/_base/prod.yaml: expected one `{}` ... `{}` block".format(BEGIN, END))
    indent = matches[0].group("indent")
    body = "{}enabled: [{}]\n".format(indent, ", ".join(sorted(enabled)))
    start, end = matches[0].span("body")
    return text[:start] + body + text[end:]


# ------------------------------------------------------------------ statuses

def read_statuses(keys, post, after="", run_url=""):
    """{MAIR key: {found, labels, rec: [{key, status, labels}]}} from n8n's status mode.

    The call carries dry_run too, so an older workflow that ignores `mode` moves nothing; its
    answer has no `tickets` and is refused.
    """
    if not keys:
        return {}
    secret = os.environ.get("N8N_WEBHOOK_SECRET")
    if not secret:
        raise sync.Error("N8N_WEBHOOK_SECRET is not set: the REC statuses cannot be read")
    payload = {"env": "prod", "mode": "status", "keys": sorted(set(keys), key=num),
               "after": after, "run_url": run_url, "dry_run": True}
    answer = post(os.environ.get("N8N_RECETTE_URL") or sync.DEFAULT_N8N_URL, secret, payload)
    tickets = answer.get("tickets") if isinstance(answer, dict) else None
    if not isinstance(tickets, list):
        raise sync.Error("n8n answered without `tickets`: publish the version of the workflow "
                         "« Recette Jira : synchro des promotions Deploiment » that has the status mode")
    statuses = {t.get("key"): t for t in tickets if isinstance(t, dict) and t.get("key")}
    missing = sorted(set(keys) - set(statuses), key=num)
    if missing:
        raise sync.Error("n8n did not answer for " + ", ".join(missing))
    return statuses


def live_rec(status):
    """REC tickets of a key, the `obsolete` ones left out."""
    return [r for r in (status or {}).get("rec") or [] if "obsolete" not in (r.get("labels") or [])]


def is_validated(status):
    """Every (non obsolete) REC ticket of the key is « Prêt » or « En prod », and there is one."""
    rec = live_rec(status)
    return bool(rec) and all(r.get("status") in VALIDATED for r in rec)


def is_hors_recette(status):
    status = status or {}
    labels = set(status.get("labels") or [])
    for rec in status.get("rec") or []:
        labels.update(rec.get("labels") or [])
    return EXEMPT_LABEL in labels


def describe(status):
    """What the acceptance knows of a key, for the summary."""
    if not status or not status.get("found"):
        return "ticket introuvable dans Jira"
    rec = live_rec(status)
    if not rec:
        return "pas de ticket de recette (REC)"
    return ", ".join("{} : {}".format(r.get("key"), r.get("status") or "?") for r in rec)


# ------------------------------------------------------------------ gate

def delivered(moves):
    """{MAIR key: set of commit types} over every move."""
    types = {}
    for move in moves:
        for key, found in (move.get("types") or {}).items():
            types.setdefault(key, set()).update(found)
        for key in move.get("keys") or []:
            types.setdefault(key, set())
    return types


def flag_of(registry):
    """{MAIR key: [flags]} of the registry."""
    flags = {}
    for name, entry in registry.items():
        for key in entry["tickets"]:
            flags.setdefault(key, []).append(name)
    return flags


def keys_to_read(types, registry, enabled):
    """The keys whose REC status the gate needs."""
    flags = flag_of(registry)
    keys = set()
    for key, found in types.items():
        if found and found <= EXEMPT_TYPES:
            continue
        if flags.get(key) and not set(flags[key]) & set(enabled):
            continue  # its code is dark in prod
        keys.add(key)
    for name in enabled:
        keys.update((registry.get(name) or {}).get("tickets") or [])
    return keys


def decide(types, registry, enabled, statuses):
    """(rows, blocking, bad_flags): one row per delivered key, the blocking keys, the problems
    of the prod list."""
    flags = flag_of(registry)
    rows, blocking = [], []
    for key in sorted(types, key=num):
        found = types[key]
        status = statuses.get(key)
        on = [f for f in flags.get(key, []) if f in enabled]
        if found and found <= EXEMPT_TYPES:
            decision = "exempté (commits {})".format(", ".join(sorted(found)))
        elif flags.get(key) and not on:
            decision = "derrière le flag {} (désactivé en prod)".format(", ".join("`{}`".format(f) for f in flags[key]))
        elif is_validated(status):
            decision = "validé"
        elif is_hors_recette(status):
            decision = "exempté (label `{}`)".format(EXEMPT_LABEL)
        else:
            decision = "**bloquant**"
            blocking.append(key)
        rows.append((key, describe(status) if status is not None else "—", decision))
    bad_flags = check_prod_list(registry, enabled)
    for name in enabled:
        tickets = (registry.get(name) or {}).get("tickets") or []
        pending = [t for t in tickets if not is_validated(statuses.get(t))]
        if pending:
            bad_flags.append("flag `{}` activé en prod mais pas validé : {}".format(
                name, ", ".join("{} ({})".format(t, describe(statuses.get(t))) for t in pending)))
    return rows, blocking, bad_flags


def unassessed(moves, skipped):
    """Deliveries the gate could not read whole: their tickets were never checked.

    A truncated comparison (over GitHub's 5 000 commits), a new image (no previous tag), a tag
    without a commit or an image missing from IMAGE_REPOS. Only an identical or backward move
    delivers nothing and is safe.
    """
    found = ["`{}` : comparaison tronquée ({} -> {})".format(m["image"], m["old"], m["new"])
             for m in moves if m.get("truncated")]
    found += ["`{}` : {}".format(name, why) for name, why in skipped if not why.startswith(sync.SAME_OR_BEHIND)]
    return found


def slot_changes(before, after, default_before=None, default_after=None):
    """Deliveries the collector does not see, between two prod values (MAIR-1459).

    The collector compares tags by image name. These changes would run something new in prod with
    no delivery to assess: a repository changed under the same name (with or without a tag of its
    own: a block may take its tag from the chart), an image override or an explicit tag removed
    (the chart's own then runs), an instance turned on whose tag did not move, a tag that moved
    on, or an instance added with, an image name another instance also uses (the inventory by
    name keeps only one of them), a new instance of a repository no running instance ran, and a
    tag that moved in a repository outside ghcr.io/mairie360 (its commits are not those of the
    GitHub repository the comparison reads).

    default_before / default_after give the chart's own image of a values path at each revision
    ({repository, tag}, None when unknown): a removed override or tag that leaves the effective
    image unchanged delivers nothing.
    """
    default_before = default_before or (lambda path: None)
    default_after = default_after or (lambda path: None)

    def same_effective(path, prev, slot):
        """True when the image that runs is known and identical at both revisions."""
        was, now = default_before(path) or {}, default_after(path) or {}
        old_image = (prev.get("repository") or was.get("repository"), prev.get("tag") or was.get("tag"))
        new_image = ((slot or {}).get("repository") or now.get("repository"),
                     (slot or {}).get("tag") or now.get("tag"))
        return None not in old_image and old_image == new_image

    old, new = sync.image_slots(before), sync.image_slots(after)
    by_name_old, by_name_new = sync.images(before), sync.images(after)

    def effective(path, slot):
        return slot.get("repository") or sync.DEFAULT_IMAGES.get(path.rsplit(".", 1)[-1])

    def runs(slot):
        return slot.get("enabled") is not False

    # Only what ran is evidence: a disabled instance pinned to an image never ran it.
    ran_before = {effective(path, slot) for path, slot in old.items() if runs(slot)} - {None}
    found = []
    for path in sorted(set(old) - set(new)):
        prev = old[path]
        if not runs(prev) or not (prev["repository"] or prev["tag"]):
            continue
        node = node_at(after, path)
        if node is None and ".instances." in path:
            continue  # the instance is gone: it stops running, nothing new runs
        if isinstance(node, dict) and node.get("enabled") is False:
            continue
        if same_effective(path, prev, None):
            continue  # the chart runs the image the override named
        found.append("`{}` : surcharge d'image retirée ({}:{} -> défaut du chart)".format(
            path, prev["repository"] or "défaut du chart", prev["tag"] or "défaut du chart"))
    for path in sorted(new):
        slot, prev = new[path], old.get(path, {})
        if not runs(slot):
            continue
        if not prev and slot["tag"] and effective(path, slot) and effective(path, slot) not in ran_before:
            # A new instance of a repository no instance ran: by name and tag it may look like one.
            found.append("`{}` : nouvelle instance d'un dépôt qui ne tournait pas ({})".format(
                path, effective(path, slot)))
        # A block without a tag of its own runs the chart's tag: only its repository can move it,
        # also when the block itself is new (the chart default image ran before).
        if ((prev and prev.get("repository") != slot["repository"]) or (
                not prev and slot["repository"] and not slot["tag"])) and not same_effective(path, prev, slot):
            found.append("`{}` : dépôt d'image changé ({} -> {})".format(
                path, prev.get("repository") or "défaut du chart", slot["repository"] or "défaut du chart"))
        if prev.get("tag") and not slot["tag"] and not same_effective(path, prev, slot):
            found.append("`{}` : tag retiré, le chart fournit le sien ({} -> défaut du chart)".format(
                path, prev["tag"]))
        if slot["enabled"] is True and prev.get("enabled") is not True and prev:
            found.append("`{}` : instance activée, ses commits ne sont pas comparés".format(path))
        if slot["tag"] and prev.get("tag") != slot["tag"]:
            # The chart's repository when the values name none (database, liquibase), the bare
            # collector name only when the chart cannot be read.
            repository = (slot["repository"] or (default_after(path) or {}).get("repository")
                          or effective(path, slot) or "")
            name = repository.rsplit("/", 1)[-1]
            if name in sync.IMAGE_REPOS and not repository.startswith(TRUSTED_REGISTRY):
                found.append("`{}` : image hors de {}, ses commits ne sont pas ceux de {} ({} -> {})".format(
                    path, TRUSTED_REGISTRY.rstrip("/"), sync.IMAGE_REPOS[name], prev.get("tag"), slot["tag"]))
            # A new instance too: when another instance of its image name is read after it.
            hidden_now = by_name_new.get(name) != slot["tag"]
            hidden_before = bool(prev) and by_name_old.get(name) != prev.get("tag")
            if hidden_now or hidden_before:
                found.append("`{}` : l'image `{}` sert aussi une autre instance, ce tag n'est pas comparé ({} -> {})"
                             .format(path, name, prev.get("tag"), slot["tag"]))
    return found


def chart_default(rev, path, read=sync.git_show):
    """{repository, tag} the chart gives the image block at a values path, at <rev> (MAIR-1459).

    The first key names the subchart (`retention`, `backup.restoreTest`); the umbrella's values
    are laid over the subchart's. None for an instance or a path the chart does not define.
    """
    if ".instances." in path:
        return None
    first, _, rest = path.partition(".")
    image = {}
    for file, at in (("charts/mairie360-stack/charts/{}/values.yaml".format(first), rest),
                     ("charts/mairie360-stack/values.yaml", path)):
        try:
            values = yaml.safe_load(read(rev, file) or "") or {}
        except yaml.YAMLError:
            return None
        node = node_at(values, at) if at else values
        if isinstance(node, dict) and isinstance(node.get("image"), dict):
            image.update({k: v for k, v in node["image"].items() if k in ("repository", "tag") and v})
    if not image:
        return None
    return {"repository": image.get("repository"), "tag": None if image.get("tag") is None else str(image["tag"])}


# Kinds that run containers: an object of one of them appearing in the render starts a workload.
WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "CronJob", "Job", "Pod", "Cluster"}
# Fields that name an image in a rendered manifest (containers, CloudNativePG `imageName`).
IMAGE_FIELDS = ("image", "imageName")


def rendered_images(rev):
    """{"<org> <Kind>/<name> <path>": image} of every prod instance rendered by Helm at <rev>
    (MAIR-1459), None when one of them cannot be rendered.

    What Helm renders is what runs: every rendering condition (an `enabled`, a global switch) and
    every image field (`image`, `waitImage`, `imageName`...) is resolved by the chart itself, with
    each instance's whole values stack (base, values.yaml, images.yaml, secrets.yaml: the AppSet's
    files), so an instance that diverges from the base cannot hide an image. Helm test hooks are
    left out, Argo CD never applies them. A container is keyed by its name, so reordering a list
    moves nothing.
    """
    import shutil
    import tempfile
    work = tempfile.mkdtemp(prefix="recette-render-")
    try:
        archive = subprocess.run(["git", "-C", sync.ROOT, "archive", rev, "charts", "clusters"],
                                 capture_output=True)
        if archive.returncode != 0:
            return None
        if subprocess.run(["tar", "-x", "-C", work], input=archive.stdout, capture_output=True).returncode != 0:
            return None
        chart = os.path.join(work, "charts", "mairie360-stack")
        if subprocess.run(["helm", "dependency", "build", chart], capture_output=True).returncode != 0:
            return None
        found = {}
        for directory in sorted(glob.glob(os.path.join(work, "clusters", "*", "instances", "prod"))):
            org = directory.split(os.sep)[-3]
            files = [os.path.join(work, "clusters", "_base", "prod.yaml")] + [
                os.path.join(directory, name) for name in ("values.yaml", "images.yaml", "secrets.yaml")]
            args = [arg for path in files if os.path.exists(path) for arg in ("-f", path)]
            render = subprocess.run(["helm", "template", "prod", chart, "--skip-tests"] + args,
                                    capture_output=True, text=True)
            if render.returncode != 0:
                return None
            found.update({"{} {}".format(org, key): image for key, image in images_of(render.stdout).items()})
        return found or None
    except (OSError, yaml.YAMLError):
        return None
    finally:
        shutil.rmtree(work, ignore_errors=True)


def images_of(manifests):
    """{"<Kind>/<name> <path>": image} of the image fields of rendered manifests."""
    found = {}

    def walk(node, key, path):
        if isinstance(node, dict):
            for child_key, child in node.items():
                if child_key in IMAGE_FIELDS and isinstance(child, str):
                    found["{} {}".format(key, ".".join(path + [child_key]))] = child
                else:
                    walk(child, key, path + [str(child_key)])
        elif isinstance(node, list):
            for index, child in enumerate(node):
                name = child.get("name") if isinstance(child, dict) else None
                walk(child, key, path + [str(name) if name else str(index)])

    for document in yaml.safe_load_all(manifests):
        if not isinstance(document, dict):
            continue
        key = "{}/{}".format(document.get("kind"), (document.get("metadata") or {}).get("name"))
        if document.get("kind") in WORKLOAD_KINDS:
            found.setdefault(key, None)  # the workload itself, even before its images
        walk(document.get("spec"), key, ["spec"])
    return found


SKIPPED_TAGS = re.compile(r"\((\S+) -> (\S+)\)$")


def split_image(reference):
    """(repository, tag) of an image reference; the digest is kept with the tag."""
    name, _, digest = reference.partition("@")
    repository, colon, tag = name.rpartition(":")
    if not colon or "/" in tag:
        repository, tag = name, None
    return repository, (tag or "") + ("@" + digest if digest else "") or None


def render_changes(old, new, moves, skipped):
    """What Helm renders differently with no delivery the collector compared (MAIR-1459).

    A workload object that appears, or an image reference that changes or appears in a workload,
    is not assessed, unless it is an image of ghcr.io/mairie360 that moves exactly between the two
    tags the collector compared for that image (or one it already reported). A chart that cannot be
    rendered at either commit is not assessed.
    """
    if old is None or new is None:
        return ["`charts/mairie360-stack` : rendu Helm impossible, ses images ne sont pas comparées"]
    compared = {(name, str(before), str(after)) for move in moves
                for name, before, after in move.get("images") or [(move["image"], move["old"], move["new"])]}
    for name, why in skipped:
        tags = SKIPPED_TAGS.search(why) if why.startswith(sync.SAME_OR_BEHIND) else None
        if tags:
            compared.add((name, tags.group(1), tags.group(2)))
    reported = {name for name, why in skipped if not why.startswith(sync.SAME_OR_BEHIND)}
    found = []
    for key in sorted(new):
        image, was = new[key], old.get(key)
        if image is None:
            if key not in old:
                found.append("`{}` : charge de travail ajoutée au rendu, ses images ne sont pas comparées".format(key))
            continue
        if was == image:
            continue
        repository, tag = split_image(image)
        name = repository.rsplit("/", 1)[-1]
        if name in reported:
            continue
        if was is not None and repository.startswith(TRUSTED_REGISTRY):
            was_repository, was_tag = split_image(was)
            if was_repository == repository and (name, str(was_tag), str(tag)) in compared:
                continue
        found.append("`{}` : image rendue changée ({} -> {})".format(key, was or "absente", image))
    return found


def node_at(values, path):
    """The mapping at a dotted values path, None when one of its keys is missing."""
    node = values
    for key in path.split("."):
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def unkeyed_changes(moves):
    """Commits that change what users see and name no MAIR ticket (MAIR-1459).

    The gate can only check a ticket a commit names. These are listed for the Prod approver, not
    refused: services still merge `fix:` / `perf:` commits without a key, and requiring one is a
    team decision.
    """
    return ["`{}` : {}".format(move["image"], line) for move in moves for line in move.get("unkeyed") or []
            if sync.commit_type(line) not in EXEMPT_TYPES]


def render_gate(rows, blocking, bad_flags, exception, skipped, note=None, unknown=(), unkeyed=()):
    lines = ["### Recette : tickets livrés par la promotion en prod", ""]
    if note:
        lines += ["> {}".format(note), ""]
    if rows:
        lines += ["| Ticket | Recette | Décision |", "| --- | --- | --- |"]
        lines += ["| {} | {} | {} |".format(*row) for row in rows]
    else:
        lines.append("Aucun ticket MAIR dans les commits livrés.")
    same = [(n, why) for n, why in skipped if why.startswith(sync.SAME_OR_BEHIND)]
    if same:
        lines += ["", "Images ignorées :", ""] + ["- `{}` : {}".format(n, why) for n, why in same]
    if unkeyed:
        lines += ["", "Commits sans ticket MAIR (non vérifiés, à relire avant d'approuver) :", ""] + [
            "- {}".format(u) for u in unkeyed]
    if bad_flags:
        lines += ["", "Liste des flags de prod refusée :", ""] + ["- {}".format(p) for p in bad_flags]
    if unknown:
        lines += ["", "Livraisons non évaluées (leurs tickets n'ont pas été vérifiés) :", ""] + [
            "- {}".format(u) for u in unknown]
        if exception:
            lines += ["", "> **Exception** : livraisons non évaluées acceptées pour cette promotion. Raison : {}".format(
                exception)]
        else:
            lines += ["", "Promotion refusée : vérifier ces livraisons à la main, puis relancer avec "
                      "`recette_exception` en donnant la raison."]
    if blocking:
        if exception:
            lines += ["", "> **Exception** : {} ticket(s) non validé(s) acceptés pour cette promotion. Raison : {}".format(
                len(blocking), exception)]
        else:
            lines += ["", "Promotion refusée : {} n'{} ni « Prêt » ni « En prod » sur le board REC. "
                      "Faire valider la recette, mettre le code derrière un flag, poser le label `{}` "
                      "si le ticket n'a rien à recetter, ou relancer avec `recette_exception`.".format(
                          ", ".join(blocking), "est" if len(blocking) == 1 else "sont", EXEMPT_LABEL)]
    return "\n".join(lines) + "\n"


def gate(args, github, post, read=sync.git_show, render=None):
    render = render or rendered_images
    first = not args.current or bool(sync.NULL_SHA.match(args.current))
    try:
        if first:
            # No previous prod commit: nothing to compare, but the flag list is still checked.
            moves, skipped = [], [("prod", "pas de commit `prod` précédent : livraisons non comparées")]
            moved = []
        else:
            moves, skipped = sync.collect("prod", args.current, args.promoted, github, read)
            before = sync.values_at(args.current, "prod", read)
            after = sync.values_at(args.promoted, "prod", read)
            moved = slot_changes(before, after,
                                 lambda path: chart_default(args.current, path, read),
                                 lambda path: chart_default(args.promoted, path, read))
            moved += render_changes(render(args.current), render(args.promoted), moves, skipped)
        registry = load_registry(read(args.promoted, "features.yaml") or "")
        enabled = prod_flags(sync.values_at(args.promoted, "prod", read))
    except (sync.UsageError, Refused) as exc:
        print("::error title=Recette::{}".format(exc))
        return 2
    except sync.Error as exc:
        print("::error title=Recette::{}".format(exc))
        return 1
    types = delivered(moves)
    unknown = unassessed(moves, skipped) + moved
    try:
        statuses = read_statuses(keys_to_read(types, registry, enabled), post, args.promoted, args.run_url)
    except sync.Error as exc:
        # Jira or n8n down: nothing says what is validated, so nothing passes (no exception either).
        print("::error title=Recette::{}".format(exc))
        args.write(render_gate([(k, "—", "statut inconnu") for k in sorted(types, key=num)], [], [], None, skipped,
                               "Statuts REC illisibles ({}) : promotion refusée.".format(exc), unknown))
        return 1
    rows, blocking, bad_flags = decide(types, registry, enabled, statuses)
    exception = (args.exception or "").strip()
    unkeyed = unkeyed_changes(moves)
    args.write(render_gate(rows, blocking, bad_flags, exception, skipped, unknown=unknown, unkeyed=unkeyed))
    if unkeyed:
        print("::warning title=Recette::{} commit(s) sans ticket MAIR livrés".format(len(unkeyed)))
    for problem in bad_flags:
        print("::error title=Recette::{}".format(problem))
    level = "warning" if exception else "error"
    if unknown:
        print("::{} title=Recette::livraisons non évaluées : {}".format(level, "; ".join(unknown)))
    if blocking:
        print("::{} title=Recette::tickets livrés non validés : {}".format(level, ", ".join(blocking)))
    if bad_flags or ((blocking or unknown) and not exception):
        return 1
    return 0


# ------------------------------------------------------------------ flags

def compute(registry, statuses, current=()):
    """(enabled, done, pending): flags to turn on, flags already on in prod whose tickets are all
    « En prod » (remove them from the code and the registry), and the others with their tickets.

    « En prod » says the image was delivered, not that the feature ran enabled: a flag is only
    proposed for removal once the current prod list turns it on."""
    enabled, done, pending = [], [], {}
    for name in sorted(registry):
        tickets = registry[name]["tickets"]
        if all(is_validated(statuses.get(t)) for t in tickets):
            enabled.append(name)
            if name in current and all(
                    r.get("status") == "En prod" for t in tickets for r in live_rec(statuses.get(t))):
                done.append(name)
        else:
            pending[name] = [t for t in tickets if not is_validated(statuses.get(t))]
    return enabled, done, pending


def render_compute(enabled, done, pending, statuses, current):
    lines = ["### Flags de prod", "", "Liste calculée : `[{}]`{}".format(
        ", ".join(enabled), "" if enabled != current else " (inchangée)"), ""]
    if enabled != current:
        lines += ["Liste actuelle : `[{}]`".format(", ".join(current)), ""]
    if pending:
        lines += ["Désactivés (recette en cours) :", ""] + [
            "- `{}` : {}".format(name, ", ".join("{} ({})".format(t, describe(statuses.get(t))) for t in tickets))
            for name, tickets in pending.items()]
    if done:
        lines += ["", "Tous les tickets sont « En prod » : retirer ces flags du code et de features.yaml : "
                  + ", ".join("`{}`".format(n) for n in done)]
    return "\n".join(lines) + "\n"


def read_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError as exc:
        raise Refused(str(exc))


def _sets_an_image(values):
    """True when a mapping of these values has an `image` key (a version pinned per instance)."""
    if isinstance(values, dict):
        return "image" in values or any(_sets_an_image(v) for v in values.values())
    if isinstance(values, list):
        return any(_sets_an_image(v) for v in values)
    return False


def instance_overrides(pattern=None):
    """Prod instance files that set `global.features`, an image or the `enabled` of a workload: the
    gate checks the flag list, the image tags and the workloads of the mairie360 instance, which the
    base holds for every prod instance, so an instance must not diverge from it."""
    found = []
    for directory in sorted(glob.glob(pattern or PROD_INSTANCES)):
        for name in ("values.yaml", "images.yaml", "secrets.yaml"):  # every file the AppSet layers
            path = os.path.join(directory, name)
            if not os.path.exists(path):
                continue
            values = load_unique(read_file(path)) or {}
            relpath = os.path.relpath(path, ROOT)
            glob_values = values.get("global") if isinstance(values, dict) else None
            if isinstance(glob_values, dict) and "features" in glob_values:
                found.append("{} sets global.features: prod flags live in clusters/_base/prod.yaml only".format(relpath))
            if _sets_an_image(values):
                found.append("{} sets an image: prod images live in clusters/_base/prod.yaml only".format(relpath))
            for chart in ("APIs", "BFFs", "Fronts"):
                instances = ((values.get(chart) or {}) if isinstance(values, dict) else {}).get("instances")
                for instance, cfg in (instances.items() if isinstance(instances, dict) else ()):
                    if isinstance(cfg, dict) and "enabled" in cfg:
                        found.append("{} turns {}.instances.{} on or off: prod workloads live in "
                                     "clusters/_base/prod.yaml only".format(relpath, chart, instance))
    return found


def check_features(args):
    try:
        registry = load_registry(read_file(REGISTRY))
        text = read_file(PROD_VALUES)
        enabled = prod_flags(yaml.safe_load(text))
        write_prod_list(text, enabled)  # the markers are there, once
    except Refused as exc:
        print("::error title=features.yaml::{}".format(exc))
        return 2
    try:
        problems = check_prod_list(registry, enabled) + instance_overrides()
    except (Refused, yaml.YAMLError) as exc:
        print("::error title=features.yaml::{}".format(exc))
        return 2
    for problem in problems:
        print("::error title=features.yaml::{}".format(problem))
    if not problems:
        print("features.yaml: {} flag(s), prod turns on [{}]".format(len(registry), ", ".join(enabled)))
    return 1 if problems else 0


def deployed_prod_flags():
    """Flags the `prod` branch turns on (what Argo CD deploys), fetched now, or None when it cannot be.

    compute-features proposes removing a flag only once prod really runs it: the working tree may
    hold a list a previous --write produced and nobody promoted yet, and a local origin/prod may be
    stale (a later promotion or rollback turned the flag off)."""
    path = os.path.relpath(PROD_VALUES, ROOT)
    try:
        # Shallow fetch in a shallow clone (CI) only: in a full clone --depth would make it shallow.
        shallow = subprocess.run(["git", "-C", ROOT, "rev-parse", "--is-shallow-repository"],
                                 check=True, capture_output=True, text=True).stdout.strip() == "true"
        subprocess.run(["git", "-C", ROOT, "fetch", "--quiet", "--no-tags"] + (["--depth=1"] if shallow else [])
                       + ["origin", "prod"], check=True, capture_output=True, timeout=60)
        text = subprocess.run(["git", "-C", ROOT, "show", "FETCH_HEAD:" + path],
                              check=True, capture_output=True, text=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        return prod_flags(yaml.safe_load(text))
    except (Refused, yaml.YAMLError):
        return None


def compute_features(args, post, deployed=deployed_prod_flags):
    try:
        registry = load_registry(read_file(REGISTRY))
        text = read_file(PROD_VALUES)
        current = prod_flags(yaml.safe_load(text))
    except Refused as exc:
        print("::error title=features.yaml::{}".format(exc))
        return 2
    keys = {t for entry in registry.values() for t in entry["tickets"]}
    try:
        statuses = read_statuses(keys, post)
    except sync.Error as exc:
        print("::error title=Flags de prod::{}".format(exc))
        return 1
    in_prod = deployed()
    if in_prod is None:
        print("::warning title=Flags de prod::branche `prod` illisible : aucun flag proposé au retrait")
    enabled, done, pending = compute(registry, statuses, in_prod or ())
    args.write(render_compute(enabled, done, pending, statuses, sorted(current)))
    if args.write_values and enabled != sorted(current):
        try:
            updated = write_prod_list(text, enabled)  # before opening: a marker error keeps the file
        except Refused as exc:
            print("::error title=features.yaml::{}".format(exc))
            return 2
        with open(PROD_VALUES, "w", encoding="utf-8") as f:
            f.write(updated)
        print("clusters/_base/prod.yaml updated: commit it on main, then promote.")
    return 0


def main(argv=None, post=sync.send_to_n8n, github=None, deployed=deployed_prod_flags):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    g = sub.add_parser("gate", help="refuse a prod promotion delivering tickets not validated")
    g.add_argument("--current", required=True, help="commit of `prod` before the promotion")
    g.add_argument("--promoted", required=True, help="commit `prod` moves to")
    g.add_argument("--exception", default="", help="why non validated tickets are accepted this time")
    g.add_argument("--run-url", default="")
    g.add_argument("--summary")
    sub.add_parser("check-features", help="features.yaml and the prod list are consistent (offline)")
    c = sub.add_parser("compute-features", help="flags whose tickets all passed the acceptance")
    c.add_argument("--write", dest="write_values", action="store_true", help="update clusters/_base/prod.yaml")
    c.add_argument("--summary")
    args = parser.parse_args(argv)

    def write(text):
        sys.stdout.write(text)
        if getattr(args, "summary", None):
            with open(args.summary, "a", encoding="utf-8") as f:
                f.write(text)

    args.write = write
    if args.command == "check-features":
        return check_features(args)
    if args.command == "compute-features":
        return compute_features(args, post, deployed)
    github = github or sync.GitHub(os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"))
    return gate(args, github, post)


if __name__ == "__main__":
    sys.exit(main())
