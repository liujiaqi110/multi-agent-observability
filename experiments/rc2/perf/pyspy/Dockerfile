# profiling sidecar (never deployed): attaches to a target container's PID namespace with SYS_PTRACE
FROM python:3.12-slim
RUN pip install --no-cache-dir "py-spy==0.4.1"
ENTRYPOINT ["py-spy"]
