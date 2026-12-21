"""Upstox OAuth login using a short-lived local web server for the redirect.

The user registers ``http://127.0.0.1:5055/callback`` (or another local URL) as
the redirect URL of their Upstox app. We open the Upstox login page in the
browser, catch the redirect on that port and swap the code for a token.
"""

from __future__ import annotations

import secrets
import threading
import webbrowser
from dataclasses import dataclass
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

from ..core.timeutil import IST
from .upstox_api import AUTH_DIALOG, UpstoxError, exchange_code, token_expiry

PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>IV Surface Studio</title>
<style>body{{font-family:Segoe UI,Arial,sans-serif;background:#f4f5f7;color:#1d2330;margin:0}}
main{{max-width:520px;margin:12vh auto;background:#fff;border:1px solid #d9dde3;padding:28px 32px}}
h1{{font-size:18px;margin:0 0 10px}}p{{font-size:14px;line-height:1.5;margin:0}}</style></head>
<body><main><h1>{title}</h1><p>{body}</p></main></body></html>"""


@dataclass
class Session:
    access_token: str
    user_id: str
    user_name: str
    email: str
    expires_at: datetime

    @property
    def valid(self) -> bool:
        return bool(self.access_token) and datetime.now(IST) < self.expires_at

    def to_dict(self) -> dict:
        return {"access_token": self.access_token, "user_id": self.user_id, "user_name": self.user_name,
                "email": self.email, "expires_at": self.expires_at.isoformat()}

    @classmethod
    def from_dict(cls, d: dict | None) -> "Session | None":
        if not d or not d.get("access_token"):
            return None
        try:
            return cls(d["access_token"], d.get("user_id", ""), d.get("user_name", ""), d.get("email", ""),
                       datetime.fromisoformat(d["expires_at"]))
        except (KeyError, ValueError):
            return None


def validate_redirect(uri: str) -> tuple[str, int, str]:
    p = urlparse(uri)
    if p.scheme != "http" or p.hostname not in ("127.0.0.1", "localhost") or not p.port:
        raise UpstoxError("The redirect URL must look like http://127.0.0.1:5055/callback "
                          "(local address with a port number).")
    return p.hostname, p.port, p.path or "/"


def authorize_url(api_key: str, redirect_uri: str, state: str) -> str:
    return AUTH_DIALOG + "?" + urlencode({"response_type": "code", "client_id": api_key,
                                          "redirect_uri": redirect_uri, "state": state})


class LoginFlow:
    """Runs one login attempt. ``wait()`` blocks until success, failure or cancel."""

    def __init__(self, api_key: str, api_secret: str, redirect_uri: str, open_browser=None):
        self.api_key, self.api_secret, self.redirect_uri = api_key.strip(), api_secret.strip(), redirect_uri.strip()
        self.host, self.port, self.path = validate_redirect(self.redirect_uri)
        self.state = secrets.token_urlsafe(16)
        self.open_browser = open_browser or webbrowser.open
        self._done = threading.Event()
        self._code: str | None = None
        self._error: str | None = None
        self._server: ThreadingHTTPServer | None = None

    def _handler(self):
        flow = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                url = urlparse(self.path)
                if url.path != flow.path:
                    self.send_response(404)
                    self.end_headers()
                    return
                q = parse_qs(url.query)
                # Upstox echoes `state`; reject only a mismatching one.
                if "state" in q and q["state"][0] != flow.state:
                    title, body = "Login not completed", "This sign-in link did not come from this app session. Start the login again from IV Surface Studio."
                    flow._error = "Login response did not match this session. Please try again."
                elif "code" in q:
                    flow._code = q["code"][0]
                    title, body = "Login complete", "You can close this tab and return to IV Surface Studio."
                else:
                    flow._error = q.get("error_description", q.get("error", ["Login was cancelled."]))[0]
                    title, body = "Login not completed", flow._error
                page = PAGE.format(title=title, body=body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)
                flow._done.set()

        return Handler

    def start(self):
        try:
            self._server = ThreadingHTTPServer((self.host, self.port), self._handler())
        except OSError as exc:
            raise UpstoxError(f"Port {self.port} is in use by another program. Close it, or change the "
                              f"redirect URL (here and in your Upstox app) to a different port.") from exc
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.open_page()

    def open_page(self):
        """Open (or reopen, e.g. after the tab was closed) the Upstox login page for this attempt."""
        self.open_browser(authorize_url(self.api_key, self.redirect_uri, self.state))

    def cancel(self):
        self._error = self._error or "Login cancelled."
        self._done.set()

    def wait(self, timeout: float = 300.0) -> Session:
        try:
            if not self._done.wait(timeout):
                raise UpstoxError("Timed out waiting for the Upstox login to finish.")
            if self._code is None:
                raise UpstoxError(self._error or "Login was not completed.")
            data = exchange_code(self._code, self.api_key, self.api_secret, self.redirect_uri)
            return Session(access_token=data["access_token"], user_id=data.get("user_id", ""),
                           user_name=data.get("user_name", ""), email=data.get("email", ""),
                           expires_at=token_expiry())
        finally:
            if self._server is not None:
                self._server.shutdown()
                self._server.server_close()
