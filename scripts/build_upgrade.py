"""Package the pinned 3.3.0 zipapp and a matching site. No private files included."""
from pathlib import Path
from io import BytesIO
import json
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"scripts"), str(ROOT/"server")]
import package_site
import deploy


def archive(entries):
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for name, data in sorted(entries.items()):
            item = zipfile.ZipInfo(name, (2026, 12, 27, 0, 0, 0))
            item.external_attr = 0o100600 << 16
            item.create_system = 3
            z.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
    return buffer.getvalue()


def build():
    version, data = package_site.pack()
    digest = deploy.digest(data)
    files = deploy.package_files(data, digest)
    if version != "3.3.0" or set(files) != deploy.SITE_FILES:
        raise ValueError("Unexpected gateway release")
    release = archive({
        "__main__.py": (ROOT/"scripts/upgrade_site.py").read_bytes(),
        "deploy.py": (ROOT/"server/deploy.py").read_bytes(),
        "trust.json": json.dumps({"sha256": digest}, separators=(",", ":")).encode()
    })
    return {f"YunDu-Site-{version}.tar.gz": data, f"YunDu-Upgrade-{version}.pyz": release}


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT/"out-site"
    out.mkdir(parents=True, exist_ok=True)
    for name, data in build().items():
        (out/name).write_bytes(data)
        print(deploy.digest(data), name)
