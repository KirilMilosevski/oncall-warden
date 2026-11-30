"""Every script that calls a tools server sends its token to that server only: a redirect is an error."""
import http.server
import importlib.util
import threading
import unittest
import urllib.error
from pathlib import Path

SCRIPTS = ("alarm-link", "alarm-watch", "chief-morning", "chief-weekly", "deploy-watch", "infra-digest", "infra-state")
TOKEN = "t" * 64


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), Path(__file__).with_name(f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class McpCallerRedirect(unittest.TestCase):
    def setUp(self):
        self.heard = heard = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                heard.append((self.path, self.headers.get("Authorization")))
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path == "/mcp":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"result": {"content": [{"text": "fine"}]}}')
                else:
                    self.send_response(int(self.path.strip("/")))
                    self.send_header("Location", f"http://localhost:{self.server.server_port}/mcp")
                    self.end_headers()

            do_GET = do_POST  # urllib turns a followed POST into a GET.

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"

    def test_a_redirect_is_an_error_and_the_new_address_gets_no_token(self):
        for name in SCRIPTS:
            module = load(name)
            for code in (301, 302, 303, 307, 308):
                with self.subTest(script=name, code=code), self.assertRaises(urllib.error.HTTPError) as raised:
                    module.mcp_caller(f"{self.base}/{code}", TOKEN)("list_alarms")
                raised.exception.close()
        self.assertNotIn("/mcp", [path for path, _ in self.heard])
        self.assertEqual(len(self.heard), 5 * len(SCRIPTS))

    def test_a_plain_answer_still_comes_back(self):
        for name in SCRIPTS:
            self.assertEqual(load(name).mcp_caller(f"{self.base}/mcp", TOKEN)("list_alarms"), "fine", name)
        self.assertEqual(set(self.heard), {("/mcp", f"Bearer {TOKEN}")})


if __name__ == "__main__":
    unittest.main()
