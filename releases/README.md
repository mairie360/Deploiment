# Release manifests (MAIR-1006)

`releases/<version>.yaml` defines a release of the platform (the global package `X.Y.Z`): the
commit of each service repo's `main` frozen when the release starts.

```yaml
version: "1.0.0"
created: "2026-11-16T17:00:00Z"
repos:
  Database:
    sha: 0123456789abcdef0123456789abcdef01234567   # full sha of main's commit
    dev_tag: dev-0123456                           # its image on dev
    semver: null                                   # "3.4.0" once the repo is released to prod
  Auth_API: ...
```

- Every repo of `scripts/release-manifest.py` (`REPOS`: Database, Auth_API, Mairie360_API,
  Compliance_API, Mairie360_BFF, Login_Web_Service, Mairie360_Web_Service: the merged platform,
  MAIR-1240) appears exactly once.
- The promotions of the release run on those commits: `gh workflow run promote-staging.yml -f
  sha=<sha>` then `promote-prod.yml -f sha=<sha>`. A commit merged on `main` after the manifest
  (Renovate) is not promoted and does not block the release.
- **Promote the whole release in one run (MAIR-1243)**: `gh workflow run promote-all.yml -R
  mairie360/CICD -f environment=staging -f release=<version>` (then `-f environment=prod`)
  dispatches the promotion of every repo on its manifest commit, layer after layer (database,
  authentication API, business and compliance APIs, BFF, fronts), skips a repo already promoted,
  and opens **one** pull request here pinning the new tags (staging values, or
  `clusters/_base/prod.yaml` plus the `semver` of the manifest for prod). Merge it, then run
  `Promote` as usual (staging is still synced by hand). `-f dry_run=true` only writes the plan and
  the diff of that pull request in the run summary. That PR only moves tags: it is a mechanical PR
  (MAIR-1248), no ticket nor reviewer needed.
- Create one with `scripts/release-manifest.py new <version>` (needs `gh` logged in): for each repo,
  main's newest commit with a pipeline (release journal and `[skip ci]` commits left out). A manifest
  is never rewritten; only `semver` is filled in as repos reach prod.
- CI (`cicd.yaml`) runs `scripts/release-manifest.py check --remote`: format, `dev_tag` matching the
  sha, file name matching the version, and every sha existing on its repo's `main`.

## Accessibility of a release

- `Promote` to prod runs `scripts/rgaa-global.py gate` (job `rgaa-global`): for each front pinned in
  `clusters/_base/prod.yaml`, it downloads the `rgaa-report.json` asset of the front's release
  `v<tag>` (attached by the CICD promote-prod) and computes the official global rate:
  a criterion invalid on one front is invalid for the platform; rate = validated / (validated +
  invalidated), rounded down. The job summary lists every failing criterion with its front, pages
  and elements; below 50 % (`--min`) prod does not move. A front released without a report is
  listed and left out; with no report at all the gate warns and passes.
- Once the release is in prod, run the `Release note` workflow (`release-note.yml`, input
  `version`): it publishes `scripts/rgaa-global.py note <version>` as the GitHub release
  `platform-v<version>` (French, for the municipalities: rate in usage terms, legal status, failing
  criteria, fronts not measured). The script refuses a note that is not accessible itself (heading
  levels, one title, table headers, explicit link text, no emoji). No commit is created.
- Fixing the failing criteria happens in the fronts, one ticket per fix.
