# Prod aligned with the acceptance

Epic MAIR-1457. Images are built once and promoted from dev to staging and prod: the code of a
ticket still under acceptance (« A tester » or « Staging » on the REC board) reaches prod with the
first promotion that carries it. Three pieces keep prod to what the acceptance validated.

## 1. The REC board follows the promotions (MAIR-1458)

When `staging` or `prod` moves, `scripts/jira-recette-sync.py` lists the MAIR keys of the commits
behind every image tag that changed and posts them to the n8n workflow « Recette Jira : synchro
des promotions Deploiment ». For each key, n8n reads the ticket in Jira:

- a MAIR ticket **moved** to REC is found through its former key (MAIR-1411 is REC-50) and moves
  like a linked one;
- otherwise its linked REC tickets move.

Staging moves `A tester` → `Staging`. Prod only moves `Prêt` → `En prod`: a delivered ticket still
`A tester` or `Staging` stays where it is and is listed in the job summary as delivered without
validation. Never backwards, never a ticket labelled `obsolete`. The code of the two decision nodes
is kept and tested in `n8n/recette-jira-sync/`.

The links are read when the sync runs, not at delivery. Before re-running an interrupted sync by
hand (`workflow_dispatch`, `--dry-run` first), check on the REC board that each listed REC ticket
is still the one of that delivery: a key relinked since then would move the new REC ticket.

## 2. The prod promotion is refused while a delivered ticket is not validated (MAIR-1459)

The `recette` job of `Promote` (target prod, not on a rollback) runs `scripts/recette.py gate`: the
MAIR tickets the promotion delivers (same compare as the sync, between the current `prod` and the
promoted commit) and their REC status, read through n8n (`mode: status`, read-only). It lists them
in the job summary and **refuses** the promotion while one of them is neither « Prêt » nor
« En prod ». The `promote` job runs the same gate again after the Prod approval, right before the
push: the board can change while the approval waits. A ticket not moved to REC yet counts as not
validated. Exempted:

- a ticket whose delivered commits are all `ci`, `test`, `docs` or `chore`;
- a ticket labelled `hors-recette` (release alignments, purely technical work), on the MAIR ticket
  or its REC ticket;
- a ticket of a feature flag prod keeps off (below): its code is dark.

A delivery the gate cannot read whole is refused too, since its tickets were never checked: a
comparison GitHub truncated (over 5 000 commits), a new image (no previous tag to compare with), a
tag without a commit, an image missing from `IMAGE_REPOS`, an image whose registry or path changed
(another artifact, whatever its tag, including a block that takes its tag from the chart), an
instance turned on while its tag stays, a tag moved on (or an instance added with) an image
name another instance also uses, a new instance of a repository no running instance ran (a disabled one does not
count), an image override or an explicit tag removed when the chart's own image differs (or is unknown), an
image Helm renders for prod that changes, or a workload that appears in the render, that does not move between the
two tags the collector compared for that image (`helm template --skip-tests` of every prod instance, with its whole values stack `secrets.yaml`
included, at both commits, so a new prod instance needs the exception: every rendering condition
and every image field, `waitImage` or CloudNativePG's `imageName` included; a chart that cannot be
rendered is refused), a tag moved in a
repository outside `ghcr.io/mairie360` (its commits are not those of the GitHub repository the
comparison reads), and the very first prod promotion (no previous `prod` commit; the prod flag list is still
checked). An identical or backward move delivers nothing and passes.

The gate only checks the tickets the commits name. Delivered commits that name no MAIR ticket and
are not `ci` / `test` / `docs` / `chore` are listed in the summary for the Prod approver, without
refusing the promotion: services still merge such `fix:` / `perf:` commits.

`recette_exception` (the reason, who decided, the ticket) accepts the blocking tickets and the
deliveries not assessed for this promotion only: the run writes it in its summary and as a warning. Refused whatever the exception:
Jira or n8n unreachable (nothing says what is validated), and a prod flag list that would turn on a
flag not validated.

## 3. Feature flags (MAIR-1460 to MAIR-1463)

A new feature or a visible change can be delivered before its acceptance behind a flag. Bug fixes,
technical work, migrations, OpenAPI contract changes and dependency bumps cannot be flagged: they
pass the gate above. Liquibase migrations must stay backwards compatible (expand / contract).

### Registry

`features.yaml` (root of this repo) declares every flag:

```yaml
features:
  budget-tracking:                      # named after the feature, kebab case, never a ticket
    description: Budget of the projects
    tickets: [MAIR-1085, MAIR-1086]     # every ticket of the feature
```

A flag is removed (code, registry, prod list) once its feature is in prod.

### Activation per environment

The chart gives every API, BFF and front `FEATURE_FLAGS` (`global.features`, read once at
startup): `*` turns every flag on, a comma-separated list turns those on, an empty value turns
everything off. A flag nobody configured is off.

| Environment | `global.features` | `FEATURE_FLAGS` |
| --- | --- | --- |
| dev, staging | `all: true` | `*` |
| prod (`clusters/_base/prod.yaml`) | `enabled: [...]`, `allForbidden: true` | the validated flags |
| local and test stacks of the services | — | `*` |

The prod list holds the flags whose tickets are **all** « Prêt » or « En prod ». Compute it with
the **Prod feature flags** workflow (manual, the patch is in its summary) or locally with
`N8N_WEBHOOK_SECRET=… scripts/recette.py compute-features --write`, commit it on `main`, then
promote: the list travels main → staging → prod like any change, and the `recette` gate checks it
again before prod moves. `scripts/recette.py check-features` (CI) checks the registry and that the
prod list only names declared flags, and that no prod instance sets `global.features`, an image or the `enabled` of a workload of its own
(every prod instance runs the list, the images and the workloads of the base); the chart refuses `all: true` in prod and names that are not
kebab case or look like a ticket. The computation also lists the flags already on in prod whose
tickets are all « En prod »: remove them from the code and from `features.yaml`. A flag never turned
on is not proposed, since « En prod » only says the image was delivered; "on in prod" is read from
the `prod` branch, fetched at each run (none proposed when it cannot be fetched), not from a list computed and not promoted yet.

### Reading a flag

- APIs: `API_lib` (`features` module), a disabled feature's route answers 404;
- BFF: `bffs_lib` (`features` module), 404 and the feature's fields left out of the answers
  (optional in the contract);
- fronts: read on the server at startup and handed to the client; the buttons, menus and pages of a
  disabled feature are not rendered, a direct access to its page answers 404.

## Order of deployment

1. Publish the draft of the n8n workflow (it answers the status mode; without it the gate stops
   with « publish the version of the workflow that has the status mode »).
2. Merge this repo's change: the sync and the gate use it from the next promotion.
