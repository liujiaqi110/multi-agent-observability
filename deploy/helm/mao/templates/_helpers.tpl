{{/* Image reference */}}
{{- define "mao.image" -}}
{{ printf "%s:%s" .Values.image.repository .Values.image.tag }}
{{- end }}

{{/* Common labels */}}
{{- define "mao.labels" -}}
app.kubernetes.io/name: mao
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}

{{/* Fixed production settings + operator-provided env (values.env) */}}
{{- define "mao.env" -}}
- name: MAO_ENV
  value: production
- name: MAO_AUTO_MIGRATE
  value: "0"
- name: MAO_INPROCESS_WORKER
  value: "0"
- name: MAO_ALLOW_FAULT_INJECTION
  value: "0"
- name: PROMETHEUS_MULTIPROC_DIR
  value: /tmp/prom
{{- range $k, $v := .Values.env }}
- name: {{ $k }}
  value: {{ $v | quote }}
{{- end }}
{{- end }}

{{/* Restricted pod security. The image USER is a name ("mao"), so the numeric UID must be explicit, otherwise the
     kubelet cannot verify runAsNonRoot and refuses to start the container. */}}
{{- define "mao.podSecurity" -}}
runAsNonRoot: true
runAsUser: 10001
runAsGroup: 10001
fsGroup: 10001
seccompProfile:
  type: RuntimeDefault
{{- end }}

{{- define "mao.containerSecurity" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: [ALL]
{{- end }}
