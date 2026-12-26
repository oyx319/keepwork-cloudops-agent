FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1
WORKDIR /app
COPY cloudops/__init__.py cloudops/
COPY cloudops/alerts/ cloudops/alerts/
RUN mkdir /state && chown 10001:10001 /state && chmod 0700 /state
USER 10001:10001
HEALTHCHECK --interval=30s --timeout=5s CMD ["python","-m","cloudops.alerts","alive"]
ENTRYPOINT ["python","-m","cloudops.alerts"]
CMD ["--help"]
