"""One TCP connect from each of the Docker host and Yundu's egress container.

Only for the single authorized proxy entry on the user's own order. In-memory
inputs. No proxy login, payload, Google request, scans, fallback or changes.
Run from the same Compose project directory as the existing instance.
"""

import errno
import inspect
import socket
import ipaddress
import json
import subprocess
import sys


def connect_one(ip, port):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as conn:
            conn.settimeout(6.0)
            conn.connect((ip, port))
        return "OK"
    except (TimeoutError, socket.timeout):
        return "TIMEOUT"
    except OSError as exc:
        return {
            errno.ECONNREFUSED: "REFUSED",
            errno.ECONNRESET: "RESET",
            errno.ENETUNREACH: "ROUTE",
            errno.EHOSTUNREACH: "ROUTE",
            errno.EPERM: "POLICY",
            errno.EACCES: "POLICY",
            errno.ETIMEDOUT: "TIMEOUT",
        }.get(exc.errno, "OTHER")


# The same function runs on both sides. No target data in argv.
CHECK = (
    "import errno, socket, sys, json\n"
    + inspect.getsource(connect_one)
    + "\nprint(connect_one(*json.load(sys.stdin)))\n"
)
LABELS = {
    "OK": "TCP 已接通",
    "TIMEOUT": "连接超时",
    "REFUSED": "端口拒绝连接",
    "RESET": "连接被重置",
    "ROUTE": "网络或地址不可达",
    "POLICY": "系统拒绝连接",
    "OTHER": "其他网络错误",
    "UNAVAILABLE": "未能在出口容器执行检测",
}


def endpoint(ip, port):
    addr = ipaddress.IPv4Address(ip)
    if (
        not addr.is_global
        or addr.is_reserved
        or addr.is_multicast
        or ip.startswith(("192.0.0.", "192.88.99."))
        or ip == "168.63.129.16"
        or not port.isascii()
        or not port.isdigit()
        or len(port) > 5
        or not 1 <= int(port) <= 65535
    ):
        raise ValueError
    return str(addr), int(port)


def container_check(target):
    try:
        result = subprocess.run(
            [
                "docker",
                "compose",
                "exec",
                "-T",
                "egress",
                "python",
                "-I",
                "-B",
                "-c",
                CHECK,
            ],
            input=json.dumps(target),
            capture_output=True,
            text=True,
            check=True,
            timeout=14,
        )
        status = result.stdout.strip()
        if status in LABELS:
            return status
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass
    return "UNAVAILABLE"


def recommendation(host, container):
    if container == "UNAVAILABLE":
        return "未取得容器结果。检查当前目录、Compose 项目参数、Docker 权限和 egress 状态。"
    if container == "OK":
        return (
            "出口容器已接通 TCP。请在网页按供应商示例核对协议、TLS 证书域名、认证方式和目标访问权限。"
            "短连接成功不代表代理认证、ipify 或 Google 可用。"
        )
    if host == "OK":
        return "只有出口容器未接通。先查 egress 外网网络、默认路由、主机转发和 NAT，勿给 studio 增加直连。"
    return (
        "两处都未接通。先核对供应商给的代理接入地址和端口、线路启用状态、"
        "服务器出站策略和供应商来源限制。此结果无法判断密码对错。"
    )


def main():
    try:
        print("仅输入自己已购买的代理接入 IPv4 和端口。请勿输入账号、密码或链接。")
        target = endpoint(
            input("代理接入 IPv4 > ").strip(), input("代理端口 > ").strip()
        )
    except (ValueError, EOFError):
        sys.exit("格式不符，需要单个公网 IPv4 和端口。未发起连接。")
    host = connect_one(*target)
    container = container_check(target)
    print("宿主机", host, LABELS[host])
    print("出口容器", container, LABELS[container])
    print(recommendation(host, container))


if __name__ == "__main__":
    main()
