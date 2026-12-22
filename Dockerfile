FROM python:3.12-slim
# Python standard library only, no extra packages.
# The code is NOT baked into the image but mounted as a volume (./app -> /app, see docker-compose.yml).
# Code update = replace files; the process detects the change and restarts (rct_reload.py).
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DB_PATH=/data/rct.sqlite
EXPOSE 8899 8087
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8087/health',timeout=3)"
CMD ["python", "rct_sniffer.py"]
