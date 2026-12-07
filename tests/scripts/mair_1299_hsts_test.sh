#!/usr/bin/env bash
# MAIR-1299: Traefik adds HSTS (two years, subdomains, no preload) to every
# HTTPS answer: a Middleware in its namespace, referenced by the websecure
# entrypoint only. Renders the wrapper chart (the live check is the e2e
# ingress test).
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
CHART="$ROOT/bootstrap/addons/traefik"
"$ROOT/scripts/addon-deps.sh" "$CHART" >/dev/null || { echo "FAIL  scripts/addon-deps.sh"; exit 1; }
rendered="$(helm template traefik "$CHART" --namespace traefik)" || { echo "FAIL  helm template"; exit 1; }
python3 - "$rendered" <<'PY'
import sys, yaml
failed = False
def check(ok, label):
    global failed
    print(f"  {'OK  ' if ok else 'FAIL'}  {label}")
    failed |= not ok
docs = [d for d in yaml.safe_load_all(sys.argv[1]) if d]
mw = [d for d in docs if d.get("kind") == "Middleware" and d["metadata"]["name"] == "hsts"]
check(len(mw) == 1 and mw[0]["metadata"].get("namespace") == "traefik", "Middleware traefik/hsts exists")
h = mw[0]["spec"]["headers"] if mw else {}
check(h.get("stsSeconds") == 63072000, "max-age of two years")
check(h.get("stsIncludeSubdomains") is True, "includeSubDomains")
check(not h.get("stsPreload"), "no preload")
check(not h.get("forceSTSHeader"), "never sent over plain HTTP")
args = [a for d in docs if d.get("kind") == "Deployment"
        for c in d["spec"]["template"]["spec"]["containers"] for a in c.get("args", [])]
check("--entryPoints.websecure.http.middlewares=traefik-hsts@kubernetescrd" in args,
      "the websecure entrypoint applies it to every router")
check(not any(a.startswith("--entryPoints.web.http.middlewares") for a in args),
      "the web (plain HTTP) entrypoint does not")
sys.exit(1 if failed else 0)
PY
