"""Exercise the exact deployed Nginx model location with encoded URLs on loopback."""
from pathlib import Path
from http.client import HTTPConnection
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.parse

import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"server"))
import deploy


def main():
    # Load the current route directly. The archived model patch and its
    # manifest describe 3.2.4 and must not be applied to a 3.3.0 checkout.
    template = (ROOT/"site"/deploy.EDGE_TEMPLATE).read_bytes()
    location = deploy.model_rule(template)
    legacy = json.loads((ROOT/"manifest.json").read_bytes())[deploy.EDGE_TEMPLATE]
    if (location != deploy.NEW_MODELS or deploy.digest(template) != legacy["new"]
            or deploy.digest(template.replace(location, deploy.OLD_MODELS)) != legacy["old"]):
        raise RuntimeError("Unexpected changes to the pinned Nginx template")
    nginx = shutil.which("nginx") or "/usr/sbin/nginx"
    with tempfile.TemporaryDirectory() as tmp:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        conf = Path(tmp) / "nginx.conf"
        conf.write_text(f"""daemon off;
master_process off;
pid {tmp}/nginx.pid;
error_log stderr warn;
events {{}}
http {{
    access_log off;
    client_body_temp_path {tmp}/body;
    proxy_temp_path {tmp}/proxy;
    fastcgi_temp_path {tmp}/fastcgi;
    uwsgi_temp_path {tmp}/uwsgi;
    scgi_temp_path {tmp}/scgi;
    server {{
        listen 127.0.0.1:{port};
        {location.decode()}
            return 204;
        }}
        location / {{ return 404; }}
    }}
}}
""")
        task = subprocess.Popen([nginx, "-p", tmp, "-c", str(conf)])
        try:
            for _ in range(100):
                if task.poll() is not None:
                    raise RuntimeError("Nginx failed to start")
                try:
                    with socket.create_connection(("127.0.0.1",port), timeout=1):
                        break
                except OSError:
                    time.sleep(.025)
            names = (("gemini-pro",204), ("云渡-Pro",204), ("月"*64,204),
                     ("gemini-2.5(high)",204), ("bad/name",404), ("bad:name",404))
            for name, expected in names:
                for prefix, suffix in (("/v1/models/",""),("/v1beta/models/",":streamGenerateContent?alt=sse")):
                    conn = HTTPConnection("127.0.0.1",port,timeout=2)
                    try:
                        conn.request("GET",prefix+urllib.parse.quote(name,safe="")+suffix)
                        status=conn.getresponse().status
                        if status != expected:
                            raise RuntimeError(f"Unexpected edge result for {name}: {status}")
                    finally:
                        conn.close()
        finally:
            task.terminate()
            task.wait(timeout=5)
    print("Passed 12 model URL checks in Nginx")

if __name__ == "__main__":
    main()
