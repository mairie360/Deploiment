{{/*
Nom du chart.
*/}}
{{- define "mairie360.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Nom complet : <release>-<chart>, ou <release> si le release contient déjà le nom.
*/}}
{{- define "mairie360.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{- define "mairie360.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "mairie360.labels" -}}
helm.sh/chart: {{ include "mairie360.chart" . }}
{{ include "mairie360.selectorLabels" . }}
app.kubernetes.io/part-of: mairie360
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{- define "mairie360.selectorLabels" -}}
app.kubernetes.io/name: {{ include "mairie360.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Name of the shared application Secret (SMTP_PASSWORD, S3_*).
*/}}
{{- define "mairie360.appSecretName" -}}
{{- default (printf "%s-app-secrets" .Release.Name) .Values.global.secrets.appSecretName -}}
{{- end }}

{{/*
Ingress controller of the instance (MAIR-260): "nginx" or "traefik", from
global.ingressController. Anything else fails the render rather than
producing an Ingress no controller serves.
*/}}
{{- define "mairie360.ingressController" -}}
{{- $c := .Values.global.ingressController | default "nginx" -}}
{{- if not (has $c (list "nginx" "traefik")) -}}
{{- fail (printf "global.ingressController must be \"nginx\" or \"traefik\", got %q" $c) -}}
{{- end -}}
{{- $c -}}
{{- end }}

{{/* IngressClass of the chart's Ingresses: ingress.className, else the controller. */}}
{{- define "mairie360.ingressClassName" -}}
{{- .Values.ingress.className | default (include "mairie360.ingressController" .) -}}
{{- end }}

{{/*
Namespace of the ingress controller (NetworkPolicies): global.ingressNamespace,
else the namespace the platform AppSet installs the controller into.
Same rule in charts/Fronts/templates/network-policy.yaml.
*/}}
{{- define "mairie360.ingressNamespace" -}}
{{- .Values.global.ingressNamespace | default (ternary "traefik" "ingress-nginx" (eq (include "mairie360.ingressController" .) "traefik")) -}}
{{- end }}

{{/* Name of the Traefik Middleware carrying the request body limit. */}}
{{/*
Name of the Traefik rateLimit Middleware of the WebSocket Ingress
(ingress.websocket.rateLimit, templates/traefik-middlewares.yaml).
*/}}
{{- define "mairie360.websocketRateLimitMiddleware" -}}
{{- printf "%s-websocket-rate" (include "mairie360.fullname" .) | trunc 63 | trimSuffix "-" -}}
{{- end }}

{{- define "mairie360.ingressBodySizeMiddleware" -}}
{{- printf "%s-body-size" (include "mairie360.fullname" .) | trunc 63 | trimSuffix "-" -}}
{{- end }}

{{/*
Annotations of an Ingress of the chart, as YAML. Translates the
controller-agnostic ingress.* values into the controller's own annotations,
then adds ingress.annotations (which win on a key conflict).
- both: cert-manager.io/cluster-issuer, and
  acme.cert-manager.io/http01-ingress-ingressclassname so that the HTTP-01
  solver Ingress uses this instance's class whatever the ClusterIssuer says
  (bootstrap/cluster-addons/cluster-issuers.yaml is shared by every instance);
- nginx: forced HTTPS redirect and proxy-body-size;
- traefik: routers on the websecure entrypoint only (the web entrypoint
  redirects to HTTPS, bootstrap/addons/traefik/values.yaml) and the body-size
  Middleware (templates/traefik-middlewares.yaml).
*/}}
{{- define "mairie360.ingressAnnotations" -}}
{{- $controller := include "mairie360.ingressController" . -}}
{{- $annotations := dict -}}
{{- with .Values.ingress.clusterIssuer }}
{{- $_ := set $annotations "cert-manager.io/cluster-issuer" . -}}
{{- $_ := set $annotations "acme.cert-manager.io/http01-ingress-ingressclassname" (include "mairie360.ingressClassName" $) -}}
{{- end }}
{{- $maxBody := int (.Values.ingress.maxBodySizeMiB | default 0) -}}
{{- if eq $controller "traefik" }}
{{- $_ := set $annotations "traefik.ingress.kubernetes.io/router.entrypoints" "websecure" -}}
{{- $_ := set $annotations "traefik.ingress.kubernetes.io/router.tls" "true" -}}
{{- if gt $maxBody 0 }}
{{- $_ := set $annotations "traefik.ingress.kubernetes.io/router.middlewares" (printf "%s-%s@kubernetescrd" .Release.Namespace (include "mairie360.ingressBodySizeMiddleware" .)) -}}
{{- end }}
{{- else }}
{{- $_ := set $annotations "nginx.ingress.kubernetes.io/ssl-redirect" "true" -}}
{{- $_ := set $annotations "nginx.ingress.kubernetes.io/force-ssl-redirect" "true" -}}
{{- if gt $maxBody 0 }}
{{- $_ := set $annotations "nginx.ingress.kubernetes.io/proxy-body-size" (printf "%dm" $maxBody) -}}
{{- end }}
{{- end }}
{{- $annotations = merge (deepCopy (.Values.ingress.annotations | default dict)) $annotations -}}
{{- toYaml $annotations -}}
{{- end }}

{{/*
Annotations of the WebSocket Ingress (templates/websocket-ingress.yaml), as
YAML. Unlike mairie360.ingressAnnotations:
- no cert-manager annotation: the fronts Ingress owns the certificate of
  these hosts, this Ingress only reuses its TLS Secret;
- traefik: no body-size Middleware (its `buffering` also buffers responses,
  which an upgraded connection cannot go through), and an explicit
  router.priority: by default Traefik ranks routers by rule length, and the
  fronts router's `PathPrefix(`/`)` rule is longer than `Path(`/ws`)`. A
  DNS name is at most 253 characters, so no fronts rule reaches 1000;
- nginx: long proxy timeouts and no buffering, no body limit (a handshake
  has no body);
- ingress.websocket.annotations are added last (they win), ingress.annotations
  are not.
*/}}
{{- define "mairie360.websocketIngressAnnotations" -}}
{{- $ws := .Values.ingress.websocket | default dict -}}
{{- $timeout := toString (int ($ws.timeoutSeconds | default 3600)) -}}
{{- $rate := $ws.rateLimit | default dict -}}
{{- $perMinute := int ($rate.perMinute | default 0) -}}
{{- $annotations := dict -}}
{{- if eq (include "mairie360.ingressController" .) "traefik" }}
{{- $_ := set $annotations "traefik.ingress.kubernetes.io/router.entrypoints" "websecure" -}}
{{- $_ := set $annotations "traefik.ingress.kubernetes.io/router.tls" "true" -}}
{{- $_ := set $annotations "traefik.ingress.kubernetes.io/router.priority" "1000" -}}
{{- if gt $perMinute 0 }}
{{- $_ := set $annotations "traefik.ingress.kubernetes.io/router.middlewares" (printf "%s-%s@kubernetescrd" .Release.Namespace (include "mairie360.websocketRateLimitMiddleware" .)) -}}
{{- end }}
{{- else }}
{{- if gt $perMinute 0 }}
{{- $_ := set $annotations "nginx.ingress.kubernetes.io/limit-rpm" (toString $perMinute) -}}
{{- $_ := set $annotations "nginx.ingress.kubernetes.io/limit-burst-multiplier" (toString (int ($rate.burst | default 1))) -}}
{{- end }}
{{- $_ := set $annotations "nginx.ingress.kubernetes.io/ssl-redirect" "true" -}}
{{- $_ := set $annotations "nginx.ingress.kubernetes.io/force-ssl-redirect" "true" -}}
{{- $_ := set $annotations "nginx.ingress.kubernetes.io/proxy-read-timeout" $timeout -}}
{{- $_ := set $annotations "nginx.ingress.kubernetes.io/proxy-send-timeout" $timeout -}}
{{- $_ := set $annotations "nginx.ingress.kubernetes.io/proxy-buffering" "off" -}}
{{- $_ := set $annotations "nginx.ingress.kubernetes.io/proxy-request-buffering" "off" -}}
{{- end }}
{{- $annotations = merge (deepCopy ($ws.annotations | default dict)) $annotations -}}
{{- toYaml $annotations -}}
{{- end }}

{{/*
Public host label of a front: `Fronts.instances.<name>.host` when
set (the single front of the merged platform is `app`), otherwise the instance
name without "-front" (login-front -> login). Takes { name, config }. Same
rule as fronts.host in the Fronts subchart: change both together.
*/}}
{{/*
The entries of global.apis.instances / global.bffs.instances (a map) that are
declared, as JSON. An instance values file retires a service the chart
declares by default with `<name>: { enabled: false }`: a `null` does not work
there, Helm puts the chart's default back into the globals of the subcharts.
`{}` stays a declared entry (default port). Read it back with `fromJson`.
*/}}
{{- define "mairie360.declared" -}}
{{- $out := dict -}}
{{- range $name, $cfg := . -}}
{{- if and (not (kindIs "invalid" $cfg)) (ne (toString (get ($cfg | default dict) "enabled")) "false") -}}
{{- $_ := set $out $name ($cfg | default dict) -}}
{{- end -}}
{{- end -}}
{{- toJson $out -}}
{{- end }}

{{- define "mairie360.frontHost" -}}
{{- (.config | default dict).host | default (.name | lower | replace "-front" "") -}}
{{- end }}

{{/*
Egress rule of a CiliumNetworkPolicy opening names (toFQDNs): the pods' DNS
goes through Cilium's DNS proxy, which learns the addresses of the names
allowed. Any name may be resolved. Shared with the subcharts (named
templates are global to a release).
*/}}
{{- define "mairie360.egressDnsRule" -}}
- toEndpoints:
    - matchLabels:
        k8s:io.kubernetes.pod.namespace: kube-system
        k8s-app: kube-dns
  toPorts:
    - ports:
        - port: "53"
          protocol: ANY
      rules:
        dns:
          - matchPattern: "*"
{{- end -}}

{{/*
TLS to Postgres (global.database.tls). The database chart issues the server
certificate (<release>-database-tls, internal CA of the namespace); every
client mounts only its ca.crt and verifies the server name (verify-full).
Shared with the subcharts: call them with the subchart's context.
*/}}
{{- define "mairie360.dbTls" -}}
{{- if (((.Values.global).database).tls).enabled }}true{{ end -}}
{{- end -}}

{{- define "mairie360.dbTlsSecret" -}}
{{- printf "%s-database-tls" .Release.Name -}}
{{- end -}}

{{- define "mairie360.dbTlsCaPath" -}}
/etc/mairie360/database-ca/ca.crt
{{- end -}}

{{/* libpq and sqlx read both variables. */}}
{{- define "mairie360.dbTlsEnv" -}}
{{- if include "mairie360.dbTls" . }}
- name: PGSSLMODE
  value: verify-full
- name: PGSSLROOTCERT
  value: {{ include "mairie360.dbTlsCaPath" . | quote }}
{{- end }}
{{- end -}}

{{/* JDBC / lib/pq URL parameters, empty without TLS. */}}
{{- define "mairie360.dbTlsUrlParams" -}}
{{- if include "mairie360.dbTls" . -}}
sslmode=verify-full&sslrootcert={{ include "mairie360.dbTlsCaPath" . }}
{{- end -}}
{{- end -}}

{{/* The CA only: the server key of the same Secret never reaches a client. */}}
{{- define "mairie360.dbTlsVolume" -}}
{{- if include "mairie360.dbTls" . }}
- name: database-ca
  secret:
    secretName: {{ include "mairie360.dbTlsSecret" . }}
    items:
      - { key: ca.crt, path: ca.crt }
{{- end }}
{{- end -}}

{{- define "mairie360.dbTlsVolumeMount" -}}
{{- if include "mairie360.dbTls" . }}
- name: database-ca
  mountPath: /etc/mairie360/database-ca
  readOnly: true
{{- end }}
{{- end -}}

{{/*
Maintenance roles (global.database.maintenanceRoles): the Postgres exporter
and the retention CronJob log in as metrics_exporter / retention_job instead
of the superuser. Needs a Database release that creates them and their
passwords sealed (scripts/seal-secrets.sh).
*/}}
{{- define "mairie360.maintenanceRoles" -}}
{{- if ((.Values.global).database).maintenanceRoles }}true{{ end -}}
{{- end -}}

{{/*
FEATURE_FLAGS (MAIR-1460, epic MAIR-1457) of every API, BFF and front, from
global.features: `*` with `all: true` (dev, staging), else the comma-separated
names of `enabled` (prod: the flags whose tickets all passed the acceptance,
scripts/recette.py), empty when nothing is configured, which turns every flag
off (API_lib, bffs_lib and the fronts read it once at startup). The values are
checked once by templates/feature-flags.yaml. Takes the root context of any chart.
*/}}
{{- define "mairie360.featureFlags" -}}
{{- $f := ((.Values.global | default dict).features | default dict) -}}
{{- if $f.all -}}*{{- else -}}{{ $f.enabled | default list | uniq | sortAlpha | join "," }}{{- end -}}
{{- end -}}

{{- /* The env list of an API, BFF or front instance, rendered through tpl with the subchart's
   own context (MAIR-1460). FEATURE_FLAGS comes from global.features only: an entry that renders
   to that name would add a second value the prod gate never checked, so it fails the render.
   dict "root" $ "env" <list> "where" "<Chart>.instances.<name>.env" */ -}}
{{- define "mairie360.instanceEnv" -}}
{{- $rendered := tpl (toYaml .env) .root -}}
{{- range ($rendered | fromYamlArray) -}}
{{- if and (kindIs "map" .) (eq (toString (.name | default "")) "FEATURE_FLAGS") -}}
{{- fail (printf "%s sets FEATURE_FLAGS: it is rendered from global.features only" $.where) -}}
{{- end -}}
{{- end -}}
{{- $rendered -}}
{{- end -}}

{{- define "mairie360.featureFlagsEnv" -}}
- name: FEATURE_FLAGS
  value: {{ include "mairie360.featureFlags" . | quote }}
{{- end -}}
