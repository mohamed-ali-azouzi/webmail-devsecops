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
ICON = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" '
        'stroke-linejoin="round" aria-hidden="true"><rect width="20" height="16" x="2" y="4" rx="2"/>'
        '<path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/></svg>')
HEAD = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Webmail</title>
<link rel="stylesheet" href="{{ url_for('static', filename='style.css') }}"></head><body>
"""
LAYOUT = HEAD + """<header class="topbar"><a class="brand" href="{{ url_for('inbox') }}">""" + ICON + """Webmail</a>
<nav class="nav" aria-label="Main">
<a href="{{ url_for('inbox') }}" {% if request.endpoint == 'inbox' %}aria-current="page"{% endif %}>Inbox</a>
<a href="{{ url_for('compose') }}" {% if request.endpoint == 'compose' %}aria-current="page"{% endif %}>Compose</a></nav>
<div class="user"><span>{{ session.user }}</span><a class="btn btn-ghost" href="{{ url_for('logout') }}">Logout</a></div>
</header><main>
{% if error %}<p class="alert" role="alert">{{ error }}</p>{% endif %}
"""
LOGIN = HEAD + """<main class="auth"><div class="brand">""" + ICON + """Webmail</div><div class="card">
<h1>Sign in</h1>
{% if error %}<p class="alert" role="alert">{{ error }}</p>{% endif %}
<form method="post">
<label>Email <input name="email" type="email" required autocomplete="username"></label>
<label>Password <input name="password" type="password" required autocomplete="current-password"></label>
<button class="btn">Sign in</button></form></div></main></body></html>"""
INBOX = LAYOUT + """<div class="card"><div class="toolbar">
<form role="search"><label>Search subject <input name="q" value="{{ q }}" type="search"></label>
<button class="btn btn-ghost">Search</button></form>
<a class="btn" href="{{ url_for('compose') }}">Compose</a></div>
<h1>Inbox</h1>
<ul class="messages">
{% for m in messages %}<li><a href="{{ url_for('read', msg_id=m.id) }}">
<span class="avatar" aria-hidden="true">{{ m.sender[0] }}</span>
<span><span class="sender">{{ m.sender }}</span><span class="subject">{{ m.subject }}</span></span></a></li>
{% else %}<li class="empty muted">No messages</li>{% endfor %}</ul></div></main></body></html>"""
READ = LAYOUT + """<article class="card"><h1>{{ m.subject }}</h1>
<div class="meta"><span class="avatar" aria-hidden="true">{{ m.sender[0] }}</span>
<span><span class="muted">From</span> <strong>{{ m.sender }}</strong></span></div>
<pre class="body">{{ m.body }}</pre></article>
<div class="actions"><a class="btn btn-ghost" href="{{ url_for('inbox') }}">Back to inbox</a></div></main></body></html>"""
COMPOSE = LAYOUT + """<div class="card"><h1>Compose</h1><form method="post">
<label>To <input name="to" type="email" required autocomplete="email"></label>
<label>Subject <input name="subject" maxlength="200" required></label>
<label>Body <textarea name="body" rows="8"></textarea></label>
<button class="btn">Send</button></form></div></main></body></html>"""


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
