# webmail-devsecops

A small Flask webmail with a DevSecOps pipeline (Gitleaks, Semgrep, Trivy, pytest, OWASP ZAP, k6) and an observability stack (Prometheus, Alertmanager, Loki, Tempo, Grafana). Full guide: `../WALKTHROUGH.md`.

## Run it (Windows, Docker Desktop)

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

The script prints the URLs and passwords (they come from `.env`):

| What | URL | Login |
|---|---|---|
| Webmail | http://localhost:8080 | `alice@lab.local` or `bob@lab.local`, password = `SEED_PASSWORD` in `.env` |
| Grafana | http://localhost:3000 | `admin`, password = `GRAFANA_ADMIN_PASSWORD` in `.env` |
| Mailpit | http://localhost:8025 | none |
| Prometheus / Alertmanager | http://localhost:9090 / http://localhost:9093 | none |

On Linux: `cp .env.example .env`, edit it, then `docker compose up -d --build`.

Do not run `python app/app.py` directly. It needs the environment and services that Compose provides.

## Run the tests

```powershell
docker run --rm -v "${PWD}/app:/app" -w /app -e PYTHONDONTWRITEBYTECODE=1 python:3.12-slim sh -c "pip install -q -r requirements.txt pytest && pytest -v -p no:cacheprovider"
```

## Stop

```powershell
docker compose down
```
