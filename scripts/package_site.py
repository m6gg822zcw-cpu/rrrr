"""Build an independent, versioned YunDu site archive. Never part of the IPA."""
import gzip
import hashlib
import io
import json
import re
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT/"site"
FILES = frozenset("""
.dockerignore Dockerfile account_routes.py compose.yaml deploy/check_live.py
deploy/check_proxy_path.py deploy/domain.py deploy/edge.conf.in deploy/ip-cert.sh
dispatch.py egress.py gateway.py inspector.py manage.py monitor.py native.py
netcheck.py network_setup.py operations.py proxy_transport.py requirements.txt
route_lock.py studio_admin.py vitals.py web/app.js web/app.webmanifest web/boot.js
web/design.css web/egress.css web/egress.js web/icon.png web/icon.svg
web/index.html web/moon.png web/moon.webp web/tide.svg web/viewer.css web/viewer.js
""".split())


def sha(data):
    return hashlib.sha256(data).hexdigest()


def pack():
    contents = {}
    for name in sorted(FILES):
        file = SITE / name
        if file.resolve() != file or not file.is_file() or not 0 < file.stat().st_size <= 16_000_000:
            raise ValueError("Invalid file: "+name)
        contents[name] = file.read_bytes()
    version = re.search(rb'release="(3\.\d+\.\d+)"', contents["operations.py"])
    if not version:
        raise ValueError("Missing version")
    version = version[1].decode()
    manifest = dict(format="yundu-site-v1",version=version,
                    files={name:sha(raw) for name,raw in contents.items()})
    contents["yundu-package.json"] = json.dumps(manifest,sort_keys=True,separators=(",",":")).encode()
    buf = io.BytesIO()
    with gzip.GzipFile(filename="",fileobj=buf,mode="wb",mtime=0,compresslevel=6) as gz:
        with tarfile.open(fileobj=gz,mode="w",format=tarfile.USTAR_FORMAT) as tar:
            for name,data in sorted(contents.items()):
                item = tarfile.TarInfo(name)
                item.size = len(data)
                item.mode = 0o644
                item.mtime = item.uid = item.gid = 0
                tar.addfile(item,io.BytesIO(data))
    return version,buf.getvalue()


if __name__ == "__main__":
    version, blob = pack()
    path = Path(sys.argv[1] if len(sys.argv)>1 else ROOT/"out-site") / ("YunDu-Site-"+version+".tar.gz")
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(blob)
    print(path, len(blob), sha(blob))
