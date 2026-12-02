"""Local console account enrollment and revocable, expiring browser sessions."""

import hashlib
import hmac
import json
import os
import secrets
import time
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


class Sessions:
    def __init__(self, service):
        self.service = service
        with service.lock, service.db:
            service.db.executescript("""
                CREATE TABLE IF NOT EXISTS console_account(
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), username TEXT, salt BLOB, digest BLOB);
                CREATE TABLE IF NOT EXISTS console_sessions(token_hash BLOB PRIMARY KEY, expires REAL);
            """)

    def enrolled(self):
        with self.service.lock:
            return self.service.db.execute("SELECT 1 FROM console_account").fetchone() is not None

    def login(self, username, password, enroll=False):
        if not username or len(username) > 128 or not password or len(password) > 256:
            return None
        with self.service.lock, self.service.db:
            row = self.service.db.execute("SELECT * FROM console_account").fetchone()
            if enroll:
                if row or len(password) < 12:
                    return None
                salt = os.urandom(16)
                digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
                self.service.db.execute(
                    "INSERT INTO console_account VALUES(1,?,?,?)", (username, salt, digest)
                )
            else:
                if row is None:
                    return None
                digest = hashlib.scrypt(password.encode(), salt=row["salt"], n=16384, r=8, p=1)
                if not hmac.compare_digest(row["digest"], digest) or row["username"] != username:
                    return None
            token = secrets.token_urlsafe(32)
            self.service.db.execute("DELETE FROM console_sessions WHERE expires<=?", (time.time(),))
            self.service.db.execute(
                "INSERT INTO console_sessions VALUES(?,?)", (self.key(token), time.time() + 43200)
            )
            return token

    @staticmethod
    def key(token):
        return hashlib.sha256(token.encode()).digest()

    def valid(self, token):
        with self.service.lock:
            return (
                self.service.db.execute(
                    "SELECT 1 FROM console_sessions WHERE token_hash=? AND expires>?",
                    (self.key(token), time.time()),
                ).fetchone()
                is not None
            )

    def logout(self, token):
        with self.service.lock, self.service.db:
            self.service.db.execute(
                "DELETE FROM console_sessions WHERE token_hash=?", (self.key(token),)
            )


def protect(base, service):
    sessions = Sessions(service)
    from device_agent.sso import SingleSignOn

    sso = SingleSignOn()

    class Console(base):
        def reply(self, status, body=b"", ctype="application/json", **headers):
            if status >= 400 and not body and ctype == "application/json":
                body = json.dumps(
                    {
                        "code": {400: "INVALID_REQUEST", 401: "UNAUTHORIZED", 403: "FORBIDDEN"}.get(
                            status, "HTTP_ERROR"
                        )
                    }
                ).encode()
            self.send_response(status)
            from device_agent.transport_security import request_identity

            self.send_header("X-Request-ID", request_identity(self))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'; base-uri 'self'")
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def dispatch(self):
            path = urlsplit(self.path).path
            from device_agent.transport_security import origins, scheme

            port = self.server.server_port
            hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
            if self.headers.get("Host") not in hosts:
                return self.reply(403)
            if self.command != "GET" and self.headers.get("Origin") not in {
                None,
                *origins(self.server),
            }:
                return self.reply(403)
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
            except CookieError:
                pass
            token = cookie["care_session"].value if "care_session" in cookie else ""
            if self.command == "GET" and path in ("/api/auth/sso/start", "/api/auth/sso/callback"):
                from device_agent.device_service import ServiceError

                try:
                    if path.endswith("/start"):
                        url, state = sso.begin(
                            f"{scheme(self.server)}://127.0.0.1:{port}/api/auth/sso/callback"
                        )
                        return self.reply(
                            303,
                            Location=url,
                            **{
                                "Set-Cookie": f"care_oidc={state}; HttpOnly; SameSite=Lax; Path=/api/auth/sso; Max-Age=300"
                            },
                        )
                    query = parse_qs(urlsplit(self.path).query)
                    sso.complete(
                        query.get("state", [""])[0],
                        query.get("code", [""])[0],
                        cookie["care_oidc"].value if "care_oidc" in cookie else "",
                    )
                    token = secrets.token_urlsafe(32)
                    with service.lock, service.db:
                        service.db.execute(
                            "INSERT INTO console_sessions VALUES(?,?)",
                            (sessions.key(token), time.time() + 43200),
                        )
                    return self.reply(
                        303,
                        Location="/",
                        **{
                            "Set-Cookie": f"care_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=43200{'; Secure' if scheme(self.server) == 'https' else ''}"
                        },
                    )
                except ServiceError as exc:
                    return self.reply(exc.status, ('{"code":"' + exc.code + '"}').encode())
                except Exception:
                    return self.reply(401, b'{"code":"SSO_LOGIN_FAILED"}')
            if self.command == "GET" and path in ("/mqtt.css", "/icons.svg"):
                kind = "text/css" if path.endswith(".css") else "image/svg+xml"
                asset = Path(__file__).resolve().parents[1] / "demo_frontend" / path[1:]
                return self.reply(200, asset.read_bytes(), kind)
            if path == "/login" and self.command == "GET":
                return self.login_page()
            if path in ("/api/auth/setup", "/api/auth/login") and self.command == "POST":
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 4096:
                        return self.reply(400)
                    body = self.rfile.read(length).decode()
                    fields = parse_qs(body)
                    token = sessions.login(
                        fields.get("username", [""])[0],
                        fields.get("password", [""])[0],
                        enroll=path.endswith("/setup"),
                    )
                except (ValueError, UnicodeError):
                    return self.reply(400)
                if not token:
                    return self.login_page("账号或密码无效，请重新输入。")
                return self.reply(
                    303,
                    Location="/",
                    **{
                        "Set-Cookie": f"care_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=43200{'; Secure' if scheme(self.server) == 'https' else ''}"
                    },
                )
            if not (
                self.command == "GET" and path in ("/health", "/livez", "/readyz")
            ) and not sessions.valid(token):
                if self.command == "GET" and not path.startswith("/api/") and path != "/metrics":
                    return self.reply(303, Location="/login")
                return self.reply(401, b'{"code":"LOGIN_REQUIRED"}')
            if path == "/api/auth/logout" and self.command == "POST":
                if hasattr(self, "frames"):
                    self.frames.clear(
                        hashlib.sha256(self.headers.get("Cookie", "").encode()).hexdigest()
                    )
                sessions.logout(token)
                return self.reply(
                    303,
                    Location="/login",
                    **{"Set-Cookie": "care_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"},
                )
            return getattr(super(), "do_" + self.command)()

        def login_page(self, error=""):
            setup = not sessions.enrolled()
            title = "创建本机照护账号" if setup else "登录照护工作台"
            action = "setup" if setup else "login"
            form = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
            <meta name="viewport" content="width=device-width, initial-scale=1">
            <title>{title} · 安居</title><link rel="stylesheet" href="/mqtt.css">
            <body class="auth"><main class="card auth-card"><div class="brand"><svg><use href="/icons.svg#home-heart"/></svg>
            <span>安居 <small>EDGE CARE</small></span></div><h1>{title}</h1>
            <form method="post" action="/api/auth/{action}">
            <label>账号<input autocomplete="username" name="username" required></label>
            <label>密码<input type="password" name="password" autocomplete="{"new-password" if setup else "current-password"}"
            {'minlength="12"' if setup else ""} required></label>
            <p>{"首次设置请使用至少 12 个字符。" if setup else ""}</p>
            <p role="alert">{error}</p><button class="primary">{"创建账号" if setup else "登录"}</button></form>{'<p><a href="/api/auth/sso/start">统一身份登录</a></p>' if os.environ.get("OIDC_ISSUER") else ""}</main></body></html>'''
            return self.reply(401 if error else 200, form.encode(), "text/html; charset=utf-8")

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = dispatch

    return Console
