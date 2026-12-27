#!/usr/bin/env python3
"""Prepare a domain migration without installing files or contacting the website.

Only 'dns' uses the network, via the system resolver. 'cert' uses a local TLS
handshake in memory. 'stage' only writes two files under a new private directory.
"""
import argparse
import ipaddress
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import sys
import time

DOMAIN = "relay.example.com"
IP = "192.0.2.1"
TEMPLATE = Path(__file__).resolve().with_name("edge.conf.in")


def domain_name(value):
    name = value.lower().removesuffix(".")
    labels = name.split(".")
    if (not value.isascii() or len(name) > 253 or len(labels) < 2
            or not re.fullmatch("[a-z]{2,63}", labels[-1])
            or any(not re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                   for part in labels)):
        raise ValueError("请输入独立 ASCII 域名，不含协议、端口或路径。")
    return name


def dns(domain, ip):
    name = domain_name(domain)
    target = ipaddress.IPv4Address(ip)
    if not target.is_global or target.is_multicast or target.is_reserved:
        raise ValueError("请填写服务器的实有公网 IPv4。")
    answers = socket.getaddrinfo(name + ".", None, socket.AF_UNSPEC, socket.SOCK_STREAM)
    ipv4 = {row[4][0] for row in answers if row[0] == socket.AF_INET}
    ipv6 = {row[4][0] for row in answers if row[0] == socket.AF_INET6}
    errors = []
    if ipv4 != {str(target)}:
        errors.append(f"A 记录应只指向 {target}，本机解析为 {', '.join(sorted(ipv4)) or '空'}。")
    if ipv6:
        errors.append("发现 AAAA 记录，请先核实 IPv6 也能到达相同入口和验证服务。"
                      "仅部署 IPv4 时应移除该子域的错误 AAAA 记录。")
    if errors:
        raise ValueError(" ".join(errors))
    return f"本机解析 {name} → {target}。还需核实公网 DNS、云防火墙与端口。"


def certificate(domain, cert, key, *, cafile=None):
    """Check server chain, SAN, validity and matching key entirely in memory."""
    name = domain_name(domain)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(certfile=cert, keyfile=key, password=lambda: b"")
    client_ctx = ssl.create_default_context(cafile=cafile)
    client_ctx.hostname_checks_common_name = False
    # Each peer's output buffer serves directly as its counterpart's input.
    to_server, to_client = ssl.MemoryBIO(), ssl.MemoryBIO()
    server = server_ctx.wrap_bio(to_server, to_client, server_side=True)
    client = client_ctx.wrap_bio(to_client, to_server, server_hostname=name)
    pending = [client, server]
    for _ in range(16):
        for peer in pending.copy():
            try:
                peer.do_handshake()
                pending.remove(peer)
            except ssl.SSLWantReadError:
                pass
        if not pending:
            break
    if pending:
        raise ValueError("本机证书握手未完成。")
    end = client.getpeercert()["notAfter"]
    if ssl.cert_time_to_seconds(end) <= time.time() + 3600:
        raise ValueError("叶证书剩余有效期不足一小时，请提前续期。")
    return f"{name} 的证书链、域名和私钥匹配，通过本机 TLS 握手。到期时间 {end}"


def _read_env(target):
    # Reject non-regular files and symlinks. Never invoke a shell or interpolate secrets.
    fd = os.open(target / ".env", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as data:
        info = os.fstat(data.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1024 * 1024:
            raise ValueError("需要常规的 .env 文件。")
        raw = data.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024 or b"\0" in raw:
        raise ValueError(".env 过大或格式不受支持。")
    return raw


def _updated(raw, name, port):
    # Accept the simple line format emitted by manage.py. Ambiguous configurations
    # require manual review. Leave all other settings, comments and line endings intact.
    indices = {}
    values = {}
    lines = raw.splitlines(keepends=True)
    for index, line in enumerate(lines):
        text = line.rstrip(b"\r\n")
        if not text.strip() or text.lstrip().startswith(b"#"):
            continue
        match = re.fullmatch(rb"([A-Za-z_][A-Za-z0-9_]*)=(.*)", text)
        if not match or match[1] in indices or match[2].endswith(b"\\"):
            raise ValueError(".env 重复定义或格式不受支持，请人工合并。")
        value = match[2].strip()
        if value.startswith((b"'", b'"', b"`")) and (len(value) < 2 or value[-1:] != value[:1]):
            raise ValueError(".env 中的多行或带引号配置需要人工合并。")
        indices[match[1]] = index
        values[match[1]] = match[2]
    origin = re.fullmatch(rb"https://([A-Za-z0-9.-]+)(?::([1-9][0-9]{0,4}))?",
                          values.get(b"ORIGIN", b""))
    if not origin or values.get(b"PORT") != (origin[2] or b"443"):
        raise ValueError("请核实原 .env 中的 ORIGIN 与 PORT，必须唯一且一致。")
    old_host = origin[1].decode("ascii")
    if re.fullmatch("[0-9.]+", old_host):
        ipaddress.IPv4Address(old_host)
    else:
        domain_name(old_host)
    old_port = int(values[b"PORT"])
    if old_port == 80 or old_port > 65535 or port not in (None, 443, 8443):
        raise ValueError("原 HTTPS 端口无效或新端口不受支持。")
    port = old_port if port is None else port
    host = name if port == 443 else f"{name}:{port}"
    if b"YUNDU_TLS_DIR" not in indices:
        newline = b"\r\n" if b"\r\n" in raw else b"\n"
        if not raw.endswith(b"\n"):
            lines[-1] += newline
        indices[b"YUNDU_TLS_DIR"] = len(lines)
        lines.append(newline)
    for key, val in ((b"PORT", str(port)), (b"ORIGIN", "https://" + host),
                     (b"YUNDU_TLS_DIR", "./tls-domain")):
        index = indices[key]
        line = lines[index]
        lines[index] = key + b"=" + val.encode("ascii") + line[len(line.rstrip(b"\r\n")):]
    return b"".join(lines), host


def stage(target, out, domain=DOMAIN, port=None):
    name = domain_name(domain)
    target, out = Path(target).absolute(), Path(out).absolute()
    if target.resolve(strict=True) != target or not target.is_dir():
        raise ValueError("请使用实际实例目录，避免符号链接。")
    parent = out.parent
    if parent.resolve(strict=True) != parent or out.name in ("", ".", "..") or out.is_relative_to(target):
        raise ValueError("候选目录必须位于实例之外，路径不可含符号链接或父目录跳转。")
    parent_stat = parent.stat()
    if parent_stat.st_uid != os.geteuid() or parent_stat.st_mode & 0o022:
        raise ValueError("请在当前用户所有且禁止其他用户写入的目录中生成候选文件。")
    env, host = _updated(_read_env(target), name, port)
    template = TEMPLATE.read_bytes()
    if b"__IP__" not in template or b"__HOST__" not in template:
        raise ValueError("缺少 3.1 入口模板占位符。")
    edge = template.replace(b"__IP__", name.encode("ascii")).replace(b"__HOST__", host.encode("ascii"))
    out.mkdir(mode=0o700, exist_ok=False)
    for leaf, content in ((".env", env), ("edge.conf", edge)):
        fd = os.open(out / leaf, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(content)
    return f"已生成 https://{host} 的候选 .env 和 edge.conf，未修改现场。请人工合并自定义入口配置。"


def main():
    parser = argparse.ArgumentParser(description="云渡 3.1 域名迁移检查和候选文件生成")
    subs = parser.add_subparsers(dest="action", required=True)
    dns_parser = subs.add_parser("dns", help="使用系统解析器核对 A 和 AAAA")
    dns_parser.add_argument("--ip", default=IP, help=f"服务器公网 IPv4，默认 {IP}")
    cert_parser = subs.add_parser("cert", help="在内存中核对证书、域名和私钥")
    cert_parser.add_argument("--cert", required=True, type=Path, help="fullchain.pem")
    cert_parser.add_argument("--key", required=True, type=Path, help="privkey.pem")
    stage_parser = subs.add_parser("stage", help="在全新目录生成 .env 与 edge.conf 候选")
    stage_parser.add_argument("--target", type=Path, required=True, help="已安装实例目录")
    stage_parser.add_argument("--out", type=Path, required=True, help="实例之外尚不存在的候选目录")
    stage_parser.add_argument("--port", type=int, choices=[443, 8443], help="默认保留原端口")
    for sub in (dns_parser, cert_parser, stage_parser):
        sub.add_argument("--domain", default=DOMAIN, help=f"入口域名，默认 {DOMAIN}")
    args = parser.parse_args()
    try:
        if args.action == "dns":
            print(dns(args.domain, args.ip))
        elif args.action == "cert":
            print(certificate(args.domain, args.cert, args.key))
        else:
            print(stage(args.target, args.out, args.domain, args.port))
    except ssl.SSLError:
        sys.exit("证书检查失败。请核对证书链、受信 CA、域名 SAN、系统时间和配套私钥。")
    except socket.gaierror:
        sys.exit("本机尚未解析到域名，请检查 A 记录与本机 DNS。")
    except FileExistsError:
        sys.exit("候选目录已存在，请选用新目录。")
    except ValueError as exc:
        sys.exit(str(exc))
    except OSError as exc:
        sys.exit("请检查路径、权限和文件类型。错误类型 " + type(exc).__name__)


if __name__ == "__main__":
    main()
