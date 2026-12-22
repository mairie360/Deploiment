# External attack campaigns: rules of engagement

The frame every external attack campaign follows: what may be attacked, from where, with which
accounts, how fast, when to stop and who to warn. A campaign replays from the Internet what a
real attacker would try, black box (no account) and grey box (a Guest account), and checks
that nothing succeeds. French version: [`docs/fr/external-attack-campaigns.md`](../fr/external-attack-campaigns.md).

The repositories are public: no defence may rely on the implementation being secret, and the
scenarios assume the attacker has read this file.

## Target

| | |
| --- | --- |
| Target | **staging** only: `login.staging.mairie360-eip.fr` and `app.staging.mairie360-eip.fr` (the two fronts; the former per-front hosts redirect to `app`) |
| Never | prod (`*.prod.mairie360-eip.fr`), a client instance, dev, the Argo CD machines, Scaleway's own APIs and consoles |
| Why staging | it runs the release about to reach prod, with the prod settings (network policies, Traefik, sealed secrets), and holds no real user data |
| Exception | the monthly reconnaissance (below) looks at every machine of the mairie360 group, prod included: it only connects to ports and reads public pages, never a client group |

Staging may be unavailable during a campaign window. It stays manually synced
(`deploiment_auto_sync_envs` is `dev` only): do not promote or sync it during a window, so
that a finding is tied to one known commit. Write that commit in the campaign report.

## Test accounts

Seeded by the Database migration (`seed_test_accounts`) on the instances whose values enable
`liquibase.testAccounts` (dev and staging). `clusters/_base/prod.yaml` forbids it, so a prod
instance that enables it fails to render, `scripts/seal-secrets.sh` refuses the password for
an environment named `prod`, and `scripts/verify.sh` fails when one is sealed there.

| E-mail | Role | Use |
| --- | --- | --- |
| `attack.admin@example.invalid` | `Admin` | checks only (what an administrator sees after an attack), never an attack source |
| `attack.maire@example.invalid` | `Maire` | access control scenarios |
| `attack.responsable@example.invalid` | `Responsable` | access control scenarios |
| `attack.user@example.invalid` | `User` | access control scenarios |
| `attack.user.b@example.invalid` | `User` | owner of the data the other accounts try to reach |
| `attack.user.c@example.invalid` | `User` | second victim, cross-user scenarios |
| `attack.guest@example.invalid` | `Guest` | the grey box posture |

All seven share one password. The `example.invalid` domain is undeliverable: no e-mail
journey (password reset, invitation) can be tested with them. Every deploy (the Liquibase
Job runs at each sync) puts them back in a known state: same password, role, active, no
first-connect step. Their projects, messages and events are kept: a scenario cleans up what it
created.

### Set the password (once per instance, dev then staging)

Prerequisite: the instance's `liquibase.image.tag` is a `liquibase-migrations` build of
Database that holds `repeatable/common/seed_test_accounts.sql` (any build from the Database
change that added the test accounts on). An older image ignores the parameter and creates
no account.

1. Generate a password (at least 16 random characters) and store it in the team vault
   (Scaleway Secret Manager of the organisation, entry `test-accounts-password` of the
   instance) and in the GitHub secret the campaign workflows read. It is never written in a
   ticket, a chat or this repository.
2. On the group's Argo CD machine, from `/opt/Deploiment`, seal it with the instance's
   other secrets (read the value without echoing it):

   ```bash
   read -rs TEST_ACCOUNTS_PASSWORD && export TEST_ACCOUNTS_PASSWORD
   # dev
   KUBECONFIG=/root/.kube/instance-dev.yaml ./scripts/seal-secrets.sh dev mairie360 dev
   # staging (with the staging password, read again)
   KUBECONFIG=/root/.kube/instance-staging.yaml ./scripts/seal-secrets.sh staging mairie360 staging
   ```

   Only its argon2id hash is sealed (`TEST_ACCOUNTS_PASSWORD` of `<env>-database-secret`).
   Later runs without the variable keep it; `--rotate` keeps it too.
3. Commit the new `secrets.yaml` through a pull request and merge: dev syncs by itself. For
   staging, promote, then sync staging by hand.
4. Check: sign in at `https://login.<env>.mairie360-eip.fr/` (`dev`, then `staging`) as
   `attack.guest@example.invalid`.

Until the key is sealed, the Liquibase Job logs that the test accounts are not seeded and
migrates normally.

## Source

| Scenarios | Source |
| --- | --- |
| Light: reconnaissance, DNS, authentication, access control, injection scans | GitHub-hosted runners (address not fixed, GitHub's published ranges) |
| Heavy: denial of service, long active scans | the disposable attack source machine of `mairie360/Infra` (root `attack-source/`): a Scaleway instance with a reserved flexible IP, outside every instance's private network, created for the window and destroyed after it |

The source address is written in the announcement. The attack source machine is created with
`scripts/tf.sh attack-source apply` and destroyed with `scripts/tf.sh attack-source destroy`
(Infra repository, with a team member's approval like any apply); its reserved IP is the
`source_ip` output.

## Monthly reconnaissance

`security/external/recon/` (workflow `external-recon.yaml`, first Monday of every month and on
demand) checks what an attacker sees of the mairie360 group (argocd, dev, staging, prod, n8n):
open ports, subdomains in the certificate transparency logs, version banners, admin interfaces
reachable from the Internet, secrets in the history of the public repositories, orphan or
dangling DNS records and the anti-spoofing records of the mail domains. It connects at
most once per second per host and sends no attack payload, so it needs no window nor
announcement; the GitHub-hosted runner is its source. Any deviation from
`security/external/recon/expected.json` fails the run; the report (artifact `external-recon` and
job summary) lists the changes since the previous month. Details:
[`security/external/README.md`](../../security/external/README.md).

## Monthly authentication scenarios

`security/external/auth/` (workflow `external-auth.yaml`, first Monday of every month and on
demand, **staging only**) replays, through the ingress, the authentication attacks: brute force and
credential stuffing, account enumeration (same answer and timing whether the account exists or not),
second-factor bypass, password-reset hijacking (without reading the e-mail: the test accounts are
undeliverable) and token forging (`alg` none / HS256 / tampered signature, refresh replay). It is
capped at five requests per second and uses the `attack.*` test accounts; it locks them on purpose,
so it runs apart from a demonstration. The forged tokens are built with no key. Any finding fails the
run (artifact `external-auth`, job summary) and goes to the vulnerability register. Fixing a finding
is its own ticket. Details: [`security/external/README.md`](../../security/external/README.md).

## Monthly access-control scenarios

`security/external/access/` (workflow `external-access.yaml`, first Monday of every month and on
demand, **staging only**) replays, through the front origins, the access-control attacks: privilege
elevation (a Guest session calling the admin front → 403 expected) and IDOR (one test account
creates a resource, another tries to read, change or delete it → 403/404 expected, no data of the
first). The per-API access matrices are the source of the expected allow/deny; the front paths are
BFF-reshaped, so the scenarios use the fronts' own CRUD paths (matrix completeness stays enforced
per-API by `access_matrix.rs`). Capped at five requests per second, on the `attack.*` test accounts.
Any finding fails the run (artifact `external-access`) and goes to the vulnerability register.
Compliance_API has no matrix yet (follow-up ticket). Details:
[`security/external/README.md`](../../security/external/README.md).

## Active DAST (manual, announced window)

`security/external/dast/` (workflow `external-dast.yaml`, **`workflow_dispatch` only**, staging) is
the active scan: it sends real injection payloads and writes on staging, so it runs by hand in an
announced campaign window, 10 requests per second, 5 threads. It drives ZAP (active scan, OpenAPI
coverage through the ingress with the `CICD/tests/zap` hook, a session per role), sqlmap on the
filter/sort parameters, testssl.sh per front, and the HTTP-level checks of `dast.py` (headers,
cookie flags, open redirect, path traversal, SSRF). `dast.py` folds every tool's report into one
gate: a High alert fails the run, a Medium is a finding for the register. The first run's report is
attached to the ticket. Details: [`security/external/README.md`](../../security/external/README.md).

## Business logic and no-session abuse (manual, announced window)

`security/external/business/` (workflow `external-business.yaml`, **`workflow_dispatch` only**,
staging) replays the logic flaws scanners miss and the abuses that need no session: per-module
sequences (a skipped step, a replayed action, an action on a deleted/archived item, inconsistent
dates — each must be refused server-side even when the front is bypassed), a bounded forgot-password
loop per account and per IP (a 429 cap must appear, Resend must not become a bulk sender) and the
unusual-activity alert hammered. It runs by hand in an announced window (the e-mail block triggers
real Resend sends), 5 requests per second; the loops stop at the first cap and are bounded. The
future public part (form spam, illicit upload) has an empty template, `scenarios/public.json.template`.
Any finding fails the run. Details: [`security/external/README.md`](../../security/external/README.md).

## Application denial of service (source machine, no CI)

`security/external/dos/` measures at what hostile load staging stops serving legitimate agents and
whether it recovers on its own. It **runs from the disposable source machine** (`run.sh`), **never
from a GitHub runner**, in the denial-of-service sub-window, raised by steps and stopped at the first
breaking point; the Argo CD machine captures the cluster snapshots (`snapshot.sh`). k6 drives the HTTP
burst (with a parallel legitimate agent), slowhttptest the slow connections, and generators the
resource exhaustion (oversized body, nested JSON, unbounded pagination, uploads, mass WebSockets).
`dos.py` aggregates the k6 summaries, the kubectl snapshots and the recovery probe and checks: the
service sheds with 429/413 not 5xx/timeouts, no pod restarted, memory under each pod's limit, the
legitimate agent's p95 latency under the frame's threshold, and self-recovery within the window. Any
threshold not met is a finding. No GitHub workflow (only the aggregator's tests run in CI). Details:
[`security/external/README.md`](../../security/external/README.md).

## DNS and e-mail spoofing

| Domain | SPF | DKIM | DMARC |
| --- | --- | --- | --- |
| `mairie360-eip.fr` (team mailbox at o2switch, Resend) | o2switch and its relay, `~all` | `default` (o2switch), `resend` | `p=quarantine` |
| `mairie360.fr` (Resend only, envelope `send.mairie360.fr`) | `v=spf1 -all` | `resend` | `p=quarantine` |

Both zones are in Scaleway Domains (mairie360/Infra `orgs/mairie360`), which refuses a DMARC
record without enforcement or report address. Aggregate reports go to `dmarc@mairie360.fr` (the
Resend inbox). **Target: `p=reject` on both domains on 2026-12-28**, once a month of reports only
shows Resend and o2switch as senders; then `dmarc_policies` of `expected.json` becomes
`["reject"]`.

The forged sender is tested for real every month by mairie360/Infra's `spoof-test.yml`: a
throwaway machine of the attack project sends one e-mail with `From: noreply@mairie360-eip.fr`
to the Resend inbox, which must judge it `dmarc=fail`. That workflow is the only scenario of the
campaigns that sends e-mail; it never writes to anyone outside the group.

## Window and announcement

- Announced in the team channel **at least 24 hours before**: start and end (date and hour,
  Europe/Paris), families of attack played, source address, staging commit, who runs it.
- Windows are on weekdays, 09:00 to 18:00, never during a demonstration, a mentor review or a
  release to prod.
- The person running the campaign stays at the keyboard for the whole window.

## Rate caps

| Family | Cap |
| --- | --- |
| Reconnaissance, DNS and e-mail | 1 request per second per host, ports scanned once per window |
| Authentication, sessions, access control, business logic | 5 requests per second |
| Active injection scans (ZAP) | 10 requests per second, 5 threads at most |
| Application denial of service | its own sub-window inside the campaign, raised by steps, stopped at the first breaking point (scenarios of that family) |

Network volumetric denial of service is not simulated: it is the host's protection.

## Stop criteria

Stop every scenario at once, then tell the team, when:

1. any other environment (dev, prod, a client instance, an Argo CD machine) receives
   campaign traffic or degrades during the window;
2. staging stays unavailable more than 15 minutes after the scenarios stopped;
3. the scenarios reach data that is not test data (real user, real document);
4. a secret or a credential is obtained: stop, write the finding, have it rotated before
   going on;
5. Scaleway sends an abuse notice or blocks the source address;
6. the end of the window is reached.

## Who to warn

- Before: the team, in the announcement.
- During, when a stop criterion is met: the team channel, then the person who can roll back
  or resync staging.
- After: the campaign report (one per family) and each finding in the vulnerability register,
  with its severity and its MAIR ticket.

## Host agreement (Scaleway)

Scaleway publishes no customer policy on intrusion or load testing (checked on 2026-11-26).
Before the first campaign, a written request goes to Scaleway support: the campaign above,
its source, its caps, and a confirmation of the anti-DDoS protection of each machine (control
E-05). Its answer is archived on the Jira ticket of the campaign frame and summarised here.

| Date | Request | Answer |
| --- | --- | --- |
| — | to be sent | — |

## A full campaign

`security/external/campaign.py` is the single entry point: it chains the families in this order —
reconnaissance, authentication, access control, active scan, business logic, supply chain, then
denial of service last — and writes one `campaign-report.md` with a section per family (what ran,
result vs its success criterion, where the evidence is), the state of controls E-01 → E-13, and the
next dates. A full campaign is played on staging **every quarter and before any major release**,
black-box then grey-box; the monthly reconnaissance stays scheduled; the denial of service stays
manual, from the source machine. The planning lives in `compliance/<org>/deadlines.yaml`
(`security-campaign`, every 3 months, n8n opens a ticket). Each finding goes to the vulnerability
register with its severity and a ticket. Details:
[`security/external/README.md`](../../security/external/README.md).
