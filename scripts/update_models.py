#!/usr/bin/env python3
"""Standalone, local installer for YunDu 4.1, upgrading gateway 3.2.3 to 3.2.4."""
import argparse
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

PACKAGE = Path(__file__).resolve().parents[1]
TEMPLATE = "deploy/edge.conf.in"
FILES = {"gateway.py", "native.py", "dispatch.py", "operations.py",
         "web/app.js", "web/design.css", TEMPLATE}
OLD = b'    location ~ "^/v1(beta)?/models/[a-zA-Z0-9][a-zA-Z0-9._()-]{0,151}(:(generateContent|streamGenerateContent|countTokens))?$" {'
ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
       "HOME": "/root", "LANG": "C.UTF-8"}


class Error(Exception):
    pass


def require(ok, why):
    if not ok:
        raise Error(why)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def regular(p):
    require(p.is_file() and p.resolve() == p and p.stat().st_nlink == 1,
            "缺少部署文件或检测到链接，请核对站点目录、权限和解压目录。")
    return p


def read(p):
    require(regular(p).stat().st_size <= 2_000_000, "源文件大小异常。")
    return p.read_bytes()


def atomic(p, data, existing=False):
    info = regular(p).stat() if existing else None
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".yd-")
    try:
        with os.fdopen(fd, "wb") as stream:
            if info:
                os.fchown(fd, info.st_uid, info.st_gid)
                os.fchmod(fd, stat.S_IMODE(info.st_mode) & 0o777)
            stream.write(data)
            stream.flush()
            os.fsync(fd)
        os.replace(tmp, p)
    finally:
        Path(tmp).unlink(missing_ok=True)


def package():
    manifest = json.loads(read(PACKAGE/"manifest.json"))
    require(type(manifest) is dict and set(manifest) in (FILES, FILES | {"web/index.html"}),
            "升级清单不匹配，请重新解压完整升级包。")
    fresh = {}
    for name, digests in manifest.items():
        data = read(PACKAGE/"site"/name)
        require(sha(data) == digests["new"] and re.fullmatch("[a-f0-9]{64}", digests["old"]),
                name + " 的升级包校验失败。")
        if name.endswith(".py"):
            compile(data, name, "exec")
        fresh[name] = data
    rules = [line for line in fresh[TEMPLATE].splitlines() if b"/v1(beta)?/models/" in line]
    require(len(rules) == 1 and rules[0] != OLD and
            sha(fresh[TEMPLATE].replace(rules[0], OLD)) == manifest[TEMPLATE]["old"],
            "本包只支持替换一条模型路径规则。")
    return manifest, fresh, rules[0]


def docker(site, *args, timeout=30):
    try:
        r = subprocess.run(["docker", *args], cwd=site, stdin=subprocess.DEVNULL,
                           capture_output=True, env=ENV, timeout=timeout, check=True)
        return r.stdout.decode().strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise Error("Docker 检查或操作失败，请在站点目录检查 Compose 和容器状态。") from None


def dc(site, *args, **kwargs):
    return docker(site, "compose", *args, **kwargs)


def target(site, rollback):
    for name in ("compose.yaml", ".env", "Dockerfile", ".dockerignore", "private/tavo", "state/dispatch.sqlite"):
        regular(site/name)
    dc(site, "config", "--quiet")
    for service in ("console", "edge"):
        ident = dc(site, "ps", "--all", "-q", service)
        require(re.fullmatch("[0-9a-f]{12,64}", ident), "未找到唯一的云渡 " + service + " 容器。")
        origin = docker(site, "inspect", "--format",
                        '{{index .Config.Labels "com.docker.compose.project.working_dir"}}', ident)
        require(origin == str(site), "容器实际的 Compose 目录和指定目录不一致。")
    if not rollback:
        require({"console", "edge", "studio", "egress"} <= set(dc(site, "ps", "--status", "running", "--services").split()),
                "现有云渡服务未全部启动，请先检查容器。")


def verify(site, expected):
    # Probe only the local TLS listener, never authenticate or call a model.
    origin = next((line[7:].strip().strip("'\"") for line in read(site/".env").decode().splitlines()
                   if line.startswith("ORIGIN=")), "")
    require(re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", origin), "无法验证站点 HTTPS 地址。")
    addr = urlsplit(origin)
    ctx = ssl.create_default_context()
    for _ in range(16):
        try:
            dc(site, "exec", "-T", "edge", "nginx", "-t", timeout=8)
            for resource, status in (("/nebula/", b"200"), ("/v1/models", b"401")):
                with socket.create_connection(("127.0.0.1", addr.port or 443), 3) as sock, \
                        ctx.wrap_socket(sock, server_hostname=addr.hostname) as c:
                    c.sendall(f"GET {resource} HTTP/1.1\r\nHost: {addr.netloc}\r\nConnection: close\r\n\r\n".encode())
                    if c.recv(1024).split()[1:2] != [status]:
                        raise OSError()
            probe = ("import pathlib,hashlib;print(hashlib.sha256("
                     "pathlib.Path('/app/gateway.py').read_bytes()).hexdigest())")
            require(dc(site, "exec", "-T", "console", "python", "-I", "-c", probe) == sha(expected["gateway.py"]),
                    "运行网关的代码版本与站点不一致。")
            return
        except (Error, OSError):
            time.sleep(2)
    raise Error("Nginx、HTTPS、网关版本或匿名请求拦截未通过检查。")


def save_backup(site, root, old):
    root.mkdir(mode=0o700, exist_ok=True)
    require(root.is_dir() and root.resolve() == root and root.stat().st_uid == os.geteuid()
            and not root.stat().st_mode & 0o077, "私有备份目录权限异常。")
    folder = Path(tempfile.mkdtemp(prefix="snapshot-", dir=root))
    for name, data in old.items():
        (folder/name).parent.mkdir(mode=0o700, exist_ok=True)
        atomic(folder/name, data)
    db = regular(site/"state/dispatch.sqlite")
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True)) as source, \
            closing(sqlite3.connect(folder/"dispatch.sqlite")) as destination:
        source.backup(destination)
        require(destination.execute("PRAGMA quick_check").fetchone() == ("ok",), "数据库快照未通过检查。")
    atomic(root/"latest", folder.name.encode())
    print("已私有备份待更新文件和密钥数据库，备份编号 " + folder.name, flush=True)


def load_backup(root, manifest):
    require(root.is_dir() and root.resolve() == root and root.stat().st_uid == os.geteuid()
            and not root.stat().st_mode & 0o077, "缺少本次更新的私有备份，或目录权限异常。")
    name = read(root/"latest").decode()
    require(re.fullmatch("snapshot-[A-Za-z0-9_-]+", name), "备份标记异常。")
    batch = {n: read(root/name/n) for n in set(manifest) | {"edge.conf"}}
    require(all(sha(batch[n]) == row["old"] for n, row in manifest.items()), "备份与本包不匹配。")
    return batch


def update(site, mode):
    require(site.is_absolute() and site.is_dir() and site.resolve() == site and site != Path("/"),
            "请使用没有符号链接的实际站点绝对路径。")
    require(PACKAGE != site and site not in PACKAGE.parents and PACKAGE not in site.parents,
            "请在生产站点之外的独立目录中解压升级包。")
    manifest, fresh, rule = package()
    root = site.parent/(".yundu-models-" + sha(str(site).encode())[:16])
    live = {n: read(site/n) for n in set(manifest) | {"edge.conf"}}
    rollback = mode == "rollback"
    original = load_backup(root, manifest) if rollback else live
    edge = original["edge.conf"]
    require((edge.splitlines().count(OLD) == 1 and edge.count(OLD) == 1 and rule not in edge) or
            (not rollback and edge.splitlines().count(rule) == 1 and OLD not in edge),
            "edge.conf 的模型路径规则已定制，请让服务器 Codex 仅合并该条规则。")
    fresh["edge.conf"] = edge.replace(OLD, rule)
    if not rollback and live == fresh:
        target(site, False)
        verify(site, fresh)
        print("已是本版，验证通过，未重复更新。")
        return
    for name, data in live.items():
        ok = (data in (original[name], fresh[name]) if rollback else
              (sha(data) == manifest[name]["old"] if name != "edge.conf" else OLD in edge))
        require(ok, name + " 含本地修改或版本不匹配，已停止。请让服务器 Codex 比对并合并，勿强制覆盖。")
    target(site, rollback)
    if not rollback:
        verify(site, live)
    if mode == "check":
        print("通过。清单、部署目录、当前网关及匿名访问控制正常，尚未更新。")
        return
    if rollback:
        print("将恢复旧网关。旧版不会执行新模型限制，请先停止向其他用户提供此入口。", flush=True)
    else:
        save_backup(site, root, live)
    desired = original if rollback else fresh
    require(all(read(site/n) == b for n,b in live.items()), "站点在检查期间发生变化，已停止。")
    touched = [n for n in desired if desired[n] != live[n]]

    def write(batch):
        for n in touched:
            atomic(site/n, batch[n], existing=True)

    def start(batch):
        # Recreate edge for its single-file bind mount after the atomic rename.
        dc(site, "up", "-d", "--no-deps", "--no-build", "--pull", "never",
           "--force-recreate", "console", "edge", timeout=200)
        verify(site, batch)

    started = False
    try:
        print("正在更新控制台并验证入口…", flush=True)
        write(desired)
        dc(site, "build", "console", timeout=900)
        started = True
        start(desired)
    except (Exception, KeyboardInterrupt):
        try:
            write(live)
            if started:
                dc(site, "build", "console", timeout=900)
                start(live)
            else:
                verify(site, live)
        except Exception:
            raise Error("自动恢复未通过。请保留私有备份，并让服务器 Codex 检查容器和源文件。") from None
        raise Error("更新或回退未完成，已恢复到操作前版本并复验。") from None
    print("回退完成，未恢复或覆盖数据库。" if rollback else "模型管理更新完成。未改动账号、Key、出口或工作台。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=Path, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    for item in ("check", "apply", "rollback"):
        group.add_argument("--"+item, dest="mode", action="store_const", const=item)
    args = parser.parse_args()
    os.umask(0o077)
    require(os.geteuid() == 0, "请用 sudo 运行以便核对本地 Docker 和私有目录。")
    lock = os.open(args.site, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        update(args.site, args.mode)
    finally:
        os.close(lock)


if __name__ == "__main__":
    try:
        main()
    except (Error, OSError, ValueError, TypeError, KeyError, SyntaxError, sqlite3.Error) as exc:
        sys.exit(str(exc) if isinstance(exc, Error) else "升级已停止。请检查包完整性、目录权限、数据备份及并发操作。")
