"""Run against an isolated nginx and a mock tile server, without root."""
import http.client
import http.server
import os
import runpy
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest

NGINX = os.getenv("NGINX_BIN") or shutil.which("nginx")
SOURCE = Path(__file__).resolve().parents[1] / "deploy/production"


@unittest.skipUnless(NGINX, "nginx unavailable")
class ProxyTest(unittest.TestCase):
    def test_auth_cache_and_paths(self):
        requests = []

        class Origin(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                requests.append((self.path, self.headers.get("Authorization"), self.headers.get("Cookie")))
                self.send_response(503 if "missing" in self.path else 200)
                self.send_header("Cache-Control", "private, immutable")
                self.end_headers()
                self.wfile.write(b"map")

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Origin)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root/"river-range.htpasswd").write_text("u:{PLAIN}p\n")
            for name in ("nginx-cache.conf", "river-range.proxy.conf", "river-range.location.conf"):
                data = (SOURCE/name).read_text()
                for path in ("/etc/nginx/", "/var/log/nginx/", "/var/cache/nginx/"):
                    data = data.replace(path, td + "/")
                (root/name).write_text(data.replace(":18084", ":" + str(server.server_port)))
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            (root/"nginx.conf").write_text(f"""
daemon off;
pid nginx.pid;
error_log stderr crit;
events {{}}
http {{
  access_log off;
  client_body_temp_path body;
  proxy_temp_path proxy;
  fastcgi_temp_path fastcgi;
  uwsgi_temp_path uwsgi;
  scgi_temp_path scgi;
  include nginx-cache.conf;
  server {{ listen 127.0.0.1:{port}; include river-range.location.conf; }}
}}
""")
            proc = subprocess.Popen([NGINX, "-e", "stderr", "-p", td, "-c", "nginx.conf"])
            try:
                def get(path, auth=True, method="GET"):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                    headers = {"Authorization": "Basic dTpw", "Cookie": "secret=1"} if auth else {}
                    conn.request(method, "/river-range/" + path, headers=headers)
                    resp = conn.getresponse()
                    resp.read()
                    conn.close()
                    return resp.status, resp.getheader("X-River-Cache")

                for _ in range(100):
                    self.assertIsNone(proc.poll())
                    try:
                        status = get("", False)[0]
                        break
                    except ConnectionRefusedError:
                        time.sleep(.02)
                else:
                    self.fail("nginx startup timeout")
                self.assertEqual(status, 401)
                for path in ("", "qa-context.json", "ctx-abcd1234/5/1/2.mvt",
                             "relief-tiles/r1/5/1/2.webp", "river-tiles/volga-base/7/2/3.mvt",
                             "river-tiles/volga-channels/7/2/3.mvt"):
                    self.assertEqual(get(path+"?test=1"), (200, "MISS"))
                    self.assertEqual(requests[-1], ("/" + (path or "index.html"), None, None))
                    self.assertEqual(get(path+"?test=2"), (200, "HIT"))
                    self.assertEqual(get(path, False)[0], 401)
                self.assertEqual(len(requests), 6)
                file = "downloads/ru-20261212-234500/2080068680.gpkg"
                self.assertEqual(get(file, False)[0], 401)
                self.assertEqual(get(file), (200, "BYPASS"))
                self.assertEqual(get(file), (200, "BYPASS"))
                self.assertEqual(len(requests), 8)
                for url in ("tasks.json","tasks.json?fresh=1"):
                    self.assertEqual(get(url,False),(200,None))
                    self.assertEqual(requests[-1],("/tasks.json",None,None))
                self.assertEqual(len(requests),10)
                self.assertEqual(get("tasks.json"),(200,None))
                self.assertEqual(requests[-1],("/tasks.json",None,None))
                self.assertEqual(get("tasks.json",False,"POST")[0],405)
                for url in ("tasks.json/","tasks.js","current.json","map.js","index.html",""):
                    self.assertIn(get(url,False)[0],(401,404))
                self.assertEqual(get("current.json",False)[0],401)
                self.assertEqual(get("current.json"),(200,"BYPASS"))
                self.assertEqual(get("current.json"),(200,"BYPASS"))
                self.assertEqual(get("tasks.js")[0],200)
                self.assertEqual(get("river-tiles/ru-1/subbasins.json")[0],200)
                water = "river-tiles/ru-20261216-164054-476037156/waterbodies.geojson"
                self.assertEqual(get(water, False)[0], 401)
                self.assertEqual(get(water), (200, "MISS"))
                self.assertEqual(requests[-1], ("/" + water, None, None))
                self.assertEqual(get(water), (200, "HIT"))
                self.assertEqual(get("river-tiles/ru-1/other.geojson")[0], 404)
                for name in ("downloads/ru-20261212-234500/all.gpkg",
                             "downloads/ru-20261212-234500-123456789/all.gpkg"):
                    self.assertEqual(get(name, False)[0],401)
                    self.assertEqual(get(name),(200,"BYPASS"))
                for path in ("downloads/ru-20261212-234500/index.gpkg", "downloads/a.gpkg", "data.gpkg", "monitor.json", "index/", ".env"):
                    self.assertEqual(get(path)[0], 404)
                for _ in range(2):
                    self.assertEqual(get("river-tiles/missing/7/2/3.mvt"), (503, "MISS"))
                access = runpy.run_path(str(SOURCE/"tasks-exje.py"))["access"]
                proxy = root/"river-range.proxy.conf"
                private = proxy.read_text().replace(td + "/", "/etc/nginx/")
                public = access(private, "public")
                self.assertEqual(access(public, None), public)
                self.assertEqual(access(public, "private"), private)
                proxy.write_text(public.replace("/etc/nginx/", td + "/"))
                proc.send_signal(1)
                for _ in range(100):
                    if all(get("",False)[0] == 200 for _ in range(10)):
                        break
                    time.sleep(.02)
                for path in ("", "current.json", "tasks.json", "map.js", file, water, "river-tiles/ru-1/5/1/2.mvt"):
                    self.assertEqual(get(path,False)[0],200,path)
                for path in ("monitor.json", "index/", "data.gpkg", "downloads/a.gpkg"):
                    self.assertEqual(get(path,False)[0],404)
                self.assertEqual(get("",False,"POST")[0],405)
            finally:
                proc.terminate()
                proc.wait(timeout=5)
