"""Simplified Webmail: the target app of the DevSecOps + Observability lab."""
import json
import logging
import os
import smtplib
import sqlite3
import sys
import time
from email.message import EmailMessage
from functools import wraps

from flask import Flask, Response, abort, g, redirect, render_template_string, request, session, url_for
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.flask import FlaskInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from werkzeug.security import check_password_hash, generate_password_hash

DB_PATH = os.environ.get("DB_PATH", "/data/webmail.db")
SMTP_HOST = os.environ.get("SMTP_HOST", "mailpit")
DOMAIN = "@lab.local"

# ---- Traces: OTLP/HTTP to Tempo (endpoint read from OTEL_EXPORTER_OTLP_ENDPOINT) ----
provider = TracerProvider(resource=Resource.create({"service.name": "webmail"}))
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
trace.set_tracer_provider(provider)


# ---- Logs: one JSON object per line on stdout; trace_id links Loki logs to Tempo traces ----
class JsonFormatter(logging.Formatter):
    def format(self, record):
        entry = {"ts": self.formatTime(record), "level": record.levelname, "msg": record.getMessage()}
        entry.update(getattr(record, "fields", {}))
        ctx = trace.get_current_span().get_span_context()
        if ctx.is_valid:
            entry["trace_id"] = format(ctx.trace_id, "032x")
        return json.dumps(entry)


handler = logging.StreamHandler(sys.stdout)
handler.setFormatter(JsonFormatter())
log = logging.getLogger("webmail")
log.addHandler(handler)
log.setLevel(logging.INFO)
log.propagate = False

# ---- Metrics (exposed on /metrics) ----
REQUESTS = Counter("http_requests", "HTTP requests", ["method", "endpoint", "status"])
LATENCY = Histogram("http_request_duration_seconds", "HTTP request latency", ["endpoint"],
                    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5))
LOGIN_FAILURES = Counter("webmail_login_failures", "Failed login attempts")
MESSAGES_SENT = Counter("webmail_messages_sent", "Messages sent")

app = Flask(__name__)
app.config.update(SECRET_KEY=os.environ["SECRET_KEY"],
                  SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")
FlaskInstrumentor().instrument_app(app)


# ---- Database ----
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    con = sqlite3.connect(DB_PATH)
    with con:
        con.executescript("""
            CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, pw_hash TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS messages(
                id INTEGER PRIMARY KEY, sender TEXT NOT NULL, recipient TEXT NOT NULL,
                subject TEXT, body TEXT, ts REAL);
        """)
        for user in ("alice", "bob"):
            con.execute("INSERT OR IGNORE INTO users(email, pw_hash) VALUES (?, ?)",
                        (user + DOMAIN, generate_password_hash(os.environ["SEED_PASSWORD"])))
    con.close()


init_db()


# ---- Request instrumentation + security headers ----
@app.before_request
def start_timer():
    g.start = time.perf_counter()


@app.after_request
def record(resp):
    endpoint = request.url_rule.rule if request.url_rule else "unmatched"
    if endpoint != "/metrics":
        elapsed = time.perf_counter() - g.get("start", time.perf_counter())
        LATENCY.labels(endpoint).observe(elapsed)
        REQUESTS.labels(request.method, endpoint, resp.status_code).inc()
        log.info("request", extra={"fields": {
            "method": request.method, "path": request.path, "status": resp.status_code,
            "duration_ms": round(elapsed * 1000, 1), "user": session.get("user"),
            "client": request.remote_addr}})
    for name, value in {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                        "Content-Security-Policy": "default-src 'self'",
                        "Referrer-Policy": "no-referrer"}.items():
        resp.headers[name] = value
    return resp


# ---- Templates (render_template_string autoescapes all variables) ----
LAYOUT = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Webmail</title></head><body>
{% if session.user %}<nav>{{ session.user }} | <a href="{{ url_for('inbox') }}">Inbox</a> |
<a href="{{ url_for('compose') }}">Compose</a> | <a href="{{ url_for('logout') }}">Logout</a></nav>{% endif %}
{% if error %}<p role="alert">{{ error }}</p>{% endif %}
"""
LOGIN = LAYOUT + """<h1>Sign in</h1><form method="post">
<label>Email <input name="email" type="email" required autocomplete="username"></label>
<label>Password <input name="password" type="password" required autocomplete="current-password"></label>
<button>Sign in</button></form></body></html>"""
INBOX = LAYOUT + """<h1>Inbox</h1>
<form><label>Search subject <input name="q" value="{{ q }}"></label> <button>Search</button></form>
<table><tr><th>From</th><th>Subject</th></tr>
{% for m in messages %}<tr><td>{{ m.sender }}</td>
<td><a href="{{ url_for('read', msg_id=m.id) }}">{{ m.subject }}</a></td></tr>
{% else %}<tr><td colspan="2">No messages</td></tr>{% endfor %}</table></body></html>"""
READ = LAYOUT + """<h1>{{ m.subject }}</h1><p>From: {{ m.sender }}</p><pre>{{ m.body }}</pre></body></html>"""
COMPOSE = LAYOUT + """<h1>Compose</h1><form method="post">
<label>To <input name="to" type="email" required></label><br>
<label>Subject <input name="subject" maxlength="200" required></label><br>
<label>Body <textarea name="body" rows="8" cols="60"></textarea></label><br>
<button>Send</button></form></body></html>"""


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user" not in session:
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


# ---- Routes ----
@app.get("/health")
def health():
    get_db().execute("SELECT 1")
    return {"status": "ok"}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), content_type=CONTENT_TYPE_LATEST)


@app.get("/")
def index():
    return redirect(url_for("inbox"))


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        row = get_db().execute("SELECT pw_hash FROM users WHERE email = ?", (email,)).fetchone()
        if row and check_password_hash(row["pw_hash"], request.form.get("password", "")):
            session.clear()  # prevents session fixation
            session["user"] = email
            log.info("login success", extra={"fields": {"event": "login_success", "user": email}})
            return redirect(url_for("inbox"))
        LOGIN_FAILURES.inc()
        log.warning("login failed", extra={"fields": {
            "event": "login_failed", "user": email, "client": request.remote_addr}})
        error = "Invalid email or password"
    return render_template_string(LOGIN, error=error), (401 if error else 200)


@app.get("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.get("/inbox")
@login_required
def inbox():
    q = request.args.get("q", "")[:100]
    messages = get_db().execute(
        "SELECT id, sender, subject FROM messages WHERE recipient = ? AND subject LIKE ? "
        "ORDER BY ts DESC LIMIT 50",
        (session["user"], f"%{q}%")).fetchall()
    return render_template_string(INBOX, messages=messages, q=q, error=None)


@app.get("/message/<int:msg_id>")
@login_required
def read(msg_id):
    # recipient check prevents reading other users' mail by changing the id (IDOR)
    m = get_db().execute("SELECT sender, subject, body FROM messages WHERE id = ? AND recipient = ?",
                         (msg_id, session["user"])).fetchone()
    if m is None:
        abort(404)
    return render_template_string(READ, m=m, error=None)


@app.route("/compose", methods=["GET", "POST"])
@login_required
def compose():
    if request.method == "GET":
        return render_template_string(COMPOSE, error=None)
    to = request.form.get("to", "").strip().lower()
    subject = " ".join(request.form.get("subject", "").split())[:200]  # drops CR/LF: no header injection
    body = request.form.get("body", "")[:10000]
    db = get_db()
    if not db.execute("SELECT 1 FROM users WHERE email = ?", (to,)).fetchone():
        return render_template_string(COMPOSE, error="Unknown recipient"), 400
    with db:
        db.execute("INSERT INTO messages(sender, recipient, subject, body, ts) VALUES (?, ?, ?, ?, ?)",
                   (session["user"], to, subject, body, time.time()))
    MESSAGES_SENT.inc()
    relay(session["user"], to, subject, body)
    return redirect(url_for("inbox"))


def relay(sender, to, subject, body):
    """Copy each message to Mailpit so it also shows up in a real mail UI."""
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, subject
    msg.set_content(body)
    try:
        with smtplib.SMTP(SMTP_HOST, 1025, timeout=5) as smtp:
            smtp.send_message(msg)
    except OSError as exc:
        log.warning("smtp relay failed", extra={"fields": {"event": "smtp_error", "error": str(exc)}})
