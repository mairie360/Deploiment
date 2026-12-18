{{/*
Collector configuration. The Cockpit token is read from the env
(${env:COCKPIT_TOKEN}), never written into the ConfigMap.
*/}}
{{- define "observability.config" -}}
{{- $metricsEndpoint := required "observability.cockpit.metricsEndpoint is required when global.observability.enabled=true" .Values.cockpit.metricsEndpoint -}}
{{- $tracesEndpoint := required "observability.cockpit.tracesEndpoint is required when global.observability.enabled=true" .Values.cockpit.tracesEndpoint -}}
extensions:
  health_check:
    endpoint: "0.0.0.0:13133"
  {{- if include "observability.logsCollection" . }}
  # Reading positions of the file receivers, kept on the node (MAIR-1362): a
  # restarted collector goes on where it stopped, it neither loses nor repeats lines.
  file_storage/logs:
    directory: {{ .Values.logs.storage.mountPath | quote }}
    create_directory: false
    fsync: true
  {{- end }}

receivers:
  otlp:
    protocols:
      grpc:
        endpoint: "0.0.0.0:4317"
      http:
        endpoint: "0.0.0.0:4318"
  {{- if include "observability.logsCollection" . }}
  # stdout of the containers (CRI format), read from the kubelet's files. The
  # `container` operator joins the partial lines and sets k8s.namespace.name,
  # k8s.pod.name, k8s.container.name... from the path. Only the instance's
  # namespace and the listed ones; the collector's own output is left out, or
  # each line it writes would be read again.
  filelog/pods:
    include:
      {{- range (concat (list .Release.Namespace) .Values.logs.namespaces | uniq) }}
      - {{ printf "%s/%s_*/*/*.log" $.Values.logs.podLogsPath . | quote }}
      {{- end }}
    exclude:
      - {{ printf "%s/%s_%s-*/otel-collector/*.log" .Values.logs.podLogsPath .Release.Namespace (include "observability.fullname" .) | quote }}
    include_file_path: true
    start_at: {{ .Values.logs.startAt }}
    storage: file_storage/logs
    retry_on_failure:
      enabled: true
    operators:
      - type: container
        id: container-parser
      - type: add
        field: resource["log.source"]
        value: pod
  {{- if .Values.logs.hostFiles }}
  # System logs of the machine (k3s and the kernel through the syslog, sshd
  # through auth.log). The OpenTelemetry image ships no journalctl, so the
  # journal is read through the files rsyslog writes from it.
  filelog/host:
    include:
      {{- range .Values.logs.hostFiles }}
      - {{ . | quote }}
      {{- end }}
    include_file_path: true
    start_at: {{ .Values.logs.startAt }}
    storage: file_storage/logs
    retry_on_failure:
      enabled: true
    operators:
      - type: add
        field: resource["log.source"]
        value: host
  {{- end }}
  {{- if .Values.logs.journald.enabled }}
  # Only with an image that holds journalctl (`logs.journald.journalctlPath`).
  journald:
    directory: {{ .Values.logs.journald.directory | quote }}
    journalctl_path: {{ .Values.logs.journald.journalctlPath | quote }}
    storage: file_storage/logs
    start_at: {{ .Values.logs.startAt }}
    units:
      {{- range .Values.logs.journald.units }}
      - {{ . | quote }}
      {{- end }}
    operators:
      - type: add
        field: resource["log.source"]
        value: journald
  {{- end }}
  {{- end }}
  {{- if .Values.usage.enabled }}
  # Usage ledgers of the APIs and BFFs (MAIR-501): closed periods, counts only.
  prometheus/usage:
    config:
      scrape_configs:
        - job_name: mairie360-usage
          scrape_interval: {{ .Values.usage.scrapeInterval | quote }}
          metrics_path: {{ .Values.usage.path | quote }}
          static_configs:
            - targets:
                {{- range required "observability.usage.services is required when observability.usage.enabled=true" .Values.usage.services }}
                - {{ printf "%s-%s:%v" $.Release.Name .name .port | quote }}
                {{- end }}
  {{- end }}
  {{- if .Values.kubeStateMetrics.enabled }}
  # State of the instance's workloads, see kube-state-metrics.yaml.
  prometheus/cluster:
    config:
      scrape_configs:
        - job_name: kube-state-metrics
          scrape_interval: {{ .Values.kubeStateMetrics.scrapeInterval | quote }}
          static_configs:
            - targets: [{{ printf "%s:8080" (include "observability.ksmName" .) | quote }}]
  {{- end }}
  {{- if .Values.postgresExporter.enabled }}
  # Connections and size of the instance's Postgres.
  prometheus/database:
    config:
      scrape_configs:
        - job_name: postgres-exporter
          scrape_interval: {{ .Values.postgresExporter.scrapeInterval | quote }}
          static_configs:
            - targets: [{{ printf "%s:9187" (include "observability.pgExporterName" .) | quote }}]
          metric_relabel_configs:
            - source_labels: [__name__]
              regex: {{ .Values.postgresExporter.keepMetrics | replace "$" "$$" | quote }}
              action: keep
  {{- end }}
  {{- if .Values.certManager.enabled }}
  # Certificates of the instance machine.
  prometheus/cert-manager:
    config:
      scrape_configs:
        - job_name: cert-manager
          scrape_interval: {{ .Values.certManager.scrapeInterval | quote }}
          static_configs:
            - targets: [{{ .Values.certManager.target | quote }}]
          metric_relabel_configs:
            - source_labels: [__name__]
              regex: {{ .Values.certManager.keepMetrics | replace "$" "$$" | quote }}
              action: keep
  {{- end }}
  {{- if include "observability.ingressMetrics" . }}
  # Requests by status code at the ingress.
  prometheus/ingress:
    config:
      scrape_configs:
        - job_name: traefik
          scrape_interval: {{ .Values.ingressMetrics.scrapeInterval | quote }}
          static_configs:
            - targets: [{{ .Values.ingressMetrics.target | quote }}]
          metric_relabel_configs:
            - source_labels: [__name__]
              regex: {{ .Values.ingressMetrics.keepMetrics | replace "$" "$$" | quote }}
              action: keep
  {{- end }}
  {{- if .Values.kubeletStats.enabled }}
  kubeletstats:
    collection_interval: {{ .Values.kubeletStats.collectionInterval | quote }}
    auth_type: serviceAccount
    endpoint: "https://${env:K8S_NODE_IP}:10250"
    insecure_skip_verify: {{ .Values.kubeletStats.insecureSkipVerify }}
    metric_groups: [{{ join ", " .Values.kubeletStats.metricGroups }}]
    {{- if .Values.kubeletStats.utilizationMetrics }}
    metrics:
      {{- range list "container" "pod" }}
      {{- $kind := . }}
      {{- range list "cpu" "memory" }}
      {{- $res := . }}
      {{- range list "request" "limit" }}
      {{ printf "k8s.%s.%s_%s_utilization" $kind $res . }}:
        enabled: true
      {{- end }}
      {{- end }}
      {{- end }}
    {{- end }}
  {{- end }}

processors:
  memory_limiter:
    check_interval: 1s
    limit_percentage: {{ .Values.memoryLimiter.limitPercentage }}
    spike_limit_percentage: {{ .Values.memoryLimiter.spikeLimitPercentage }}
  # The kubelet reports every pod of the node (kube-system, argocd agents...):
  # only this instance's namespace is worth paying Cockpit ingestion for.
  # Metrics without the attribute (OTLP from the apps, the node's own
  # k8s.node.* series) are kept.
  filter/namespace:
    error_mode: ignore
    metrics:
      metric:
        - 'resource.attributes["k8s.namespace.name"] != nil and resource.attributes["k8s.namespace.name"] != "{{ .Release.Namespace }}"'
  # Lets Grafana tell dev / staging / prod apart in a shared Cockpit project.
  resource:
    attributes:
      - key: deployment.environment.name
        value: {{ .Release.Name | quote }}
        action: insert
      - key: service.namespace
        value: "mairie360"
        action: insert
  # Cockpit only keeps the attributes of a data point: the resource attributes
  # (pod, container, namespace, environment, service) would be dropped and every
  # pod merged into one series. Copied onto each point, after `resource`.
  transform/resource-labels:
    error_mode: ignore
    metric_statements:
      - context: datapoint
        statements:
          {{- range .Values.metricResourceLabels }}
          - {{ printf "set(datapoint.attributes[\"%s\"], resource.attributes[\"%s\"]) where resource.attributes[\"%s\"] != nil" . . . | toJson }}
          {{- end }}
  batch: {}
  {{- if and (include "observability.logsCollection" .) .Values.logs.noise }}
  # MAIR-1362: chatty lines that carry nothing worth the ingestion (probes,
  # debug of the system components). Each rule: an optional namespace and
  # container (exact / RE2) and a regex on the line.
  filter/noisy-logs:
    error_mode: ignore
    logs:
      log_record:
        {{- range .Values.logs.noise }}
        {{- $cond := list }}
        {{- with .namespace }}{{ $cond = append $cond (printf "resource.attributes[\"k8s.namespace.name\"] == \"%s\"" (include "observability.ottlString" .)) }}{{ end }}
        {{- with .container }}{{ $cond = append $cond (printf "IsMatch(resource.attributes[\"k8s.container.name\"], \"%s\")" (include "observability.ottlString" .)) }}{{ end }}
        {{- $cond = append $cond (printf "IsMatch(body.string, \"%s\")" (include "observability.ottlString" .body)) }}
        - {{ join " and " $cond | toJson }}
        {{- end }}
  {{- end }}
  {{- if .Values.logMasking.enabled }}
  # MAIR-498: masking of personal data (values `logMasking`, a copy of
  # Compliance_API's masking-patterns.yaml). Each OTTL string escapes `\` and
  # `"`, and `$` is doubled for the collector's env expansion.
  transform/mask-personal-data:
    error_mode: ignore
    log_statements:
      - context: log
        statements:
          {{- range .Values.logMasking.patterns }}
          {{- $re := include "observability.ottlString" .regex }}
          {{- $rep := include "observability.ottlString" .replacement }}
          - {{ printf "replace_pattern(body, \"%s\", \"%s\")" $re $rep | toJson }}
          - {{ printf "replace_all_patterns(attributes, \"value\", \"%s\", \"%s\")" $re $rep | toJson }}
          {{- end }}
    trace_statements:
      - context: span
        statements:
          {{- range .Values.logMasking.patterns }}
          {{- $re := include "observability.ottlString" .regex }}
          {{- $rep := include "observability.ottlString" .replacement }}
          - {{ printf "replace_all_patterns(attributes, \"value\", \"%s\", \"%s\")" $re $rep | toJson }}
          {{- end }}
  {{- end }}
  # MAIR-501: a span keeps the allowlisted attributes only; everything that could carry a
  # person's data (user id, query string, body, client address, user agent) is dropped.
  transform/span-allowlist:
    error_mode: ignore
    trace_statements:
      - context: span
        statements:
          - keep_keys(span.attributes, [{{ range $i, $a := .Values.spanAttributesAllowlist }}{{ if $i }}, {{ end }}{{ $a | quote }}{{ end }}])
  {{- if .Values.usage.enabled }}
  # MAIR-501: only the ledger leaves (not the scrape's own up / scrape_* series), and a second
  # guard on the threshold in case a service exports a count under it. A Prometheus sample is a
  # double (value_int is then 0): the point is dropped when both values are under k.
  filter/usage-threshold:
    error_mode: ignore
    metrics:
      metric:
        - 'not IsMatch(name, "^mairie360_usage_")'
      datapoint:
        - 'IsMatch(metric.name, "^mairie360_usage_(actions|distinct_users)$") and value_double < {{ int .Values.usage.threshold }} and value_int < {{ int .Values.usage.threshold }}'
  # The scrape adds the target's address and job: neither belongs in the ledger.
  transform/usage-labels:
    error_mode: ignore
    metric_statements:
      - context: datapoint
        statements:
          - keep_keys(datapoint.attributes, ["service", "operation", "method", "status", "period_start"])
      - context: resource
        statements:
          - keep_keys(resource.attributes, ["deployment.environment.name", "service.namespace"])
    {{- with .Values.usage.export.mairie }}
          - set(resource.attributes["mairie360.mairie"], {{ . | quote }})
    {{- end }}
  {{- end }}

exporters:
  otlphttp/cockpit-metrics:
    # Full URL: `endpoint` would append /v1/metrics after Cockpit's /otlp/v1/metrics.
    metrics_endpoint: {{ $metricsEndpoint | quote }}
    headers:
      X-TOKEN: "${env:COCKPIT_TOKEN}"
  otlphttp/cockpit-traces:
    traces_endpoint: {{ $tracesEndpoint | quote }}
    headers:
      X-TOKEN: "${env:COCKPIT_TOKEN}"
  {{- with .Values.cockpit.logsEndpoint }}
  otlphttp/cockpit-logs:
    logs_endpoint: {{ . | quote }}
    headers:
      X-TOKEN: "${env:COCKPIT_TOKEN}"
  {{- end }}
  {{- if and .Values.usage.enabled .Values.usage.export.enabled }}
  # Usage ledger towards Mairie 360 (MAIR-501): counts only, per mairie and per service.
  otlphttp/usage:
    metrics_endpoint: {{ required "observability.usage.export.endpoint is required when observability.usage.export.enabled=true" .Values.usage.export.endpoint | quote }}
  {{- end }}

service:
  extensions: [health_check{{ if include "observability.logsCollection" . }}, file_storage/logs{{ end }}]
  pipelines:
    traces:
      receivers: [otlp]
      processors: [memory_limiter, transform/span-allowlist{{ if .Values.logMasking.enabled }}, transform/mask-personal-data{{ end }}, resource, batch]
      exporters: [otlphttp/cockpit-traces]
    {{- if .Values.cockpit.logsEndpoint }}
    logs:
      receivers: [otlp{{ if include "observability.logsCollection" . }}, filelog/pods{{ if .Values.logs.hostFiles }}, filelog/host{{ end }}{{ if .Values.logs.journald.enabled }}, journald{{ end }}{{ end }}]
      processors: [memory_limiter{{ if and (include "observability.logsCollection" .) .Values.logs.noise }}, filter/noisy-logs{{ end }}{{ if .Values.logMasking.enabled }}, transform/mask-personal-data{{ end }}, resource, batch]
      exporters: [otlphttp/cockpit-logs]
    {{- end }}
    metrics:
      receivers: [otlp{{ if .Values.kubeletStats.enabled }}, kubeletstats{{ end }}{{ if .Values.kubeStateMetrics.enabled }}, prometheus/cluster{{ end }}{{ if .Values.postgresExporter.enabled }}, prometheus/database{{ end }}{{ if .Values.certManager.enabled }}, prometheus/cert-manager{{ end }}{{ if include "observability.ingressMetrics" . }}, prometheus/ingress{{ end }}]
      processors: [memory_limiter, filter/namespace, resource, transform/resource-labels, batch]
      exporters: [otlphttp/cockpit-metrics]
    {{- if .Values.usage.enabled }}
    metrics/usage:
      receivers: [prometheus/usage]
      processors: [memory_limiter, filter/usage-threshold, transform/usage-labels, resource, batch]
      exporters: [otlphttp/cockpit-metrics{{ if .Values.usage.export.enabled }}, otlphttp/usage{{ end }}]
    {{- end }}
{{- end -}}


{{/* A raw string as the inside of an OTTL "..." literal, `$` doubled for the
     collector's ${env:...} expansion (MAIR-498). */}}
{{- define "observability.ottlString" -}}
{{- . | replace "\\" "\\\\" | replace "\"" "\\\"" | replace "$" "$$" -}}
{{- end -}}
