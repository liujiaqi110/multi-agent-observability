# ---- frontend build ----
FROM node:22-alpine AS web
WORKDIR /web
RUN corepack enable
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm run build

# ---- python app ----
# D-055 (rc.2): Alpine base. Trivy on the Debian slim base: 0 critical / 54 high (OS packages, mostly without
# upstream fix); on Alpine: 0 after the upgrades below and removing pip. Same test suite result on both.
FROM python:3.12-alpine AS app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
RUN apk upgrade --no-cache && pip install --upgrade "pip>=26.2" "setuptools>=78.1.1"
COPY pyproject.toml README.md ./
COPY src ./src
# D-051: runtime dependencies only (the image used to ship pytest, ruff, bandit, playwright and the test suite)
# D-055: no package manager in the production image. pip is only needed to build it; its vendored
# setuptools 70.3.0 metadata was the last Trivy finding, and pip in a running container lets an intruder install tools.
RUN pip install -e . && python -m pip uninstall -y pip
COPY datasets ./datasets
COPY experiments/gates.yaml ./experiments/gates.yaml
COPY configs ./configs
COPY --from=web /web/dist ./frontend/dist
RUN addgroup -g 10001 mao && adduser -D -u 10001 -G mao mao && mkdir -p /app/data /app/experiments/runs && chown -R mao /app
USER mao
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=12 CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health').status==200 else 1)"
CMD ["python", "-m", "agent_observability", "serve", "--host", "0.0.0.0", "--port", "8000"]

# ---- test image (CI only; never deployed): the production image + dev tools + tests ----
FROM app AS test
USER root
RUN python -m ensurepip && python -m pip install --upgrade "pip>=26.2" && python -m pip install -e ".[dev]"
COPY tests ./tests
COPY experiments ./experiments
COPY sdk ./sdk
COPY deploy ./deploy
COPY docker-compose.prod.yml ./
COPY docs ./docs
COPY .github ./.github
RUN chown -R mao /app
USER mao
