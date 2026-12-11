# webmail-devsecops

An integrated **DevSecOps + Observability** platform built around a small Flask webmail.

- **Security in the pipeline:** every change is checked by Gitleaks, Semgrep, Trivy, pytest, OWASP ZAP and k6. A policy gate blocks risky changes.
- **Monitoring of the running app:** Prometheus, Loki, Tempo and Grafana collect metrics, logs and traces. Alertmanager emails the alerts.
- **One shared view:** security results also become Prometheus metrics, so the same dashboards and alerts cover security, availability and performance.

---

## Contents
1. [Quick start](#1-quick-start)
2. [Architecture](#2-architecture)
3. [The application](#3-the-application)
4. [CI/CD pipeline and security policy](#4-cicd-pipeline-and-security-policy)
5. [Security tools configuration](#5-security-tools-configuration)
6. [Observability: metrics, logs, traces](#6-observability-metrics-logs-traces)
7. [Dashboards](#7-dashboards)
8. [Alerts and notifications](#8-alerts-and-notifications)
9. [Tests and validation scenarios](#9-tests-and-validation-scenarios)
10. [Results](#10-results)
11. [Repository layout](#11-repository-layout)
12. [Known limits](#12-known-limits)
13. [Troubleshooting](#13-troubleshooting)

---

## 1. Quick start

**Needs:** Docker Desktop (Windows) or Docker Engine + the compose plugin (Linux), and Git.

### Windows
```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

The script:
1. starts Docker Desktop if needed;
2. on the first run, creates `.env` with random secrets;
3. builds and starts the 12 containers;
4. waits until the webmail is healthy, then prints the URLs and passwords.

Add `-HidePasswords` when your screen is shared or recorded. The script then prints where the passwords are instead of the passwords.

### Linux
```bash
cp .env.example .env      # then change every value
docker compose up -d --build
```

### URLs and logins
| Service | URL | Login |
|---|---|---|
| Webmail | http://localhost:8080 | `alice@lab.local` or `bob@lab.local`, password = `SEED_PASSWORD` in `.env` |
| Grafana | http://localhost:3000 | `admin`, password = `GRAFANA_ADMIN_PASSWORD` in `.env` |
| Mailpit (sent mail + alert emails) | http://localhost:8025 | none |
| Prometheus | http://localhost:9090 | none |
| Alertmanager | http://localhost:9093 | none |
| Pushgateway | http://127.0.0.1:9091 (local only) | none |

### Stop
```powershell
docker compose down        # add -v to also delete the data
```

Do not run `python app/app.py` on its own: it needs the environment variables and the services that Compose provides.

---

## 2. Architecture

```
            ┌──────────────── Block 1: security in CI/CD (GitHub Actions, self-hosted runner) ───────────────┐
 git push → │ Gitleaks · Semgrep · Trivy fs · pytest → build + Trivy image → deploy → OWASP ZAP → k6           │
            │                 every result → security/gate.sh → BLOCK / WARN / REPORT                         │
            └───────────────────────────────────────────┬────────────────────────────────────────────────────┘
                                                        │ gate results (Pushgateway)
 ┌───────────── Block 2: deployment (Docker Compose) ───▼───────── Block 3: observability ──────────────────┐
 │ webmail (Flask + gunicorn) ──metrics──► Prometheus ◄── node-exporter · cAdvisor · Blackbox · Pushgateway │
 │        │      └──traces (OTLP)──► Tempo                │                                                │
 │        └──JSON logs──► Alloy ──► Loki                  ├──► Grafana (dashboards; Loki ↔ Tempo by trace_id)│
 │        └──SMTP──► Mailpit ◄── emails ◄── Alertmanager ◄─┘ alert rules                                    │
 └─────────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

All 12 containers run on one Docker network (`devsecops_net`).

### Why these tools
| Need | Tool | Why |
|---|---|---|
| CI/CD | GitHub Actions + self-hosted runner | The pipeline lives next to the code. A runner on the lab machine can deploy the app and attack it with ZAP and k6. |
| Secret scanning | Gitleaks | Fast, and scans the whole git history: a deleted secret is still in old commits. |
| SAST | Semgrep | Readable rules, ready-made Python and Flask packs, and easy custom rules. |
| SCA + container scan | Trivy | One tool for both dependency and OS-package CVEs. |
| DAST | OWASP ZAP | The open-source standard for attacking a running web app. Can scan while logged in. |
| Load test | k6 | Test as code, with pass/fail thresholds. Writes results to Prometheus. |
| Metrics | Prometheus | Standard for metrics and alert rules. Pull model plus a Pushgateway for short CI jobs. |
| Logs | Loki + Alloy | Cheap log storage, queried from Grafana. Alloy collects container logs. |
| Traces | Tempo + OpenTelemetry | Shows the path of one request. Linked to logs by `trace_id`. |
| Dashboards | Grafana | One place for metrics, logs and traces. |
| Notifications | Alertmanager → Mailpit | Routes alerts by severity. Mailpit catches the emails locally. |

---

## 3. The application

A Flask webmail (`app/app.py`), served by gunicorn (1 worker, 8 threads), with SQLite storage.

**Features:** login, inbox, search, compose, read. Each sent mail is also relayed over SMTP to Mailpit.

**Built-in protections:**
- Parameterized SQL queries (no SQL injection).
- Every query filters on the logged-in user, so no one can read another user's mail (no IDOR).
- Hashed passwords (Werkzeug).
- Session cookie: HttpOnly, SameSite=Lax.
- Security headers: `Content-Security-Policy: default-src 'self'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`.
- The container runs as a non-root user, and its OS packages are upgraded at build time.

**Observability built in:**
- `/metrics`: request count, latency histogram, failed logins.
- `/health`: health check.
- JSON logs with a `trace_id`.
- OpenTelemetry traces.

---

## 4. CI/CD pipeline and security policy

File: [`.github/workflows/devsecops.yml`](.github/workflows/devsecops.yml). It runs on every push and on pull requests to `main`.

| # | Job | Tool | Runs after |
|---|---|---|---|
| 1 | Secret scanning | Gitleaks | — |
| 1 | SAST | Semgrep | — |
| 1 | SCA | Trivy fs | — |
| 1 | Unit + security tests | pytest | — |
| 2 | Build image + scan | Trivy image | all 4 jobs above |
| 3 | Deploy to test environment | Docker Compose | image |
| 4 | DAST | OWASP ZAP (logged in) | deploy |
| 5 | Load test | k6 | DAST |

**Policy gate** ([`security/gate.sh`](security/gate.sh)), called with each scanner's finding counts:

| Severity | Decision | Effect |
|---|---|---|
| Critical / High | **BLOCK** | exit 1: the job fails and the next jobs don't run |
| Medium | **WARN** | passes, shown in the job summary and in Grafana |
| Low | **REPORT** | passes, recorded |

The gate also pushes `security_findings`, `security_gate_blocked` and `security_scan_timestamp_seconds` to the Pushgateway, so Prometheus and Grafana see every scan.

**Branch protection on `main`:** a pull request is required, the checks must pass, and force-push is disabled.

**GitHub Actions secrets** (the same values as `.env`): `SECRET_KEY`, `SEED_PASSWORD`, `GRAFANA_ADMIN_PASSWORD`.

**The image is built with `--pull --no-cache`,** so each build gets the latest OS security fixes instead of reusing an old cached layer.

### The self-hosted runner
The jobs run on the lab machine, so they can deploy the stack and reach it on `127.0.0.1`. The runner is a Docker container built from [`runner/Dockerfile`](runner/Dockerfile): the official runner image plus Gitleaks, Semgrep, Trivy and jq.

```powershell
gh auth login                                                            # once
powershell -ExecutionPolicy Bypass -File .\runner\start-runner.ps1       # build, register and start the runner "lab-pc"
docker logs -f gh-runner                                                 # "Listening for Jobs" = ready
```

- It uses `--network host` (so `127.0.0.1:8080` and `:9091` work as on the machine).
- `/tmp/runner` is mounted at the same path, so the jobs' `docker run -v $PWD/...` see the checkout.
- It runs as root (it drives Docker) and restarts with Docker Desktop.
- Each run on `main` redeploys the local lab (the test environment).
- Jobs wait in the queue while the PC or Docker Desktop is off.
- Re-run a pipeline: `gh run rerun <run-id>`, or Actions → DevSecOps pipeline → Run workflow.
- Remove it: `docker rm -f gh-runner; docker volume rm gh-runner-data`, then delete the runner in Settings → Actions → Runners.

---

## 5. Security tools configuration

| Type | Tool | Configuration |
|---|---|---|
| Secret scanning | Gitleaks | Full history (`fetch-depth: 0`) |
| SAST | Semgrep | `p/python` + `p/flask` + custom rules in [`.semgrep/webmail-rules.yml`](.semgrep/webmail-rules.yml) (flags any SQL query built from a variable, f-string or concatenation) |
| SCA | Trivy fs | Scans `app/requirements.txt` |
| Container | Trivy image | `--scanners vuln --ignore-unfixed` (blocks only on flaws that have a fix) |
| DAST | OWASP ZAP | `zap-full-scan.py` against the deployed app, with a logged-in session cookie |
| Performance | k6 | [`load/k6-webmail.js`](load/k6-webmail.js): ramps up to 30 users over 3 min; fails if p95 ≥ 500 ms or errors ≥ 1% |

Reports are saved as job artifacts (`report-gitleaks`, `report-semgrep`, …).

---

## 6. Observability: metrics, logs, traces

| Signal | Source → collector | Config |
|---|---|---|
| App metrics | webmail `/metrics` → Prometheus | [`monitoring/prometheus/prometheus.yml`](monitoring/prometheus/prometheus.yml) |
| Host metrics | node-exporter → Prometheus | same |
| Container metrics | cAdvisor → Prometheus | same |
| External availability (as a user) | Blackbox probes `/health` and `/login` | same |
| Security scan results | `gate.sh` → Pushgateway → Prometheus | same |
| Logs | container stdout (JSON) → Alloy → Loki | [`monitoring/alloy/config.alloy`](monitoring/alloy/config.alloy) |
| Traces | OpenTelemetry (in the app) → Tempo | [`monitoring/tempo/tempo.yml`](monitoring/tempo/tempo.yml) |
| Grafana data sources | Prometheus, Loki, Tempo (log ↔ trace link by `trace_id`) | [`monitoring/grafana/provisioning/datasources/datasources.yml`](monitoring/grafana/provisioning/datasources/datasources.yml) |

---

## 7. Dashboards

They load automatically when Grafana starts ([`provisioning/dashboards/dashboards.yml`](monitoring/grafana/provisioning/dashboards/dashboards.yml)).

| Dashboard | File | Shows |
|---|---|---|
| **Security posture** | [`security-posture.json`](monitoring/grafana/dashboards/security-posture.json) | Critical/High and Medium findings per scanner, gate status (PASS/BLOCK), trend, minutes since last scan, failed logins, 4xx errors |
| **Webmail: Availability, Performance & UX** | [`webmail-overview.json`](monitoring/grafana/dashboards/webmail-overview.json) | Availability (SLA %), error rate, Apdex, requests/s, latency p50/p95/p99, CPU, RAM, logs |

You can also import the community dashboard *Node Exporter Full* (ID 1860) for the host.

---

## 8. Alerts and notifications

Rules: [`monitoring/prometheus/rules.yml`](monitoring/prometheus/rules.yml)

| Alert | Fires when | Severity |
|---|---|---|
| WebmailDown | A Blackbox probe fails for 1 min | critical |
| HighLatencyP95 | p95 latency > 500 ms for 2 min | warning |
| HighErrorRate | 5xx responses > 5% for 2 min | critical |
| WebmailHighCPU | App CPU > 80% for 2 min | warning |
| WebmailHighMemory | App RAM > 400 MB for 2 min | warning |
| TrafficAnomaly | Traffic is more than 3 standard deviations from its 1-hour average (z-score) for 2 min | warning |
| BruteForceSuspected | More than 20 failed logins in 5 min | high |
| SecurityGateBlocked | A scanner's gate returned BLOCK | high |

Routing: [`monitoring/alertmanager/alertmanager.yml`](monitoring/alertmanager/alertmanager.yml)
- critical / high → **soc@lab.local**
- everything else → **ops@lab.local**

The emails arrive in Mailpit (http://localhost:8025). A **RESOLVED** email follows when the problem is fixed.

---

## 9. Tests and validation scenarios

### Unit + security tests (pytest)
```powershell
docker run --rm -v "${PWD}/app:/app" -w /app -e PYTHONDONTWRITEBYTECODE=1 python:3.12-slim sh -c "pip install -q -r requirements.txt pytest && pytest -v -p no:cacheprovider"
```

| Test | Checks that |
|---|---|
| `test_login_required` | `/inbox` without a login redirects to the login page |
| `test_wrong_password_rejected` | A wrong password gets 401 |
| `test_send_and_search` | Sending and searching mail work |
| `test_search_cannot_read_other_mailboxes` | A SQL injection in the search box (`%' OR recipient LIKE '%`) does **not** show other users' mail |
| `test_cannot_read_other_users_message_by_id` | Changing the message number in the URL does **not** show other users' mail (IDOR) |

### Validation scenarios
| Scenario | How | Expected |
|---|---|---|
| A. SAST blocks a vulnerability | In `app/app.py`, build the inbox search SQL with an f-string, then run pytest and Semgrep | `test_search_cannot_read_other_mailboxes` fails, Semgrep reports 1 High, gate BLOCK, **SecurityGateBlocked** alert + email |
| B. Secret leak | Commit a fake token | Gitleaks finds it, gate BLOCK |
| C. Vulnerable dependency | Add `PyYAML==5.3` to `app/requirements.txt` | Trivy fs reports 2 Critical, gate BLOCK |
| D. Deployment + DAST | Pipeline jobs `deploy-test` + `dast` | ZAP: 0 High → WARN |
| E. Load test | k6 (below), then watch the Webmail dashboard | p95 < 500 ms, 0% errors |
| F. Outage | `docker stop webmail`, wait 1–2 min, then `docker start webmail` | **WebmailDown** + email, then RESOLVED |
| G. Brute force | Enter 25 wrong passwords at http://localhost:8080 | **BruteForceSuspected** + email to soc@ |

Run the gate by hand (Git Bash), as the pipeline does:
```bash
bash security/gate.sh semgrep 0 1 0 0   # 1 High → BLOCK
bash security/gate.sh semgrep 0 0 0 0   # clean → alert resolves
```

Run the load test against the local stack:
```powershell
Get-Content load\k6-webmail.js | docker run --rm -i --network devsecops_net -e SEED_PASSWORD=<password from .env> -e K6_PROMETHEUS_RW_SERVER_URL=http://prometheus:9090/api/v1/write grafana/k6 run -o experimental-prometheus-rw -
```

Follow one request end to end: Grafana → Explore → Loki → `{container="webmail"} | json`, then click a `trace_id` to open the trace in Tempo.

---

## 10. Results

First full GitHub Actions run on the self-hosted runner (11 Dec 2026): **all 8 jobs green** in about 12 min.

| Check | Result | Gate |
|---|---|---|
| pytest | 5/5 passed | PASS |
| Gitleaks (full history) | 0 leaks | PASS |
| Semgrep | 0 findings | PASS |
| Trivy fs | 0 Critical/High, 2 Low | PASS |
| Trivy image | 0 Critical/High, 7 Medium, 3 Low | WARN |
| OWASP ZAP (logged in) | 0 High, 4 Medium, 5 Low | WARN |
| k6 (30 users, 3 min) | 13,560 requests, 0% errors, p95 43 ms | PASS |
| Prometheus targets | 7/7 UP | OK |

Every control was also proven with a planted problem: scenarios A, B, C, F and G above all blocked or alerted as expected.

---

## 11. Repository layout

```
.github/workflows/devsecops.yml   CI/CD pipeline
.semgrep/webmail-rules.yml        custom SAST rules
security/gate.sh                  policy gate + push results to Prometheus
app/                              Flask webmail (app.py, test_app.py, Dockerfile, static/style.css)
load/k6-webmail.js                load test
monitoring/prometheus/            scrape config + alert rules
monitoring/alertmanager/          notification routing
monitoring/alloy/                 log collection
monitoring/tempo/                 trace storage
monitoring/grafana/               data sources + dashboards (provisioned)
docker-compose.yml                the 12-container lab
start.ps1                         one-command start on Windows
runner/                           self-hosted GitHub Actions runner (Dockerfile + start-runner.ps1)
.env.example                      template for the secrets (.env is never committed)
```

---

## 12. Known limits

- **No CSRF tokens:** ZAP reports it (Medium). Fix: Flask-WTF.
- **HTTP only, no TLS:** fine for a local lab. Fix: a reverse proxy with TLS.
- **No rate limiting on login:** brute force is detected and alerted on, but not slowed down.
- **The runner lives on the lab PC.** When the PC or Docker Desktop is off, pipeline jobs wait in the queue.
- **CSP has no fallback for `form-action`/`frame-ancestors`** (ZAP, Medium).

---

## 13. Troubleshooting

| Problem | Fix |
|---|---|
| `running scripts is disabled on this system` | Use `powershell -ExecutionPolicy Bypass -File .\start.ps1` |
| `docker compose up` fails with "port already in use" | Free port 8080, 3000, 8025, 9090 or 9093, or change it in `docker-compose.yml` |
| `KeyError: 'SECRET_KEY'` | You ran `app.py` directly. Use `start.ps1` or `docker compose` |
| A Grafana panel says "No data" | Wait 1–2 min after start, or generate traffic (log in, send a mail) |
| SecurityGateBlocked keeps firing | Push a clean result: `bash security/gate.sh <scanner> 0 0 0 0` |
| Trivy image blocks on an OS package | Rebuild without cache: `docker build --pull --no-cache -t webmail:dev app/` |
| Pipeline jobs stay "queued" | The runner is offline: start Docker Desktop, then `docker start gh-runner` (or rerun `runner\start-runner.ps1`) |
| Docker hangs (pages time out, `docker ps` stuck) | Quit Docker Desktop, run `wsl --shutdown`, start Docker Desktop, then `docker compose up -d` |
