# Plateforme fusionnée

La plateforme fusionnée remplace les cinq APIs métier, les sept BFFs et sept des huit fronts par cinq
services :

| Service | Image | Rôle |
| --- | --- | --- |
| `auth-api` | `ghcr.io/mairie360/auth-api` | connexion, second facteur, passkeys, sessions ; signe les jetons de session |
| `mairie360-api` | `ghcr.io/mairie360/mairie360-api` | tous les modules métier (utilisateurs, projets, calendriers, messages, e-learning) |
| `mairie360-bff` | `ghcr.io/mairie360/bff-mairie360` | le BFF unique (Rust, uid 10001, sans Redis) |
| `mairie360-front` | `ghcr.io/mairie360/mairie360-front` | le front unique, sur `app.<domaine>` |
| `login-front` | `ghcr.io/mairie360/login-front` | la page de connexion, appelle `auth-api` directement |

## Cohabitation avec les anciens services

Une instance peut faire tourner les deux plateformes à la fois (c'est le cas de dev) : les nouveaux
services sont des instances ordinaires des charts `APIs`, `BFFs` et `Fronts`, et les anciens gardent
leur configuration.

- **Signature.** `global.jwt.signing.instances` liste les instances qui reçoivent `JWT_PRIVATE_KEY`.
  Tant que les deux plateformes tournent, `core-api` et `auth-api` signent avec la même clé : une
  session ouverte d'un côté est valable de l'autre.
- **Matériel d'authentification partagé.** `global.auth.sharedInstances` (`auth-api`,
  `mairie360-api`) reçoivent `TOTP_ENCRYPTION_KEY`, la relying party WebAuthn
  (`webauthnOriginHosts` : `login`, `settings`, `app`), `INTERNAL_API_TOKEN` et `REDIS_KEY_PREFIX`.
  `mairie360-api` reçoit aussi `AUTH_API_URL`, l'adresse des routes internes d'`auth-api`.
- **Redis.** Les deux instances partagées utilisent le préfixe de clés `mairie360-api:`, écrivent la
  liste de révocation (`revoked:*`, `session:*`), et `mairie360-api` relaie la messagerie sur les
  canaux `mairie360-api:*`. `mairie360-bff` n'a pas de compte (`redis: false`).
- **Réseau.** Chaque nouveau service liste dans `allowFrom` qui peut l'appeler et reçoit sa propre
  NetworkPolicy :

  ```
  ingress ─► mairie360-front ─► mairie360-bff ─► mairie360-api ─► compliance-api
  ingress ─► login-front ─────────────────────► auth-api ◄─ mairie360-bff, mairie360-api
  ```

  Les règles larges (`allow-from-fronts`, `allow-from-bffs`) excluent ces services : un ancien front
  ou BFF ne peut pas les joindre. `global.compliance.callers` liste qui peut appeler
  `compliance-api`. `mairie360-api` fait effacer les comptes par `compliance-api` : avec
  `global.compliance.enabled`, les deux reçoivent `COMPLIANCE_API_TOKEN` (`<release>-app-secrets`,
  généré une fois par `scripts/seal-secrets.sh`) et les appelants `COMPLIANCE_API_URL`.
  `mairie360-api` refuse de démarrer sans eux : avant de déployer un `mairie360-api` qui efface par
  lui, activer `global.compliance.enabled`, ajouter une entrée `APIs.instances.compliance-api` activée
  avec son image (l'interrupteur seul ne déploie aucun service de conformité), garder `mairie360-api`
  dans `global.compliance.callers` (une liste qui l'omet ne lui donne aucune des deux variables) et
  resceller.

## Secrets ajoutés après le scellement d'une instance

Les nouveaux rôles Postgres (`auth_api`, `mairie360_api`), leurs comptes Redis et
`INTERNAL_API_TOKEN` n'existent qu'une fois `scripts/seal-secrets.sh` relancé. D'ici là, l'instance
liste ces services dans `global.unsealedInstances` :

- leurs `DB_PASSWORD` et `REDIS_PASSWORD` sont des clés optionnelles (le pod démarre sans) ;
- leur compte Redis reste désactivé ;
- Liquibase donne à leur rôle un mot de passe aléatoire, jeté, pour que la migration ne s'arrête pas.

Pour terminer, sur la machine Argo CD du groupe, depuis `/opt/Deploiment` (ou via
`playbooks/secrets.yml` d'ansible) :

```bash
./scripts/seal-secrets.sh <kube-context> <org> <env>
```

committer le nouveau `secrets.yaml`, puis vider `global.unsealedInstances` dans le `values.yaml` de
l'instance.

## Bascule d'un environnement

Une fois l'environnement rescellé (`global.unsealedInstances` vide) et le front unique couvrant toutes
les sections, ses values :

- retirent les anciennes instances `APIs`, `BFFs` et `Fronts` ;
- retirent les anciennes entrées que le chart déclare par défaut dans `global.apis.instances` /
  `global.bffs.instances` avec `<nom>: { enabled: false }` (un `null` ne marche pas : Helm remet la
  valeur par défaut dans les globals des sous-charts). Elles n'ont alors ni compte Redis ni
  `<NOM>_URL` ;
- fixent `global.jwt.signing.instances: ["auth-api"]` et `global.compliance.callers: ["mairie360-api"]` ;
- passent `login-front` sur une image qui se connecte à `auth-api`, avec `DASHBOARD_FRONT_URL` vers
  `https://app.<domaine>/` (sa destination par défaut et l'origine qu'il accepte comme adresse de retour) ;
- listent les anciens hôtes des fronts dans `ingress.redirects` (voir plus bas) ;
- limitent `ingress.websocket.paths` et `global.observability.apis` aux nouveaux services.

Dev bascule d'abord, puis staging, puis prod (avec validation). Tous les environnements sont basculés :
dev (MAIR-1240), staging (MAIR-1391) et prod (MAIR-1423, dans `clusters/_base/prod.yaml`, donc toutes
les instances prod suivent). Les tests unitaires qui couvrent le comportement du chart pour les anciens
services lisent encore `charts/mairie360-stack/tests/fixtures/legacy-platform-values.yaml` (dev avant sa
bascule) ; eux et la fixture partent quand les anciens services quittent le chart.

## Anciens hôtes des fronts

Après la bascule d'un environnement, `ingress.redirects` associe chaque ancien hôte à l'hôte du front
qui le remplace (`{ project: app, calendar: app, … }`). `https://<from>.<domaine>/<n'importe quoi>`
répond par une 301 vers `https://<to>.<domaine>/` : un Middleware Traefik `redirectRegex`, ou
`nginx.ingress.kubernetes.io/permanent-redirect`. Les anciens hôtes restent sur le certificat des
fronts. Un hôte encore servi par un front activé, ou une cible qu'aucun front activé ne sert, fait
échouer le rendu.

## Vérifications

- `tests/mair_1240_merged_platform_test.yaml` (helm unittest) ;
- `tests/scripts/mair_1240_verify_signers_test.sh` et `tests/scripts/mair_1240_seal_internal_token_test.sh` ;
- `scripts/verify.sh` sur une instance déployée. L'étape 5b contrôle les signataires (`SIGNING_APIS` ; par défaut `core-api auth-api` tant que core-api est déployé, `auth-api` une fois qu'il a disparu). Les étapes 8 et 9 sondent core-api sur une instance qui fait tourner les anciens services, et `mairie360-api` une fois basculée : seul un pod étiqueté comme `mairie360-bff` l'atteint, un pod BFF quelconque est refusé.
