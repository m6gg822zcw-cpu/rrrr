"""Private SSH console login tests using throwaway site data and in-memory TLS."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import ssl
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import deploy as d


class ConsoleLogin(unittest.TestCase):
    host = "console.example.invalid"
    origin = "https://" + host + ":8443"
    token = "A0_-" * 8
    cookie = "aistudio_admin=" + token + "; Path=/api; HttpOnly; Secure; SameSite=Strict"
    password = "fixture_secret+0=1"
    config = ("ADMIN_AUTH_ENABLED=true\nADMIN_USERNAME='管理员'\n"
              'ADMIN_PASSWORD="' + password + '"\nPROXY_API_KEY=not-a-login-value\n')
    good = b'{"enabled":true,"authenticated":true}'

    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.site = Path(sandbox.name).resolve()
        for path in ("compose.yaml", "gateway.py", "operations.py", "web/index.html",
                     "edge.conf", "private/tavo"):
            p = self.site / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("fixture", encoding="utf-8")
        (self.site / ".env").write_text("ORIGIN=" + self.origin + "\nPORT=8443\n")
        self.secret = self.site / "studio-data/.env"
        self.secret.parent.mkdir()
        self.secret.write_text(self.config, encoding="utf-8")
        self.request = {"action": "console", "site": str(self.site), "origin": self.origin}
        self.connect = self.patch(d.socket, "create_connection")
        self.tcp = self.connect.return_value.__enter__.return_value
        self.context = self.patch(d.ssl, "create_default_context")
        self.wrap = self.context.return_value.wrap_socket
        self.tls = self.wrap.return_value.__enter__.return_value
        self.run = self.patch(d, "run", side_effect=AssertionError("unexpected command"))
        self.kickoff = self.patch(d, "kickoff", side_effect=AssertionError("unexpected job"))
        self.logs = io.StringIO()
        for redirect in (redirect_stderr, redirect_stdout):
            ctx = redirect(self.logs)
            ctx.__enter__()
            self.addCleanup(ctx.__exit__, None, None, None)

    def patch(self, obj, name, **kw):
        replaced = patch.object(obj, name, **kw)
        self.addCleanup(replaced.stop)
        return replaced.start()

    def reply(self, status=200, headers=None, body=None):
        body = self.good if body is None else body
        if headers is None:
            headers = ["Set-Cookie: " + self.cookie]
        head = [f"HTTP/1.1 {status} Fixture", *headers, "Connection: close",
                "Content-Length: " + str(len(body)), "", ""]
        self.tls.makefile.return_value = io.BytesIO("\r\n".join(head).encode("ascii") + body)

    def rejected(self, req=None):
        with self.assertRaises(d.Fault) as failure:
            d.console_session(self.request if req is None else req)
        result = str(failure.exception) + self.logs.getvalue()
        for value in (self.password, "管理员", self.token, "not-a-login-value"):
            self.assertNotIn(value, result)

    def test_verified_loopback_only_no_saved_session(self):
        before = {p: p.read_bytes() for p in self.site.rglob("*") if p.is_file()}
        self.reply()
        with patch.object(d.os, "getuid", return_value=0):
            result = d.request({**self.request, "sudoPassword": "local-sudo"})
        self.assertEqual(result, {"ok": True, "consoleOrigin": self.origin, "consoleSession": self.token})
        self.connect.assert_called_once_with(("127.0.0.1", 8443), timeout=10)
        self.context.assert_called_once_with()
        self.wrap.assert_called_once_with(self.tcp, server_hostname=self.host)
        self.tls.sendall.assert_called_once()
        request = self.tls.sendall.call_args.args[0]
        head, raw = request.split(b"\r\n\r\n", 1)
        lines = head.decode("ascii").split("\r\n")
        self.assertEqual(lines[0], "POST /api/auth/login HTTP/1.1")
        headers = dict(line.split(": ", 1) for line in lines[1:])
        self.assertEqual(headers["Origin"], self.origin)
        self.assertEqual(headers["Host"], self.host + ":8443")
        self.assertEqual(headers["X-Yundu"], "1")
        self.assertEqual(int(headers["Content-Length"]), len(raw))
        self.assertEqual(json.loads(raw), {"username": "管理员", "password": self.password, "remember": False})
        self.assertEqual(before, {p: p.read_bytes() for p in self.site.rglob("*") if p.is_file()})
        self.assertFalse(self.logs.getvalue())
        self.kickoff.assert_not_called()
        self.run.assert_not_called()

    def test_default_https_port_and_canonical_origin(self):
        (self.site / ".env").write_text("ORIGIN=https://" + self.host + "\nPORT=443\n")
        self.reply()
        result = d.console_session({**self.request, "origin": "https://" + self.host.upper() + ":443/"})
        self.assertEqual(result["consoleOrigin"], "https://" + self.host)
        self.connect.assert_called_once_with(("127.0.0.1", 443), timeout=10)
        self.wrap.assert_called_once_with(self.tcp, server_hostname=self.host)

    def test_wrong_origin_port_or_extra_parameters_stop_before_login(self):
        for addr in ("https://other.invalid:8443", "http://" + self.host + ":8443",
                     self.origin + "/admin", "https://" + self.host, self.origin + "?x", "https://x@" + self.host):
            with self.subTest(address=addr):
                self.rejected({**self.request, "origin": addr})
        for extra in ({"session": self.token}, {"packageId": "fixture"}, {"site": str(self.site / "absent")}):
            self.rejected({**self.request, **extra})
        (self.site / ".env").write_text("ORIGIN=" + self.origin + "\nPORT=8444\n")
        self.rejected()
        self.connect.assert_not_called()

    def test_invalid_private_config_stops_before_login(self):
        for text in ("", self.config.replace("true", "false"), self.config + "ADMIN_USERNAME=other\n",
                     self.config.replace(self.password, ""), self.config.replace("管理员", ""),
                     self.config.replace(self.password, "x" * 513)):
            self.secret.write_text(text)
            self.rejected()
        self.secret.unlink()
        self.secret.symlink_to(self.site / "private/tavo")
        self.rejected()
        self.connect.assert_not_called()

    def test_tls_error_does_not_send_credentials(self):
        self.wrap.side_effect = ssl.SSLCertVerificationError(self.password)
        self.rejected()
        self.tls.sendall.assert_not_called()

    def test_reject_redirect_auth_errors_and_invalid_body_without_echo(self):
        for status in (301, 302, 307, 308, 401, 403, 429, 500):
            self.connect.reset_mock()
            self.reply(status, ["Location: https://other.invalid/" + self.token], self.password.encode())
            self.rejected()
            self.connect.assert_called_once()
        for body in (b"", self.password.encode(), b"[]", b'{"authenticated":true}',
                     b'{"authenticated":1,"enabled":true}', b'{"authenticated":false,"enabled":true}',
                     b'{"authenticated":true,"enabled":false}', b" " * 33000 + self.good):
            self.reply(body=body)
            self.rejected()

    def test_cookie_scope_flags_count_and_value(self):
        header = "Set-Cookie: " + self.cookie
        for headers in ([], [header, header], [header.replace("aistudio_admin", "unrelated")],
                        [header + "; Domain=" + self.host], [header.replace("/api", "/")],
                        [header.replace("; HttpOnly", "")], [header.replace("; Secure", "")],
                        [header.replace(self.token, "short")], [header.replace(self.token, "X" * 193)],
                        [header.replace(self.token, "Invalid+cookie:value")]):
            self.reply(headers=headers)
            self.rejected()


if __name__ == "__main__":
    unittest.main()
