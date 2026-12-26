FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1
WORKDIR /app
COPY requirements.lock .
RUN python -m pip install --no-cache-dir -r requirements.lock && python -m pip check
COPY cloudops/ cloudops/
COPY skills/ skills/
COPY deploy/console/ pc/
COPY deploy/pc.example.json .
COPY config.example.json .
RUN useradd --uid 10001 --create-home agent && mkdir -m 0700 runtime vault-keys bridge /recovery && chown agent:agent runtime vault-keys bridge /recovery
USER agent
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=4s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3)"
CMD ["python","-m","cloudops","serve"]
