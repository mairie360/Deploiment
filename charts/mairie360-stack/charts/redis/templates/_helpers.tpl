{{- define "redis.name" -}}
{{- .Chart.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "redis.fullname" -}}
{{- printf "%s-%s" .Release.Name .Chart.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "redis.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{ include "redis.selectorLabels" . }}
app.kubernetes.io/component: cache
app.kubernetes.io/part-of: mairie360
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{/* Sélecteur immuable (inchangé). */}}
{{- define "redis.selectorLabels" -}}
app: {{ include "redis.name" . }}
{{- end -}}

{{- define "redis.podLabels" -}}
{{ include "redis.selectorLabels" . }}
app.kubernetes.io/name: {{ include "redis.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/component: cache
app.kubernetes.io/part-of: mairie360
{{- end -}}

{{/*
Redis ACL roles: one account per API and per BFF, derived from
global.apis.instances and global.bffs.instances — the same single source as
the Services/URLs of those charts, so the ACL accounts never drift from the
real list of instances. Returns a sorted YAML list.
*/}}
{{- define "redis.roles" -}}
{{- $g := .Values.global | default dict -}}
{{- $apis := include "mairie360.declared" ((($g.apis | default dict).instances) | default dict) | fromJson -}}
{{- $bffs := include "mairie360.declared" ((($g.bffs | default dict).instances) | default dict) | fromJson -}}
{{- $roles := keys $apis -}}
{{- /* A BFF declared with `redis: false` (the single BFF) gets no account. */ -}}
{{- range $name, $cfg := $bffs -}}
{{- if ne (toString (get ($cfg | default dict) "redis")) "false" -}}
{{- $roles = append $roles $name -}}
{{- end -}}
{{- end -}}
{{- /* MAIR-498: the compliance service's account, only once it is enabled
     (its password key must be sealed first). */ -}}
{{- if (($g.compliance | default dict).enabled) -}}
{{- $roles = append $roles "compliance-api" -}}
{{- end -}}
{{- $roles | uniq | sortAlpha | toYaml -}}
{{- end -}}

{{/*
BFF accounts (MAIR-531): no BFF reads Redis yet (MAIR-499 will), so their
passwords are optional. A Secret sealed before them leaves Redis and the BFFs
starting; the account is then written `off` until the next seal-secrets.sh.
*/}}
{{- define "redis.optionalRoles" -}}
{{- $g := .Values.global | default dict -}}
{{- $bffs := include "mairie360.declared" ((($g.bffs | default dict).instances) | default dict) | fromJson -}}
{{- /* The instances added since the instance was last sealed
     (global.unsealedInstances) too: their account is `off` until then. */ -}}
{{- concat (keys $bffs) ($g.unsealedInstances | default list) | uniq | sortAlpha | toYaml -}}
{{- end -}}

{{/*
Key prefix of a role's account: global.auth.redisKeyPrefix for the
instances of global.auth.sharedInstances (auth-api and mairie360-api hand each
other tokens through prefixed keys, and the APIs chart gives them that
REDIS_KEY_PREFIX), the role name otherwise (API_lib's default prefix).
*/}}
{{- define "redis.keyPrefix" -}}
{{- $auth := ((.root.Values.global | default dict).auth | default dict) -}}
{{- if and $auth.redisKeyPrefix (has .role ($auth.sharedInstances | default list)) -}}
{{- $auth.redisKeyPrefix -}}
{{- else -}}
{{- .role -}}
{{- end -}}
{{- end -}}

{{/* Nom de la variable d'env portant le mot de passe ACL d'un rôle. */}}
{{- define "redis.roleEnvVar" -}}
{{- printf "%s_REDIS_PASSWORD" (. | upper | replace "-" "_") -}}
{{- end -}}

{{/* Clé, dans le Secret <release>-redis, du mot de passe ACL d'un rôle. */}}
{{- define "redis.rolePasswordKey" -}}
{{- printf "%s-password" . -}}
{{- end -}}
