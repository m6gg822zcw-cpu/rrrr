#!/usr/bin/env python3
"""Check the running Docker project from its directory. No external requests.

Run using the same Compose project, environment and overrides used for startup.
Only safe labels are reported. Never print raw environment or inspect output.
"""

import argparse
import json
import re
import subprocess
import sys


class Block(Exception):
    pass


def run(*argv):
    result = subprocess.run(
        ["docker", *argv], check=True, capture_output=True, timeout=20
    )
    return result.stdout.decode().strip()


def inspect(role):
    ident = run("compose", "ps", "-q", role)
    if not re.fullmatch("[a-f0-9]{12,64}", ident):
        raise Block(role + " 未运行或实例数量异常")
    template = (
        "{{json .State.Running}}\n{{json .HostConfig.PortBindings}}\n"
        "{{json .NetworkSettings.Networks}}\n{{json .HostConfig.NetworkMode}}\n"
        "{{json .HostConfig.Privileged}}\n{{json .HostConfig.CapAdd}}\n"
        '{{range .Config.Env}}{{if eq . "PROXY=http://egress:3128"}}proxy-set{{end}}{{end}}'
    )
    lines = run(
        "inspect", "--type", "container", "--format", template, ident
    ).splitlines()
    running, ports, nets, mode, privileged, caps = map(json.loads, lines[:6])
    if not running or mode == "host" or privileged or caps:
        raise Block(role + " 的进程状态、权限或隔离配置异常")
    if role == "studio" and lines[6:] != ["proxy-set"]:
        raise Block("studio 未指定单一内部出口")
    return ports or {}, set(nets)


def check(strict):
    containers = {
        role: inspect(role) for role in ("studio", "egress", "console", "edge")
    }
    for role, (ports, _) in containers.items():
        if role != "edge" and ports:
            raise Block(role + " 不能发布端口")
    if set(containers["edge"][0]) != {"8443/tcp"}:
        raise Block("edge 应只发布容器端口 8443")
    studio, egress, console, edge = [item[1] for item in containers.values()]
    pair = studio & egress
    backend = studio & console & edge
    if (
        len(pair) != 1
        or len(backend) != 1
        or pair & (console | edge)
        or studio != pair | backend
        or len(egress) != 2
        or (egress & (console | edge))
    ):
        raise Block("studio 或 egress 网络拓扑与隔离设计不一致")
    for name in studio:
        if run("network", "inspect", "--format", "{{.Internal}}", name) != "true":
            raise Block("studio 存在对外网络，禁止放行")
    if (
        run(
            "network", "inspect", "--format", "{{.Internal}}", next(iter(egress - pair))
        )
        != "false"
    ):
        raise Block("egress 缺少出口网络")
    print("PASS 应用内部端口未发布，studio 仅接入隔离网络，代理环境指向 egress")
    probe = """import asyncio
from egress import Control
s=asyncio.run(Control().snapshot())
print('ready' if s.get('active') is True and s.get('configured') and s.get('status')=='ready'
      else 'empty' if s.get('status')=='empty' else 'failed' if s.get('status')=='failed' else 'offline')"""
    status = run("compose", "exec", "-T", "console", "python", "-B", "-c", probe)
    if status not in ("ready", "empty", "failed"):
        raise Block("管理容器不能连接本地出口控制套接字")
    print("PASS 控制套接字可用")
    if status == "ready":
        print("出口检测正常。仍需实际确认 Google 授权和模型响应。")
    elif status == "empty" and not strict:
        print("待配置代理。登录和模型转发保持阻断。")
    else:
        raise Block("出口尚未就绪，请在网页进行检测")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="检查云渡 3.1 网络与控制套接字")
    parser.add_argument(
        "--require-ready", action="store_true", help="填写代理后要求出口就绪"
    )
    try:
        check(parser.parse_args().require_ready)
    except Block as exc:
        sys.exit(str(exc))
    except Exception:
        sys.exit("无法读取当前 Compose 状态，请核对项目、容器版本和 Docker 权限。")
