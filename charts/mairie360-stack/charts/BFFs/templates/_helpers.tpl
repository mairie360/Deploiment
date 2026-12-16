{{- define "bffs.name" -}}
{{- default .Chart.Name .Values.nameOverride | lower | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "bffs.fullname" -}}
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

{{- define "bffs.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/component: bff
app.kubernetes.io/part-of: mairie360
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/* Sélecteur immuable d'une instance (inchangé par rapport à la v0.1). */}}
{{- define "bffs.instanceSelectorLabels" -}}
app: {{ .name }}
{{- end }}

{{- define "bffs.instancePodLabels" -}}
{{ include "bffs.instanceSelectorLabels" . }}
app.kubernetes.io/name: {{ .name }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: bff
app.kubernetes.io/part-of: mairie360
component: bff
{{- end }}

{{- define "bffs.appSecretName" -}}
{{- $g := .Values.global | default dict -}}
{{- $s := $g.secrets | default dict -}}
{{- $s.appSecretName | default (printf "%s-app-secrets" .Release.Name) -}}
{{- end }}

{{/*
Variables injected into EVERY BFF.
The API and BFF URLs derive from global.apis.instances and
global.bffs.instances: one source of truth for the ports, and the release
name is right whatever the environment.
Takes a { root, name } context (name = the current instance, e.g. "user-bff").
*/}}
{{- define "bffs.commonEnv" -}}
- name: HOST
  value: "0.0.0.0"
- name: HOSTNAME
  value: "0.0.0.0"
{{- /*
MAIR-414: no DB_* (no BFF has a database, and the database NetworkPolicy
refuses them anyway). MAIR-680: no JWT_SECRET either, the BFFs only verify
the EdDSA session tokens core-api signs.
*/}}
{{- /*
MAIR-680 (audit A1): every BFF verifies the EdDSA session tokens core-api
signs with the public key(s) of global.jwt.publicKey (bffs-lib
`requireSession`). A BFF never gets JWT_PRIVATE_KEY: it cannot sign.
*/}}
{{- with ((($.root.Values.global).jwt).publicKey | default "" | trim) }}
- name: JWT_PUBLIC_KEY
  value: {{ . | quote }}
{{- end }}
{{- /*
MAIR-531: each BFF gets its own Redis ACL account (charts/redis, prefix
`<bff>:*`), wired ahead of the bffs-lib Redis client (MAIR-499); no BFF reads
it yet. Same shape as the APIs: REDIS_URL is expanded from the variables above
it, so the password (hex, URL-safe) never appears in the manifest. The key is
optional, so a Secret sealed before these accounts does not block the BFFs:
REDIS_PASSWORD is then unset and REDIS_URL keeps the literal `$(REDIS_PASSWORD)`
until the next scripts/seal-secrets.sh.
*/}}
{{- /* A BFF declared with `redis: false` in global.bffs.instances
       (the single BFF, which reads no Redis) gets neither these variables nor an
       ACL account (charts/redis, redis.roles). */}}
{{- $bffGlobal := index (((($.root.Values.global | default dict).bffs | default dict).instances) | default dict) $.name | default dict }}
{{- if ne (toString (get $bffGlobal "redis")) "false" }}
- name: REDIS_HOST
  value: {{ printf "%s-redis" $.root.Release.Name | quote }}
- name: REDIS_PORT
  value: "6379"
- name: REDIS_USERNAME
  value: {{ $.name | quote }}
- name: REDIS_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ printf "%s-redis" $.root.Release.Name }}
      key: {{ printf "%s-password" $.name }}
      optional: true
- name: REDIS_URL
  value: {{ printf "redis://$(REDIS_USERNAME):$(REDIS_PASSWORD)@%s-redis:6379" $.root.Release.Name | quote }}
{{- end }}
{{- /*
TRUST_PROXY (MAIR-226): Express `trust proxy` = loopback + the in-cluster
pod CIDR(s), so req.ip is the client address carried by X-Forwarded-For
through ingress-nginx and the fronts, never one chosen from outside.
Skipped when global.trustedProxyCIDRs is empty or when the instance sets
TRUST_PROXY itself in its `env` (no duplicate env entry).
*/}}
{{- $trusted := ((($.root.Values.global | default dict).trustedProxyCIDRs) | default list) }}
{{- $instance := (index ($.root.Values.instances | default dict) $.name) | default dict }}
{{- $overridden := false }}
{{- range ($instance.env | default list) }}
{{- if eq .name "TRUST_PROXY" }}{{ $overridden = true }}{{ end }}
{{- end }}
{{- if and $trusted (not $overridden) }}
- name: TRUST_PROXY
  value: {{ prepend $trusted "loopback" | join ", " | quote }}
{{- end }}
{{- /*
commonEnv holds the Node.js variables (NODE_ENV, NODE_OPTIONS): an instance
declared `runtime: rust` (the single BFF) gets none of them.
*/}}
{{- if ne ($instance.runtime | default "node") "rust" }}
{{- with $.root.Values.commonEnv }}
{{ toYaml . }}
{{- end }}
{{- end }}
{{- $g := $.root.Values.global | default dict }}
{{- /* MAIR-825: BFF_Dashboard shows the commune of the mairie (`communeName` of
       /dashboard/bootstrap) from MAIRIE_NAME. Same source as the fronts' COMMUNE_NAME
       (MAIR-1109): global.legal.mairie.name, trimmed, not injected while empty, so the
       BFF answers `communeName: null`. The API URLs below already give it
       MESSAGE_API_URL and ELEARNING_API_URL. */}}
{{- with ((($g.legal | default dict).mairie | default dict).name | default "" | trim) }}
- name: MAIRIE_NAME
  value: {{ . | quote }}
{{- end }}
{{- /*
MAIR-1166: the links of the messages open the pages of the Projects and Calendar fronts
(`<PROJECT_FRONT_URL>/?project=&task=`, `<CALENDAR_FRONT_URL>/?date=&event=`). Their public URLs
follow the Ingress hosts (`project.<domain>`, `calendar.<domain>`, same as fronts.commonEnv);
only message-bff reads them (MAIR-414: a BFF gets what it reads).
*/}}
{{- if and (eq $.name "message-bff") $g.domain }}
- name: PROJECT_FRONT_URL
  value: {{ printf "https://project.%s/" $g.domain | quote }}
- name: CALENDAR_FRONT_URL
  value: {{ printf "https://calendar.%s/" $g.domain | quote }}
{{- end }}
{{- /*
`instances.<name>.apiUrls` maps a variable name to an entry of
global.apis.instances, for a BFF that reads the URL of an API under another
name: the single BFF still reads CORE_API_URL, PROJECT_API_URL… and they all
point at mairie360-api. A mapped name replaces the generated one.
*/}}
{{- $apis := include "mairie360.declared" (((($g.apis) | default dict).instances) | default dict) | fromJson }}
{{- $apiUrls := $instance.apiUrls | default dict }}
{{- range $apiName, $apiConfig := $apis }}
{{- $var := printf "%s_URL" ($apiName | upper | replace "-" "_") }}
{{- if not (hasKey $apiUrls $var) }}
- name: {{ $var }}
  value: {{ printf "http://%s-%s:%d" $.root.Release.Name ($apiName | lower) (int ($apiConfig.port | default 3000)) | quote }}
{{- end }}
{{- end }}
{{- range $var, $apiName := $apiUrls }}
{{- if not (hasKey $apis $apiName) }}
{{- fail (printf "BFFs.instances.%s.apiUrls.%s names %s, which is not in global.apis.instances" $.name $var $apiName) }}
{{- end }}
{{- $apiConfig := index $apis $apiName | default dict }}
- name: {{ $var }}
  value: {{ printf "http://%s-%s:%d" $.root.Release.Name ($apiName | lower) (int ($apiConfig.port | default 3000)) | quote }}
{{- end }}
{{- $bffs := include "mairie360.declared" (((($g.bffs) | default dict).instances) | default dict) | fromJson }}
{{- range $bffName, $bffConfig := $bffs }}
- name: {{ $bffName | upper | replace "-" "_" }}_URL
  value: {{ printf "http://%s-%s:%d" $.root.Release.Name ($bffName | lower) (int ($bffConfig.port | default 4000)) | quote }}
{{- end }}
{{- end -}}
