#!/usr/bin/env python3
"""YunDu 4 SSH deployment helper for systemd Linux. No network service or shell input."""
import contextlib
import datetime
import fcntl
import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path
import platform
import pwd
import re
import shutil
import socket
import sqlite3
import ssl
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlsplit
import urllib.request
import uuid

ROOT = Path("/var/lib/yundu4-ops")
RUN = Path("/run/yundu4-ops")
LIB = Path("/usr/local/lib/yundu4")
SITE = Path("/opt/yundu4")
HOME = Path("/var/lib/yundu4")
WORK = HOME/"workspace"
USER = "yundu-codex"
CERT = Path("/opt/yundu4-certbot/bin/certbot")
COD = Path("/usr/local/bin/codex")
SSH_DIR = Path.home()/".yundu4"
ACTIONS = {"install","codex","publish","upgrade","backup","restart","rollback"}
UID = os.getuid()
ENV = {"HOME":"/root","LANG":"C.UTF-8","DEBIAN_FRONTEND":"noninteractive",
       "PATH":"/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"}
APP = frozenset(["account_routes.py","route_lock.py","native.py","egress.py","proxy_transport.py",
                 "studio_admin.py","gateway.py","monitor.py","operations.py","dispatch.py","inspector.py",
                 "vitals.py","netcheck.py","network_setup.py"] +
                ["web/"+x for x in ("app.js","viewer.js","index.html","egress.js","boot.js","design.css",
                 "viewer.css","egress.css","icon.png","moon.png","moon.webp","icon.svg","tide.svg","app.webmanifest")])
IMAGE = "ghcr.io/mag1cfall/aistudio2api"
# Stable fingerprints of the sorted APP checksum map, excluding all host settings.
# A standalone model update does not refresh the iOS deployer's baseline.
SITE_323 = "730963cc148281b150567be05b8afe983afad8c19cb62833674855317ea97dd9"
SITE_324 = "7d316c6a86f719093104e1a8fd12de88b2f0044c00d7e2c3a356e0d80e80fcd8"
EDGE_TEMPLATE = "deploy/edge.conf.in"
OLD_MODELS = b'    location ~ "^/v1(beta)?/models/[a-zA-Z0-9][a-zA-Z0-9._()-]{0,151}(:(generateContent|streamGenerateContent|countTokens))?$" {'
NEW_MODELS = br'    location ~ "^/v1(beta)?/models/[a-zA-Z0-9\\x80-\\xff][a-zA-Z0-9._()\\x80-\\xff-]{0,191}(:(generateContent|streamGenerateContent|countTokens))?$" {'
JOB = {}
class Fault(Exception):
    pass

def require(ok, msg):
    if not ok:
        raise Fault(msg)

def digest(value):
    return hashlib.sha256(value).hexdigest()

def encode(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(",",":")).encode("utf8")

def emit(obj):
    print(encode(obj).decode("utf8"),flush=True)

def atomic(p,data,mode=0o600,owner=None):
    fd,tmp=tempfile.mkstemp(dir=p.parent,prefix=".yd-")
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            if owner:
                os.fchown(f.fileno(),*owner)
            os.fchmod(f.fileno(),mode)
        os.replace(tmp,p)
    finally:
        Path(tmp).unlink(missing_ok=True)

def read_at(folder,name,limit=16000000,owner=None,consume=False):
    # No symlink, hard link, FIFO or oversized files when crossing trust domains.
    bits=Path(name).parts
    require(bits and not Path(name).is_absolute() and ".." not in bits,"文件路径不合法")
    flags=os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    fd=os.open(folder,flags)
    try:
        for bit in bits[:-1]:
            nxt=os.open(bit,flags,dir_fd=fd)
            os.close(fd)
            fd=nxt
        with os.fdopen(os.open(bits[-1],os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW,dir_fd=fd),"rb") as f:
            info=os.fstat(f.fileno())
            if consume:
                os.unlink(bits[-1],dir_fd=fd)
            require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_size<=limit and
                    (owner is None or info.st_uid==owner),"文件类型、属主或大小不符合要求")
            x=f.read(limit+1)
            require(len(x)<=limit,"文件过大")
            return x
    finally:
        os.close(fd)

def run(*args,cwd=None,timeout=90,required=True,error="服务器命令未成功，检查本阶段的环境与权限",stdin=None):
    try:
        r=subprocess.run([str(x) for x in args],cwd=cwd,timeout=timeout,env=ENV,
                         input=stdin if stdin is not None else b"",capture_output=True,check=False)
        if r.returncode==0:
            return r.stdout.decode("utf-8","replace").strip()
    except (OSError,subprocess.TimeoutExpired):
        pass
    if required:
        raise Fault(error)
    return None

def jobfile():
    return ROOT/("job-%d.json"%UID)

def report(n,text,state="running"):
    JOB.update(progress=n,state=state)
    JOB["logs"].append(text)
    atomic(jobfile(),encode(JOB),0o400,(UID,-1))

def read_job():
    try:
        return json.loads(jobfile().read_bytes())
    except (OSError,ValueError):
        return None

def busy(ident,required=True):
    require(re.fullmatch("[a-f0-9]{32}",ident),"任务编号无效")
    # --collect also unloads failed units. A missing unit after reboot is
    # therefore different from a lost connection to the system bus.
    rows=run("systemctl","list-units","--all","--plain","--no-legend","--no-pager",
             "yundu4-job-"+ident+".service",required=required,timeout=5,
             error="无法确定上次部署状态")
    if rows is None:
        return True
    return any(len(row.split())<3 or row.split()[2] not in ("inactive","failed")
               for row in rows.splitlines() if row.strip())

def current_job():
    job=read_job()
    if (job and job.get("state")=="running" and time.time()-jobfile().stat().st_mtime>15
            and not busy(job["id"],False)):
        # Re-read after polling to avoid marking a just-completed job interrupted.
        latest=read_job()
        if latest!=job:
            return latest
        job.update(state="failed",logs=job["logs"]+["后台任务中断，请核实服务和备份后再继续"])
    return job

def normalize(s):
    try:
        x=urlsplit(s.strip())
        port=x.port or 443
        host=x.hostname or ""
        if (x.scheme!="https" or x.username is not None or x.password is not None or x.query or
            x.fragment or x.path not in ("","/","/nebula","/nebula/") or port in (22,80) or x.port==0):
            raise ValueError()
        if re.fullmatch("[0-9.]+",host):
            addr=ipaddress.IPv4Address(host)
            require(addr.is_global and not addr.is_multicast and not addr.is_reserved,"请使用服务器公网 IPv4")
        elif not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}",host):
            raise ValueError()
        return host,port,"https://"+host+(":"+str(port) if port!=443 else "")
    except (AttributeError,TypeError,ValueError):
        raise Fault("请填写有效的 HTTPS 域名或公网 IPv4 地址及端口") from None

def settings(site):
    raw=read_at(site,".env",64000).decode()
    return {k:v.strip().strip('"').strip("'") for k,sep,v in
            (line.partition("=") for line in raw.splitlines()) if sep and k in ("ORIGIN","PORT","YUNDU_TLS_DIR")}

def is_site(p):
    return (p.is_absolute() and p.is_dir() and not p.is_symlink() and
            all((p/n).is_file() and not (p/n).is_symlink() for n in
                ("compose.yaml","gateway.py","operations.py","web/index.html","edge.conf",".env","private/tavo")))

def discover(q):
    entered=(q.get("site") or "").strip()
    if entered:
        p=Path(entered)
        require(is_site(p) and p.resolve()==p,"指定的站点路径不存在，未重建或覆盖")
        return p
    candidates={SITE,Path("/opt/yundu"),Path("/opt/nebula"),Path(pwd.getpwuid(UID).pw_dir)/"yundu",Path("/root/yundu")}
    known=ROOT/("site-%d"%UID)
    if known.exists():
        p=Path(known.read_text().strip())
        if is_site(p):
            return p
    output=run("docker","ps","-a","--filter","label=com.docker.compose.service=console","--format",
               '{{.Label "com.docker.compose.project.working_dir"}}',required=False,timeout=6) or ""
    candidates.update(Path(s) for s in output.splitlines() if s.startswith("/"))
    hits={x.resolve() for x in candidates if is_site(x)}
    require(len(hits)<2,"发现多个云渡站点，请指定准确目录")
    if not hits and (known.exists() or output.strip()):
        raise Fault("检测到旧站点记录或控制台容器，请核实安装目录")
    return next(iter(hits),None)

def dc(site,*args,**kw):
    return run("docker","compose",*args,cwd=site,**kw)

def stats():
    col=Path("/proc/stat").read_text().splitlines()[0].split()[1:9]
    a=list(map(int,col))
    rx=tx=0
    for line in Path("/proc/net/dev").read_text().splitlines()[2:]:
        iface,raw=line.split(":",1)
        if iface.strip()=="lo" or iface.strip().startswith(("veth","docker","br-")):
            continue
        fields=raw.split()
        rx+=int(fields[0]); tx+=int(fields[8])
    return sum(a),sum(a[3:5]),rx,tx,time.monotonic()

def installed_version():
    try:
        contents=read_at(LIB,"agent.py",1000000)
        found=re.search(br'(?m)^VERSION = "([0-9]+[.][0-9]+)"$',contents)
        if not found:
            return "4.0"
        return found.group(1).decode()
    except (Fault,OSError):
        return ""

def health(p):
    t,j,r,w,s=stats()
    time.sleep(.24)
    t2,j2,r2,w2,s2=stats()
    mem={line.split()[0]:int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()}
    disk=shutil.disk_usage(p or "/")
    info=dict(cpu=round(max(0,1-(j2-j)/max(1,t2-t))*100,1),
              memory=round((1-mem["MemAvailable:"]/mem["MemTotal:"])*100,1),
              disk=round(disk.used/disk.total*100,1),uptime=int(float(Path("/proc/uptime").read_text().split()[0])),
              rx=max(0,int((r2-r)/(s2-s))),tx=max(0,int((w2-w)/(s2-s))),
              site=str(p or ""),origin="",containers=[],tlsDays=-1,codex="",backup=False)
    info["bridge"] = installed_version()
    if COD.is_file():
        version=run(COD,"--version",required=False,timeout=3) or ""
        info["codex"]=version if re.fullmatch(r"codex(?:-cli)? [0-9a-zA-Z.\-]+",version) else "已安装"
    if p:
        cfg=settings(p)
        info["origin"]=normalize(cfg.get("ORIGIN",""))[2]
        info["backup"]=(store(p)/"current").is_file()
        fmt='{{.Label "com.docker.compose.service"}} {{.State}}'
        rows=run("docker","ps","-a","--filter","label=com.docker.compose.project.working_dir="+str(p),
                 "--format",fmt,required=False,timeout=5) or ""
        for line in rows.splitlines():
            if re.fullmatch("(studio|egress|console|edge) [a-z]+",line):
                k,v=line.split()
                if not any(a["name"]==k for a in info["containers"]):
                    info["containers"].append(dict(name=k,state=v))
        cert=p/(cfg.get("YUNDU_TLS_DIR") or "tls")/"fullchain.pem"
        if cert.is_file():
            with contextlib.suppress(Exception):
                end=ssl.cert_time_to_seconds(ssl._ssl._test_decode_cert(str(cert))["notAfter"])
                info["tlsDays"]=int((end-time.time())//86400)
    return info

def fetch(url,limit=1500000):
    headers={"User-Agent":"YunduInstaller/4.2","Accept":"*/*"}
    try:
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(urllib.request.Request(url,headers=headers),timeout=120) as r:
            require(r.geturl().startswith("https://"),"下载重定向不安全")
            data=r.read(limit+1)
            require(0<len(data)<=limit,"安装文件大小不正确")
            return data
    except OSError:
        raise Fault("无法通过 HTTPS 获取官方安装资源，请检查服务器网络和证书") from None

def apt(*packages):
    run("apt-get","update",timeout=240,error="apt 索引刷新失败，请检查软件源")
    run("apt-get","install","-y","--no-install-recommends",*packages,timeout=600,error="系统依赖安装失败，请检查 apt 锁或软件源")

def docker_install():
    if run("docker","compose","version",required=False) is None:
        require(not shutil.which("docker"),"已有 Docker 缺少 Compose V2，请先安装配套插件，不自动替换运行环境")
        osrel=platform.freedesktop_os_release()
        dist=osrel.get("ID")
        code=osrel.get("VERSION_CODENAME","")
        require(dist in ("ubuntu","debian") and re.fullmatch("[a-z]+",code),"自动安装 Docker 仅支持 Ubuntu 与 Debian")
        apt("ca-certificates")
        keys=Path("/etc/apt/keyrings")
        keys.mkdir(mode=0o755,parents=True,exist_ok=True)
        host="https://download.docker.com/linux/"+dist
        key=keys/"yundu-docker.asc"
        atomic(key,fetch(host+"/gpg"),0o644)
        arch=run("dpkg","--print-architecture")
        text=f"Types: deb\nURIs: {host}\nSuites: {code}\nComponents: stable\nArchitectures: {arch}\nSigned-By: {key}\n"
        atomic(Path("/etc/apt/sources.list.d/yundu-docker.sources"),text.encode(),0o644)
        apt("docker-ce","docker-ce-cli","containerd.io","docker-compose-plugin","docker-buildx-plugin")
        run("systemctl","enable","--now","docker")
    run("docker","info","--format","{{.ServerVersion}}",error="Docker 服务不可用")

def install_binary():
    if COD.is_file():
        require(run(COD,"--version",required=False,timeout=8),"已有 Codex 无法运行，请检查安装")
        return
    arch={"x86_64":"x86_64","aarch64":"aarch64","arm64":"aarch64"}.get(platform.machine())
    require(arch,"Codex 自动安装仅支持 x86_64 和 ARM64")
    executable="codex-"+arch+"-unknown-linux-musl"
    index=json.loads(fetch("https://api.github.com/repos/openai/codex/releases/latest",4000000))
    item=next((x for x in index["assets"] if x["name"]==executable+".tar.gz"),None)
    require(item and item.get("digest") and item["browser_download_url"].startswith("https://github.com/openai/codex/releases/download/"),
            "未找到可校验的官方 Codex Linux 二进制发行文件")
    data=fetch(item["browser_download_url"],250000000)
    require("sha256:"+digest(data)==item["digest"],"Codex 官方文件校验失败")
    with tarfile.open(fileobj=io.BytesIO(data),mode="r:gz") as tar:
        files={e.name.removeprefix("./"):e for e in tar if e.isfile()}
        member=files.get(executable)
        require(member and member.size<500000000,"Codex 官方安装包格式变化")
        COD.parent.mkdir(mode=0o755,parents=True,exist_ok=True)
        for helper in ("codex-exec-server","codex-code-mode-host"):
            target=COD.parent/helper
            companion=files.get(helper) or files.get(helper+"-"+arch+"-unknown-linux-musl")
            if companion and not os.path.lexists(target):
                require(companion.size<250000000,"Codex 配套文件过大")
                atomic(target,tar.extractfile(companion).read(),0o755)
        atomic(COD,tar.extractfile(member).read(),0o755)
    run(COD,"--version",error="Codex 安装验证失败")

SERVICE="""[Unit]
Description=Yundu 4.2 private Codex workbench
After=network-online.target

[Service]
Type=simple
User=yundu-codex
Group=yundu-codex
WorkingDirectory=/var/lib/yundu4
InaccessiblePaths=-/var/lib/yundu4-ops -/run/yundu4-ops -/run/docker.sock -/run/containerd
Environment=HOME=/var/lib/yundu4
Environment=PATH=/usr/local/bin:/usr/bin:/bin
ExecStart=/usr/bin/python3 -I /usr/local/lib/yundu4/agent.py --serve
Restart=always
RestartSec=3
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/yundu4
KillMode=control-group
StandardOutput=null
StandardError=null

[Install]
WantedBy=multi-user.target
"""
def account():
    try:
        entry=pwd.getpwnam(USER)
    except KeyError:
        require(not os.path.lexists(HOME),"工作台目录已存在，拒绝接管")
        run("useradd","--user-group","--system","--create-home","--home-dir",HOME,
            "--shell","/usr/sbin/nologin",USER,error="创建独立 Codex 用户失败")
        entry=pwd.getpwnam(USER)
    require(entry.pw_uid!=0 and entry.pw_dir==str(HOME) and HOME.resolve()==HOME
            and entry.pw_shell.endswith("/nologin") and HOME.stat().st_uid==entry.pw_uid,
            "已存在同名且配置不同的用户，请检查系统账号")
    require(set(os.getgrouplist(USER,entry.pw_gid))=={entry.pw_gid},"Codex 工作账号有额外用户组，已停止安装")
    HOME.chmod(0o700)
    return entry

def as_worker(*args,**kw):
    return run("runuser","-u",USER,"--",*args,**kw)

def setup_codex(agent,site):
    report(20,"核验 Codex 及独立工作账户")
    if (not shutil.which("git") or not shutil.which("bwrap") or
        (UID and not shutil.which("visudo")) or not Path("/etc/ssl/certs/ca-certificates.crt").exists()):
        apt("ca-certificates","git","bubblewrap",*(["sudo"] if UID else []))
    install_binary()
    entry=account()
    require(b"--serve" in agent and b"--worker" in agent and b'VERSION = "4.2"' in agent,
            "工作台组件版本不匹配，请使用 4.2 客户端重新连接")
    compile(agent,"agent.py","exec")
    LIB.mkdir(parents=True,exist_ok=True,mode=0o755)
    LIB.chmod(0o755)
    worker=LIB/"agent.py"
    unit=Path("/etc/systemd/system/yundu4-codex.service")
    previous=worker.read_bytes() if worker.exists() else None
    prior_unit=unit.read_bytes() if unit.exists() else None
    dirty=previous!=agent or prior_unit!=SERVICE.encode()
    if UID:
        name=pwd.getpwuid(UID).pw_name
        require(re.fullmatch("[a-zA-Z_][a-zA-Z0-9_-]*", name),"SSH 用户名不适用于工作台授权")
        rule=f"{name} ALL=({USER}) NOPASSWD: /usr/bin/python3 -I /usr/local/lib/yundu4/agent.py --worker\n"
        with tempfile.TemporaryDirectory() as td:
            test=Path(td)/"rule"
            test.write_text(rule)
            run("visudo","-cf",test,error="工作台权限规则检查失败")
        atomic(Path("/etc/sudoers.d/yundu4-"+str(UID)),rule.encode(),0o440)
    as_worker("/usr/bin/mkdir","-m","0700","-p",WORK)
    require(WORK.is_dir() and WORK.resolve()==WORK and WORK.stat().st_uid==entry.pw_uid,
            "工作副本路径或所有者异常，已停止")
    if site:
        seed(site,entry)
    report(66 if site else 29,"校验工作台进程与本地通信")
    install_worker(worker,unit,agent,previous,prior_unit,dirty)

def install_worker(worker,unit,agent,previous,prior_unit,dirty):
    svc="yundu4-codex.service"
    try:
        if dirty:
            atomic(worker,agent,0o644)
            atomic(unit,SERVICE.encode(),0o644)
        run("systemctl","daemon-reload")
        run("systemctl","enable",svc)
        run("systemctl","restart" if dirty else "start",svc)
        # A stale socket remains after SIGKILL. Check the new daemon through the real RPC route.
        for _ in range(25):
            if (HOME/"agent.sock").is_socket() and run("systemctl","is-active",svc,required=False)=="active":
                reply=as_worker("/usr/bin/python3","-I",worker,"--worker",
                                stdin=encode({"op":"history"}),timeout=4,required=False)
                if reply:
                    with contextlib.suppress(ValueError,TypeError,AttributeError):
                        if json.loads(reply).get("ok") is True:
                            return
            time.sleep(.4)
        raise Fault("工作台本地通信检查失败，请检查系统服务")
    except Exception as exc:
        if dirty and previous is not None and prior_unit is not None:
            atomic(worker,previous,0o644)
            atomic(unit,prior_unit,0o644)
            run("systemctl","daemon-reload",required=False)
            run("systemctl","restart",svc,required=False)
            raise Fault("工作台更新未通过检查。已恢复原程序，请核对服务状态") from exc
        raise

def hash_map(files):
    return {k:digest(v) for k,v in files.items()}

def code(folder,owner=None):
    return {k:read_at(folder,k,owner=owner) for k in sorted(APP)}

def store(site):
    return ROOT/("web-"+digest(str(site).encode())[:24])

def fingerprint(hashes):
    return digest(encode(dict(sorted(hashes.items()))))

def refresh_models(site,previous,files,entry):
    """Refresh unchanged working files after an official 3.2.3 -> 3.2.4 upgrade."""
    current=hash_map(files)
    if fingerprint(previous)!=SITE_323 or fingerprint(current)!=SITE_324:
        return
    location=store(site)
    # Keep local edits and stop a stale draft from rolling back model permissions.
    # The worker rechecks its input immediately before replacing the file.
    cmd="""import hashlib,os,pathlib,sys,tempfile
p=pathlib.Path(sys.argv[1])
data=sys.stdin.buffer.read()
with tempfile.NamedTemporaryFile(dir=p.parent,delete=False) as f:
    f.write(data)
try:
    if (p.resolve()==p and p.is_file() and p.stat().st_size<=16000000 and
            hashlib.sha256(p.read_bytes()).hexdigest()==sys.argv[2]):
        os.replace(f.name,p)
finally:
    pathlib.Path(f.name).unlink(missing_ok=True)
"""
    unresolved={}
    for name in sorted(APP):
        if current[name]==previous[name]:
            continue
        working=digest(read_at(WORK,name,owner=entry.pw_uid))
        if working==previous[name]:
            as_worker("/usr/bin/python3","-I","-c",cmd,WORK/name,working,stdin=files[name],required=False)
            working=digest(read_at(WORK,name,owner=entry.pw_uid))
        if working!=current[name]:
            unresolved[name]=working
    atomic(location/"workspace-stale.json",encode(unresolved))
    atomic(location/"official.json",encode(current))
    atomic(location/"baseline.json",encode(current))
    if unresolved:
        report(JOB.get("progress",50),"工作副本有旧版改动，已保留。发布前请合并 "+"、".join(unresolved))

def seed(site,entry):
    # File creation under the workspace always occurs as its unprivileged owner.
    files=code(site)
    base=store(site)/"baseline.json"
    binding=ROOT/"workspace-site"
    require(not binding.exists() or binding.read_bytes()==str(site).encode(),
            "此工作台已连接另一站点，请先核实目录，避免混用代码")
    if base.exists() and all((WORK/k).is_file() for k in APP):
        if binding.exists():
            refresh_models(site,json.loads(base.read_bytes()),files,entry)
        return
    if not base.exists():
        for k in sorted(APP):
            require(not (WORK/k).exists() or read_at(WORK,k,owner=entry.pw_uid)==files[k],
                    "工作副本有同名代码，未覆盖或关联生产站点")
    for k in sorted(APP):
        data=files[k]
        if (WORK/k).exists():
            continue
        cmd='import sys,pathlib;p=pathlib.Path(sys.argv[1]);p.parent.mkdir(parents=True,exist_ok=True);p.open("xb").write(sys.stdin.buffer.read())'
        as_worker("/usr/bin/python3","-I","-c",cmd,WORK/k,stdin=data)
    store(site).mkdir(exist_ok=True,mode=0o700)
    atomic(binding,str(site).encode())
    atomic(base,encode(hash_map(files)))

def unpack(blob,where,expected):
    require(re.fullmatch("[0-9a-f]{64}",expected or "") and digest(blob)==expected,"安装包校验失败，请重新上传")
    seen=set()
    total=0
    with tarfile.open(fileobj=io.BytesIO(blob),mode="r:gz") as tf:
        for item in tf:
            name=item.name.removeprefix("./")
            if name in ("",".") and item.isdir():
                continue
            parts=Path(name).parts
            require(name and not Path(name).is_absolute() and ".." not in parts and len(parts)<=6
                    and parts[0] not in ("private","state","egress-control","egress-state","studio-data","tls",".git")
                    and ".env" not in parts and len(seen)<1000 and len(name)<220,
                    "不接受安装包中的路径或私有数据")
            target=where/name
            if item.isdir():
                target.mkdir(mode=0o755,parents=True,exist_ok=True)
                continue
            total+=item.size
            require(item.isfile() and not item.islnk() and item.size<=16000000 and total<=64000000
                    and name not in seen and not target.exists(),"安装包包含重复文件、链接或超长内容")
            seen.add(name)
            target.parent.mkdir(mode=0o755,parents=True,exist_ok=True)
            atomic(target,tf.extractfile(item).read(),0o644)
    require(APP | {"manage.py","deploy/edge.conf.in","compose.yaml","Dockerfile",".dockerignore","requirements.txt"}<=seen,
            "缺少完整 3.2.4 站点源码")
    require(b'release="3.2.4"' in read_at(where,"operations.py"),"站点版本不匹配")
    for p in where.rglob("*"):
        if p.is_dir():
            p.chmod(0o755)

def params(q):
    host,port,origin=normalize(q.get("origin",""))
    email=q.get("email","")
    pwd1=q.get("adminPassword","")
    require(q.get("agree") is True and re.fullmatch(r"[^@\s-][^@\s]*@[^@\s]+\.[^@\s]+",email),
            "首次签发需要同意 Let's Encrypt 条款、公开记录及续期，并填写有效邮箱")
    require(re.fullmatch("[a-zA-Z0-9!%+_,.=@:-]{12,128}",pwd1),"管理员密码需 12 至 128 位，仅限英数与 !%+_,.=@:-")
    return host,port,origin

def tls_pair(host,site,reload=False):
    line=Path("/etc/letsencrypt/live/yundu4-"+host)
    tls=site/"tls"
    require(tls.is_dir() and not tls.is_symlink(),"站点 TLS 目录不可用")
    check="-verify_ip" if host[0].isdigit() and re.fullmatch(r"[0-9.]+",host) else "-verify_hostname"
    run("openssl","verify","-purpose","sslserver",check,host,"-untrusted",line/"fullchain.pem",
        line/"fullchain.pem",error="证书主机名或信任链校验失败")
    key=run("openssl","pkey","-in",line/"privkey.pem","-pubout")
    pub=run("openssl","x509","-in",line/"fullchain.pem","-pubkey","-noout")
    require(key==pub and key,"证书与私钥不匹配")
    old={}
    try:
        for n in ("privkey.pem","fullchain.pem"):
            p=tls/n
            if p.is_file():
                old[p]=p.read_bytes()
            atomic(p,(line/n).read_bytes())
        if reload:
            dc(site,"exec","-T","edge","nginx","-t")
            dc(site,"exec","-T","edge","nginx","-s","reload")
    except Exception:
        for p,content in old.items():
            atomic(p,content)
        raise

def cert_issue(q,site):
    host=normalize(q["origin"])[0]
    if not CERT.exists():
        apt("python3-venv","ca-certificates","openssl")
        run("/usr/bin/python3","-m","venv",CERT.parent.parent,error="创建证书服务虚拟环境失败")
        run(CERT.parent/"pip","install","--disable-pip-version-check","certbot>=5.4,<7",
            timeout=420,error="安装 Certbot 失败，检查 Python 版本及外网")
    args=["certonly","--standalone","--preferred-challenges","http","--http-01-address","0.0.0.0",
          "--non-interactive","--agree-tos","--keep-until-expiring","--no-directory-hooks",
          "--cert-name","yundu4-"+host,"--email",q["email"]]
    if re.fullmatch("[0-9.]+",host):
        args.extend(["--preferred-profile","shortlived","--ip-address",host])
    else:
        args.extend(["-d",host])
    run(CERT,*args,timeout=260,error="证书签发失败，请检查域名解析、TCP 80 可达性和签发限制")
    tls_pair(host,site)

def renew():
    host=normalize(settings(SITE)["ORIGIN"])[0]
    run(CERT,"renew","--cert-name","yundu4-"+host,"--no-directory-hooks","--quiet",timeout=300)
    if (SITE/"tls/fullchain.pem").read_bytes()!=(Path("/etc/letsencrypt/live/yundu4-"+host)/"fullchain.pem").read_bytes():
        tls_pair(host,SITE,True)

def renewal_job():
    unit="""[Unit]
Description=Yundu certificate renewal
After=network-online.target docker.service
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I /usr/local/lib/yundu4/renew.py --renew
UMask=0077
"""
    timer="""[Unit]
Description=Check Yundu HTTPS certificates twice a day
[Timer]
OnCalendar=*-*-* 03,15:13:00
RandomizedDelaySec=1800
Persistent=true
[Install]
WantedBy=timers.target
"""
    atomic(LIB/"renew.py",Path(__file__).read_bytes())
    for suffix,body in (("service",unit),("timer",timer)):
        atomic(Path("/etc/systemd/system/yundu4-renew."+suffix),body.encode(),0o644)
    run("systemctl","daemon-reload")
    run("systemctl","enable","--now","yundu4-renew.timer")

def verify(site):
    host,port,origin=normalize(settings(site)["ORIGIN"])
    ctx=ssl.create_default_context()
    for i in range(18):
        try:
            rows=dc(site,"ps","--status","running","--services",timeout=5).splitlines()
            if not {"edge","egress","studio","console"}<=set(rows):
                time.sleep(2)
                continue
            with socket.create_connection(("127.0.0.1",port),timeout=3) as s,ctx.wrap_socket(s,server_hostname=host) as c:
                c.sendall(("GET /nebula/ HTTP/1.1\r\nHost: "+origin[8:]+"\r\nConnection: close\r\n\r\n").encode())
                if b" 200 " not in c.recv(1024).split(b"\r\n",1)[0]:
                    raise OSError()
            with socket.create_connection(("127.0.0.1",port),timeout=3) as s,ctx.wrap_socket(s,server_hostname=host) as c:
                c.sendall(("POST /v1/chat/completions HTTP/1.1\r\nHost: "+origin[8:]+"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").encode())
                if b" 401 " not in c.recv(1024).split(b"\r\n",1)[0]:
                    raise OSError()
            dc(site,"exec","-T","edge","nginx","-t")
            return
        except (OSError,Fault):
            time.sleep(2)
    raise Fault("容器、HTTPS 入口或未登录访问控制校验失败")

def fresh(q,archive):
    host,port,origin=params(q)
    require(not os.path.lexists(SITE),"目标目录已存在，禁止覆盖，请检查站点路径")
    try:
        ips=socket.getaddrinfo(host,None,socket.AF_INET,socket.SOCK_STREAM)
        ip=ips[0][4][0]
        normalize("https://"+ip)
        for n in (port,80):
            with socket.socket() as check:
                check.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
                check.bind(("0.0.0.0",n))
    except OSError:
        raise Fault("DNS 解析不可用，或 TCP 80 / HTTPS 端口已占用") from None
    with tempfile.TemporaryDirectory(prefix=".yd-build-",dir="/opt") as td:
        src=Path(td)/"site"
        src.mkdir(mode=0o700)
        unpack(archive,src,q["sha256"])
        report(42,"安装或检查 Docker Compose")
        docker_install()
        require(not run("docker","ps","-aq","--filter","label=com.docker.compose.project=yundu"),
                "现有 Docker 项目与云渡重名，请先核实旧站")
        report(55,"获取固定的 Studio 0.4.2 镜像，创建站点配置")
        for suffix in (":0.4.2",":v0.4.2"):
            if run("docker","pull",IMAGE+suffix,required=False,timeout=720) is not None:
                break
        else:
            raise Fault("未取得 Studio 0.4.2 完整版镜像，未替换为不兼容版本")
        run("/usr/bin/python3","-I",src/"manage.py","init",ip,"--port",str(port),"--image",IMAGE+suffix,
            cwd=src,timeout=300,error="首次生成站点配置失败")
        env=src/".env"
        atomic(env,re.sub(r"(?m)^ORIGIN=.*$","ORIGIN="+origin,env.read_text()).encode())
        secret=src/"studio-data/.env"
        text,count=re.subn(r"(?m)^ADMIN_PASSWORD=.*$","ADMIN_PASSWORD="+q["adminPassword"],secret.read_text())
        require(count==1,"初始管理员配置缺失")
        atomic(secret,text.encode())
        conf=(src/"deploy/edge.conf.in").read_text().replace("__IP__",host).replace("__HOST__",origin[8:])
        atomic(src/"edge.conf",conf.encode(),0o644)
        dc(src,"config","--quiet",error="Compose 站点配置无效")
        report(64,"构建内部服务并验证网站入口")
        dc(src,"build","console","egress",timeout=900,error="构建失败，请检查镜像和依赖源")
        dc(src,"pull","edge",timeout=360,error="获取 Nginx 镜像失败")
        report(74,"签发 HTTPS 证书并安排自动续期")
        cert_issue(q,src)
        src.rename(SITE)
    try:
        report(82,"启动服务，核验 HTTPS 与密钥保护")
        dc(SITE,"up","-d","--no-build","--pull","never",timeout=200)
        verify(SITE)
        renewal_job()
    except Exception:
        dc(SITE,"stop",required=False)
        SITE.rename(Path("/opt/yundu4-incomplete-"+JOB["id"]))
        raise Fault("新站启动或验收失败，已保留未启用的私有配置。请检查 /opt/yundu4-incomplete-<任务编号>") from None
    seed(SITE,pwd.getpwnam(USER))
    return SITE

def snapshot(site):
    location=store(site)
    location.mkdir(exist_ok=True,mode=0o700)
    folder=location/("snapshot-"+uuid.uuid4().hex)
    folder.mkdir(mode=0o700)
    try:
        for name,data in code(site).items():
            dest=folder/name
            dest.parent.mkdir(exist_ok=True)
            atomic(dest,data)
        # Retain a private disaster-recovery copy. A normal rollback does not
        # restore state databases or credentials and cannot erase newer data.
        for n in ("compose.yaml",".env","edge.conf","Dockerfile",".dockerignore","requirements.txt"):
            atomic(folder/n,read_at(site,n))
        if (site/EDGE_TEMPLATE).is_file():
            (folder/"deploy").mkdir(mode=0o700)
            atomic(folder/EDGE_TEMPLATE,read_at(site,EDGE_TEMPLATE))
        for dirname in ("state","egress-state","private","studio-data"):
            root=site/dirname
            if not root.is_dir() or root.is_symlink():
                continue
            for p in root.rglob("*"):
                if p.is_symlink() or not p.is_file() or p.name.endswith(("-shm","-wal")):
                    continue
                dest=folder/p.relative_to(site)
                dest.parent.mkdir(exist_ok=True,parents=True)
                with p.open("rb") as src:
                    db=src.read(16)==b"SQLite format 3\0"
                if db:
                    with contextlib.closing(sqlite3.connect(p.as_uri()+"?mode=ro",uri=True)) as dbin, \
                         contextlib.closing(sqlite3.connect(dest)) as dbout:
                        dbin.backup(dbout)
                else:
                    shutil.copyfile(p,dest)
        atomic(location/"current",folder.name.encode())
        return folder
    except Exception:
        shutil.rmtree(folder,ignore_errors=True)
        raise

def validate(source):
    for name,data in source.items():
        if name.endswith(".py"):
            compile(data,name,"exec")
        if name.endswith(".js") and shutil.which("node",path=ENV["PATH"]):
            run("node","--check","-",stdin=data,error="JavaScript 语法检查失败")
    require(b"native" in source["gateway.py"] and b"route_guard" in source["account_routes.py"]
            and b"proxy_changed" in source["egress.py"],"缺少原有住宅出口保护组件，未发布")

def model_rule(data):
    rules=[line for line in data.splitlines() if b"/v1(beta)?/models/" in line]
    require(len(rules)==1 and rules[0] in (OLD_MODELS,NEW_MODELS) and data.count(rules[0])==1,
            "Nginx 模型路径存在定制，请先合并该条规则，原站未变更")
    return rules[0]

def model_routes(site,old,new,backup=None):
    # Only change a known location matcher. Never substitute a host, certificate,
    # access rule or any other production setting from a bundle or snapshot.
    for name in ("edge.conf",EDGE_TEMPLATE):
        old[name]=read_at(site,name)
        existing=model_rule(old[name])
        desired=model_rule(read_at(backup,name)) if backup else NEW_MODELS
        new[name]=old[name].replace(existing,desired)

def protect_models(site,old,new):
    if b"q.model_grant(" not in old["gateway.py"]:
        return
    if (b"q.model_grant(" in new["gateway.py"] and b"model_grants" in new["dispatch.py"]
            and b"visible_catalog(" in new["native.py"]):
        return
    db=site/"state/dispatch.sqlite"
    require(db.resolve()==db and db.is_file(),"无法确认模型授权状态，已停止回退")
    with contextlib.closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as c:
        c.execute("BEGIN")
        require(c.execute("SELECT catalog FROM model_catalog WHERE id=1").fetchone()==("[]",)
                and not c.execute("SELECT 1 FROM model_grants LIMIT 1").fetchone(),
                "旧网关无法执行当前模型限制，已停止回退，请先核对模型授权")

def switch(site,before,after):
    touched=[x for x in before if before[x]!=after[x]]
    services=[]
    if any(x.endswith(".py") for x in touched):
        if set(touched) & {"egress.py","route_lock.py","proxy_transport.py"}:
            services.append("egress")
        services.append("console")
    def apply(batch):
        for name in touched:
            p=site/name
            info=p.lstat()
            require(stat.S_ISREG(info.st_mode),"目标文件类型变化，已停止")
            atomic(p,batch[name],stat.S_IMODE(info.st_mode)&0o777,(info.st_uid,info.st_gid))
        if services:
            dc(site,"build",*services,timeout=850)
        # edge.conf is a single-file bind mount. Recreate to see an atomic rename.
        restart=services+(["edge"] if "edge.conf" in touched else [])
        if restart:
            dc(site,"up","-d","--no-build","--no-deps","--pull","never","--force-recreate",*restart,timeout=180)
        verify(site)
    try:
        apply(after)
    except Exception:
        try:
            apply(before)
        except Exception:
            raise Fault("发布未通过，回退验证也失败，请保留备份并核对运行容器") from None
        raise Fault("发布验证未通过，已恢复原代码并复验") from None

def change(site,q,archive):
    # Coordinate with the standalone installer which holds the same directory lock.
    fd=os.open(site,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise Fault("其他升级任务正在操作此站点，请稍后重试") from None
        return change_locked(site,q,archive)
    finally:
        os.close(fd)

def change_locked(site,q,archive):
    old=code(site)
    act=q["action"]
    loc=store(site)
    before=hash_map(old)
    baseline=loc/"baseline.json"
    previous=json.loads(baseline.read_bytes()) if baseline.is_file() else {}
    pending=loc/"workspace-stale.json"
    linked=(ROOT/"workspace-site").is_file() and (ROOT/"workspace-site").read_bytes()==str(site).encode()
    if act=="rollback":
        require((loc/"current").exists(),"还没有这个站点的代码备份")
        suffix=(loc/"current").read_text()
        require(re.fullmatch("snapshot-[0-9a-f]{32}",suffix),"备份标记异常")
        new=code(loc/suffix)
        if (loc/suffix/EDGE_TEMPLATE).is_file() and fingerprint(before)==SITE_324 and fingerprint(hash_map(new))==SITE_323:
            model_routes(site,old,new,loc/suffix)
    else:
        if act=="publish":
            require(previous==before,"生产代码与基线不一致，请先更新工作台并核对定制修改")
            require(linked,"工作副本与目标站点不匹配")
            new=code(WORK,pwd.getpwnam(USER).pw_uid)
            if pending.is_file():
                stale=json.loads(pending.read_bytes())
                conflicts=[name for name,value in stale.items() if digest(new[name])==value and new[name]!=old[name]]
                require(not conflicts,"请先合并工作副本的旧版改动 "+"、".join(conflicts))
        else:
            with tempfile.TemporaryDirectory() as td:
                unpack(archive,Path(td),q["sha256"])
                new=code(Path(td))
            require(fingerprint(before) in (SITE_323,SITE_324) and fingerprint(hash_map(new))==SITE_324,
                    "现有源码有本地定制或版本不匹配，请先人工合并，已保留原站")
            model_routes(site,old,new)
    target={k:new[k] for k in sorted(APP)}
    validate(target)
    protect_models(site,old,target)
    changed=old!=new
    if changed:
        report(50,"保存现有代码及数据备份")
        snapshot(site)
        require(all(read_at(site,k)==v for k,v in old.items()),"站点内容在备份时变化，已停止")
        report(72,"发布经确认的文件并进行 HTTPS 验收")
        switch(site,old,new)
    elif act!="upgrade":
        return "源码一致，无需替换"
    else:
        verify(site)
    if act=="upgrade":
        loc.mkdir(exist_ok=True,mode=0o700)
        atomic(loc/"official.json",encode(hash_map(target)))
        if linked and fingerprint(previous)==SITE_323:
            try:
                refresh_models(site,previous,target,pwd.getpwnam(USER))
            except (OSError,Fault,KeyError):
                return "网关已更新，工作副本未同步。请更新工作台并核对副本后再发布"
        elif linked and previous!=before:
            return "网关版本已核对，请先合并工作台旧版改动后再发布"
    if linked:
        atomic(baseline,encode(hash_map(target)))
    if act=="publish":
        pending.unlink(missing_ok=True)
    return "代码发布完成，现有账号、配置与数据保留" if changed else "源码一致，入口验证通过"

def process(q,folder):
    action=q["action"]
    report(8,"识别站点及运行环境")
    site=discover(q)
    if action in ("install","codex"):
        if action=="install" and not site:
            params(q)
        setup_codex(read_at(folder,"agent.py"),site)
        if action=="install" and not site:
            site=fresh(q,read_at(folder,"site.tar.gz",64000000))
            atomic(store(site)/"official.json",encode(hash_map(code(site))))
            msg="新站及工作台安装完成，登录后配置住宅出口"
        else:
            if site and action=="install" and (folder/"site.tar.gz").is_file():
                with tempfile.TemporaryDirectory() as td:
                    unpack(read_at(folder,"site.tar.gz",64000000),Path(td),q["sha256"])
                    existing=hash_map(code(site))
                    if existing==hash_map(code(Path(td))):
                        atomic(store(site)/"official.json",encode(existing))
            msg="工作台已就绪，已保留原站及数据" if site else "独立工作台已就绪"
    else:
        require(site,"未定位到云渡站点，请先确认安装目录")
        if action=="backup":
            report(25,"备份当前代码、配置与数据库")
            snapshot(site)
            msg="服务器本地私有备份完成"
        elif action=="restart":
            report(40,"重启站点并检查 HTTPS")
            dc(site,"restart",timeout=180)
            verify(site)
            msg="重启并验证完成"
        else:
            require(action in ("publish","upgrade","rollback"),"未识别的操作")
            msg=change(site,q,read_at(folder,"site.tar.gz",64000000) if action=="upgrade" else None)
    if site:
        atomic(ROOT/("site-%d"%UID),str(site).encode())
    report(100,msg,"done")

def worker(ident):
    global UID,JOB
    require(os.getuid()==0 and re.fullmatch("[a-f0-9]{32}",ident),"无效任务")
    folder=RUN/ident
    try:
        package=json.loads(read_at(folder,"request.json",48000,owner=0,consume=True))
        UID=package["uid"]
        JOB=read_job()
        require(JOB and JOB["id"]==ident,"任务已失效")
        try:
            process(package["q"],folder)
        except Exception as exc:
            report(JOB["progress"],str(exc) if isinstance(exc,Fault) else
                   "此阶段未完成，请检查系统、磁盘及站点文件（"+type(exc).__name__+"）","failed")
    finally:
        shutil.rmtree(folder,ignore_errors=True)

def kickoff(q):
    global JOB
    require(q.get("action") in ACTIONS,"未知部署操作")
    require(sys.version_info>=(3,10) and Path("/run/systemd/system").is_dir(),"需要 systemd 和 Python 3.10 以上版本")
    ROOT.mkdir(mode=0o711,parents=True,exist_ok=True)
    ROOT.chmod(0o711)
    RUN.mkdir(mode=0o700,parents=True,exist_ok=True)
    with open(ROOT/"lock","a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        active=ROOT/"active"
        if active.exists():
            previous=active.read_text()
            require(re.fullmatch("[0-9a-f]{32}",previous),"无效任务记录")
            require(not busy(previous),"已有部署任务运行中，请稍后重试")
        ident=uuid.uuid4().hex
        folder=RUN/ident
        folder.mkdir(mode=0o700)
        try:
            act=q["action"]
            if act in ("install","codex"):
                atomic(folder/"agent.py",read_at(SSH_DIR,"agent.py",1000000,UID))
            new_install=act=="install" and not discover(q)
            if new_install:
                params(q)
            if act=="upgrade" or new_install or (act=="install" and q.get("sha256")):
                data=read_at(SSH_DIR,"site.tar.gz",64000000,UID)
                require(q.get("sha256")==digest(data),"站点安装包校验失败")
                atomic(folder/"site.tar.gz",data)
            atomic(folder/"job.py",Path(__file__).read_bytes())
            atomic(folder/"request.json",encode(dict(uid=UID,q=q)))
            JOB=dict(id=ident,action=act,logs=[])
            report(2,"任务已提交，可断开 SSH 后再查看")
            atomic(active,ident.encode())
            run("systemd-run","--unit=yundu4-job-"+ident,"--collect","--quiet",
                "--service-type=exec","/usr/bin/python3","-I",folder/"job.py","--worker",ident,
                error="无法启动 systemd 后台任务")
            return dict(ok=True,job=JOB)
        except Exception:
            if JOB.get("id")==ident:
                report(2,"后台任务未启动","failed")
            shutil.rmtree(folder,ignore_errors=True)
            raise

def request(q):
    require(isinstance(q,dict),"请求无效")
    if q.get("action")=="status":
        return dict(ok=True,job=current_job())
    require(q.get("action")=="health" or q.get("action") in ACTIONS,"未知部署操作")
    pw=q.pop("sudoPassword","") or ""
    if os.getuid():
        require(isinstance(pw,str) and not any(c in pw for c in "\n\r\x00"),"sudo 密码格式错误")
        args=["/usr/bin/sudo","-S" if pw else "-n","-p","","--","/usr/bin/python3","-I",
              str(Path(__file__).resolve()),"--root",str(os.getuid())]
        data=((pw+"\n").encode() if pw else b"")+encode(q)
        result=run(*args,stdin=data,timeout=55,error="请检查 sudo 管理权限及密码")
        return json.loads(result)
    if q.get("action")=="health":
        return dict(ok=True,health=health(discover(q)),job=current_job())
    return kickoff(q)

def main(argv):
    global UID,SSH_DIR
    if argv==["--renew"] and os.getuid()==0:
        renew()
        return
    if len(argv)==2 and argv[0]=="--worker":
        worker(argv[1])
        return
    if len(argv)==2 and argv[0]=="--root" and not os.getuid():
        UID=int(argv[1])
        SSH_DIR=Path(pwd.getpwuid(UID).pw_dir)/".yundu4"
        data=sys.stdin.buffer.read(48001)
        require(len(data)<=48000,"请求过长")
        q=json.loads(data.rsplit(b"\n",1)[-1])
    else:
        require(len(argv)==1 and re.fullmatch("[a-fA-F0-9]{8}(?:-?[a-fA-F0-9]{4}){3}-?[a-fA-F0-9]{12}",argv[0]),
                "无效请求编号")
        q=json.loads(read_at(SSH_DIR,"inbox/"+argv[0]+".json",32000,UID,consume=True))
    emit(request(q))

if __name__=="__main__":
    os.umask(0o077)
    try:
        main(sys.argv[1:])
    except Exception as exc:
        if sys.argv[1:2] in (["--renew"],["--worker"]):
            sys.exit(1)
        emit(dict(ok=False,error=str(exc) if isinstance(exc,Fault) else
             "无法读取请求、站点文件或系统状态（"+type(exc).__name__+"）"))
