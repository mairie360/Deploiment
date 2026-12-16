{{- define "apis.name" -}}
{{- default .Chart.Name .Values.nameOverride | lower | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "apis.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | lower | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride | lower }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | lower | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | lower | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/* Labels communs (non sélecteurs). */}}
{{- define "apis.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/component: api
app.kubernetes.io/part-of: mairie360
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Labels de sélection d'UNE instance. Le label `app` est conservé tel quel :
spec.selector d'un Deployment est immuable, le changer obligerait à
supprimer/recréer chaque Deployment.
*/}}
{{- define "apis.instanceSelectorLabels" -}}
app: {{ .name }}
{{- end }}

{{/* Labels posés sur les pods : sélecteurs + labels standard. */}}
{{- define "apis.instancePodLabels" -}}
{{ include "apis.instanceSelectorLabels" . }}
app.kubernetes.io/name: {{ .name }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: api
app.kubernetes.io/part-of: mairie360
component: api
{{- end }}

{{/* Port de Service d'une API, lu dans global.apis.instances (source unique). */}}
{{- define "apis.servicePort" -}}
{{- $g := dict -}}
{{- if and .root.Values.global .root.Values.global.apis .root.Values.global.apis.instances -}}
{{- $g = index .root.Values.global.apis.instances .name | default dict -}}
{{- end -}}
{{- $c := ((.root.Values.global).compliance) | default dict -}}
{{- if and (eq .name "compliance-api") (not $g.port) -}}
{{- $g = dict "port" $c.port -}}
{{- end -}}
{{- $g.port | default 3000 -}}
{{- end }}

{{- define "apis.dbSecretName" -}}
{{- $g := .Values.global | default dict -}}
{{- $db := $g.database | default dict -}}
{{- $db.secretName | default (printf "%s-database-secret" .Release.Name) -}}
{{- end }}

{{- define "apis.appSecretName" -}}
{{- $g := .Values.global | default dict -}}
{{- $s := $g.secrets | default dict -}}
{{- $s.appSecretName | default (printf "%s-app-secrets" .Release.Name) -}}
{{- end }}

{{/* Postgres role name for an API instance key, e.g. "core-api" -> "core_api". */}}
{{- define "apis.dbRole" -}}
{{- . | replace "-" "_" -}}
{{- end }}

{{/* Secret key holding a role's password, e.g. "core-api" -> "CORE_API_PASSWORD". */}}
{{- define "apis.dbRolePasswordKey" -}}
{{- printf "%s_PASSWORD" (include "apis.dbRole" . | upper) -}}
{{- end }}

{{/*
Variables d'environnement injectées dans TOUTES les APIs.
Tous les secrets viennent de Secrets Kubernetes, jamais des values.
Prend un contexte { root, name } (name = l'instance courante, ex. "core-api") :
c'est aussi le nom du compte ACL Redis dédié à cette instance.
*/}}
{{- define "apis.commonEnv" -}}
- name: HOST
  value: "0.0.0.0"
- name: PORT
  value: "3000"
- name: DB_TYPE
  value: "postgres"
- name: DB_HOST
  value: {{ printf "%s-database" .root.Release.Name | quote }}
- name: DB_PORT
  value: "5432"
- name: DB_NAME
  valueFrom:
    secretKeyRef:
      name: {{ include "apis.dbSecretName" .root }}
      key: POSTGRES_DB
{{- /* MAIR-114: each API connects with its own Postgres role, never the
     postgres superuser (that stays reserved to Liquibase). An instance with
     no entry in global.database.roles gets no DB_USER/DB_PASSWORD at all
     rather than falling back to the superuser. */ -}}
{{- $dbRoles := ((.root.Values.global).database).roles | default list }}
{{- if (((.root.Values.global).compliance).enabled) }}
{{- $dbRoles = append $dbRoles "compliance-api" }}
{{- end }}
{{- if has .name $dbRoles }}
- name: DB_USER
  value: {{ include "apis.dbRole" .name | quote }}
- name: DB_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ include "apis.dbSecretName" .root }}
      key: {{ include "apis.dbRolePasswordKey" .name }}
      {{- if include "apis.unsealed" . }}
      optional: true
      {{- end }}
{{- end }}
- name: REDIS_HOST
  value: {{ printf "%s-redis" .root.Release.Name | quote }}
- name: REDIS_PORT
  value: "6379"
- name: REDIS_USERNAME
  value: {{ .name | quote }}
- name: REDIS_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ printf "%s-redis" .root.Release.Name }}
      key: {{ printf "%s-password" .name }}
      {{- if include "apis.unsealed" . }}
      optional: true
      {{- end }}
{{- /*
The APIs (API_lib `Redis::new`) only read REDIS_URL: the credentials must be
in it, or every command hits the disabled `default` account (NOAUTH).
Kubernetes expands $(VAR) from the variables defined ABOVE it in this list,
so the password never appears in the manifest. MAIR-264. $(VAR) expansion
cannot percent-encode: the password must be URL-safe. scripts/seal-secrets.sh
generates hex and regenerates any kept value that is not (base64 ones from
before Deploiment#50 broke calendar/message/elearning-api with "Redis URL did
not parse"), scripts/verify.sh checks it on the cluster. MAIR-531.
*/}}
- name: REDIS_URL
  value: {{ printf "redis://$(REDIS_USERNAME):$(REDIS_PASSWORD)@%s-redis:6379" .root.Release.Name | quote }}
{{- include "apis.redisKeyPrefixEnv" . }}
{{- /* MAIR-680: no JWT_SECRET anymore, the APIs verify EdDSA tokens only. */}}
{{- include "apis.jwtKeysEnv" . }}
{{- include "apis.totpKeyEnv" . }}
{{- include "apis.webauthnEnv" . }}
{{- include "apis.internalAuthEnv" . }}
{{- include "apis.dbPoolEnv" . }}
{{- include "apis.rateLimitEnv" . }}
{{- include "apis.otelEnv" . }}
{{- include "apis.complianceEnv" . }}
{{- if .root.Values.requireSession }}
- name: JWT_REQUIRE_SESSION
  value: "true"
{{- end }}
{{- include "apis.complianceTokenEnv" . }}
{{- with .root.Values.commonEnv }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{/*
MAIR-565: size of the API's Postgres pool (API_lib `DbPoolConfig::from_env`).
`dbPool` of the chart, overridden key by key by `instances.<name>.dbPool`
(a key set to 0 still overrides). A key missing from both is not rendered and
the API keeps its own default. Every replica of every API shares Postgres'
max_connections (database.postgresql.maxConnections): keep
sum(replicas x maxConnections) well below it.
*/}}
{{- define "apis.dbPoolEnv" -}}
{{- $pool := deepCopy (.root.Values.dbPool | default dict) }}
{{- $instance := index (.root.Values.instances | default dict) .name | default dict }}
{{- range $key, $value := $instance.dbPool | default dict }}
{{- $_ := set $pool $key $value }}
{{- end }}
{{- if hasKey $pool "minConnections" }}
- name: DB_POOL_MIN_CONNECTIONS
  value: {{ $pool.minConnections | toString | quote }}
{{- end }}
{{- if hasKey $pool "maxConnections" }}
- name: DB_POOL_MAX_CONNECTIONS
  value: {{ $pool.maxConnections | toString | quote }}
{{- end }}
{{- if hasKey $pool "idleTimeoutSecs" }}
- name: DB_POOL_IDLE_TIMEOUT_SECS
  value: {{ $pool.idleTimeoutSecs | toString | quote }}
{{- end }}
{{- end -}}

{{/*
Per-user rate limit of the business APIs listed in rateLimitInstances (API_lib
`RateLimiter::from_env`). `rateLimit` of the chart, overridden key by key by
`rateLimit.perInstance.<name>` then `instances.<name>.rateLimit` (a perSecond of
0 turns the limiter off; trustForwarded, only behind one proxy that appends the
address it saw, makes anonymous callers count per forwarded address). A key missing
everywhere is not rendered and the API keeps the lib's default. The counters are per pod.
*/}}
{{- define "apis.rateLimitEnv" -}}
{{- if has .name (.root.Values.rateLimitInstances | default list) }}
{{- $limit := deepCopy (omit (.root.Values.rateLimit | default dict) "perInstance") }}
{{- $perInstance := index ((.root.Values.rateLimit | default dict).perInstance | default dict) .name | default dict }}
{{- range $key, $value := $perInstance }}
{{- $_ := set $limit $key $value }}
{{- end }}
{{- $instance := index (.root.Values.instances | default dict) .name | default dict }}
{{- range $key, $value := $instance.rateLimit | default dict }}
{{- $_ := set $limit $key $value }}
{{- end }}
{{- if hasKey $limit "perSecond" }}
- name: RATE_LIMIT_PER_SECOND
  value: {{ $limit.perSecond | toString | quote }}
{{- end }}
{{- if hasKey $limit "burst" }}
- name: RATE_LIMIT_BURST
  value: {{ $limit.burst | toString | quote }}
{{- end }}
{{- if hasKey $limit "trustForwarded" }}
- name: RATE_LIMIT_TRUST_FORWARDED
  value: {{ $limit.trustForwarded | toString | quote }}
{{- end }}
{{- end }}
{{- end -}}

{{/*
MAIR-131: OpenTelemetry SDK settings (standard OTEL_* variables) for the APIs
listed in global.observability.apis, once global.observability.enabled turns
on the collector of the observability subchart. Its Service name
(<release>-otel-collector) is fixed there. K8S_POD_NAME must come before
OTEL_RESOURCE_ATTRIBUTES for the $(K8S_POD_NAME) expansion to work.
*/}}
{{- define "apis.otelEnv" -}}
{{- $o := (.root.Values.global).observability | default dict }}
{{- if and $o.enabled (has .name ($o.apis | default list)) }}
- name: OTEL_SERVICE_NAME
  value: {{ .name | quote }}
- name: OTEL_EXPORTER_OTLP_ENDPOINT
  value: {{ printf "http://%s-otel-collector:4318" .root.Release.Name | quote }}
- name: OTEL_EXPORTER_OTLP_PROTOCOL
  value: "http/protobuf"
- name: K8S_POD_NAME
  valueFrom:
    fieldRef: { fieldPath: metadata.name }
- name: OTEL_RESOURCE_ATTRIBUTES
  value: {{ printf "k8s.namespace.name=%s,k8s.pod.name=$(K8S_POD_NAME)" .root.Release.Namespace | quote }}
{{- end }}
{{- end -}}

{{/*
MAIR-498: settings and erasure credentials of the compliance service, injected
into compliance-api ONLY: no other API gets the Resend key or the S3 delete keys. Every secret key is optional: a connector
without its credentials stays "not configured" (Compliance_API CLAUDE.md).
Redis: the same ACL account scans and erases (redis chart, configmap.yaml).
*/}}
{{- define "apis.complianceSecretName" -}}
{{- $c := (.Values.global).compliance | default dict -}}
{{- $c.secretName | default (printf "%s-compliance-secret" .Release.Name) -}}
{{- end }}

{{/*
The service token of the compliance service (COMPLIANCE_API_TOKEN of the app
Secret, generated once by scripts/seal-secrets.sh): compliance-api requires
it on every call to /api, and each API of global.compliance.callers presents
it, with COMPLIANCE_API_URL, to have an account erased. Only while
global.compliance.enabled: without the service there is nothing to call. The
key is optional so an instance sealed before it keeps syncing; compliance-api
and mairie360-api refuse to start until the next seal.
*/}}
{{- define "apis.complianceTokenEnv" -}}
{{- $c := (.root.Values.global).compliance | default dict }}
{{- $callers := hasKey $c "callers" | ternary ($c.callers | default list) (list "core-api") }}
{{- if and $c.enabled (or (eq .name "compliance-api") (has .name $callers)) }}
- name: COMPLIANCE_API_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ include "apis.appSecretName" .root }}
      key: COMPLIANCE_API_TOKEN
      optional: true
{{- if ne .name "compliance-api" }}
- name: COMPLIANCE_API_URL
  value: {{ printf "http://%s-compliance-api:%s" .root.Release.Name (include "apis.servicePort" (dict "root" .root "name" "compliance-api")) | quote }}
{{- end }}
{{- end }}
{{- end -}}

{{- define "apis.complianceEnv" -}}
{{- $c := (.root.Values.global).compliance | default dict }}
{{- if and $c.enabled (eq .name "compliance-api") }}
{{- $secret := include "apis.complianceSecretName" .root }}
- name: SCAN_INTERVAL_SECONDS
  value: {{ $c.scanIntervalSeconds | default 21600 | quote }}
- name: ERASURE_RETRY_SECONDS
  value: {{ $c.erasureRetrySeconds | default 300 | quote }}
- name: REDIS_SCAN_URL
  value: "$(REDIS_URL)"
- name: REDIS_LONG_TTL_SECONDS
  value: {{ ($c.redis).longTtlSeconds | default 2592000 | quote }}
{{- with ($c.redis).erasurePatterns }}
- name: REDIS_ERASURE_URL
  value: "$(REDIS_URL)"
- name: REDIS_ERASURE_PATTERNS
  value: {{ join "," . | quote }}
{{- end }}
{{- with ($c.resend).audienceId }}
- name: RESEND_AUDIENCE_ID
  value: {{ . | quote }}
{{- end }}
- name: RESEND_API_KEY
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: RESEND_API_KEY, optional: true }
{{- with $c.s3 }}
{{- if .bucket }}
- name: S3_ENDPOINT
  value: {{ .endpoint | quote }}
- name: S3_REGION
  value: {{ .region | quote }}
- name: S3_ERASURE_BUCKET
  value: {{ .bucket | quote }}
- name: S3_ERASURE_PREFIX
  value: {{ .prefix | default "users/{user_id}/" | quote }}
{{- end }}
{{- end }}
- name: S3_ACCESS_KEY_ID
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: S3_ACCESS_KEY_ID, optional: true }
- name: S3_SECRET_ACCESS_KEY
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: S3_SECRET_ACCESS_KEY, optional: true }
{{- with ($c.keyManager).projectId }}
# MAIR-500: destroys the user's backup key at erasure.
- name: SCW_DEFAULT_PROJECT_ID
  value: {{ . | quote }}
- name: SCW_REGION
  value: {{ ($c.keyManager).region | default "fr-par" | quote }}
- name: SCW_SECRET_KEY
  valueFrom:
    secretKeyRef: { name: {{ $secret }}, key: SCW_SECRET_KEY, optional: true }
{{- end }}
{{- end }}
{{- end -}}

{{/*
MAIR-680 (audit A1): session token keys. Every API (compliance-api included)
gets the public key(s) of global.jwt.publicKey as JWT_PUBLIC_KEY (plain PEM,
not a secret) and verifies EdDSA tokens with them. core-api, and no other
instance whatever its name in a values file, gets JWT_PRIVATE_KEY from the
sealed signing Secret once global.jwt.signing.enabled: it alone can sign.
templates/jwt-session-keys.yaml (umbrella) guards both values.
*/}}
{{- define "apis.jwtKeysEnv" -}}
{{- $jwt := ((.root.Values.global).jwt) | default dict }}
{{- with ($jwt.publicKey | default "" | trim) }}
- name: JWT_PUBLIC_KEY
  value: {{ . | quote }}
{{- end }}
{{- if and (has .name (include "apis.signingInstances" .root | fromYamlArray)) (($jwt.signing).enabled) }}
- name: JWT_PRIVATE_KEY
  valueFrom:
    secretKeyRef:
      name: {{ printf "%s-jwt-signing-secret" .root.Release.Name }}
      key: JWT_PRIVATE_KEY
{{- end }}
{{- end -}}

{{/*
MAIR-805: TOTP_ENCRYPTION_KEY (base64 of 32 bytes) seals the second-factor
secrets of the users in core-api (AES-256-GCM), and core-api alone reads it,
whatever the instance is called in a values file it is the one named core-api.
`optional`: an instance whose secrets.yaml was sealed before MAIR-805 keeps
starting, and core-api then answers 503 on the second-factor routes instead of
crash-looping. scripts/seal-secrets.sh generates it once per instance and
never replaces it: a new key makes every enrolled secret unreadable.
*/}}
{{- define "apis.totpKeyEnv" -}}
{{- if or (eq .name "core-api") (include "apis.authShared" .) }}
- name: TOTP_ENCRYPTION_KEY
  valueFrom:
    secretKeyRef:
      name: {{ include "apis.appSecretName" .root }}
      key: TOTP_ENCRYPTION_KEY
      optional: true
{{- end }}
{{- end -}}

{{/*
MAIR-810: the WebAuthn relying party of core-api (passkeys). The `rpId` is the
instance domain and the origins are the two fronts that touch passkeys: the
login front signs in with them, the settings front registers them (an origin
must be on the `rpId` domain, and a passkey is only usable with the `rpId` it
was created for, so changing global.domain strands every registered passkey).
Rendered for core-api only, whenever global.domain is set; without it core-api
answers 503 on the passkey routes and the administrator cannot allow them.
`instances.core-api.env` still wins when it names the same variables.
*/}}
{{- define "apis.webauthnEnv" -}}
{{- $domain := ((.root.Values.global).domain) | default "" }}
{{- if and (or (eq .name "core-api") (include "apis.authShared" .)) $domain }}
{{- $origins := list }}
{{- range ((((.root.Values.global).auth).webauthnOriginHosts) | default (list "login" "settings")) }}
{{- $origins = append $origins (printf "https://%s.%s" . $domain) }}
{{- end }}
- name: WEBAUTHN_RP_ID
  value: {{ $domain | quote }}
- name: WEBAUTHN_RP_ORIGIN
  value: {{ join "," $origins | quote }}
{{- end }}
{{- end -}}


{{/*
Instances whose per-instance secret keys (Postgres role password,
Redis ACL password) may still be missing from the sealed Secrets, i.e. the
services added since the instance was last sealed (global.unsealedInstances).
Their secretKeyRefs are optional, so a missing key does not block the sync of
the whole instance: the pod only fails to connect until scripts/seal-secrets.sh
runs again. Prints "true" or nothing. Takes { root, name }.
*/}}
{{- define "apis.unsealed" -}}
{{- if has .name (((.root.Values.global).unsealedInstances) | default list) }}true{{ end -}}
{{- end -}}

{{/*
The instances sharing the authentication material of the merged
platform (global.auth.sharedInstances: auth-api and mairie360-api). Prints
"true" or nothing. Takes { root, name }.
*/}}
{{- define "apis.authShared" -}}
{{- if has .name ((((.root.Values.global).auth).sharedInstances) | default list) }}true{{ end -}}
{{- end -}}

{{/*
MAIR-680: the instances that get JWT_PRIVATE_KEY once
global.jwt.signing.enabled (global.jwt.signing.instances, default core-api).
While the old fronts run, core-api and auth-api sign with the same key; after
the cut-over auth-api alone. Returns a YAML list. Takes the root context.
*/}}
{{- define "apis.signingInstances" -}}
{{- ((((.Values.global).jwt).signing).instances) | default (list "core-api") | toYaml -}}
{{- end -}}

{{/*
One Redis key prefix for the shared instances. auth-api and
mairie360-api hand each other tokens (invitation, forgotten password, e-mail
change) through prefixed keys, while API_lib takes the prefix from the
username of REDIS_URL, i.e. each instance's own account: REDIS_KEY_PREFIX
(read first by API_lib) makes it the same. The Redis ACL of those accounts
follows (charts/redis, redis.keyPrefix).
*/}}
{{- define "apis.redisKeyPrefixEnv" -}}
{{- $prefix := (((.root.Values.global).auth).redisKeyPrefix) | default "" }}
{{- if and $prefix (include "apis.authShared" .) }}
- name: REDIS_KEY_PREFIX
  value: {{ $prefix | quote }}
{{- end }}
{{- end -}}

{{/*
The internal routes of the authentication API (/internal/v1:
password hashing and check, invitations). Every shared instance gets the
service token both sides hold (INTERNAL_API_TOKEN of the app Secret, generated
once by scripts/seal-secrets.sh), and the ones that call it get AUTH_API_URL.
The key is optional: auth-api answers 503 on /internal without it, and
mairie360-api refuses to start, until the next seal. Those routes are never
exposed: no Ingress reaches an API.
*/}}
{{- define "apis.internalAuthEnv" -}}
{{- if include "apis.authShared" . }}
{{- $auth := (((.root.Values.global).auth).authApi) | default "auth-api" }}
- name: INTERNAL_API_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ include "apis.appSecretName" .root }}
      key: INTERNAL_API_TOKEN
      optional: true
{{- if ne .name $auth }}
{{- $authCfg := index ((((.root.Values.global).apis).instances) | default dict) $auth | default dict }}
- name: AUTH_API_URL
  value: {{ printf "http://%s-%s:%d" .root.Release.Name $auth (int ($authCfg.port | default 3000)) | quote }}
{{- end }}
{{- end }}
{{- end -}}
