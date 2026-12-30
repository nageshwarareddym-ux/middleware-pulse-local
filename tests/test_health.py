import http.server
import json
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from middlepulse.health import check_endpoint, normalize_url, tls_context, validate_config


class Handler(http.server.BaseHTTPRequestHandler):
    redirects_followed = 0

    def log_message(self, *_):
        pass

    def do_GET(self):
        status = 200
        if self.path == "/slow":
            time.sleep(.14)
        elif self.path == "/timeout":
            time.sleep(1.3)
        elif self.path == "/failure":
            status = 503
        elif self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/redirect-target")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        elif self.path == "/redirect-target":
            type(self).redirects_followed += 1
        body = b"synthetic body should not appear in report"
        try:
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


class ValidationTests(unittest.TestCase):
    def test_urls(self):
        self.assertEqual(normalize_url("https://EXAMPLE.invalid"), "https://example.invalid/")
        self.assertEqual(normalize_url("http://[::1]:8080/health"), "http://[::1]:8080/health")
        self.assertEqual(normalize_url("http://localhost:9990/health"), "http://localhost:9990/health")

    def test_reject_unsafe_or_unsupported_urls(self):
        for url in ("file:///etc/passwd", "ftp://example.invalid", "https://user:password@example.invalid/",
                    "https://example.invalid/?token=demo", "http://example.invalid/#hash",
                    "http://example.invalid:0/", "http://example.invalid:65536/", "http://example.invalid/\r\nhi",
                    "http://example.invalid\\other", "http://bad_host/", "http://example.invalid//path",
                    "http://example.invalid/%QQ"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                normalize_url(url)

    def test_defaults(self):
        config = validate_config({"name":" Demo ", "url":"http://localhost/health"})
        self.assertEqual(config["name"],"Demo")
        self.assertEqual(config["interval_seconds"],60)

    def test_validation(self):
        for change in ({"interval_seconds":59},{"timeout_seconds":16},{"timeout_seconds":True},
                       {"slow_ms":1},{"tls_warn_days":0},{"expected_min":500,"expected_max":200},{"headers":{}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_config({"name":"Demo","url":"http://localhost/health",**change})


class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Handler)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True)
        cls.thread.start()
        cls.base=f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.thread.join()

    def check(self,path,**kwargs):
        return check_endpoint({"name":"Test","url":self.base+path,**kwargs})

    def test_healthy(self):
        result=self.check("/")
        self.assertEqual(result["status"],"up")
        self.assertTrue(result["available"])
        self.assertEqual(result["http_status"],200)
        self.assertIsNone(result["tls_expires_at"])
        self.assertNotIn("synthetic body",json.dumps(result))

    def test_slow(self):
        result=self.check("/slow",slow_ms=50)
        self.assertEqual(result["status"],"degraded")
        self.assertTrue(result["available"])
        self.assertGreaterEqual(result["latency_ms"],50)

    def test_unexpected_status(self):
        result=self.check("/failure")
        self.assertEqual(result["status"],"down")
        self.assertEqual(result["http_status"],503)
        self.assertFalse(result["available"])

    def test_expected_status_override(self):
        self.assertEqual(self.check("/failure",expected_min=503,expected_max=503)["status"],"up")

    def test_redirect_not_followed(self):
        Handler.redirects_followed=0
        result=self.check("/redirect")
        self.assertEqual(result["http_status"],302)
        self.assertEqual(result["status"],"down")
        self.assertEqual(Handler.redirects_followed,0)

    def test_timeout(self):
        result=self.check("/timeout",timeout_seconds=1)
        self.assertEqual(result["error_kind"],"timeout")
        self.assertEqual(result["status"],"down")


@unittest.skipUnless(shutil.which("openssl"),"OpenSSL executable required for ephemeral TLS integration fixture")
class TLSTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory(prefix="pulse-test-",dir=Path.cwd())
        base=Path(cls.tmp.name)
        cls.cert=base/"cert.pem";key=base/"key.pem"
        run=subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes",
                            "-keyout",str(key),"-out",str(cls.cert),"-days","3",
                            "-subj","/CN=127.0.0.1","-addext","subjectAltName=IP:127.0.0.1"],
                           capture_output=True)
        if run.returncode:
            cls.tmp.cleanup()
            raise unittest.SkipTest("Unable to generate ephemeral test certificate.")
        cls.server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Handler)
        ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);ctx.load_cert_chain(cls.cert,key)
        cls.server.socket=ctx.wrap_socket(cls.server.socket,server_side=True)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
        cls.base=f"https://127.0.0.1:{cls.server.server_port}/"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.thread.join();cls.tmp.cleanup()

    def test_untrusted_cert_verification(self):
        result=check_endpoint({"name":"Test","url":self.base})
        self.assertEqual(result["status"],"down")
        self.assertEqual(result["error_kind"],"tls-verification")
        self.assertIsNone(result["tls_expires_at"])

    def test_trusted_certificate_days_and_warning(self):
        context=tls_context(str(self.cert))
        result=check_endpoint({"name":"Test","url":self.base,"tls_warn_days":30},context=context)
        self.assertEqual(result["status"],"degraded")
        self.assertTrue(result["available"])
        self.assertIsNotNone(result["tls_expires_at"])
        self.assertGreater(result["tls_days_remaining"],2)
        self.assertEqual(check_endpoint({"name":"Test","url":self.base,"tls_warn_days":1},context=context)["status"],"up")

    def test_hostname_mismatch(self):
        context=tls_context(str(self.cert))
        result=check_endpoint({"name":"Test","url":self.base.replace("127.0.0.1","localhost")},context=context)
        self.assertEqual(result["error_kind"],"tls-verification")

    def test_unverified_context_not_allowed(self):
        with self.assertRaisesRegex(ValueError,"verification"):
            check_endpoint({"name":"Test","url":self.base},context=ssl._create_unverified_context())


if __name__=="__main__":
    unittest.main()
