# BuildKit can replace the wheelhouse stub with a local named build context.
ARG PYTHON_IMAGE=python:3.12-slim
FROM scratch AS wheelhouse
COPY requirements.lock /
FROM ${PYTHON_IMAGE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1 CLOUDOPS_CONFIG=/app/console.json
# An empty value fails validation. The web service must set its exact DNS name.
ENV CLOUDOPS_CONSOLE_HOST=""
WORKDIR /app
COPY requirements.lock .
RUN --mount=type=bind,from=wheelhouse,target=/wheels \
    if ls /wheels/*.whl >/dev/null 2>&1; then export PIP_NO_INDEX=1 PIP_FIND_LINKS=/wheels; fi && \
    python -m pip install --no-cache-dir -r requirements.lock && python -m pip check

# Explicit source allowlist. No alert worker, CLI, example identities or deployment scripts.
COPY cloudops/__init__.py cloudops/agent_secrets.py cloudops/app.py cloudops/store.py cloudops/vault.py cloudops/
COPY cloudops/agents/ cloudops/agents/
COPY cloudops/integrations/ cloudops/integrations/
COPY cloudops/policies/ cloudops/policies/
COPY cloudops/providers/ cloudops/providers/
COPY cloudops/rsi/ cloudops/rsi/
COPY cloudops/workflows/ cloudops/workflows/
COPY skills/ skills/
COPY deploy/console/ pc/
COPY deploy/console.server.json console.json
RUN useradd --uid 10001 --create-home agent && mkdir -m 0700 runtime vault-keys bridge && chown agent:agent runtime vault-keys bridge
USER 10001:10001
CMD ["python","-m","uvicorn","pc.web:app","--host","0.0.0.0","--port","8443","--no-proxy-headers","--no-access-log","--no-server-header","--ssl-certfile","/cert/server.crt","--ssl-keyfile","/cert/server.key","--ssl-ca-certs","/cert/ca.crt","--ssl-cert-reqs","2"]
