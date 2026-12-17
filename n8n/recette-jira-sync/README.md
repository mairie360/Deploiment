# n8n workflow « Recette Jira : synchro des promotions Deploiment »

The workflow lives in n8n (webhook `recette-jira-sync`, it holds the Jira credentials). This
folder keeps a copy of the code of its two decision nodes, so that their rules are reviewed and
tested here (`tests/jira/n8n_nodes.test.mjs`, run by the CI):

| File | n8n node | Does |
| --- | --- | --- |
| `associer-les-tickets-rec.js` | Associer les tickets REC | maps each MAIR key to its REC tickets: a MAIR ticket moved to REC is its own REC ticket (its former key still resolves, MAIR-1458), otherwise the REC tickets it is linked to; a Jira error other than « not found » fails the run |
| `planifier-les-deplacements.js` | Planifier les déplacements | staging: `A tester` → `Staging`; prod: only `Prêt` → `En prod`, the delivered tickets still `A tester` / `Staging` stay and are listed in `unvalidated`; never backwards, never `obsolete`; `dry_run` and `mode: status` move nothing; the answer lists every key with its REC tickets (`tickets`) |

Flow: webhook → Normaliser la promotion (`env`, `mode` = `sync` | `status`, `keys`, `after`,
`run_url`, `dry_run`) → Une ligne par clé → Lire les tickets MAIR (Jira *get*, one per key,
errors kept) → Associer les tickets REC → Lire les tickets REC liés (JQL `key in (...)`) →
Planifier les déplacements → transitions, comment, answer.

Callers: `scripts/jira-recette-sync.py` (`mode: sync`, when `staging` or `prod` moves) and
`scripts/recette.py` (`mode: status` with `dry_run`, the prod gate and the prod feature flags).

Changing a rule: edit the node in n8n and the file here in the same change, keep the test green,
then publish the workflow (n8n keeps the draft apart from the published version).
