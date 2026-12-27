"""Offline enrollment helper. Only accepts endpoints on a private TTY."""

import argparse
import sys
import warnings
from getpass import GetPassWarning, getpass
from pathlib import Path

from netcheck import NetChecks


def main():
    parser = argparse.ArgumentParser(description="云渡网络诊断 · 管理已授权线路")
    verbs = parser.add_subparsers(dest="verb", required=True)
    verbs.add_parser("list")
    for v in ("add", "remove"):
        verbs.add_parser(v).add_argument("id")
    args = parser.parse_args()
    try:
        net = NetChecks(Path("/state"), Path("/run/secrets/network").read_bytes())
        if args.verb == "list":
            data = net.snapshot()
            for item in data["choices"] + data["profiles"]:
                print(
                    item["id"], item["kind"], "已监控" if "name" in item else "待添加"
                )
            return
        if not sys.stdin.isatty() or not sys.stderr.isatty():
            raise SystemExit("线路信息只允许在私有交互终端输入。")
        if args.verb == "add":
            with warnings.catch_warnings():
                warnings.simplefilter("error", GetPassWarning)
                endpoint = getpass("输入已授权诊断线路 URL，内容不会显示 > ")
            net._enroll(args.id, endpoint)
            print("已登记。请在手机网络页选择编号并添加监测。")
        else:
            if input("确认移除密文和诊断历史，请再次输入编号 > ") != args.id:
                raise SystemExit("已取消。")
            net._remove(args.id)
            print("已移除。")
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except (GetPassWarning, EOFError, KeyboardInterrupt, OSError):
        raise SystemExit("未完成，请检查文件、终端权限或重试。") from None


if __name__ == "__main__":
    main()
