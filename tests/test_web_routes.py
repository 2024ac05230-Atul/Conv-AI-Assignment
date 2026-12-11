"""Exercise web request dispatch with the real store and agent, without network transport."""
from contextlib import redirect_stdout
from email.message import Message
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from servicemate import web


class WebRoutes(unittest.TestCase):
    def test_request_validation_and_conversation(self):
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            test = self

            class InProcessServer:
                def __init__(self, address, handler):
                    test.assertEqual(address, ("127.0.0.1", 8000))
                    self.handler = handler

                def serve_forever(self):
                    def request(path, payload=b"", method="POST", origin=None, content_type="application/json"):
                        exchange = self.handler.__new__(self.handler)
                        exchange.path = path
                        exchange.headers = Message()
                        exchange.headers["Content-Type"] = content_type
                        exchange.headers["Content-Length"] = str(len(payload))
                        if origin:
                            exchange.headers["Origin"] = origin
                        exchange.rfile = BytesIO(payload)
                        response = []
                        exchange.send = lambda status, data, *_: response.append((status, data))
                        (exchange.do_GET if method == "GET" else exchange.do_POST)()
                        return response[0]

                    def post(path, body, **kwargs):
                        return request(path, json.dumps(body).encode(), **kwargs)

                    test.assertIn(b"ServiceMate", request("/", method="GET")[1])
                    test.assertFalse(request("/api/status", method="GET")[1]["live"])
                    test.assertEqual(request("/missing", method="GET")[0], 404)
                    test.assertEqual(post("/api/session", {}, origin="https://example.invalid")[0], 403)
                    test.assertEqual(post("/api/session", {}, content_type="text/plain")[0], 403)
                    for payload in (b"", b"not JSON", b"[]", b"x"*32769):
                        test.assertEqual(request("/api/session", payload)[0], 400)
                    test.assertEqual(post("/missing", {})[0], 404)
                    test.assertEqual(post("/api/session", {"account": "missing"})[0], 400)
                    test.assertEqual(post("/api/chat", {"session": "unknown"})[0], 401)
                    status, session = post("/api/session", {"account":"demo-resident"})
                    test.assertEqual(status, 200)

                    def chat(message):
                        return post("/api/chat", {"session":session["session"], "message":message})

                    for text in ("", 12, "x"*10001, "sample@example.invalid"):
                        test.assertEqual(chat(text)[0], 400)
                    with patch.object(web.ServiceMate, "handle_turn", side_effect=RuntimeError):
                        status, response = chat("Check my maintenance dues")
                        test.assertEqual(status, 500)
                        test.assertIn("No success is confirmed", response["error"])
                    test.assertIn("2500.00", chat("Check my maintenance dues")[1]["reply"])
                    status, pending = chat("Book Hall on 2026-12-22 at 11:00")
                    test.assertEqual(status, 200)
                    test.assertTrue(pending["confirmation"])
                    status, confirmed = chat("yes")
                    test.assertEqual(status, 200)
                    test.assertFalse(confirmed["confirmation"])
                    test.assertTrue(any(e.get("tool")=="book_facility" for e in confirmed["trace"]))
                    test.assertIn("Booked Hall", chat("What do you remember about me?")[1]["reply"])

                def server_close(self):
                    pass

            argv = ["web", "--offline", "--db", str(temp/"web.sqlite"), "--log", str(temp/"web.jsonl")]
            with patch.object(web, "HTTPServer", InProcessServer), patch("sys.argv", argv), redirect_stdout(StringIO()):
                web.main()

    def test_live_startup_requires_key_and_successful_probe(self):
        from servicemate.config import Settings

        for config in (Settings(), Settings(api_key="mock-key", model="mock-model")):
            with self.subTest(has_key=bool(config.api_key)):
                with patch.object(web.Settings, "from_env", return_value=config), patch("sys.argv", ["web"]), \
                        patch("servicemate.check_groq.check", return_value=False) as probe, patch("sys.stderr", StringIO()):
                    with self.assertRaises(SystemExit) as failure:
                        web.main()
                    self.assertEqual(failure.exception.code, 2)
                    self.assertEqual(probe.call_count, int(bool(config.api_key)))
