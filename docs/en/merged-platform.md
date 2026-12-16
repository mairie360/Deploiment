# Merged platform

The merged platform replaces the five business APIs, the seven BFFs and seven of the eight fronts with
five services:

| Service | Image | Role |
| --- | --- | --- |
| `auth-api` | `ghcr.io/mairie360/auth-api` | sign-in, second factor, passkeys, sessions; signs the session tokens |
| `mairie360-api` | `ghcr.io/mairie360/mairie360-api` | every business module (users, projects, calendars, messages, e-learning) |
| `mairie360-bff` | `ghcr.io/mairie360/bff-mairie360` | the single BFF (Rust, uid 10001, no Redis) |
| `mairie360-front` | `ghcr.io/mairie360/mairie360-front` | the single front, on `app.<domain>` |
| `login-front` | `ghcr.io/mairie360/login-front` | the sign-in page, calls `auth-api` directly |

## Running next to the old services

An instance can run both platforms at once (dev does): the new services are plain instances of the
`APIs`, `BFFs` and `Fronts` charts, and the old ones keep their configuration.

- **Signing.** `global.jwt.signing.instances` lists the instances that get `JWT_PRIVATE_KEY`. While both
  platforms run, `core-api` and `auth-api` sign with the same key, so a session opened on either side
  is valid on the other.
- **Shared authentication material.** `global.auth.sharedInstances` (`auth-api`, `mairie360-api`) get
  `TOTP_ENCRYPTION_KEY`, the WebAuthn relying party (`webauthnOriginHosts`: `login`, `settings`,
  `app`), `INTERNAL_API_TOKEN` and `REDIS_KEY_PREFIX`. `mairie360-api` also gets `AUTH_API_URL`, the
  address of the internal routes of `auth-api`.
- **Redis.** Both shared instances use the `mairie360-api:` key prefix, write the revocation list
  (`revoked:*`, `session:*`), and `mairie360-api` relays the chat on `mairie360-api:*` channels.
  `mairie360-bff` has no account (`redis: false`).
- **Network.** Each new service lists who may call it in `allowFrom` and gets its own NetworkPolicy:

  ```
  ingress ─► mairie360-front ─► mairie360-bff ─► mairie360-api ─► compliance-api
  ingress ─► login-front ─────────────────────► auth-api ◄─ mairie360-bff, mairie360-api
  ```

  The broad rules (`allow-from-fronts`, `allow-from-bffs`) leave those services out, so an old front or
  BFF cannot reach them. `global.compliance.callers` lists who may call `compliance-api`.
  `mairie360-api` has accounts erased by `compliance-api`: with `global.compliance.enabled`, both get
  `COMPLIANCE_API_TOKEN` (`<release>-app-secrets`, generated once by `scripts/seal-secrets.sh`) and
  the callers `COMPLIANCE_API_URL`. `mairie360-api` refuses to start without them: before deploying a `mairie360-api` that
  erases through it, set `global.compliance.enabled`, add an enabled `APIs.instances.compliance-api`
  entry with its image (the switch alone deploys no compliance service), keep `mairie360-api` in
  `global.compliance.callers` (an override that leaves it out gives it neither variable) and re-seal.

## Secrets added after an instance was sealed

The new Postgres roles (`auth_api`, `mairie360_api`), their Redis accounts and `INTERNAL_API_TOKEN`
only exist once `scripts/seal-secrets.sh` has run again. Until then the instance lists those services
in `global.unsealedInstances`:

- their `DB_PASSWORD` and `REDIS_PASSWORD` are optional keys (the pod starts without them);
- their Redis account stays off;
- Liquibase gives their role a random password, thrown away, so the migration does not stop.

To finish, on the group's Argo CD machine, from `/opt/Deploiment` (or through ansible's
`playbooks/secrets.yml`):

```bash
./scripts/seal-secrets.sh <kube-context> <org> <env>
```

commit the new `secrets.yaml`, then empty `global.unsealedInstances` in the instance's `values.yaml`.

## Cut-over of an environment

Once the environment is re-sealed (`global.unsealedInstances` empty) and the single front covers every
section, its values:

- drop the old `APIs`, `BFFs` and `Fronts` instances;
- retire the old entries the chart declares by default in `global.apis.instances` /
  `global.bffs.instances` with `<name>: { enabled: false }` (a `null` does not work: Helm puts the
  default back into the subcharts' globals). They then get no Redis account and no `<NAME>_URL`;
- set `global.jwt.signing.instances: ["auth-api"]` and `global.compliance.callers: ["mairie360-api"]`;
- move `login-front` to an image that signs in on `auth-api`, with `DASHBOARD_FRONT_URL` pointing at
  `https://app.<domain>/` (its default destination and the origin it accepts as a return address);
- list the former front hosts in `ingress.redirects` (see below);
- keep `ingress.websocket.paths` and `global.observability.apis` to the new services only.

Dev is cut over first, then staging, then prod (with validation). Every environment is cut over:
dev (MAIR-1240), staging (MAIR-1391) and prod (MAIR-1423, in `clusters/_base/prod.yaml`, so every
prod instance follows). The unit tests that cover the chart's behaviour for the old services still
read `charts/mairie360-stack/tests/fixtures/legacy-platform-values.yaml` (dev before its cut-over);
they and the fixture go away once the old services leave the chart.

## Retired front hosts

After an environment's cut-over, `ingress.redirects` maps each retired host label to the host of the
front replacing it (`{ project: app, calendar: app, … }`). `https://<from>.<domain>/<anything>`
answers a 301 to `https://<to>.<domain>/`: a Traefik `redirectRegex` Middleware, or
`nginx.ingress.kubernetes.io/permanent-redirect`. The retired hosts stay on the fronts certificate.
A host still served by an enabled front, or a target no enabled front serves, fails the render.

## Checks

- `tests/mair_1240_merged_platform_test.yaml` (helm unittest);
- `tests/scripts/mair_1240_verify_signers_test.sh` and `tests/scripts/mair_1240_seal_internal_token_test.sh`;
- `scripts/verify.sh` on a deployed instance. Step 5b checks the signers (`SIGNING_APIS`; by default `core-api auth-api` while core-api is deployed, `auth-api` once it is gone). Steps 8 and 9 probe core-api on an instance running the former services, and `mairie360-api` once it is cut over: only a pod labelled like `mairie360-bff` reaches it, a generic BFF pod is refused.
