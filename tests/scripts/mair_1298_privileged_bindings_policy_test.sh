#!/usr/bin/env bash
# MAIR-1298: bootstrap/cluster-addons/privileged-bindings-policy.yaml refuses
# any binding to cluster-admin / admin / edit outside kube-system, even when
# the request comes from the cluster's admin certificate (what Argo CD uses),
# and leaves the system bindings and every other binding alone. Runs the
# policy on a real API server: a throwaway k3s container, removed at the end.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
POLICY="$ROOT/bootstrap/cluster-addons/privileged-bindings-policy.yaml"
# Same minor as ansible's k3s_version.
IMAGE="${K3S_IMAGE:-rancher/k3s:v1.35.8-k3s1}"
NAME="mair-1298-policy-$$"

if ! docker info >/dev/null 2>&1; then
  echo "docker is required" >&2; exit 1
fi
cleanup() { docker rm -f -v "$NAME" >/dev/null 2>&1; }
trap cleanup EXIT
docker run -d --name "$NAME" --privileged --tmpfs /run --tmpfs /var/run "$IMAGE" \
  server --disable=traefik,servicelb,metrics-server,local-storage --disable-network-policy >/dev/null || exit 1
k() { docker exec -i "$NAME" kubectl "$@"; }
for _ in $(seq 90); do k get --raw /readyz >/dev/null 2>&1 && break; sleep 2; done
k get --raw /readyz >/dev/null 2>&1 || { echo "k3s did not start" >&2; docker logs "$NAME" | tail -20; exit 1; }
k apply -f - <"$POLICY" >/dev/null || exit 1
k create namespace mairie360-dev >/dev/null
k -n mairie360-dev create serviceaccount app >/dev/null

FAILED=0
expect() { # expect <allowed|denied> <description> <manifest>
  local out got
  if out=$(printf '%s\n' "$3" | k apply --dry-run=server -f - 2>&1); then got=allowed; else got=denied; fi
  if [ "$got" = denied ] && ! grep -q "mairie360-no-privileged-bindings" <<<"$out"; then got="error: $out"; fi
  if [ "$got" = "$1" ]; then echo "  OK    $2: $got"; else echo "  FAIL  $2: expected $1, got $got"; echo "$out" | sed "s/^/        /"; FAILED=1; fi
}
crb() { # crb <role> <subject yaml>
  printf 'apiVersion: rbac.authorization.k8s.io/v1\nkind: ClusterRoleBinding\nmetadata: {name: t-%s}\nroleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: %s}\nsubjects: [%s]\n' "$RANDOM" "$1" "$2"
}
rb() { # rb <namespace> <role kind> <role> <subject yaml>
  printf 'apiVersion: rbac.authorization.k8s.io/v1\nkind: RoleBinding\nmetadata: {name: t-%s, namespace: %s}\nroleRef: {apiGroup: rbac.authorization.k8s.io, kind: %s, name: %s}\nsubjects: [%s]\n' "$RANDOM" "$1" "$2" "$3" "$4"
}
APP='{kind: ServiceAccount, name: app, namespace: mairie360-dev}'

# Waits for the policy to be loaded (the first denial).
for _ in $(seq 30); do
  printf '%s\n' "$(crb cluster-admin "$APP")" | k apply --dry-run=server -f - >/dev/null 2>&1 || break; sleep 2
done

expect denied  "cluster-admin to an instance service account"  "$(crb cluster-admin "$APP")"
expect denied  "admin to an instance service account"          "$(crb admin "$APP")"
expect denied  "edit through a RoleBinding in an instance"     "$(rb mairie360-dev ClusterRole edit "$APP")"
expect denied  "cluster-admin to every authenticated user"     "$(crb cluster-admin '{kind: Group, name: "system:authenticated", apiGroup: rbac.authorization.k8s.io}')"
expect denied  "a kube-system account mixed with another one"  "$(crb cluster-admin "{kind: ServiceAccount, name: x, namespace: kube-system}, $APP")"
expect allowed "cluster-admin to a kube-system service account" "$(crb cluster-admin '{kind: ServiceAccount, name: x, namespace: kube-system}')"
expect allowed "cluster-admin to system:masters"               "$(crb cluster-admin '{kind: Group, name: "system:masters", apiGroup: rbac.authorization.k8s.io}')"
expect allowed "edit through a RoleBinding in kube-system"     "$(rb kube-system ClusterRole edit "$APP")"
expect allowed "view to an instance service account"           "$(crb view "$APP")"
expect allowed "the collector's own read-only ClusterRole"     "$(crb mairie360-dev-observability "$APP")"
expect allowed "a namespaced Role named edit"                  "$(rb mairie360-dev Role edit "$APP")"
exit "$FAILED"
