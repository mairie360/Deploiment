#!/usr/bin/env bash
# Flow matrix of the chart's NetworkPolicies. Each line: source probe,
# target Service, expected verdict. Every flow is checked (no early exit) so
# one run shows the whole picture; the script fails if any verdict differs.
#
# "allow" flows matter as much as "deny" ones: without them, a cluster where
# nothing can talk at all would pass.
set -uo pipefail

: "${NAMESPACE:?}" "${RELEASE:?}"
TIMEOUT=3

FRONT="${RELEASE}-login-front:80"
BFF="${RELEASE}-user-bff:4000"
OTHER_BFF="${RELEASE}-calendar-bff:4002"
API="${RELEASE}-core-api:3000"
DB="${RELEASE}-database:5432"
REDIS="${RELEASE}-redis:6379"
# The merged platform, reached on its pods' IP (see probes.yaml).
AUTH="pod:auth-api:3000"
BIZ="pod:mairie360-api:3000"
SINGLE_BFF="pod:mairie360-bff:4009"

FLOWS="
ingress   $FRONT     allow
ingress   $BFF       deny
ingress   $API       deny
ingress   $DB        deny
ingress   $REDIS     deny

none      $FRONT     deny
none      $BFF       deny
none      $API       deny
none      $DB        deny
none      $REDIS     deny

frontend  $FRONT     deny
frontend  $BFF       allow
frontend  $API       deny
frontend  $DB        deny
frontend  $REDIS     deny

bff       $FRONT     deny
bff       $OTHER_BFF allow
bff       $API       allow
bff       $REDIS     allow
bff       $DB        deny

api       $FRONT     deny
api       $BFF       deny
api       $API       deny
api       $DB        allow
api       $REDIS     allow

migration $DB        allow
migration $API       deny
migration $REDIS     deny

backup    $DB        allow
backup    $API       deny
backup    $REDIS     deny

retention $DB        allow
retention $API       deny
retention $REDIS     deny

# Merged platform: each service only admits the pods of its allowFrom, even
# from the component its broad rule used to admit.
frontend  $SINGLE_BFF deny
bff       $BIZ       deny
bff       $AUTH      deny
api       $AUTH      deny
app-mairie360-front $SINGLE_BFF allow
app-mairie360-front $AUTH       deny
app-login-front     $AUTH       allow
app-login-front     $BIZ        deny
app-mairie360-bff   $BIZ        allow
app-mairie360-bff   $AUTH       allow
app-mairie360-api   $AUTH       allow
app-mairie360-api   $BIZ        deny
"

FAILED=0
while read -r source target expected; do
  # Blank lines and comments of the matrix.
  [ -z "$source" ] && continue
  [[ "$source" == \#* ]] && continue

  if [[ "$target" == pod:* ]]; then
    # pod:<app>:<port>: the IP of the chart's pod (it has the instance label,
    # the probes do not).
    target="${target#pod:}"
    ns="$NAMESPACE"
    # A service the deployed values do not enable (an instance not cut over
    # yet, INSTANCE=staging run.sh) has no hop to check. An enabled one
    # without a running pod stays a failure.
    if [ -z "$(kubectl -n "$ns" get deploy -l "app=${target%%:*},app.kubernetes.io/instance=${RELEASE}" -o name 2>/dev/null)" ]; then
      printf 'skip  %-19s -> %-26s %s is not deployed\n' "$source" "pod:$target" "${target%%:*}"
      continue
    fi
    host=$(kubectl -n "$ns" get pod -l "app=${target%%:*},app.kubernetes.io/instance=${RELEASE}" \
      -o jsonpath='{.items[0].status.podIP}' 2>/dev/null)
    [ -n "$host" ] || host="no-pod-for-${target%%:*}"
  elif [ "$source" = ingress ]; then
    # Cross-namespace: the Service needs its fully qualified name.
    ns=traefik
    host="${target%%:*}.${NAMESPACE}.svc.cluster.local"
  else
    ns="$NAMESPACE"
    host="${target%%:*}"
  fi
  port="${target##*:}"

  # Cilium drops denied packets silently, so a denied flow is a TIMEOUT. A
  # fast failure (connection refused, unknown host) means the target itself
  # is broken, and must not pass as a "deny".
  start=$(date +%s%N)
  if out=$(kubectl -n "$ns" exec "probe-$source" -- nc -z -w "$TIMEOUT" "$host" "$port" 2>&1); then
    actual=allow
  elif (( ($(date +%s%N) - start) / 1000000 >= (TIMEOUT * 1000) - 200 )); then
    actual=deny
  else
    actual="error (${out:-connection refused})"
  fi

  if [ "$actual" = "$expected" ]; then
    printf 'ok    %-19s -> %-26s %s\n' "$source" "$target" "$actual"
  else
    printf 'FAIL  %-19s -> %-26s expected %s, got %s\n' "$source" "$target" "$expected" "$actual"
    FAILED=1
  fi
done <<< "$FLOWS"

exit "$FAILED"
