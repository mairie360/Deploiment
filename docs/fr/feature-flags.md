# La prod alignée sur la recette

Epic MAIR-1457. Les images sont construites une seule fois puis promues de dev à staging et à la
prod : le code d'un ticket encore en recette (« A tester » ou « Staging » sur le board REC) part en
prod avec la première promotion qui l'embarque. Trois mécanismes limitent la prod à ce que la
recette a validé.

## 1. Le board REC suit les promotions (MAIR-1458)

Quand `staging` ou `prod` avance, `scripts/jira-recette-sync.py` liste les clés MAIR des commits
derrière chaque tag d'image qui a changé et les envoie au workflow n8n « Recette Jira : synchro des
promotions Deploiment ». Pour chaque clé, n8n lit le ticket dans Jira :

- un ticket MAIR **déplacé** vers REC est retrouvé par son ancienne clé (MAIR-1411 est REC-50) et
  avance comme un ticket lié ;
- sinon, ses tickets REC liés avancent.

Staging fait passer `A tester` → `Staging`. La prod ne fait passer que `Prêt` → `En prod` : un
ticket livré encore `A tester` ou `Staging` reste à sa place et apparaît dans le résumé du job comme
livré sans validation. Jamais en arrière, jamais un ticket `obsolete`. Le code des deux nœuds de
décision est copié et testé dans `n8n/recette-jira-sync/`.

Les liens sont lus au moment de la synchro, pas à la livraison. Avant de relancer à la main une
synchro interrompue (`workflow_dispatch`, d'abord en `--dry-run`), vérifier sur le board REC que
chaque ticket REC listé est toujours celui de cette livraison : une clé reliée entre-temps ferait
avancer le nouveau ticket REC.

## 2. La promotion en prod est refusée tant qu'un ticket livré n'est pas validé (MAIR-1459)

Le job `recette` de `Promote` (cible prod, hors retour arrière) lance `scripts/recette.py gate` :
les tickets MAIR livrés par la promotion (même comparaison que la synchro, entre la `prod` actuelle
et le commit promu) et leur statut REC, lu via n8n (`mode: status`, lecture seule). Il les liste
dans le résumé du job et **refuse** la promotion tant que l'un d'eux n'est ni « Prêt » ni
« En prod ». Le job `promote` relance le même contrôle après l'approbation de la prod, juste avant
le push : le board peut changer pendant l'attente. Un ticket pas encore déplacé vers REC compte
comme non validé. Exemptés :

- un ticket dont tous les commits livrés sont `ci`, `test`, `docs` ou `chore` ;
- un ticket portant le label `hors-recette` (alignements de release, travail purement technique),
  sur le ticket MAIR ou son ticket REC ;
- un ticket d'un flag que la prod garde désactivé (ci-dessous) : son code est éteint.

Une livraison que le contrôle ne peut pas lire en entier est refusée aussi, car ses tickets n'ont
pas été vérifiés : une comparaison tronquée par GitHub (plus de 5 000 commits), une nouvelle image
(pas de tag précédent à comparer), un tag sans commit, une image absente d'`IMAGE_REPOS`, une image
dont le registre ou le chemin a changé (un autre artefact, quel que soit son tag, y compris un bloc
qui prend son tag dans le chart), une instance activée dont le tag ne bouge pas, un tag déplacé (ou une instance ajoutée) sur
une des instances qui partagent un nom d'image, une nouvelle instance d'un dépôt
qu'aucune instance active ne faisait tourner (une instance désactivée ne compte pas), une surcharge
d'image ou un tag explicite retiré quand l'image du chart diffère (ou est inconnue), une image
que Helm rend pour la prod qui change, ou une charge de travail qui apparaît dans le rendu, qui ne passe pas
exactement entre les deux tags que le collecteur a comparés pour cette image (`helm template --skip-tests` de chaque instance prod, avec tous ses fichiers de valeurs
`secrets.yaml` compris, aux deux commits, si bien qu'une nouvelle instance prod demande l'exception : toutes les conditions
de rendu et tous les champs d'image, `waitImage` ou `imageName` de CloudNativePG compris ; un chart
qu'on ne peut pas rendre est refusé), un tag déplacé dans un dépôt
hors de `ghcr.io/mairie360` (ses commits ne sont pas ceux du dépôt GitHub comparé), et la toute première promotion en prod (pas de
commit `prod` précédent ; la liste des flags de prod est quand même vérifiée). Un retour en arrière
ou un même commit ne livre rien et passe.

Le contrôle ne vérifie que les tickets que les commits nomment. Les commits livrés qui ne nomment
aucun ticket MAIR et ne sont pas `ci` / `test` / `docs` / `chore` sont listés dans le résumé pour
l'approbateur de la prod, sans refuser la promotion : les services mergent encore de tels commits
`fix:` / `perf:`.

`recette_exception` (la raison, qui a décidé, le ticket) accepte les tickets bloquants et les
livraisons non évaluées pour cette seule promotion : le run l'écrit dans son résumé et en avertissement. Refusé quelle que soit
l'exception : Jira ou n8n injoignable (rien ne dit ce qui est validé), et une liste de flags de prod
qui activerait un flag non validé.

## 3. Feature flags (MAIR-1460 à MAIR-1463)

Une nouvelle fonctionnalité ou un changement visible peut être livré avant sa recette derrière un
flag. Les correctifs, le technique, les migrations, les changements de contrat OpenAPI et les
montées de dépendances ne peuvent pas l'être : ils passent par la garde ci-dessus. Les migrations
Liquibase doivent rester rétrocompatibles (expand / contract).

### Registre

`features.yaml` (racine de ce dépôt) déclare chaque flag :

```yaml
features:
  budget-tracking:                      # nom de la fonctionnalité, en kebab case, jamais un ticket
    description: Budget des projets
    tickets: [MAIR-1085, MAIR-1086]     # tous les tickets de la fonctionnalité
```

Un flag est retiré (code, registre, liste de prod) une fois la fonctionnalité en prod.

### Activation par environnement

Le chart transmet `FEATURE_FLAGS` à chaque API, BFF et front (`global.features`, lu une fois au
démarrage) : `*` active tout, une liste séparée par des virgules active ces flags, une valeur vide
désactive tout. Un flag que personne n'a configuré est désactivé.

| Environnement | `global.features` | `FEATURE_FLAGS` |
| --- | --- | --- |
| dev, staging | `all: true` | `*` |
| prod (`clusters/_base/prod.yaml`) | `enabled: [...]`, `allForbidden: true` | les flags validés |
| stacks locales et de test des services | — | `*` |

La liste de prod contient les flags dont **tous** les tickets sont « Prêt » ou « En prod ». La
calculer avec le workflow **Prod feature flags** (manuel, le patch est dans son résumé) ou en local
avec `N8N_WEBHOOK_SECRET=… scripts/recette.py compute-features --write`, la commiter sur `main`,
puis promouvoir : la liste suit main → staging → prod comme tout changement, et la garde `recette`
la revérifie avant que la prod avance. `scripts/recette.py check-features` (CI) vérifie le registre
et que la liste de prod ne nomme que des flags déclarés, et qu'aucune instance de prod ne pose son
propre `global.features`, ni sa propre image, ni le `enabled` d'une de ses instances (toutes les instances de prod suivent la liste, les images et les services de la base) ; le chart refuse `all: true` en prod et les
noms qui ne sont pas en kebab case ou ressemblent à un ticket. Le calcul liste aussi les flags déjà
activés en prod dont tous les tickets sont « En prod » : les retirer du code et de `features.yaml`.
Un flag jamais activé n'est pas proposé, car « En prod » dit seulement que l'image a été livrée ;
« activé en prod » se lit sur la branche `prod`, récupérée à chaque calcul (aucun retrait proposé si elle ne l'est pas), pas sur une liste calculée et pas encore promue.

### Lire un flag

- APIs : `API_lib` (module `features`), la route d'une fonctionnalité désactivée répond 404 ;
- BFF : `bffs_lib` (module `features`), 404 et champs de la fonctionnalité absents des réponses
  (optionnels dans le contrat) ;
- fronts : lus côté serveur au démarrage et transmis au client ; les boutons, menus et pages d'une
  fonctionnalité désactivée ne sont pas rendus, l'accès direct à sa page répond 404.

## Ordre de mise en service

1. Publier le brouillon du workflow n8n (il répond au mode statut ; sans lui la garde s'arrête sur
   « publish the version of the workflow that has the status mode »).
2. Merger ce changement : la synchro et la garde s'en servent dès la promotion suivante.
