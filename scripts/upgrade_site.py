"""云渡 3.3.0 现有站点升级工具。请使用随版本发布的 pyz 和独立站点部署包。"""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import zipfile

if __name__ == "__main__" and not zipfile.is_zipfile(sys.argv[0]):
    sys.exit("请使用原始 .pyz 升级工具。")

import deploy as d

TARGET = (3, 3, 0)


def trust(archive):
    """Read the pinned digest from this very zipapp, never from the site or stdin."""
    with zipfile.ZipFile(archive) as z:
        d.require(z.namelist().count("trust.json") == 1 and z.getinfo("trust.json").file_size <= 256,
                  "升级工具缺少可信发布信息")
        info = json.loads(z.read("trust.json"))
    d.require(isinstance(info, dict) and set(info) == {"sha256"} and
              isinstance(info["sha256"], str) and re.fullmatch("[0-9a-f]{64}", info["sha256"]),
              "升级工具内的校验值无效")
    return info["sha256"]


def _private(path):
    d.require(path.resolve() == path and path.is_dir() and path.stat().st_uid == os.geteuid()
              and not path.stat().st_mode & 0o022, "部署记录或备份目录权限异常")


@contextlib.contextmanager
def _lock(path, *, directory=False, create=False):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if directory:
        flags |= os.O_DIRECTORY
    if create:
        flags |= os.O_CREAT
    fd = os.open(path, flags, 0o600)
    try:
        st = os.fstat(fd)
        d.require(directory or (stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and
                                st.st_uid == os.geteuid() and not st.st_mode & 0o022), "部署锁权限异常")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise d.Fault("其他部署任务持有锁，请稍后再试") from None
        yield
    finally:
        os.close(fd)


@contextlib.contextmanager
def locked(site, mutate):
    # Check mode neither creates the app's operations directory nor a lock file.
    with contextlib.ExitStack() as stack:
        if mutate:
            d.ROOT.mkdir(mode=0o711, parents=True, exist_ok=True)
        if os.path.lexists(d.ROOT):
            _private(d.ROOT)
            if mutate or os.path.lexists(d.ROOT/"lock"):
                stack.enter_context(_lock(d.ROOT/"lock", create=mutate))
            if os.path.lexists(d.ROOT/"active"):
                active = d.read_at(d.ROOT, "active", 64, owner=os.geteuid()).decode()
                d.require(not d.busy(active), "手机端有部署任务进行中，请稍后再试")
        # Use the same directory lock as deploy.change, from preflight until
        # post-switch verification. change_locked is its in-lock implementation.
        stack.enter_context(_lock(site, directory=True))
        if os.path.lexists(d.store(site)):
            _private(d.store(site))
        yield


def _idle_db(path, query, message):
    if not os.path.lexists(path):
        return
    d.require(path.is_file() and path.resolve() == path and path.stat().st_nlink == 1,
              "无法安全读取任务状态")
    wal, shm = Path(str(path)+"-wal"), Path(str(path)+"-shm")
    d.require(not os.path.lexists(str(path)+"-journal"), "任务数据库正在写入，请稍后再试")
    # Opening an idle WAL database in ordinary mode can create sidecars.
    # Never bypass a live WAL by passing immutable=1 unconditionally.
    if os.path.lexists(wal):
        for item in (wal, shm):
            d.require(item.is_file() and item.resolve() == item and item.stat().st_nlink == 1,
                      "任务数据库状态不完整，请检查服务后再试")
        suffix = "?mode=ro"
    else:
        suffix = "?mode=ro&immutable=1"
    with contextlib.closing(sqlite3.connect(path.as_uri()+suffix, uri=True, timeout=2)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        d.require(db.execute(query).fetchone() is None, message)
    if suffix.endswith("immutable=1"):
        d.require(not os.path.lexists(wal), "任务状态变化，请稍后再试")


def idle(site):
    _idle_db(d.HOME/".workbench/history.db",
             "SELECT 1 FROM task WHERE state IN ('queued','approval','running') LIMIT 1",
             "Codex 工作台有未结束的任务，请先等待完成或取消")
    _idle_db(site/"state/inspector.sqlite3", "SELECT 1 FROM trace WHERE status=0 LIMIT 1",
             "请求透视中有未结束的模型请求，请等待完成或核对中断记录")


def platform(site):
    # A compose build executes the existing host's instructions. Only accept
    # the pinned platform with the one legacy route recognized by deploy.
    files = {k:d.read_at(site, k) for k in d.PLATFORM_FILES}
    old = files[d.EDGE_TEMPLATE]
    files[d.EDGE_TEMPLATE] = old.replace(d.model_rule(old), d.NEW_MODELS)
    d.require(d.fingerprint(d.hash_map(files)) == d.PLATFORM_V1,
              "站点安装脚本或容器配置有定制，请先人工核对")
    d.model_rule(d.read_at(site, "edge.conf"))
    d.normalize(d.settings(site)["ORIGIN"])
    d.require(not any((site/name).exists() for name in
              ("compose.yml", "docker-compose.yml", "docker-compose.yaml",
               "compose.override.yml", "compose.override.yaml", "Dockerfile.dockerignore")),
              "发现额外构建或 Compose 配置，未自动切换")
    env = d.read_at(site, ".env", 64000)
    d.require(not re.search(br"(?mi)^\s*(?:export\s+)?COMPOSE_FILE\s*=", env),
              "站点指向自定义 Compose 配置，请先人工核对")


def containers(site, rollback):
    d.dc(site, "config", "--quiet", error="现有 Compose 配置无效")
    for name in ("console","edge"):
        cid = d.dc(site, "ps", "--all", "-q", name)
        d.require(re.fullmatch("[a-f0-9]{12,64}",cid), "未发现唯一的现有站点容器")
        owner = d.run("docker", "inspect", "--format",
                      '{{index .Config.Labels "com.docker.compose.project.working_dir"}}', cid)
        d.require(owner == str(site), "运行中的容器与站点目录不匹配，请核实 --site")
    if not rollback:
        running = d.dc(site,"ps","--status","running","--services")
        d.require({"console","studio","edge","egress"} <= set(running.split()), "原站容器未全部运行")


def running_code(site):
    # Read only the known application modules in the running console, never
    # the environment, credentials, or any user-supplied code.
    names = sorted(name for name in d.APP if name.endswith(".py"))
    probe = ("import pathlib,sys,hashlib,json;"
             "print(json.dumps({n:hashlib.sha256((pathlib.Path('/app')/n).read_bytes()).hexdigest() "
             "for n in sys.argv[1:]}))")
    data = d.dc(site,"exec","-T","console","python","-I","-B","-c",probe,*names,
                timeout=12,error="无法读取网关容器版本")
    d.require(json.loads(data)=={n:d.digest(d.read_at(site,n)) for n in names},
              "运行中网关与站点源码不一致，未通过版本核验")


def validate_source(site, old, package):
    loc = d.store(site)
    previous = d.site_version(old["operations.py"])
    d.require(d.known_release(loc, d.hash_map(old)), "当前网关存在自定义改动或版本未核实，未覆盖")
    if package is not None:
        new = {k:package[k] for k in d.APP}
        d.require(old == new or previous < TARGET, "禁止降级或同版本覆盖不同代码")
    else:
        d.require(previous == TARGET, "本工具只回退由 3.3.0 升级生成的上一版快照")
        d.require((loc/"current").is_file(), "未找到上一版站点快照")
        name = d.read_at(loc, "current", 96, owner=os.geteuid()).decode()
        d.require(re.fullmatch("snapshot-[a-f0-9]{32}",name), "备份编号无效")
        snapshot = loc/name
        _private(snapshot)
        new = d.code(snapshot)
        d.require(d.known_release(snapshot,d.hash_map(new)) and
                  d.site_version(new["operations.py"]) < TARGET, "最近快照不是可核验的较早版本，未回退")
        d.validate(new)
    return previous, d.site_version(new["operations.py"])


@contextlib.contextmanager
def console_progress():
    # Do not publish this synchronous job as an asynchronous phone job.
    report,verify = d.report,d.verify
    def status(progress,message,state="running"):
        print(f"[{progress}%] {message}", flush=True)
    def checked(site):
        verify(site)
        running_code(site)
    d.report,d.verify = status,checked
    try:
        yield
    finally:
        d.report,d.verify = report,verify


def execute(mode, location, package_file, pinned):
    d.require(mode in ("check","apply","rollback"), "操作无效")
    rollback = mode == "rollback"
    d.require(rollback == (package_file is None), "预检和升级需 --package，回滚请省略 --package")
    blob = files = None
    if not rollback:
        path = Path(package_file).absolute()
        blob = d.read_at(path.parent,path.name,d.PACKAGE_LIMIT)
        files = d.package_files(blob,pinned)
        d.require(d.site_version(files["operations.py"]) == TARGET, "需要 3.3.0 站点包")
    site = d.discover({"site":location or ""})
    d.require(site and site.resolve() == site and site != Path("/"), "没有可升级的现有站点，请指定 --site 绝对目录")
    with locked(site, mode!="check"):
        platform(site)
        previous, target = validate_source(site, d.code(site), files)
        containers(site, rollback)
        if not rollback:
            running_code(site)
        idle(site)
        print("已核对",site,".".join(map(str,previous)),"→",".".join(map(str,target)),flush=True)
        if mode == "check":
            print("预检通过。未写入站点、修改服务或发起模型调用。",flush=True)
            return
        args = {"action":"rollback"} if rollback else {"action":"upgrade","sha256":pinned}
        with console_progress():
            if not rollback:
                d.verify(site)
            idle(site)
            message = d.change_locked(site,args,blob)
        print(message,flush=True)
        print("站点版本", ".".join(map(str,target)), "已核验。仅回退代码，账号、密钥与数据库未回退。" if rollback
              else "已核验。保留原站配置、账号、密钥与住宅 IP 绑定。",flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    for flag in ("--site","--package"):
        parser.add_argument(flag, help="现有站点绝对路径" if flag=="--site" else "原始 3.3.0 站点 .tar.gz")
    modes = parser.add_mutually_exclusive_group(required=True)
    for mode in ("check","apply","rollback"):
        modes.add_argument("--"+mode,dest="mode",action="store_const",const=mode)
    args = parser.parse_args()
    os.umask(0o077)
    d.require(sys.version_info >= (3,10), "需要 Python 3.10 或更高版本")
    d.require(os.getuid()==0 and os.geteuid()==0,"请在服务器管理员终端用 sudo 运行")
    execute(args.mode,args.site,args.package,trust(sys.argv[0]))


if __name__ == "__main__":
    try:
        main()
    except d.Fault as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, SyntaxError, sqlite3.Error, zipfile.BadZipFile):
        sys.exit("升级已停止，请核对原始文件、运行服务、备份及目录权限。")
