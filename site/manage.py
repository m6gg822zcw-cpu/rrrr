"""Local setup. No system changes or requests to Google."""

import argparse
import ipaddress
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
IMAGE = "ghcr.io/mag1cfall/aistudio2api"


def existing(path, text):
    with Path(path).open("x") as f:
        f.write(text)


def digest(source):
    if not re.fullmatch(
        re.escape(IMAGE)
        + r"(?::(?![A-Za-z0-9_.-]*slim)[A-Za-z0-9_.-]+|@sha256:[a-f0-9]{64})",
        source,
    ):
        raise SystemExit("需要完整版本的官方项目镜像地址。")
    if "@sha256:" in source:
        return source
    subprocess.run(["docker", "pull", source], check=True)
    refs = subprocess.check_output(
        [
            "docker",
            "image",
            "inspect",
            source,
            "--format",
            "{{range .RepoDigests}}{{println .}}{{end}}",
        ],
        text=True,
    )
    for item in refs.splitlines():
        if re.fullmatch(re.escape(IMAGE) + r"@sha256:[a-f0-9]{64}", item):
            return item
    raise SystemExit("没有可固定的镜像摘要，尚未创建配置。")


def init(args):
    addr = ipaddress.IPv4Address(args.ip)
    if (
        not addr.is_global
        or addr.is_multicast
        or addr.is_reserved
        or not 1 <= args.port <= 65535
        or args.port == 80
    ):
        raise SystemExit("需要实际公网 IPv4，HTTPS 端口不能为 80。")
    host = str(addr) + (":" + str(args.port) if args.port != 443 else "")
    if any(
        os.path.lexists(x)
        for x in (
            ".env",
            "private",
            "studio-data",
            "egress-control",
            "egress-state",
            "state",
            "edge.conf",
        )
    ):
        raise SystemExit("已存在配置或数据，请勿重复初始化。请用 show 查看安装信息。")
    if os.path.lexists("tls") and (
        not Path("tls").is_dir() or Path("tls").is_symlink()
    ):
        raise SystemExit("TLS 目录不适用")
    img = digest(args.image)
    setup(host, args.port, addr, img)
    print("配置已生成。请申请并部署 HTTPS 证书，再启动服务。")
    print("控制台地址    https://" + host + "/nebula/")
    print("完成后在受信任的终端运行 sudo python3 manage.py show")


def setup(host, port, addr, img):
    user = "admin"
    password = secrets.token_urlsafe(27)
    key = "sk-" + secrets.token_urlsafe(36)
    for d in (
        "tls",
        "private",
        "studio-data",
        "egress-control",
        "egress-state",
        "state",
    ):
        Path(d).mkdir(mode=0o700, exist_ok=d == "tls")
    existing("private/tavo", key + "\n")
    os.chown("private/tavo", 65532, 65532)
    os.chmod("private/tavo", 0o400)
    for d in ("state", "egress-control", "egress-state"):
        os.chown(d, 65532, 65532)
    existing("state/no-external-master", "1\n")
    existing(".env", f"PORT={port}\nORIGIN=https://{host}\nSTUDIO_IMAGE={img}\n")
    existing(
        "studio-data/.env",
        f"""ADMIN_AUTH_ENABLED=true
ADMIN_USERNAME={user}
ADMIN_PASSWORD={password}
PROXY_API_KEY={key}
PROXY=http://egress:3128
LISTEN_ADDR=0.0.0.0:2048
AUTO_START=true
REQUEST_BODY_LOG=false
LOG_FILE=false
UPSTREAM_CHANNELS=playground
DISCOVER_HIDDEN_MODELS=false
CONTINUATION_REWRITE=false
USER_MESSAGE_REWRITE=off
MAX_ACCOUNT_SWITCHES=0
MAX_HIGH_DEMAND_SWITCHES=0
MAX_QUOTA_SWITCHES=0
FIRST_EVENT_HEDGE=off
PER_ACCOUNT_CONCURRENCY=1
WARM_STARTUP_CONCURRENCY=1
WARM_WORKER_LIMIT=0
""",
    )
    template = Path("deploy/edge.conf.in").read_text()
    existing(
        "edge.conf", template.replace("__IP__", str(addr)).replace("__HOST__", host)
    )
    prepare_v2(None)


def prepare_v2(_):
    """Create only missing V2 material. Never overwrite keys on an upgrade."""
    for d in ("private", "state"):
        folder = Path(d)
        if not folder.is_dir() or folder.is_symlink():
            raise SystemExit("未找到可用的 V1 数据目录。")
    if not Path("private/tavo").is_file():
        raise SystemExit("缺少原安装的私有 Key，停止操作。")
    for name in ("network", "smtp_password"):
        f = Path("private") / name
        if f.is_symlink():
            raise SystemExit("密钥不接受符号链接。")
        if not f.exists():
            if name == "network" and Path("state/network.sqlite3").exists():
                raise SystemExit("已存在网络数据库，必须找回原密钥。")
            with f.open("xb") as out:
                if name == "network":
                    out.write(secrets.token_bytes(32))
            os.chown(f, 65532, 65532)
            os.chmod(f, 0o400)
        elif not f.is_file() or (name == "network" and f.stat().st_size != 32):
            raise SystemExit("请检查密钥文件，拒绝覆盖。")
    probe = Path("disk-probe")
    if probe.is_symlink():
        raise SystemExit("disk-probe 不可为链接。")
    probe.mkdir(mode=0o755, exist_ok=True)
    if list(probe.iterdir()):
        raise SystemExit("disk-probe 必须为空。")
    probe.chmod(0o755)


def show(_):
    if not sys.stdout.isatty():
        raise SystemExit("仅允许在私有交互终端显示，不可重定向。")

    def config(path):
        return dict(
            line.split("=", 1)
            for line in Path(path).read_text().splitlines()
            if line and not line.lstrip().startswith("#") and "=" in line
        )

    origin = config(".env")["ORIGIN"]
    auth = config("studio-data/.env")
    print("请勿截图或转发本页。")
    print("控制台    " + origin + "/nebula/")
    print("管理用户  " + auth["ADMIN_USERNAME"])
    print("管理密码  " + auth["ADMIN_PASSWORD"])
    print("Tavo 地址 " + origin + "/v1")
    print("API Key   登录云渡 → 密钥 → 创建 Key")


if __name__ == "__main__":
    os.chdir(ROOT)
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(required=True)
    p = sub.add_parser("init")
    p.add_argument("ip")
    p.add_argument("--port", type=int, default=8443)
    p.add_argument("--image", default=IMAGE + ":latest")
    p.set_defaults(func=init)
    sub.add_parser("show").set_defaults(func=show)
    sub.add_parser("prepare-v2").set_defaults(func=prepare_v2)
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("请在服务器安装目录使用 sudo 执行。")
    if ROOT.stat().st_uid != 0 or ROOT.stat().st_mode & 0o022:
        raise SystemExit("安装目录应由 root 持有且不可由他人写入。")
    args.func(args)
