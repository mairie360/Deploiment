{{- define "fronts.name" -}}
{{- default .Chart.Name .Values.nameOverride | lower | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "fronts.fullname" -}}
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

{{- define "fronts.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{ include "fronts.selectorLabels" . }}
app.kubernetes.io/part-of: mairie360
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Sélecteur commun (inchangé par rapport à la v0.1 : immuable sur un
Deployment existant). Le label `app: <nom>` est ajouté par instance.
*/}}
{{- define "fronts.selectorLabels" -}}
app.kubernetes.io/name: {{ include "fronts.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/component: frontend
{{- end }}

{{/*
Variables injectées dans TOUS les fronts :
 - COOKIE_DOMAIN (MAIR-747), `.<global.domain>`: no longer the scope of the session
   cookies, which are host-only since MAIR-1287 (`__Host-accessToken`,
   `__Secure-refreshToken`; Login hands the session to the single front with a
   one-time code). It scopes the display preferences shared by the fronts and lets
   them expire the former shared session cookies. Derived here so that no front can
   miss it: the instance values must not declare it,
 - INSTANCE_TIMEZONE (MAIR-1507), from global.timezone: same rule, never in an `env` list,
 - l'URL publique de chaque front (pour les liens inter-modules),
 - l'URL interne de chaque BFF (les fronts appellent les BFFs dans le cluster).
*/}}
{{- define "fronts.commonEnv" -}}
{{- $domain := .Values.global.domain }}
- name: HOSTNAME
  value: "0.0.0.0"
- name: COOKIE_DOMAIN
  value: {{ printf ".%s" $domain | quote }}
- name: INSTANCE_TIMEZONE
  value: {{ .Values.global.timezone | quote }}
{{- with .Values.commonEnv }}
{{ toYaml . }}
{{- end }}
{{- range $frontName, $frontConfig := .Values.instances }}
{{- if $frontConfig.enabled }}
- name: {{ $frontName | upper | replace "-" "_" }}_URL
  value: {{ printf "https://%s.%s/" (include "fronts.host" (dict "name" $frontName "config" $frontConfig)) $domain | quote }}
{{- end }}
{{- end }}
- name: ADMINISTRATION_FRONT_URL
  value: {{ printf "https://admin.%s/" $domain | quote }}
{{- $g := .Values.global | default dict }}
{{- /* MAIR-1109 (lib-components 2.3): the shared Header shows « Mairie de » + the commune.
       Its name is the mairie's of global.legal (the fronts drop a leading « Mairie de »);
       not injected while empty, so a front hides the block instead of a sample name. */}}
{{- with ((($g.legal | default dict).mairie | default dict).name | default "" | trim) }}
- name: COMMUNE_NAME
  value: {{ . | quote }}
{{- end }}
{{- /* The fronts verify the session cookie's signature before trusting it (the guard of the
       single front answers 503 without a usable key, and reads the shell's role from the
       verified claims only): same public key as the APIs and BFFs, never a private one. */}}
{{- with ((($g.jwt | default dict).publicKey) | default "" | trim) }}
- name: JWT_PUBLIC_KEY
  value: {{ . | quote }}
{{- end }}
{{- $bffs := include "mairie360.declared" (((($g.bffs) | default dict).instances) | default dict) | fromJson }}
{{- range $bffName, $bffConfig := $bffs }}
- name: {{ $bffName | upper | replace "-" "_" }}_URL
  value: {{ printf "http://%s-%s:%d" $.Release.Name ($bffName | lower) (int ($bffConfig.port | default 4000)) | quote }}
{{- end }}
{{- end -}}


{{/*
TRUST_INGRESS_IP_HEADERS (MAIR-414): the fronts in
trustIngressIpHeadersInstances relay X-Forwarded-For / X-Real-IP to BFF_user,
whose per-IP rate limit (TRUST_PROXY, MAIR-226) would otherwise see the front
pod's address for every user. Same condition as TRUST_PROXY on the BFFs
(global.trustedProxyCIDRs), plus the NetworkPolicies: the header is only
trustworthy when the ingress controller, which overwrites it, is the only way
into the front pod. An instance `env` entry of the same name wins.
Takes { root, name, config }.
*/}}
{{- define "fronts.trustIngressIpHeaders" -}}
{{- $g := .root.Values.global | default dict -}}
{{- $overridden := false -}}
{{- range (.config.env | default list) -}}
{{- if eq .name "TRUST_INGRESS_IP_HEADERS" }}{{ $overridden = true }}{{ end -}}
{{- end -}}
{{- if and (has .name (.root.Values.trustIngressIpHeadersInstances | default list)) ($g.trustedProxyCIDRs | default list) (($g.networkPolicy | default dict).enabled) (not $overridden) -}}
- name: TRUST_INGRESS_IP_HEADERS
  value: "true"
{{- end -}}
{{- end -}}

{{/*
LEGAL_CONFIG (MAIR-292): global.legal as JSON, for the fronts of
legalConfigInstances (the login front, which serves /mentions-legales and
/confidentialite). Read at request time, so one image serves every mairie.
Takes { root, name }.
*/}}
{{- define "fronts.legalConfig" -}}
{{- if has .name (.root.Values.legalConfigInstances | default list) -}}
{{- $g := .root.Values.global | default dict -}}
- name: LEGAL_CONFIG
  value: {{ ($g.legal | default dict) | toJson | quote }}
{{- end -}}
{{- end -}}

{{/*
APP_VERSION (MAIR-844): the instance's image tag, shown as the version in the
footer of the fronts' shell (Messages V2 and Login read it, the other fronts get
it ahead of their V2 shell). Read at request time. An explicit value wins: a
`commonEnv` or instance `env` entry of the same name is kept and this one is
not rendered (no duplicate name in the container env). The commune name of the
shell is COMMUNE_NAME, from global.legal.mairie.name (fronts.commonEnv, MAIR-1109).
Takes { root, config }.
*/}}
{{- define "fronts.appVersion" -}}
{{- $names := list -}}
{{- range (.root.Values.commonEnv | default list) }}{{ $names = append $names .name }}{{ end -}}
{{- range (.config.env | default list) }}{{ $names = append $names .name }}{{ end -}}
{{- $version := ((.config.image | default dict).tag | default "") | toString -}}
{{- if and $version (not (has "APP_VERSION" $names)) }}
- name: APP_VERSION
  value: {{ $version | quote }}
{{- end }}
{{- end -}}


{{/*
Public host label of a front: `instances.<name>.host` when set (the
single front of the merged platform is `app`), otherwise the instance name
without "-front". Same rule as mairie360.frontHost in the umbrella chart (the
Ingress hosts): change both together. Takes { name, config }.
*/}}
{{- define "fronts.host" -}}
{{- (.config | default dict).host | default (.name | lower | replace "-front" "") -}}
{{- end -}}

{{/*
AUTH_API_URL: the login front signs in against the
authentication API directly, without a BFF. Given to the fronts of
authApiInstances only, built from global.apis.instances.auth-api (port) like
the other in-cluster URLs; not rendered while that API is not declared there.
An instance `env` entry of the same name wins. Takes { root, name, config }.
*/}}
{{- define "fronts.authApiUrl" -}}
{{- $g := .root.Values.global | default dict -}}
{{- $apis := include "mairie360.declared" ((($g.apis | default dict).instances) | default dict) | fromJson -}}
{{- $auth := index $apis "auth-api" | default dict -}}
{{- $overridden := false -}}
{{- range (.config.env | default list) -}}
{{- if eq .name "AUTH_API_URL" }}{{ $overridden = true }}{{ end -}}
{{- end -}}
{{- if and (hasKey $apis "auth-api") (has .name (.root.Values.authApiInstances | default list)) (not $overridden) -}}
- name: AUTH_API_URL
  value: {{ printf "http://%s-auth-api:%d" .root.Release.Name (int ($auth.port | default 3000)) | quote }}
{{- end -}}
{{- end -}}
