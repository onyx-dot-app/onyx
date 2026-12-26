{{/*
Expand the name of the chart.
*/}}
{{- define "onyx.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
We truncate at 63 chars because some Kubernetes name fields are limited to this (by the DNS naming spec).
If release name contains chart name it will be used as a full name.
*/}}
{{- define "onyx.fullname" -}}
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

{{/*
Create chart name and version as used by the chart label.
*/}}
{{- define "onyx.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Build a child resource name as `<fullname>-<suffix>`, capped at 63 chars to
satisfy the Kubernetes DNS-1123 label limit that applies to Services, Pods,
Deployments, HPAs, etc. Names that fit are used as-is. Longer names are
truncated and get a short hash of the full name, so two suffixes that share a
prefix (e.g. celery-worker-docfetching / celery-worker-docprocessing) cannot
collapse onto the same truncated name. The result is deterministic, so every
caller that passes the same suffix renders the same name and cross-references
stay consistent. Always use this instead of
  {{ include "onyx.fullname" . }}-<suffix>
Callers must pass `(list . "<suffix>")`.
*/}}
{{- define "onyx.resourceName" -}}
{{- $ctx := index . 0 -}}
{{- $suffix := index . 1 -}}
{{- $name := printf "%s-%s" (include "onyx.fullname" $ctx) $suffix -}}
{{- if gt (len $name) 63 -}}
{{- printf "%s-%s" ($name | trunc 54 | trimSuffix "-") (sha256sum $name | trunc 8) -}}
{{- else -}}
{{- $name -}}
{{- end -}}
{{- end }}

{{/*
Common labels
*/}}
{{- define "onyx.labels" -}}
helm.sh/chart: {{ include "onyx.chart" . }}
{{ include "onyx.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels
*/}}
{{- define "onyx.selectorLabels" -}}
app.kubernetes.io/name: {{ include "onyx.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Create the name of the service account to use
*/}}
{{- define "onyx.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "onyx.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/*
"true" when the api-server runs as its own service account with read access to
pods, pod logs, and events for the admin log export. dig: a --reuse-values
upgrade from a release without logExport.kubernetes keeps it off.
*/}}
{{- define "onyx.logExportKubernetesEnabled" -}}
{{- if eq (toString (dig "kubernetes" "enabled" false (.Values.logExport | default dict))) "true" -}}true{{- end -}}
{{- end }}

{{/*
The api-server's service account: a dedicated one when the log export reads the
Kubernetes API, so no other Onyx pod gets that access.
*/}}
{{- define "onyx.apiServerServiceAccountName" -}}
{{- if eq (include "onyx.logExportKubernetesEnabled" .) "true" -}}
{{- include "onyx.resourceName" (list . "api-server") -}}
{{- else -}}
{{- include "onyx.serviceAccountName" . -}}
{{- end -}}
{{- end }}

{{/*
Pod-spec line that turns off the service account token for a component that
makes no Kubernetes API call. Pass (list $ "<values key>" <its values>).
"<values key>.automountServiceAccountToken" (true or false) overrides it.
Without an override, no line renders, so the service account decides, when
the values show a possible user of the token: pod annotations (a secret
injector such as the Vault agent refuses a pod without it), or the token path.
Cloud workload identities use a separate token volume or a metadata server.
*/}}
{{- define "onyx.automountServiceAccountToken" -}}
{{- $ctx := index . 0 -}}
{{- $values := index . 2 | default dict -}}
{{- $override := toString $values.automountServiceAccountToken | replace "<nil>" "" -}}
{{- if has $override (list "true" "false") -}}
automountServiceAccountToken: {{ $override }}
{{- else if $override -}}
{{- fail (printf "%s.automountServiceAccountToken must be true, false or empty, not %q" (index . 1) $override) -}}
{{- else if not (or $values.podAnnotations (contains "kubernetes.io/serviceaccount" (toJson (list $values $ctx.Values.configMap)))) -}}
automountServiceAccountToken: false
{{- end -}}
{{- end }}

{{/*
Render a container securityContext. Kubernetes rejects
allowPrivilegeEscalation=false alongside privileged or CAP_SYS_ADMIN, so the
default is dropped when an override asks for either.
*/}}
{{- define "onyx.containerSecurityContext" -}}
{{- $sc := deepCopy (. | default dict) -}}
{{- $added := (get ($sc.capabilities | default dict) "add") | default list -}}
{{- if or $sc.privileged (has "SYS_ADMIN" $added) (has "CAP_SYS_ADMIN" $added) -}}
{{- $_ := unset $sc "allowPrivilegeEscalation" -}}
{{- end -}}
{{- toYaml $sc -}}
{{- end }}

{{/*
Set secret name
*/}}
{{- define "onyx.secretName" -}}
{{- default .secretName .existingSecret }}
{{- end }}

{{/*
Create env vars from secrets (global secrets only — skips entries with allPods: false)
*/}}
{{- define "onyx.envSecrets" -}}
{{- include "onyx.envSecretsExcept" (dict "auth" .Values.auth "except" list) }}
{{- end }}

{{/*
The global secrets for the web server and the model servers, which use no data
store, sign-in or email credential. Entries that a deployment adds under auth
stay, for example a model registry token.
*/}}
{{- define "onyx.envSecretsNonBackend" -}}
{{- $backendOnly := list
    "POSTGRES_USER" "POSTGRES_PASSWORD"
    "DB_READONLY_USER" "DB_READONLY_PASSWORD"
    "REDIS_PASSWORD"
    "S3_AWS_ACCESS_KEY_ID" "S3_AWS_SECRET_ACCESS_KEY"
    "OPENSEARCH_ADMIN_USERNAME" "OPENSEARCH_ADMIN_PASSWORD"
    "OAUTH_CLIENT_ID" "OAUTH_CLIENT_SECRET"
    "SMTP_PASS"
    "USER_AUTH_SECRET" }}
{{- include "onyx.envSecretsExcept" (dict "auth" .Values.auth "except" $backendOnly) }}
{{- end }}

{{- define "onyx.envSecretsExcept" -}}
    {{- $except := .except }}
    {{- range $secretSuffix, $secretContent := .auth }}
    {{- $allPods := or (not (hasKey $secretContent "allPods")) (ne (toString $secretContent.allPods) "false") }}
    {{- if and (ne $secretSuffix "metricsAuth") (ne (toString $secretContent.enabled) "false") ($secretContent.secretKeys) $allPods }}
    {{- range $name, $key := $secretContent.secretKeys }}
    {{- $envName := $name | upper | replace "-" "_" }}
    {{- if not (has $envName $except) }}
- name: {{ $envName | quote }}
  valueFrom:
    secretKeyRef:
      name: {{ include "onyx.secretName" $secretContent }}
      key: {{ default $name $key }}
    {{- end }}
    {{- end }}
    {{- end }}
    {{- end }}
{{- end }}

{{/*
Create env vars from secrets restricted to specific pods (entries with allPods: false)
*/}}
{{- define "onyx.envSecretsRestricted" -}}
    {{- range $secretSuffix, $secretContent := .Values.auth }}
    {{- $restricted := and (hasKey $secretContent "allPods") (eq (toString $secretContent.allPods) "false") }}
    {{- if and (ne $secretSuffix "metricsAuth") (ne (toString $secretContent.enabled) "false") ($secretContent.secretKeys) $restricted }}
    {{- range $name, $key := $secretContent.secretKeys }}
- name: {{ $name | upper | replace "-" "_" | quote }}
  valueFrom:
    secretKeyRef:
      name: {{ include "onyx.secretName" $secretContent }}
      key: {{ default $name $key }}
    {{- end }}
    {{- end }}
    {{- end }}
{{- end }}

{{/*
Inject metrics auth only into pods that expose the protected endpoint.
*/}}
{{- define "onyx.metricsAuthEnv" -}}
    {{- $metricsAuth := .Values.auth.metricsAuth | default dict }}
    {{- if dig "enabled" false $metricsAuth }}
- name: METRICS_AUTH_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ include "onyx.secretName" $metricsAuth }}
      key: {{ default "METRICS_AUTH_TOKEN" (dig "secretKeys" "METRICS_AUTH_TOKEN" "" $metricsAuth) }}
    {{- end }}
{{- end }}

{{/*
Helpers for mounting a psql convenience script into pods.
*/}}
{{- define "onyx.pgInto.enabled" -}}
{{- if and .Values.tooling .Values.tooling.pgInto .Values.tooling.pgInto.enabled }}true{{- end }}
{{- end }}

{{- define "onyx.pgInto.configMapName" -}}
{{- include "onyx.resourceName" (list . "pginto") -}}
{{- end }}

{{- define "onyx.pgInto.checksumAnnotation" -}}
{{- if (include "onyx.pgInto.enabled" .) }}
checksum/pginto: {{ include (print $.Template.BasePath "/tooling-pginto-configmap.yaml") . | sha256sum }}
{{- end }}
{{- end }}

{{- define "onyx.pgInto.volumeMount" -}}
{{- if (include "onyx.pgInto.enabled" .) }}
- name: pginto-script
  mountPath: {{ default "/usr/local/bin/pginto" .Values.tooling.pgInto.mountPath }}
  subPath: pginto
  readOnly: true
{{- end }}
{{- end }}

{{- define "onyx.pgInto.volume" -}}
{{- if (include "onyx.pgInto.enabled" .) }}
- name: pginto-script
  configMap:
    name: {{ include "onyx.pgInto.configMapName" . }}
    defaultMode: 0755
{{- end }}
{{- end }}

{{- define "onyx.renderVolumeMounts" -}}
{{- $pginto := include "onyx.pgInto.volumeMount" .ctx -}}
{{- $ca := include "onyx.customCACerts.volumeMount" .ctx -}}
{{- $postgresTls := include "onyx.postgresTls.volumeMount" .ctx -}}
{{- $redisTls := include "onyx.redisTls.volumeMount" .ctx -}}
{{- $existing := .volumeMounts -}}
{{- if or $pginto $ca $postgresTls $redisTls $existing -}}
volumeMounts:
{{- if $pginto }}
{{ $pginto | nindent 2 }}
{{- end }}
{{- if $existing }}
{{ toYaml $existing | nindent 2 }}
{{- end }}
{{- if $ca }}
{{ $ca | nindent 2 }}
{{- end }}
{{- if $postgresTls }}
{{ $postgresTls | nindent 2 }}
{{- end }}
{{- if $redisTls }}
{{ $redisTls | nindent 2 }}
{{- end }}
{{- end -}}
{{- end }}

{{- define "onyx.renderVolumes" -}}
{{- $pginto := include "onyx.pgInto.volume" .ctx -}}
{{- $ca := include "onyx.customCACerts.volume" .ctx -}}
{{- $postgresTls := include "onyx.postgresTls.volume" .ctx -}}
{{- $redisTls := include "onyx.redisTls.volume" .ctx -}}
{{- $existing := .volumes -}}
{{- if or $pginto $ca $postgresTls $redisTls $existing -}}
volumes:
{{- if $pginto }}
{{ $pginto | nindent 2 }}
{{- end }}
{{- if $existing }}
{{ toYaml $existing | nindent 2 }}
{{- end }}
{{- if $ca }}
{{ $ca | nindent 2 }}
{{- end }}
{{- if $postgresTls }}
{{ $postgresTls | nindent 2 }}
{{- end }}
{{- if $redisTls }}
{{ $redisTls | nindent 2 }}
{{- end }}
{{- end -}}
{{- end }}

{{/*
Return the configured autoscaling engine; defaults to HPA when unset.
*/}}
{{- define "onyx.autoscaling.engine" -}}
{{- $engine := default "hpa" .Values.autoscaling.engine -}}
{{- $engine | lower -}}
{{- end }}

{{/*
Validate the firewall switch without treating false as an absent value.
*/}}
{{- define "onyx.sandboxNetAdminLockdown" -}}
{{- $sandboxPod := .Values.sandboxPod | default dict -}}
{{- if hasKey $sandboxPod "netAdminLockdown" -}}
{{- if not (kindIs "bool" $sandboxPod.netAdminLockdown) -}}
{{- fail "sandboxPod.netAdminLockdown must be a boolean" -}}
{{- end -}}
{{- $sandboxPod.netAdminLockdown -}}
{{- else -}}
true
{{- end -}}
{{- end -}}

{{/*
craft.sandboxRuntime: "auto" (default), "firecracker", "pod" or "off".
Mirrors Terraform craft_sandbox_runtime. An Onyx release before v6
(onyx.craftPreV6App) does not know "auto", so "auto" acts as "pod" there.
*/}}
{{- define "onyx.craftSandboxRuntime" -}}
{{- $runtime := lower (toString ((.Values.craft | default dict).sandboxRuntime | default "auto")) -}}
{{- if not (has $runtime (list "auto" "firecracker" "pod" "off")) -}}
{{- fail (printf "craft.sandboxRuntime must be \"auto\", \"firecracker\", \"pod\" or \"off\", not %q" $runtime) -}}
{{- end -}}
{{- if and (eq $runtime "auto") (include "onyx.craftPreV6App" .) -}}
{{- $runtime = "pod" -}}
{{- end -}}
{{- $runtime -}}
{{- end }}

{{/*
"true" when the Onyx images are a release before v6.0.0: global.version,
or an api or celery_shared image tag that overrides it. A "latest" or
"latest-dev" tag, also one that an image takes from global.version
(onyx.craftAppVersionIsLatest), is the chart appVersion.
*/}}
{{- define "onyx.craftPreV6App" -}}
{{- $app := toString .Chart.AppVersion -}}
{{- $api := toString (dig "image" "tag" "" (.Values.api | default dict)) -}}
{{- $celery := toString (dig "image" "tag" "" (.Values.celery_shared | default dict)) -}}
{{- $tags := list (toString (.Values.global.version | default "")) $api $celery -}}
{{- if include "onyx.craftAppVersionIsLatest" . -}}
{{- $tags = list ($api | default "latest") ($celery | default "latest") -}}
{{- end -}}
{{- $old := false -}}
{{- range $tags -}}
{{- $v := . -}}
{{- if eq (trimSuffix "-dev" $v) "latest" -}}{{- $v = $app -}}{{- end -}}
{{- if include "onyx.craftPreV6Version" $v -}}{{- $old = true -}}{{- end -}}
{{- end -}}
{{- if $old -}}true{{- end -}}
{{- end }}

{{/*
The Onyx image tag: global.version, else the chart appVersion. A published
chart carries a release tag as its appVersion, so a default install runs
that release and does not follow the moving "latest" image tag.
*/}}
{{- define "onyx.appVersion" -}}
{{- toString (.Values.global.version | default .Chart.AppVersion) -}}
{{- end }}

{{/*
"true" when global.version is unset, empty, "latest" or "latest-dev". A published
chart carries the newest stable Onyx tag as its appVersion
(helm-chart-releases.yml), the release that "latest" points at. It says
nothing about "edge" or "beta" images.
*/}}
{{- define "onyx.craftAppVersionIsLatest" -}}
{{- if has (trimSuffix "-dev" (toString (.Values.global.version | default ""))) (list "" "latest") -}}true{{- end -}}
{{- end }}

{{/* "true" when the tag is a release before v6.0.0, also a short one such as 5 or 5.1. */}}
{{- define "onyx.craftPreV6Version" -}}
{{- $v := trimSuffix "-dev" . -}}
{{- if and (regexMatch "^v?[0-9]+(\\.[0-9]+){0,2}(-[0-9A-Za-z.-]+)?$" $v) (semverCompare "<6.0.0-0" $v) -}}true{{- end -}}
{{- end }}

{{/*
SANDBOX_RUNTIME for the backend and sandbox-proxy: the runtime, or empty
for "off" on a release before v6 (it does not know "off").
*/}}
{{- define "onyx.craftSandboxRuntimeEnv" -}}
{{- $runtime := include "onyx.craftSandboxRuntime" . -}}
{{- if not (and (eq $runtime "off") (include "onyx.craftPreV6App" .)) -}}{{- $runtime -}}{{- end -}}
{{- end }}

{{/*
"true" when the chart renders the Firecracker parts: the host agent, its
mTLS sets, the relay TLS, the egress CA access and sandbox-proxy. Always
with "firecracker" (which fails on a missing input). With "auto" only when
the chart has every input: an image tag for the agent and the root drive,
and auth.sandboxNodeRegistration. Else "auto" renders none of them and the
backend offers no sandbox tools.
*/}}
{{- define "onyx.craftFcEnabled" -}}
{{- $runtime := include "onyx.craftSandboxRuntime" . -}}
{{- if eq $runtime "firecracker" -}}
true
{{- else if eq $runtime "auto" -}}
{{- $agent := (.Values.craft | default dict).hostAgent | default dict -}}
{{- $reg := (.Values.auth | default dict).sandboxNodeRegistration | default dict -}}
{{- $agentTag := dig "image" "tag" "" $agent | default (include "onyx.craftFcReleaseTag" .) -}}
{{- $rootfsTag := dig "rootfs" "image" "tag" "" $agent | default (dig "rootfs" "version" "" $agent) | default (include "onyx.craftFcReleaseTag" .) -}}
{{- /* An explicit drive image needs its template name (craft-fc-host-agent.yaml). */}}
{{- if and (dig "rootfs" "image" "tag" "" $agent) (not (index .Values.configMap "SANDBOX_FC_TEMPLATE")) -}}
{{- $rootfsTag = "" -}}
{{- end -}}
{{- /* The agent needs its own copy of the credential (craft-fc-host-agent.yaml). */}}
{{- $agentReg := or $agent.registrationExistingSecret (and (not $reg.existingSecret) (include "onyx.sandboxNodeRegistrationValue" .)) -}}
{{- if and (include "onyx.craftFcPinned" $agentTag) (include "onyx.craftFcPinned" $rootfsTag) (eq (toString $reg.enabled) "true") $agentReg -}}true{{- end -}}
{{- end -}}
{{- end }}

{{/*
The node registration value when auth.sandboxNodeRegistration has no
existingSecret: the inline value, else the value in the Secret of an earlier
install (upgrades keep it), else a new random value. The first call stores it
in .Values, so every template of one render uses the same value.
*/}}
{{- define "onyx.sandboxNodeRegistrationValue" -}}
{{- $reg := (.Values.auth | default dict).sandboxNodeRegistration | default dict -}}
{{- if not $reg.existingSecret -}}
{{- $key := dig "secretKeys" "SANDBOX_NODE_REGISTRATION_SECRET" "sandbox_node_registration_secret" $reg -}}
{{- $value := dig "values" $key "" $reg -}}
{{- if not $value -}}
{{- $existing := lookup "v1" "Secret" .Release.Namespace ($reg.secretName | default "onyx-sandbox-node-registration") -}}
{{- $value = index (($existing | default dict).data | default dict) $key | default "" | b64dec -}}
{{- if not $value -}}{{- $value = randAlphaNum 64 -}}{{- end -}}
{{- if not $reg.values -}}{{- $_ := set $reg "values" dict -}}{{- end -}}
{{- $_ := set $reg.values $key $value -}}
{{- end -}}
{{- $value -}}
{{- end -}}
{{- end }}

{{/* "true" when sandbox-proxy and the sandbox namespace render: for Firecracker or for harness sandbox pods. */}}
{{- define "onyx.sandboxProxyEnabled" -}}
{{- if or (include "onyx.craftFcEnabled" .) (include "onyx.harnessSandboxEnabled" .) -}}true{{- end -}}
{{- end }}

{{/*
"true" when the container backend of harness sandboxes renders (one pod per
user sandbox, chat sandbox tools without KVM): craft.sandboxRuntime auto or
pod, harnessSandbox.enabled, an Onyx release from v6 on, and the Celery
workers (not Lite, vectorDB.enabled=false): beat and the heavy worker stop
idle pods and delete orphans. With auto, the
backend uses Firecracker while a node serves the template, and these pods
otherwise.
*/}}
{{- define "onyx.harnessSandboxEnabled" -}}
{{- $runtime := include "onyx.craftSandboxRuntime" . -}}
{{- $harness := .Values.harnessSandbox | default dict -}}
{{- if and (has $runtime (list "auto" "pod")) (ne (toString $harness.enabled) "false") (not (include "onyx.craftPreV6App" .)) .Values.vectorDB.enabled -}}true{{- end -}}
{{- end }}

{{/* "true" when the sandbox namespace gets the sandbox-manager RBAC: for harness sandbox pods. */}}
{{- define "onyx.sandboxPodsEnabled" -}}
{{- if include "onyx.harnessSandboxEnabled" . -}}true{{- end -}}
{{- end }}

{{- define "onyx.sandboxContainerTag" -}}
{{- printf "%s-container" (include "onyx.appVersion" .) -}}
{{- end }}

{{- define "onyx.harnessSandboxImage" -}}
{{- $image := (.Values.harnessSandbox | default dict).image | default dict -}}
{{- printf "%s:%s" ($image.repository | default "onyxdotapp/craft-runtime") ($image.tag | default (include "onyx.sandboxContainerTag" .)) -}}
{{- end }}

{{- define "onyx.harnessSandboxDaemonPort" -}}
{{- (.Values.harnessSandbox | default dict).daemonPort | default 8052 | int -}}
{{- end }}

{{/* Node selector of the pods on the Firecracker (KVM) nodes:
craft.hostAgent.nodeSelector, else sandboxPod.nodeSelector (or
onyx.app/workload=sandbox) plus onyx.app/kvm=true. */}}
{{- define "onyx.craftKvmNodeSelector" -}}
{{- $agent := (.Values.craft | default dict).hostAgent | default dict -}}
{{- $nodeSelector := $agent.nodeSelector -}}
{{- if not $nodeSelector -}}
{{- $nodeSelector = merge (dict "onyx.app/kvm" "true") (deepCopy (index (.Values.sandboxPod | default dict) "nodeSelector" | default (dict "onyx.app/workload" "sandbox"))) -}}
{{- end -}}
{{- toYaml $nodeSelector -}}
{{- end }}

{{/* "true" when the KVM node demand Deployment renders (craft.hostAgent.nodeDemand). */}}
{{- define "onyx.craftFcNodeDemandEnabled" -}}
{{- if and (include "onyx.craftFcEnabled" .) (eq (toString (dig "hostAgent" "nodeDemand" "enabled" false (.Values.craft | default dict))) "true") -}}
true
{{- end -}}
{{- end }}

{{- define "onyx.craftFcNodeDemandName" -}}
{{- include "onyx.resourceName" (list . "craft-fc-node-demand") -}}
{{- end }}

{{/* Tolerations (default: the sandbox tolerations) plus the onyx.app/kvm taint
that Terraform puts on Firecracker nodes (kubelet does not count VM memory).
Only the host agent, the node demand pods and the preflight use this; pod sandboxes and the
prepuller must not. Call with (dict "ctx" $ "tolerations" $list). */}}
{{- define "onyx.craftKvmNodeTolerations" -}}
{{- $sandboxPod := .ctx.Values.sandboxPod | default dict -}}
{{- $base := .tolerations | default (index $sandboxPod "tolerations") | default (list (dict "key" "workload" "operator" "Equal" "value" "sandbox" "effect" "NoSchedule")) -}}
{{- $out := list -}}
{{- $hasKvm := false -}}
{{- range $base -}}
{{- $out = append $out . -}}
{{- $effectMatches := has (toString (.effect | default "")) (list "" "NoSchedule") -}}
{{- $exists := eq (toString .operator) "Exists" -}}
{{- $keyMatches := and (eq (toString .key) "onyx.app/kvm") (or $exists (eq (toString .value) "true")) -}}
{{- if and $effectMatches (or $keyMatches (and (not .key) $exists)) -}}{{- $hasKvm = true -}}{{- end -}}
{{- end -}}
{{- if not $hasKvm -}}
{{- $out = append $out (dict "key" "onyx.app/kvm" "operator" "Equal" "value" "true" "effect" "NoSchedule") -}}
{{- end -}}
{{- toYaml $out -}}
{{- end }}

{{/* Fails when a sandbox pod toleration list would let the pods onto the
onyx.app/kvm nodes while Firecracker renders: that key, or an Exists
toleration without a key. Call with (dict "ctx" $ "field" <values path>
"tolerations" $list). */}}
{{- define "onyx.craftCheckNoKvmTolerations" -}}
{{- if include "onyx.craftFcEnabled" .ctx -}}
{{- $field := .field -}}
{{- range .tolerations -}}
{{- $effectMatches := has (toString (.effect | default "")) (list "" "NoSchedule") -}}
{{- if and $effectMatches (or (eq (toString .key) "onyx.app/kvm") (and (not .key) (eq (toString .operator) "Exists"))) -}}
{{- fail (printf "%s must not tolerate the onyx.app/kvm taint (key onyx.app/kvm, or operator Exists without a key) while the chart renders Firecracker (craft.sandboxRuntime auto or firecracker): pod sandboxes must stay off the Firecracker nodes" $field) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end }}

{{/* The tolerations of harness sandbox pods: harnessSandbox.tolerations,
else sandboxPod.tolerations, else the sandbox node pool taint. */}}
{{- define "onyx.harnessSandboxTolerations" -}}
{{- $harness := .Values.harnessSandbox | default dict -}}
{{- toYaml ($harness.tolerations | default (index (.Values.sandboxPod | default dict) "tolerations") | default (list (dict "key" "workload" "operator" "Equal" "value" "sandbox" "effect" "NoSchedule"))) -}}
{{- end }}

{{/* Prometheus job label of the host agent series (alert rules, dashboard).
The value goes into PromQL and JSON strings unescaped, so only plain characters pass. */}}
{{- define "onyx.craftHostAgentMetricsJob" -}}
{{- $job := (dig "hostAgent" "metrics" "job" "" (.Values.craft | default dict)) | default (include "onyx.resourceName" (list . "craft-fc-host-agent")) -}}
{{- if not (regexMatch "^[A-Za-z0-9_.:/-]+$" $job) -}}
{{- fail "craft.hostAgent.metrics.job may only have letters, digits and _ . : / -" -}}
{{- end -}}
{{- $job -}}
{{- end }}

{{/*
Increase of a counter selector over a window, for alert rules. A labeled
counter series starts at its first event, and increase() does not count that
event, so a series with no sample in the hour before the window gives its
full value. The hour keeps a short scrape gap from making an old series new.
Input: (list "<selector>" "<window>").
*/}}
{{- define "onyx.craftFcCounterIncrease" -}}
{{- $x := index . 0 -}}
{{- $w := index . 1 -}}
(({{ $x }} unless present_over_time({{ $x }}[1h] offset {{ $w }})) or increase({{ $x }}[{{ $w }}]))
{{- end }}

{{- define "onyx.craftHostAgentNamespace" -}}
{{- (dig "hostAgent" "namespace" "" (.Values.craft | default dict)) | default "onyx-sandbox-runtime" -}}
{{- end }}

{{/*
Firecracker host agent /metrics auth, the same rules as the api_server
/metrics: "disabled" with configMap.DISABLE_METRICS_AUTH=true, "token" with
auth.metricsAuth.enabled, else "locked" (every scrape gets 401).
*/}}
{{- define "onyx.craftHostAgentMetricsAuth" -}}
{{- $metricsAuth := (.Values.auth | default dict).metricsAuth | default dict -}}
{{- if eq (lower (toString ((.Values.configMap | default dict).DISABLE_METRICS_AUTH | default ""))) "true" -}}
disabled
{{- else if dig "enabled" false $metricsAuth -}}
token
{{- else -}}
locked
{{- end -}}
{{- end }}

{{/*
Onyx release tag for the Firecracker images, without the "-dev"
suffix of the debug image twins: global.version when it is pinned, else the
chart appVersion when global.version is "latest" and the appVersion is a
pinned v6.0.0 or later, else empty. Releases publish the agent and the root
drive only under pinned tags (craft-runtime-release.yml), from v6 on.
*/}}
{{- define "onyx.craftFcReleaseTag" -}}
{{- $app := toString .Chart.AppVersion -}}
{{- $appTag := "" -}}
{{- if and (include "onyx.craftAppVersionIsLatest" .) (not (include "onyx.craftPreV6Version" $app)) -}}{{- $appTag = include "onyx.craftFcReleaseTagOf" $app -}}{{- end -}}
{{- include "onyx.craftFcReleaseTagOf" (toString (.Values.global.version | default "")) | default $appTag -}}
{{- end }}

{{/*
The Firecracker release tag of one Onyx image tag, or empty. Releases
publish the images only for stable, beta, cloud and nightly-latest git tags
(craft-runtime-release.yml), so 6.0.0 maps to v6.0.0, and other tags
(6, 6.0, dev-build-*, edge) give none.
*/}}
{{- define "onyx.craftFcReleaseTagOf" -}}
{{- $v := trimSuffix "-dev" . -}}
{{- if regexMatch "^[0-9]+\\.[0-9]+\\.[0-9]+" $v -}}
{{- $v = printf "v%s" $v -}}
{{- end -}}
{{- /* Cloud tags: the same rule as cloudTagRe in tools/ods/internal/release/cloud.go (no leading zeroes), so the chart never pins a tag the release does not publish. */ -}}
{{- $cloud := regexMatch "^v(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)-cloud\\.(0|[1-9][0-9]*)$" $v -}}
{{- if or (regexMatch "^v[0-9]+\\.[0-9]+\\.[0-9]+(-beta\\.[0-9]+)?$" $v) $cloud (regexMatch "^nightly-latest-[0-9A-Za-z.-]+$" $v) -}}
{{- $v -}}
{{- end -}}
{{- end }}

{{/* The tag, or empty when it is empty or floating. */}}
{{- define "onyx.craftFcPinned" -}}
{{- if not (has (toString .) (list "" "latest" "edge" "beta")) -}}{{- . -}}{{- end -}}
{{- end }}

{{/*
Source image tag of the root drive: craft.hostAgent.rootfs.version, else the
release tag. The rootfs image is rootfs-<version> and SANDBOX_FC_TEMPLATE is
<version>. Fails on a floating tag: no root drive is published for it.
*/}}
{{- define "onyx.craftFcRootfsVersion" -}}
{{- $v := (dig "hostAgent" "rootfs" "version" "" (.Values.craft | default dict)) | default (include "onyx.craftFcReleaseTag" .) -}}
{{- include "onyx.craftFcPinnedTag" (list $v "root drive version" "craft.hostAgent.rootfs.version") -}}
{{- end }}

{{/* Returns the tag, or fails when it is empty or floating. Input: (list tag what value). */}}
{{- define "onyx.craftFcPinnedTag" -}}
{{- $v := index . 0 -}}
{{- if not (include "onyx.craftFcPinned" $v) -}}
{{- fail (printf "craft.sandboxRuntime=firecracker needs a pinned %s, not %q: set global.version to a stable, beta, cloud or nightly-latest Onyx release tag (for example v6.0.0; not latest, edge, beta or a dev build), or set %s" (index . 1) $v (index . 2)) -}}
{{- end -}}
{{- $v -}}
{{- end }}

{{/*
mTLS client of the Firecracker host agents, for the pods that call them:
api_server, and the heavy (VM reconcile) and scheduled-tasks workers. Empty
unless the chart renders Firecracker (onyx.craftFcEnabled). Env names: backend/onyx/microvm/configs.py.
With no existingSecret, craft-fc-host-agent.yaml makes the certificates.
*/}}
{{- define "onyx.craftFcAgentClient.secretName" -}}
{{- if include "onyx.craftFcEnabled" . -}}
{{- $agent := (.Values.craft | default dict).hostAgent | default dict -}}
{{- $name := dig "client" "existingSecret" "" $agent -}}
{{- if ne (empty $name) (empty (dig "tls" "existingSecret" "" $agent)) -}}
{{- fail "set both craft.hostAgent.tls.existingSecret and craft.hostAgent.client.existingSecret, or neither (the chart then makes the certificates)" -}}
{{- end -}}
{{- $name | default (printf "%s-client-tls" (include "onyx.resourceName" (list . "craft-fc-host-agent"))) -}}
{{- end -}}
{{- end }}

{{/* Name the clients verify in the agent certificate. Default with chart-made certificates: the agent Service DNS name. */}}
{{- define "onyx.craftFcAgentClient.tlsServerName" -}}
{{- $agent := (.Values.craft | default dict).hostAgent | default dict -}}
{{- $name := dig "client" "tlsServerName" "" $agent -}}
{{- if and (not $name) (not (dig "tls" "existingSecret" "" $agent)) -}}
{{- $name = printf "%s.%s.svc" (include "onyx.resourceName" (list . "craft-fc-host-agent")) (include "onyx.craftHostAgentNamespace" .) -}}
{{- end -}}
{{- $name -}}
{{- end }}

{{/*
Chart-made agent mTLS set (no existingSecret). "onyx.craftFcAgentCerts.stored"
returns the stored set as YAML when it can be reused: both Secrets exist with
the same CA, the agent DNS names are the same, and renewal is not due. Else
it returns "" and the agent template makes a new set. The decision depends
only on the cluster state, so the client pods use it too.
*/}}
{{- define "onyx.craftFcAgentCerts.names" -}}
{{- $name := include "onyx.resourceName" (list . "craft-fc-host-agent") -}}
{{- $ns := include "onyx.craftHostAgentNamespace" . -}}
{{- toYaml (uniq (list (include "onyx.craftFcAgentClient.tlsServerName" .) (printf "%s.%s.svc" $name $ns) (printf "%s.%s.svc.%s" $name $ns (include "onyx.clusterDomain" .)))) -}}
{{- end }}

{{- define "onyx.craftFcAgentCerts.stored" -}}
{{- $name := include "onyx.resourceName" (list . "craft-fc-host-agent") -}}
{{- $old := lookup "v1" "Secret" (include "onyx.craftHostAgentNamespace" .) (printf "%s-tls" $name) | default dict -}}
{{- $oldClient := lookup "v1" "Secret" .Release.Namespace (include "onyx.craftFcAgentClient.secretName" .) | default dict -}}
{{- $server := $old.data | default dict -}}
{{- $client := $oldClient.data | default dict -}}
{{- $annotations := dig "metadata" "annotations" dict $old -}}
{{- $renewAfter := index $annotations "onyx.app/craft-fc-cert-renew-after" | default "0" | int64 -}}
{{- $sans := join "," (include "onyx.craftFcAgentCerts.names" . | fromYamlArray) -}}
{{- if and (index $server "ca.crt") (index $server "tls.crt") (index $server "tls.key") (index $client "tls.crt") (index $client "tls.key") (eq (index $server "ca.crt") (index $client "ca.crt" | default "")) (eq (index $annotations "onyx.app/craft-fc-agent-sans" | default "") $sans) (lt (now | unixEpoch | int64) $renewAfter) -}}
{{- toYaml (dict "server" $server "client" $client "renewAfter" (toString $renewAfter) "revision" (index $annotations "onyx.app/craft-fc-cert-revision" | default "0")) -}}
{{- end -}}
{{- end }}

{{/* Pod annotation that restarts the agent clients when the chart makes a new mTLS set: they load the certificate once. */}}
{{- define "onyx.craftFcAgentClient.podAnnotations" -}}
{{- $agent := (.Values.craft | default dict).hostAgent | default dict -}}
{{- if and (include "onyx.craftFcAgentClient.secretName" .) (not (dig "tls" "existingSecret" "" $agent)) -}}
{{- $stored := include "onyx.craftFcAgentCerts.stored" . | fromYaml -}}
onyx.app/craft-fc-cert-revision: {{ (get $stored "revision" | default .Release.Revision) | toString | quote }}
{{- end -}}
{{- end }}

{{/*
mTLS on the relay → sandbox-proxy hop (craft.hostAgent.relayTls). On with
Firecracker (onyx.craftFcEnabled) unless relayTls.enabled=false. Its own CA,
apart from the agent set: the two sets renew on their own, and an agent or
client certificate never opens the proxy relay port. With no existingSecret,
craft-fc-relay-tls.yaml makes the certificates.
*/}}
{{- define "onyx.craftFcRelayTls.enabled" -}}
{{- if include "onyx.craftFcEnabled" . -}}
{{- if ne (toString (dig "hostAgent" "relayTls" "enabled" true (.Values.craft | default dict))) "false" -}}true{{- end -}}
{{- end -}}
{{- end }}

{{- define "onyx.craftFcRelayTls.values" -}}
{{- toYaml (dig "hostAgent" "relayTls" dict (.Values.craft | default dict)) -}}
{{- end }}

{{- define "onyx.craftFcRelayTls.port" -}}
{{- (include "onyx.craftFcRelayTls.values" . | fromYaml).port | default 8443 | int -}}
{{- end }}

{{/* "true" when the customer brings the relay certificates. */}}
{{- define "onyx.craftFcRelayTls.existing" -}}
{{- $r := include "onyx.craftFcRelayTls.values" . | fromYaml -}}
{{- if ne (empty $r.existingSecret) (empty $r.proxyExistingSecret) -}}
{{- fail "set both craft.hostAgent.relayTls.existingSecret and craft.hostAgent.relayTls.proxyExistingSecret, or neither (the chart then makes the certificates)" -}}
{{- end -}}
{{- if $r.existingSecret -}}true{{- end -}}
{{- end }}

{{/* Agent namespace: the relay client certificate and the proxy CA. */}}
{{- define "onyx.craftFcRelayTls.relaySecretName" -}}
{{- $r := include "onyx.craftFcRelayTls.values" . | fromYaml -}}
{{- $r.existingSecret | default (printf "%s-relay-tls" (include "onyx.resourceName" (list . "craft-fc-host-agent"))) -}}
{{- end }}

{{/* Release namespace: the proxy certificate and the relay CA. */}}
{{- define "onyx.craftFcRelayTls.proxySecretName" -}}
{{- $r := include "onyx.craftFcRelayTls.values" . | fromYaml -}}
{{- $r.proxyExistingSecret | default (printf "%s-relay-tls" (include "onyx.resourceName" (list . "sandbox-proxy"))) -}}
{{- end }}

{{- define "onyx.craftFcRelayTls.serverName" -}}
{{- (include "onyx.craftFcRelayTls.values" . | fromYaml).serverName | default (include "onyx.sandboxProxyHost" .) -}}
{{- end }}

{{/* DNS names of the chart-made proxy certificate. */}}
{{- define "onyx.craftFcRelayTls.proxyNames" -}}
{{- $svc := include "onyx.resourceName" (list . "sandbox-proxy") -}}
{{- toYaml (uniq (list (include "onyx.craftFcRelayTls.serverName" .) (printf "%s.%s.svc" $svc .Release.Namespace) (include "onyx.serviceFqdn" (list . $svc)))) -}}
{{- end }}

{{- define "onyx.craftFcRelayTls.clientName" -}}
{{- printf "%s.%s.svc" (include "onyx.resourceName" (list . "craft-fc-relay")) (include "onyx.craftHostAgentNamespace" .) -}}
{{- end }}

{{/* SANs the proxy accepts. Chart-made: only the relay certificate name. */}}
{{- define "onyx.craftFcRelayTls.allowedSans" -}}
{{- $sans := (include "onyx.craftFcRelayTls.values" . | fromYaml).clientAllowedSans -}}
{{- if and (not $sans) (not (include "onyx.craftFcRelayTls.existing" .)) -}}
{{- $sans = include "onyx.craftFcRelayTls.clientName" . -}}
{{- end -}}
{{- $sans -}}
{{- end }}

{{/*
The stored chart-made relay set as YAML when it can be reused: both Secrets
exist with the same CA, the names are the same, and renewal is not due.
Else "" and craft-fc-relay-tls.yaml makes a new set.
*/}}
{{- define "onyx.craftFcRelayTls.namesKey" -}}
{{- join "," (concat (include "onyx.craftFcRelayTls.proxyNames" . | fromYamlArray) (list (include "onyx.craftFcRelayTls.clientName" .))) -}}
{{- end }}

{{- define "onyx.craftFcRelayTls.stored" -}}
{{- $old := lookup "v1" "Secret" .Release.Namespace (include "onyx.craftFcRelayTls.proxySecretName" .) | default dict -}}
{{- $oldRelay := lookup "v1" "Secret" (include "onyx.craftHostAgentNamespace" .) (include "onyx.craftFcRelayTls.relaySecretName" .) | default dict -}}
{{- $proxy := $old.data | default dict -}}
{{- $relay := $oldRelay.data | default dict -}}
{{- $annotations := dig "metadata" "annotations" dict $old -}}
{{- $renewAfter := index $annotations "onyx.app/craft-fc-relay-cert-renew-after" | default "0" | int64 -}}
{{- if and (index $proxy "ca.crt") (index $proxy "tls.crt") (index $proxy "tls.key") (index $relay "tls.crt") (index $relay "tls.key") (eq (index $proxy "ca.crt") (index $relay "ca.crt" | default "")) (eq (index $annotations "onyx.app/craft-fc-relay-names" | default "") (include "onyx.craftFcRelayTls.namesKey" .)) (lt (now | unixEpoch | int64) $renewAfter) -}}
{{- toYaml (dict "proxy" $proxy "relay" $relay "renewAfter" (toString $renewAfter) "revision" (index $annotations "onyx.app/craft-fc-relay-cert-revision" | default "0")) -}}
{{- end -}}
{{- end }}

{{/* NetworkPolicy peer: the host agent pods in their namespace. */}}
{{- define "onyx.craftFcRelayTls.agentPeer" -}}
namespaceSelector:
  matchLabels:
    kubernetes.io/metadata.name: {{ include "onyx.craftHostAgentNamespace" . }}
podSelector:
  matchLabels:
    {{- include "onyx.selectorLabels" . | nindent 4 }}
    app.kubernetes.io/component: craft-fc-host-agent
{{- end }}

{{/* sandbox-proxy pod annotation: a new chart-made relay set restarts the proxy, which loads its certificate once. */}}
{{- define "onyx.craftFcRelayTls.podAnnotations" -}}
{{- if and (include "onyx.craftFcRelayTls.enabled" .) (not (include "onyx.craftFcRelayTls.existing" .)) -}}
{{- $stored := include "onyx.craftFcRelayTls.stored" . | fromYaml -}}
onyx.app/craft-fc-relay-cert-revision: {{ (get $stored "revision" | default .Release.Revision) | toString | quote }}
{{- end -}}
{{- end }}

{{- define "onyx.craftFcAgentClient.env" -}}
{{- if include "onyx.craftFcAgentClient.secretName" . -}}
- name: SANDBOX_FC_AGENT_CLIENT_CERT_PATH
  value: /etc/onyx/craft-fc-agent-client/tls.crt
- name: SANDBOX_FC_AGENT_CLIENT_KEY_PATH
  value: /etc/onyx/craft-fc-agent-client/tls.key
- name: SANDBOX_FC_AGENT_CA_PATH
  value: /etc/onyx/craft-fc-agent-client/ca.crt
{{- with include "onyx.craftFcAgentClient.tlsServerName" . }}
- name: SANDBOX_FC_AGENT_TLS_SERVER_NAME
  value: {{ . | quote }}
{{- end }}
{{- end -}}
{{- end }}

{{/* YAML lists, for concat with the pod's own volumeMounts and volumes. */}}
{{- define "onyx.craftFcAgentClient.volumeMounts" -}}
{{- if include "onyx.craftFcAgentClient.secretName" . -}}
- name: craft-fc-agent-client
  mountPath: /etc/onyx/craft-fc-agent-client
  readOnly: true
{{- end -}}
{{- end }}

{{- define "onyx.craftFcAgentClient.volumes" -}}
{{- with include "onyx.craftFcAgentClient.secretName" . -}}
- name: craft-fc-agent-client
  secret:
    secretName: {{ . }}
    defaultMode: 0440
{{- end -}}
{{- end }}

{{/*
Key of the metrics token in auth.metricsAuth's Secret; the agent namespace
copy uses the same key.
*/}}
{{- define "onyx.craftHostAgentMetricsKey" -}}
{{- default "METRICS_AUTH_TOKEN" (dig "secretKeys" "METRICS_AUTH_TOKEN" "" ((.Values.auth | default dict).metricsAuth | default dict)) -}}
{{- end }}

{{/*
Secret with the metrics token in the agent namespace (Secrets are namespaced).
*/}}
{{- define "onyx.craftHostAgentMetricsSecret" -}}
{{- (dig "hostAgent" "metrics" "authExistingSecret" "" (.Values.craft | default dict)) | default (printf "%s-metrics-auth" (include "onyx.resourceName" (list . "craft-fc-host-agent"))) -}}
{{- end }}

{{/* Sandbox callbacks stay inside Kubernetes unless the operator sets a URL. */}}
{{- define "onyx.sandboxApiUrl" -}}
{{- (index .Values.configMap "ONYX_SERVER_URL") | default (printf "http://%s:%v" (include "onyx.serviceFqdn" (list . (include "onyx.resourceName" (list . "api-service")))) (.Values.api.service.servicePort | default 8080)) -}}
{{- end }}

{{- define "onyx.sandboxProxyHost" -}}
{{- (index .Values.configMap "SANDBOX_PROXY_HOST") | default (include "onyx.serviceFqdn" (list . (include "onyx.resourceName" (list . "sandbox-proxy")))) -}}
{{- end }}

{{- define "onyx.sandboxProxyPort" -}}
8080
{{- end }}

{{/* Sandbox egress-proxy env. Mirrors _proxy_main_container_env_vars(). */}}
{{- define "onyx.sandboxProxyEnv" -}}
{{- $proxyUrl := printf "http://sandbox-proxy:%v" .proxyPort }}
- { name: HTTPS_PROXY, value: "{{ $proxyUrl }}" }
- { name: HTTP_PROXY, value: "{{ $proxyUrl }}" }
- { name: https_proxy, value: "{{ $proxyUrl }}" }
- { name: http_proxy, value: "{{ $proxyUrl }}" }
- { name: NO_PROXY, value: "127.0.0.1,localhost,::1,[::1]" }
- { name: no_proxy, value: "127.0.0.1,localhost,::1,[::1]" }
- { name: NODE_USE_ENV_PROXY, value: "1" }
- { name: NODE_EXTRA_CA_CERTS, value: "{{ .caBundleFile }}" }
- { name: REQUESTS_CA_BUNDLE, value: "{{ .caBundleFile }}" }
- { name: SSL_CERT_FILE, value: "{{ .caBundleFile }}" }
- { name: AWS_CA_BUNDLE, value: "{{ .caBundleFile }}" }
- { name: CURL_CA_BUNDLE, value: "{{ .caBundleFile }}" }
- { name: GIT_SSL_CAINFO, value: "{{ .caBundleFile }}" }
{{- end }}

{{/*
"true" when custom CA certificates are configured, empty otherwise.
*/}}
{{- define "onyx.customCACerts.enabled" -}}
{{- if and .Values.customCACerts .Values.customCACerts.enabled -}}true{{- end -}}
{{- end }}

{{/*
Volume sourcing the custom CA certificates from a Secret or ConfigMap.
*/}}
{{- define "onyx.customCACerts.volume" -}}
{{- if include "onyx.customCACerts.enabled" . -}}
{{- if and .Values.customCACerts.secretName .Values.customCACerts.configMapName -}}
{{- fail "customCACerts.secretName and customCACerts.configMapName are mutually exclusive; set exactly one" -}}
{{- end -}}
{{- if .Values.customCACerts.secretName -}}
- name: custom-ca-certs
  secret:
    secretName: {{ .Values.customCACerts.secretName }}
{{- else if .Values.customCACerts.configMapName -}}
- name: custom-ca-certs
  configMap:
    name: {{ .Values.customCACerts.configMapName }}
{{- else -}}
{{- fail "customCACerts.enabled is true but neither customCACerts.secretName nor customCACerts.configMapName is set" -}}
{{- end -}}
{{- end -}}
{{- end }}

{{/*
Mount for the custom CA certificates. update-ca-certificates picks up
PEM files with a .crt suffix from /usr/local/share/ca-certificates.
*/}}
{{- define "onyx.customCACerts.volumeMount" -}}
{{- if include "onyx.customCACerts.enabled" . -}}
- name: custom-ca-certs
  mountPath: /usr/local/share/ca-certificates
  readOnly: true
{{- end -}}
{{- end }}

{{/*
Env vars so Python HTTP clients (which default to certifi's bundle) trust
the system bundle regenerated by update-ca-certificates.
*/}}
{{- define "onyx.customCACerts.env" -}}
{{- if include "onyx.customCACerts.enabled" . -}}
- name: REQUESTS_CA_BUNDLE
  value: /etc/ssl/certs/ca-certificates.crt
- name: SSL_CERT_FILE
  value: /etc/ssl/certs/ca-certificates.crt
{{- end -}}
{{- end }}

{{/*
Items to prepend to an exec-form container command so update-ca-certificates
runs first; sh passes the original command through via "$0" "$@".
Emits a single line ending with a comma.
*/}}
{{- define "onyx.customCACerts.commandPrefix" -}}
{{- if include "onyx.customCACerts.enabled" . -}}
"/bin/sh", "-c", "update-ca-certificates && exec \"$0\" \"$@\"",
{{- end -}}
{{- end }}

{{/*
"true" when PostgreSQL TLS settings and a CA certificate source are configured.
*/}}
{{- define "onyx.postgresTls.enabled" -}}
{{- if and .Values.postgresTls .Values.postgresTls.enabled }}true{{- end -}}
{{- end }}

{{/*
Volume sourcing the PostgreSQL server CA. The backend validates the configured
path at startup, so mount exactly the configured key at its expected filename.
*/}}
{{- define "onyx.postgresTls.volume" -}}
{{- if include "onyx.postgresTls.enabled" . -}}
{{- $tls := .Values.postgresTls -}}
{{- if and $tls.caSecretName $tls.caConfigMapName -}}
{{- fail "postgresTls.caSecretName and postgresTls.caConfigMapName are mutually exclusive; set exactly one" -}}
{{- end -}}
{{- $caPath := $tls.caMountPath | default "/etc/postgres-ca/ca.crt" -}}
{{- $caKey := $tls.caKey | default "ca.crt" -}}
- name: postgres-ca
  {{- if $tls.caSecretName }}
  secret:
    secretName: {{ $tls.caSecretName }}
    items:
      - key: {{ $caKey }}
        path: {{ base $caPath }}
  {{- else if $tls.caConfigMapName }}
  configMap:
    name: {{ $tls.caConfigMapName }}
    items:
      - key: {{ $caKey }}
        path: {{ base $caPath }}
  {{- else -}}
  {{- fail "postgresTls.enabled is true but neither postgresTls.caSecretName nor postgresTls.caConfigMapName is set" -}}
  {{- end }}
{{- end -}}
{{- end }}

{{/* Mount for the PostgreSQL server CA. */}}
{{- define "onyx.postgresTls.volumeMount" -}}
{{- if include "onyx.postgresTls.enabled" . -}}
{{- $caPath := .Values.postgresTls.caMountPath | default "/etc/postgres-ca/ca.crt" -}}
- name: postgres-ca
  mountPath: {{ dir $caPath }}
  readOnly: true
{{- end -}}
{{- end }}

{{/*
"true" when Redis TLS settings and a CA certificate source are configured.
*/}}
{{- define "onyx.redisTls.enabled" -}}
{{- $tls := .Values.redisTls | default dict -}}
{{- if hasKey $tls "enabled" -}}
{{- if eq (toString (index $tls "enabled")) "true" }}true{{- end -}}
{{- end -}}
{{- end }}

{{/*
Redis hostname verification defaults to enabled. Only an explicit Boolean false
disables it; missing, null, and invalid values keep the secure default.
*/}}
{{- define "onyx.redisTls.checkHostname" -}}
{{- $tls := .Values.redisTls | default dict -}}
{{- $checkHostname := index $tls "checkHostname" -}}
{{- if kindIs "bool" $checkHostname -}}
{{- $checkHostname -}}
{{- else -}}
true
{{- end -}}
{{- end }}

{{/*
Volume sourcing the Redis server CA. The backend uses the configured path for
REDIS_SSL_CA_CERTS, so mount exactly the configured key at its expected name.
*/}}
{{- define "onyx.redisTls.volume" -}}
{{- if include "onyx.redisTls.enabled" . -}}
{{- $tls := .Values.redisTls | default dict -}}
{{- if and $tls.caSecretName $tls.caConfigMapName -}}
{{- fail "redisTls.caSecretName and redisTls.caConfigMapName are mutually exclusive; set exactly one" -}}
{{- end -}}
{{- $caPath := $tls.caMountPath | default "/etc/ssl/certs/redis-ca.crt" -}}
{{- $caKey := $tls.caKey | default "ca.crt" -}}
- name: redis-ca
  {{- if $tls.caSecretName }}
  secret:
    secretName: {{ $tls.caSecretName }}
    items:
      - key: {{ $caKey }}
        path: {{ base $caPath }}
  {{- else if $tls.caConfigMapName }}
  configMap:
    name: {{ $tls.caConfigMapName }}
    items:
      - key: {{ $caKey }}
        path: {{ base $caPath }}
  {{- else -}}
  {{- fail "redisTls.enabled is true but neither redisTls.caSecretName nor redisTls.caConfigMapName is set" -}}
  {{- end }}
{{- end -}}
{{- end }}

{{/* Mount for the Redis server CA. */}}
{{- define "onyx.redisTls.volumeMount" -}}
{{- if include "onyx.redisTls.enabled" . -}}
{{- $tls := .Values.redisTls | default dict -}}
{{- $caPath := $tls.caMountPath | default "/etc/ssl/certs/redis-ca.crt" -}}
- name: redis-ca
  mountPath: {{ $caPath }}
  subPath: {{ base $caPath }}
  readOnly: true
{{- end -}}
{{- end }}

{{/*
Model-server variant of the custom-CA env. The model servers run on a distroless
image with no shell to run update-ca-certificates, so instead of pointing at the
merged system store they hand the mount directory to the Python entrypoint, which
concatenates the mounted roots with certifi's public roots at startup. Any key
name(s) under the mount work, and the roots stay additive to the public roots.
*/}}
{{- define "onyx.customCACerts.modelServerEnv" -}}
{{- if include "onyx.customCACerts.enabled" . -}}
- name: ONYX_CUSTOM_CA_CERTS_DIR
  value: /etc/onyx/certs
{{- end -}}
{{- end }}

{{/*
Model-server variant of the custom-CA mount: mounts the bundle directory the
entrypoint reads (no update-ca-certificates step) at the path the env above names.
*/}}
{{- define "onyx.customCACerts.modelServerVolumeMount" -}}
{{- if include "onyx.customCACerts.enabled" . -}}
- name: custom-ca-certs
  mountPath: /etc/onyx/certs
  readOnly: true
{{- end -}}
{{- end }}

{{/*
Render a volumeMounts block for the model servers, combining pod-specific mounts
with the model-server custom-CA mount.
Usage: include "onyx.modelServer.volumeMountsWithCA" (dict "ctx" . "volumeMounts" <list>)
*/}}
{{- define "onyx.modelServer.volumeMountsWithCA" -}}
{{- $ca := include "onyx.customCACerts.modelServerVolumeMount" .ctx -}}
{{- $existing := .volumeMounts -}}
{{- if or $ca $existing -}}
volumeMounts:
{{- if $existing }}
{{ toYaml $existing | nindent 2 }}
{{- end }}
{{- if $ca }}
{{ $ca | nindent 2 }}
{{- end }}
{{- end -}}
{{- end }}

{{/*
Render a volumes block combining pod-specific volumes with the model-server
custom-CA volume. Usage: include "onyx.modelServer.volumesWithCA" (dict "ctx" . "volumes" <list>)
*/}}
{{- define "onyx.modelServer.volumesWithCA" -}}
{{- $ca := include "onyx.customCACerts.volume" .ctx -}}
{{- $existing := .volumes -}}
{{- if or $ca $existing -}}
volumes:
{{- if $existing }}
{{ toYaml $existing | nindent 2 }}
{{- end }}
{{- if $ca }}
{{ $ca | nindent 2 }}
{{- end }}
{{- end -}}
{{- end }}

{{/*
Render a volumeMounts block combining pod-specific mounts with the custom CA
mount. Usage: include "onyx.volumeMountsWithCA" (dict "ctx" . "volumeMounts" <list>)
*/}}
{{- define "onyx.volumeMountsWithCA" -}}
{{- $ca := include "onyx.customCACerts.volumeMount" .ctx -}}
{{- $postgresTls := include "onyx.postgresTls.volumeMount" .ctx -}}
{{- $redisTls := include "onyx.redisTls.volumeMount" .ctx -}}
{{- $existing := .volumeMounts -}}
{{- if or $ca $postgresTls $redisTls $existing -}}
volumeMounts:
{{- if $existing }}
{{ toYaml $existing | nindent 2 }}
{{- end }}
{{- if $ca }}
{{ $ca | nindent 2 }}
{{- end }}
{{- if $postgresTls }}
{{ $postgresTls | nindent 2 }}
{{- end }}
{{- if $redisTls }}
{{ $redisTls | nindent 2 }}
{{- end }}
{{- end -}}
{{- end }}

{{/*
Render a volumes block combining pod-specific volumes with the custom CA
volume. Usage: include "onyx.volumesWithCA" (dict "ctx" . "volumes" <list>)
*/}}
{{- define "onyx.volumesWithCA" -}}
{{- $ca := include "onyx.customCACerts.volume" .ctx -}}
{{- $postgresTls := include "onyx.postgresTls.volume" .ctx -}}
{{- $redisTls := include "onyx.redisTls.volume" .ctx -}}
{{- $existing := .volumes -}}
{{- if or $ca $postgresTls $redisTls $existing -}}
volumes:
{{- if $existing }}
{{ toYaml $existing | nindent 2 }}
{{- end }}
{{- if $ca }}
{{ $ca | nindent 2 }}
{{- end }}
{{- if $postgresTls }}
{{ $postgresTls | nindent 2 }}
{{- end }}
{{- if $redisTls }}
{{ $redisTls | nindent 2 }}
{{- end }}
{{- end -}}
{{- end }}

{{/* Set = used as-is, empty = chart default, null = no probe (Helm drops null keys). */}}
{{- define "onyx.readinessProbe" -}}
{{- if hasKey .values "readinessProbe" }}
{{- with (.values.readinessProbe | default (merge (dict "periodSeconds" 10 "timeoutSeconds" 5 "failureThreshold" 3) .handler)) }}
readinessProbe:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end }}
{{- end }}

{{/* Native sleep action: the web image has no shell or sleep binary. */}}
{{- define "onyx.preStopSleep" -}}
{{- $seconds := int (.values.preStopSleepSeconds | default 0) }}
{{- if and (gt $seconds 0) (semverCompare ">=1.30.0-0" .ctx.Capabilities.KubeVersion.Version) }}
lifecycle:
  preStop:
    sleep:
      seconds: {{ $seconds }}
{{- end }}
{{- end }}

{{/*
Whether the chart runs the bundled object store. Unset follows minio.enabled, so
an install on external object storage (minio.enabled: false) is left as it is.
*/}}
{{- define "onyx.objectStore.enabled" -}}
{{- $objectStore := .Values.objectStore | default dict -}}
{{- if kindIs "bool" $objectStore.enabled -}}
{{- $objectStore.enabled -}}
{{- else -}}
{{- .Values.minio.enabled | default false -}}
{{- end -}}
{{- end }}

{{/*
objectStore values over the defaults below. `helm upgrade --reuse-values` swaps
the chart's values.yaml for the old release's values, which have no objectStore,
so the templates must not depend on values.yaml for these keys.
*/}}
{{- define "onyx.objectStore.values" -}}
{{- $minioPersistence := .Values.minio.persistence | default dict -}}
{{- $defaults := dict
  "image" (dict "repository" "chrislusf/seaweedfs" "tag" "4.47@sha256:ce9e796f1fe6f06968f4c04bdaf8f678dad9c8acdfef3d244133d71bfa6bf882" "pullPolicy" "IfNotPresent")
  "service" (dict "port" 8333)
  "persistence" (dict "size" (dig "size" "30Gi" $minioPersistence) "storageClass" (dig "storageClass" "" $minioPersistence) "annotations" dict)
  "resources" (dict "requests" (dict "cpu" "100m" "memory" "256Mi") "limits" (dict "memory" "2Gi"))
  "podSecurityContext" (dict "runAsNonRoot" true "runAsUser" 1000 "runAsGroup" 1000 "fsGroup" 1000 "fsGroupChangePolicy" "OnRootMismatch" "seccompProfile" (dict "type" "RuntimeDefault"))
  "securityContext" (dict "allowPrivilegeEscalation" false "readOnlyRootFilesystem" true "capabilities" (dict "drop" (list "ALL")))
  "podAnnotations" dict
  "podLabels" dict
  "nodeSelector" dict
  "tolerations" list
  "affinity" dict
  "priorityClassName" ""
  "legacyCopy" (dict "enabled" true "settleSeconds" 600 "workers" 16 "backoffLimit" 20 "resources" (dict "requests" (dict "cpu" "100m" "memory" "256Mi") "limits" (dict "memory" "1Gi")) "nodeSelector" dict "tolerations" list "affinity" dict)
-}}
{{- $user := .Values.objectStore | default dict -}}
{{- $merged := mergeOverwrite $defaults (deepCopy $user) -}}
{{- /* A merge cannot clear a default, and OpenShift needs podSecurityContext: {}. */ -}}
{{- range $key := list "podSecurityContext" "securityContext" "resources" -}}
{{- if hasKey $user $key -}}
{{- $_ := set $merged $key (get $user $key) -}}
{{- end -}}
{{- end -}}
{{- $userCopy := $user.legacyCopy | default dict -}}
{{- if hasKey $userCopy "resources" -}}
{{- $_ := set $merged.legacyCopy "resources" $userCopy.resources -}}
{{- end -}}
{{- toYaml $merged -}}
{{- end }}

{{- define "onyx.clusterDomain" -}}
{{- .Values.global.clusterDomain | default "cluster.local" -}}
{{- end }}

{{/* <service>.<release namespace>.svc.<cluster domain> */}}
{{- define "onyx.serviceFqdn" -}}
{{- $ctx := index . 0 -}}
{{- printf "%s.%s.svc.%s" (index . 1) $ctx.Release.Namespace (include "onyx.clusterDomain" $ctx) -}}
{{- end }}

{{/*
Host of a bundled store Service in S3_ENDPOINT_URL. Firecracker host agents
upload to the presigned URL host from their own namespace, so with Firecracker
it is the FQDN; otherwise the short name.
*/}}
{{- define "onyx.bundledStoreHost" -}}
{{- $ctx := index . 0 -}}
{{- if include "onyx.craftFcEnabled" $ctx -}}
{{- include "onyx.serviceFqdn" (list $ctx (index . 1)) -}}
{{- else -}}
{{- index . 1 -}}
{{- end -}}
{{- end }}

{{/* The bundled object store's Service name and S3 endpoint. */}}
{{- define "onyx.objectStore.endpoint" -}}
{{- $objectStore := include "onyx.objectStore.values" . | fromYaml -}}
{{- printf "http://%s:%v" (include "onyx.resourceName" (list . "object-store")) $objectStore.service.port -}}
{{- end }}

{{/* S3_ENDPOINT_URL of the bundled object store. */}}
{{- define "onyx.objectStore.s3Endpoint" -}}
{{- $objectStore := include "onyx.objectStore.values" . | fromYaml -}}
{{- printf "http://%s:%v" (include "onyx.bundledStoreHost" (list . (include "onyx.resourceName" (list . "object-store")))) $objectStore.service.port -}}
{{- end }}

{{/*
Holds a pod until the bundled object store's Service answers, so the api's
startup bucket check and the legacy copy do not crash-loop while it starts.
Uses the app image and the guarded container's resources and securityContext,
so mirrors, admission and the pod's request stay the same. It renders into the
legacy copy pod, so any edit here reruns the copy.
*/}}
{{- define "onyx.objectStore.waitInitContainer" -}}
{{- $ctx := .ctx -}}
- name: wait-for-object-store
  image: "{{ $ctx.Values.api.image.repository }}:{{ $ctx.Values.api.image.tag | default (include "onyx.appVersion" $ctx) }}"
  imagePullPolicy: {{ $ctx.Values.global.pullPolicy }}
  command:
    - python
    - -c
    - |
      import http.client
      import time
      import urllib.request
      url = "{{ include "onyx.objectStore.endpoint" $ctx }}/healthz"
      while True:
          try:
              urllib.request.urlopen(url, timeout=5).close()
              break
          except (OSError, http.client.HTTPException) as e:
              print(f"Waiting for the object store at {url}: {e}", flush=True)
              time.sleep(3)
  resources:
    {{- toYaml .resources | nindent 4 }}
  securityContext:
    {{- include "onyx.containerSecurityContext" .securityContext | nindent 4 }}
{{- end }}

{{/* The app's S3 key pair, which is also the object store's admin identity. */}}
{{- define "onyx.objectStore.credentialEnv" -}}
{{- $auth := .Values.auth.objectstorage -}}
- name: AWS_ACCESS_KEY_ID
  valueFrom:
    secretKeyRef:
      name: {{ include "onyx.secretName" $auth }}
      key: {{ $auth.secretKeys.S3_AWS_ACCESS_KEY_ID | default "s3_aws_access_key_id" }}
- name: AWS_SECRET_ACCESS_KEY
  valueFrom:
    secretKeyRef:
      name: {{ include "onyx.secretName" $auth }}
      key: {{ $auth.secretKeys.S3_AWS_SECRET_ACCESS_KEY | default "s3_aws_secret_access_key" }}
{{- end }}

{{/*
The legacy-minio-copy Job's pod. Scheduling falls back to api's. The Job is named
by this template's hash, so comments here are template comments, or a reworded
comment would rerun the copy.
*/}}
{{- define "onyx.objectStore.legacyCopyPod" -}}
{{- $ctx := .ctx -}}
{{- $copy := .copy -}}
{{- /* Without the chart version, so a chart-only upgrade keeps the same Job name. */ -}}
metadata:
  labels:
    {{- include "onyx.selectorLabels" $ctx | nindent 4 }}
    app: legacy-minio-copy
spec:
  restartPolicy: OnFailure
  {{- with $ctx.Values.imagePullSecrets }}
  imagePullSecrets:
    {{- toYaml . | nindent 4 }}
  {{- end }}
  serviceAccountName: {{ include "onyx.serviceAccountName" $ctx }}
  securityContext:
    {{- toYaml $ctx.Values.api.podSecurityContext | nindent 4 }}
  {{- with ($copy.nodeSelector | default $ctx.Values.api.nodeSelector) }}
  nodeSelector:
    {{- toYaml . | nindent 4 }}
  {{- end }}
  {{- with ($copy.affinity | default $ctx.Values.api.affinity) }}
  affinity:
    {{- toYaml . | nindent 4 }}
  {{- end }}
  {{- with ($copy.tolerations | default $ctx.Values.api.tolerations) }}
  tolerations:
    {{- toYaml . | nindent 4 }}
  {{- end }}
  {{- /* Waiting here keeps the copy's retries for real copy failures. */}}
  initContainers:
    {{- include "onyx.objectStore.waitInitContainer" (dict "ctx" $ctx "resources" $copy.resources "securityContext" $ctx.Values.api.securityContext) | nindent 4 }}
  containers:
    - name: legacy-minio-copy
      image: "{{ $ctx.Values.api.image.repository }}:{{ $ctx.Values.api.image.tag | default (include "onyx.appVersion" $ctx) }}"
      imagePullPolicy: {{ $ctx.Values.global.pullPolicy }}
      command: ["python", "-m", "onyx.file_store.legacy_copy"]
      {{- /* The same config and secrets as the app, so the copy reaches both stores as it does. */}}
      envFrom:
        - configMapRef:
            name: {{ $ctx.Values.config.envConfigMapName }}
        {{- with $ctx.Values.extraEnvFromSecret }}
        - secretRef:
            name: {{ . }}
        {{- end }}
      env:
        {{- include "onyx.envSecrets" $ctx | nindent 8 }}
        {{- with include "onyx.customCACerts.env" $ctx }}
        {{- . | nindent 8 }}
        {{- end }}
        {{- with $ctx.Values.api.extraEnv }}
        {{- toYaml . | nindent 8 }}
        {{- end }}
        - name: LEGACY_COPY_SETTLE_SECONDS
          value: {{ $copy.settleSeconds | quote }}
        - name: LEGACY_COPY_WORKERS
          value: {{ $copy.workers | quote }}
      resources:
        {{- toYaml $copy.resources | nindent 8 }}
      securityContext:
        {{- include "onyx.containerSecurityContext" $ctx.Values.api.securityContext | nindent 8 }}
      {{- /* The api's files too, such as a CA bundle its extraEnv points at. */}}
      {{- $tmpMount := dict "name" "tmp" "mountPath" "/tmp" }}
      {{- include "onyx.renderVolumeMounts" (dict "ctx" $ctx "volumeMounts" (prepend ($ctx.Values.api.volumeMounts | default list) $tmpMount)) | nindent 6 }}
  {{- $tmpVolume := dict "name" "tmp" "emptyDir" dict }}
  {{- include "onyx.renderVolumes" (dict "ctx" $ctx "volumes" (prepend ($ctx.Values.api.volumes | default list) $tmpVolume)) | nindent 2 }}
{{- end }}

{{/*
The legacy-minio-copy Job's name, empty when the Job does not render. The name
changes with the pod template or retry limit, since a Job's pod template is
immutable.
*/}}
{{- define "onyx.objectStore.legacyCopyJobName" -}}
{{- $objectStore := include "onyx.objectStore.values" . | fromYaml -}}
{{- if and (eq (include "onyx.objectStore.enabled" .) "true") .Values.minio.enabled $objectStore.legacyCopy.enabled -}}
{{- $copy := $objectStore.legacyCopy -}}
{{- $podTemplate := include "onyx.objectStore.legacyCopyPod" (dict "ctx" . "copy" $copy) -}}
{{- printf "%s-%s" (include "onyx.resourceName" (list . "legacy-minio-copy") | trunc 54 | trimSuffix "-") (printf "%s\n%v" $podTemplate $copy.backoffLimit | sha256sum | trunc 8) -}}
{{- end -}}
{{- end }}

{{/*
"true" when the chart deploys a docconversion worker. The worker runs the
celery_shared image, and Onyx images before v6.0.0 do not have it, so the
chart deploys none for them. A "latest" tag is the chart appVersion
(onyx.craftAppVersionIsLatest).
*/}}
{{- define "onyx.docconversion.deployed" -}}
{{- $worker := .Values.celery_worker_docconversion -}}
{{- $tag := toString (dig "image" "tag" "" (.Values.celery_shared | default dict) | default (include "onyx.appVersion" .)) -}}
{{- if eq (trimSuffix "-dev" $tag) "latest" -}}{{- $tag = toString .Chart.AppVersion -}}{{- end -}}
{{- if and .Values.vectorDB.enabled (not (include "onyx.craftPreV6Version" $tag)) (or $worker.autoscaling.enabled (gt (int $worker.replicaCount) 0)) -}}
true
{{- end -}}
{{- end }}
