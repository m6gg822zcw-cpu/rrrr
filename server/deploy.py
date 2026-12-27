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
import zlib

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
ACTIONS = {"environment","install","codex","publish","upgrade","backup","restart","rollback"}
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
SITE_330 = "591478ce970dcd1b5733503d09226c711f483d3164e2a9e09dfe2cfd295a2dbd"
EDGE_TEMPLATE = "deploy/edge.conf.in"
# The mobile build contains no site archive. A v1 package can update the 28
# application files, but cannot introduce a different privileged installer,
# host/container configuration, entry point or build script.
PACKAGE_MANIFEST = "yundu-package.json"
PACKAGE_LIMIT = 64_000_000
PLATFORM_FILES = frozenset({"manage.py","Dockerfile","compose.yaml",".dockerignore",
    "requirements.txt",EDGE_TEMPLATE,"deploy/ip-cert.sh","deploy/check_live.py",
    "deploy/check_proxy_path.py","deploy/domain.py"})
SITE_FILES = APP | PLATFORM_FILES
PLATFORM_V1 = "3c0edc92e0cfc82ac710b5c797c3b1b36aeac8310c1a4fec2357d325cdb8ae12"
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
    info["codex"],info["codexReady"],info["codexIssue"]=_runtime_health()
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

# The Linux CLI tarball is only one executable. The code-mode host and exec
# server have their own release assets. Always obtain them from the CLI's tag.
_EXECUTORS = ("codex-code-mode-host", "codex-exec-server")
_RUNTIME = (*_EXECUTORS, "codex")
_RELEASES = "https://api.github.com/repos/openai/codex/releases/"
_CLI_VERSION = r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(?:-[a-z0-9.-]{1,32})?"

def _runtime_file(name):
    return COD.parent/name

def _runtime_stamp(path):
    st=path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_uid==os.geteuid() and st.st_nlink==1
            and not st.st_mode & 0o6022, path.name+" 不是受信任的独立安装文件，请通过原安装方式修复，未覆盖")
    return [st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns,st.st_mode]

def _runtime_last():
    try:
        data=json.loads(read_at(ROOT,"codex-runtime.json",65536,os.geteuid()))
        if (isinstance(data,dict) and re.fullmatch(_CLI_VERSION,str(data.get("version","")))
                and isinstance(data.get("files"),dict)):
            return data
    except (OSError,ValueError,Fault):
        pass
    return {"files":{}}

def _runtime_health():
    # Health is polled frequently. Do not download, hash hundreds of MB or
    # launch executors as root. Trust only an unchanged verified installation.
    if not os.path.lexists(COD):
        return "", False, "尚未部署 Codex 工作台"
    last=_runtime_last()
    changed=False
    version="已安装"
    try:
        for name in ("codex",*_EXECUTORS):
            target=_runtime_file(name)
            if not os.path.lexists(target):
                return version,False,"缺少 "+name+"，请在部署与维护中修复 Codex"
            stamp=_runtime_stamp(target)
            if not stamp[-1] & 0o001:
                return version,False,name+" 不可执行，请修复 Codex"
            if last["files"].get(name)!=stamp:
                changed=True
            elif name=="codex":
                version="codex-cli "+last["version"]
    except (OSError,Fault):
        return version,False,"Codex 路径或权限异常，请检查现有安装"
    return (version,False,"检测到未校验的 Codex 组件，请修复工作台") if changed else (version,True,"")

def _cli_release():
    # Check the existing program as the workbench user, never as root.
    value=as_worker(COD,"--version",timeout=15,cwd="/",required=False) or ""
    found=re.fullmatch(r"codex(?:-cli)? ("+_CLI_VERSION+r")",value)
    require(found,"无法识别已有 Codex 版本，请通过原安装方式修复，未覆盖")
    return found.group(1)

def _release_index(version):
    tag="rust-v"+version if version else None
    try:
        index=json.loads(fetch(_RELEASES+("tags/"+tag if tag else "latest"),10000000))
    except (Fault,ValueError) as exc:
        raise Fault("无法读取 Codex "+(version or "稳定版")+" 官方发布信息，请检查 GitHub 连通性及 API 限额") from exc
    require(isinstance(index,dict) and isinstance(index.get("assets"),list)
            and re.fullmatch("rust-v"+_CLI_VERSION,str(index.get("tag_name","")))
            and (index["tag_name"]==tag if tag else not index.get("prerelease"))
            and not index.get("draft"),"Codex 官方发布版本不匹配，未混用其他版本的组件")
    return index["tag_name"],{a.get("name"):a for a in index["assets"] if isinstance(a,dict)}

def _stage_runtime(stage,names,version):
    arch={"x86_64":"x86_64","aarch64":"aarch64","arm64":"aarch64"}.get(platform.machine())
    require(arch,"Codex 自动安装仅支持 x86_64 和 ARM64")
    triple=arch+"-unknown-linux-musl"
    tag,assets=_release_index(version)
    plan={n+"-"+triple+".tar.gz":{n} for n in names}
    # Some releases only distribute the complete package. In that case,
    # accept exactly the bin/ layout used by the official installer.
    bundle="codex-package-"+triple+".tar.gz"
    if not plan.keys()<=assets.keys():
        require(bundle in assets,"此版本缺少配套执行组件，请先从官方渠道更新完整 Codex")
        plan={bundle:set(names)}
    for filename,want in plan.items():
        asset=assets[filename]
        url="https://github.com/openai/codex/releases/download/"+tag+"/"+filename
        require(asset.get("browser_download_url")==url and
                re.fullmatch("sha256:[a-f0-9]{64}",str(asset.get("digest",""))),
                "Codex 官方安装文件缺少可信下载地址或 SHA-256")
        blob=fetch(url,300000000)
        require(asset["digest"]=="sha256:"+digest(blob),"Codex 官方组件 SHA-256 校验失败")
        targets={("bin/"+n if filename==bundle else n+"-"+triple):n for n in want}
        try:
            with tarfile.open(fileobj=io.BytesIO(blob),mode="r:gz") as archive:
                # No extractall, archive paths, links, devices or permissions are used.
                seen=set()
                for member in archive:
                    name=targets.get(member.name.removeprefix("./"))
                    if name is None:
                        continue
                    require(name not in seen and member.isfile() and not member.issparse()
                            and 64<=member.size<=(550000000 if name=="codex" else 250000000),
                            "Codex 组件类型、大小或数量异常")
                    seen.add(name)
                    path=stage/name
                    with archive.extractfile(member) as src, path.open("xb") as dst:
                        header=src.read(20)
                        machine=62 if arch=="x86_64" else 183
                        require(header.startswith(b"\x7fELF\x02\x01")
                                and int.from_bytes(header[18:20],"little")==machine,
                                "Codex 组件与服务器架构不符")
                        dst.write(header)
                        shutil.copyfileobj(src,dst,1024*1024)
                        require(dst.tell()==member.size,"Codex 组件不完整")
                        dst.flush()
                        os.fchmod(dst.fileno(),0o755)
                        os.fsync(dst.fileno())
                require(seen==want,"Codex 组件不完整，请检查官方发布包布局")
        except (tarfile.TarError,EOFError) as exc:
            raise Fault("Codex 官方组件包无法解压") from exc
        del blob
    return tag.removeprefix("rust-v")

def _check_runtime(version):
    require(_cli_release()==version,"Codex 版本与执行组件不匹配")
    server=as_worker(_runtime_file("codex-exec-server"),"--version",timeout=15,
                     cwd="/",required=False) or ""
    require(server.split()[-1:]==[version],"codex-exec-server 无法运行或与 Codex 版本不一致")
    # code-mode-host uses clap without a --version flag. Its release is
    # identified by the verified tag and payload, and --help checks spawn.
    help_text=as_worker(_runtime_file("codex-code-mode-host"),"--help",timeout=15,
                        cwd="/",required=False) or ""
    require("--listen" in help_text,"codex-code-mode-host 启动检查失败，请检查服务器执行权限")

def _file_sha256(path):
    h=hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""):
            h.update(chunk)
    return h.digest()

def install_binary(activate=None):
    # The worker runs with a private umask, even on a minimal Linux image.
    if not COD.parent.exists():
        COD.parent.mkdir(mode=0o755,parents=True)
        COD.parent.chmod(0o755)
    parent=COD.parent.stat()
    require(COD.parent.resolve()==COD.parent and parent.st_uid==os.geteuid()
            and not parent.st_mode & 0o022,"Codex 安装目录权限异常，未写入")
    old={name:_runtime_stamp(_runtime_file(name)) for name in _RUNTIME
         if os.path.lexists(_runtime_file(name))}
    version=_cli_release() if "codex" in old else None
    last=_runtime_last()
    # Never replace a pre-existing CLI or silently upgrade it on repair.
    need=[n for n in _RUNTIME if n not in old or (n!="codex" and (
        version!=last.get("version") or old[n]!=last["files"].get(n)))]
    with tempfile.TemporaryDirectory(dir=COD.parent,prefix=".yundu-codex-") as folder:
        stage=Path(folder)
        if need:
            report(22,"校验并补全 Codex "+(version or "稳定版")+" 配套组件")
            version=_stage_runtime(stage,need,version)
        receipt=ROOT/"codex-runtime.json"
        installed=[]
        try:
            for name in need:  # Commit helpers before exposing a new CLI.
                target=_runtime_file(name)
                if name in old:
                    require(_runtime_stamp(target)==old[name],"安装时 Codex 组件已变化，已停止")
                    same=_file_sha256(target)==_file_sha256(stage/name)
                    if same and old[name][-1] & 0o001:
                        continue
                    require(same or old[name]==last["files"].get(name),
                            name+" 已由其他安装程序管理，未覆盖，请通过原渠道核对版本")
                    os.link(target,stage/(name+".previous"))
                    os.replace(stage/name,target)
                else:
                    # Exclusive creation also refuses an intervening symlink.
                    os.link(stage/name,target)
                    (stage/name).unlink()
                installed.append(name)
            _check_runtime(version)
            result={"version":version,"files":{n:_runtime_stamp(_runtime_file(n)) for n in _RUNTIME}}
            if activate:
                activate()
            atomic(receipt,encode(result))
        except Exception:
            for name in reversed(installed):
                target=_runtime_file(name)
                if name in old:
                    os.replace(stage/(name+".previous"),target)
                else:
                    target.unlink(missing_ok=True)
            raise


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
    def activate():
        report(66 if site else 29,"执行组件已验证，校验工作台进程与本地通信")
        install_worker(worker,unit,agent,previous,prior_unit,dirty)
    install_binary(activate)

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

def known_release(location,hashes):
    # A workbench publish never grants the resulting code the release stamp.
    # Only a previously verified upload (or one of the two legacy releases)
    # can be replaced by an automatic package upgrade.
    if fingerprint(hashes) in (SITE_323,SITE_324,SITE_330):
        return True
    record=location/"official.json"
    return record.is_file() and json.loads(read_at(location,"official.json",16000))==hashes

def refresh_models(site,previous,files,entry):
    """Advance untouched files and retain edits over package upgrades."""
    current=hash_map(files)
    location=store(site)
    if previous==current or set(previous)!=APP or not known_release(location,current):
        return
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
    pending=location/"workspace-stale.json"
    unresolved=json.loads(pending.read_bytes()) if pending.is_file() else {}
    for name in sorted(APP):
        if current[name]==previous[name]:
            continue
        unresolved.pop(name,None)
        working=digest(read_at(WORK,name,owner=entry.pw_uid))
        if working==previous[name]:
            as_worker("/usr/bin/python3","-I","-c",cmd,WORK/name,working,stdin=files[name],required=False)
            working=digest(read_at(WORK,name,owner=entry.pw_uid))
        if working!=current[name]:
            unresolved[name]=working
    atomic(pending,encode(unresolved))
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

def site_version(payload):
    found=re.findall(br"""(?m)^[ \t]*release[ \t]*=[ \t]*["'](3[.](?:0|[1-9][0-9]{0,3})[.](?:0|[1-9][0-9]{0,3}))["'][ \t]*,?[ \t]*$""",payload)
    require(len(found)==1,"无法确认网关版本，已停止部署")
    return tuple(map(int,found[0].split(b".")))

def package_files(blob,expected):
    """Authenticate transfer, then check a bounded, regular-files-only v1 USTAR."""
    require(isinstance(expected,str) and re.fullmatch("[0-9a-f]{64}",expected)
            and 0<len(blob)<=PACKAGE_LIMIT and digest(blob)==expected,
            "站点安装包大小或 SHA-256 校验失败，请重新选择部署包")
    # Bound inflation before interpreting even a single tar header. Reject
    # concatenated streams, hidden data, sparse/PAX entries and invalid CRC.
    try:
        dec=zlib.decompressobj(16+zlib.MAX_WBITS)
        raw=dec.decompress(blob,PACKAGE_LIMIT+131073)
        require(dec.eof and not dec.unused_data and len(raw)<=PACKAGE_LIMIT+131072
                and len(raw)%512==0,"部署包过大、未传完或包含额外内容")
        files={}
        pos=total=0
        while pos<len(raw) and raw[pos:pos+512]!=bytes(512):
            header=raw[pos:pos+512]
            item=tarfile.TarInfo.frombuf(header,"utf-8","strict")
            name=item.name
            require(header[257:263]==b"ustar\0" and item.type in (tarfile.REGTYPE,tarfile.AREGTYPE)
                    and not item.linkname and name not in files and (name in SITE_FILES or name==PACKAGE_MANIFEST),
                    "部署包文件清单不符，禁止链接、重复项、额外目录或私有数据")
            total+=item.size
            pos+=512
            limit=65536 if name==PACKAGE_MANIFEST else 16000000
            require(0<=item.size<=limit and total<=PACKAGE_LIMIT and pos+item.size<=len(raw),
                    "部署包内容缺失或超过大小限制")
            files[name]=raw[pos:pos+item.size]
            aligned=pos+((item.size+511)//512)*512
            require(not any(raw[pos+item.size:aligned]),"部署包包含无效填充")
            pos=aligned
        require(len(raw)-pos>=1024 and not any(raw[pos:]) and set(files)==SITE_FILES|{PACKAGE_MANIFEST},
                "请使用完整的云渡站点部署包，含 yundu-package.json")
        def distinct(pairs):
            fields=dict(pairs)
            require(len(fields)==len(pairs),"部署清单存在重复字段")
            return fields
        manifest=json.loads(files.pop(PACKAGE_MANIFEST).decode("utf-8"),object_pairs_hook=distinct)
    except (zlib.error,tarfile.TarError,ValueError,UnicodeError,OverflowError,RecursionError) as exc:
        raise Fault("部署包损坏或格式不正确，请选择云渡 .tar.gz 部署包") from exc
    hashes=hash_map(files)
    require(type(manifest) is dict and set(manifest)=={"format","version","files"}
            and manifest["format"]=="yundu-site-v1" and manifest["files"]==hashes,
            "部署包清单或文件校验失败，请使用原始完整部署包")
    require(fingerprint({k:hashes[k] for k in PLATFORM_FILES})==PLATFORM_V1,
            "部署包的系统安装脚本或容器配置与本版部署器不匹配")
    version=site_version(files["operations.py"])
    require(version>=(3,2,4) and manifest["version"]==".".join(map(str,version)),
            "部署包声明版本与站点代码不符，或版本过旧")
    require(version!=(3,3,0) or fingerprint({k:hashes[k] for k in APP})==SITE_330,
            "3.3.0 网关内容与发布版本不符")
    require(version!=(3,2,4) or fingerprint({k:hashes[k] for k in APP})==SITE_324,
            "3.2.4 网关内容与发布版本不符")
    require(b"q.model_grant(" in files["gateway.py"] and b"model_grants" in files["dispatch.py"]
            and b"visible_catalog(" in files["native.py"],"安装包缺少模型权限管理功能")
    validate({k:files[k] for k in APP})
    return files

def write_site(files,where):
    require(where.is_dir() and not where.is_symlink() and not any(where.iterdir()),"部署临时目录异常")
    for name,data in files.items():
        target=where/name
        if target.parent!=where:
            target.parent.mkdir(mode=0o755,exist_ok=True)
            target.parent.chmod(0o755)
        atomic(target,data,0o644)

def unpack(blob,where,expected):
    write_site(package_files(blob,expected),where)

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

def fresh(q,files):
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
        write_site(files,src)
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
        sources=code(site)
        hashes=hash_map(sources)
        if known_release(location,hashes):
            atomic(folder/"official.json",encode(hashes))
        for name,data in sources.items():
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
        rollback_release=known_release(loc/suffix,hash_map(new))
        if (loc/suffix/EDGE_TEMPLATE).is_file() and fingerprint(before)!=SITE_323 and fingerprint(hash_map(new))==SITE_323:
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
            require(act=="upgrade","无效的站点操作")
            package=package_files(archive,q.get("sha256"))
            new={k:package[k] for k in sorted(APP)}
            require(known_release(loc,before),"现有代码有本地定制或版本未核实，请先人工合并，已保留原站")
            require(old==new or site_version(new["operations.py"])>site_version(old["operations.py"]),
                    "禁止降级或以相同版本覆盖不同代码，已保留原站")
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
    if act=="upgrade" or (act=="rollback" and rollback_release):
        loc.mkdir(exist_ok=True,mode=0o700)
        source_release=known_release(loc,before)
        atomic(loc/"official.json",encode(hash_map(target)))
        if linked and previous!=before:
            return "网关已核对，请先合并工作台旧版改动后再发布"
        if linked and source_release:
            try:
                refresh_models(site,previous,target,pwd.getpwnam(USER))
            except (OSError,Fault,KeyError):
                return "网关已更新，工作副本未同步。请更新工作台并核对副本后再发布"
    if linked:
        atomic(baseline,encode(hash_map(target)))
    if act=="publish":
        pending.unlink(missing_ok=True)
    return "代码发布完成，现有账号、配置与数据保留" if changed else "源码一致，入口验证通过"

def prepare_environment():
    report(18,"检查 CA、Git 和进程隔离工具")
    packages=[]
    if not Path("/etc/ssl/certs/ca-certificates.crt").is_file():
        packages.append("ca-certificates")
    for command,package in (("git","git"),("bwrap","bubblewrap")):
        if not shutil.which(command,path=ENV["PATH"]):
            packages.append(package)
    if packages:
        apt(*packages)
    require(Path("/etc/ssl/certs/ca-certificates.crt").is_file(),"未找到可用 CA 证书")
    run("git","--version",error="Git 不可用")
    run("bwrap","--version",error="Bubblewrap 不可用")
    report(58,"检查 Docker 与 Compose，仅在未安装 Docker 时安装")
    docker_install()
    run("docker","compose","version",error="Docker Compose 不可用")

def process(q,folder):
    action=q["action"]
    report(8,"识别站点及运行环境")
    site=discover(q)
    if action=="environment":
        require(not site,"检测到已有站点，已停止空机环境准备")
        prepare_environment()
        msg="环境检查完成，未部署站点或 Codex"
    elif action=="install":
        require(not site and not os.path.lexists(SITE),"目标已有站点或目录，禁止覆盖，请使用更新站点或安装工作台")
        params(q)
        report(12,"校验上传的部署包版本、路径及文件清单")
        files=package_files(read_at(folder,"site.tar.gz",PACKAGE_LIMIT),q.get("sha256"))
        setup_codex(read_at(folder,"agent.py"),None)
        site=fresh(q,files)
        atomic(store(site)/"official.json",encode(hash_map(code(site))))
        msg="新站及工作台安装完成，登录后配置住宅出口"
    elif action=="codex":
        setup_codex(read_at(folder,"agent.py"),site)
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
            msg=change(site,q,read_at(folder,"site.tar.gz",PACKAGE_LIMIT) if action=="upgrade" else None)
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

def consume_package(q):
    ident=q.get("packageId")
    require(isinstance(ident,str) and re.fullmatch("[0-9A-F]{8}(?:-[0-9A-F]{4}){3}-[0-9A-F]{12}",ident),
            "请先从文件中选择并上传独立站点部署包")
    try:
        data=read_at(SSH_DIR,"inbox/"+ident+".bin",PACKAGE_LIMIT,owner=UID,consume=True)
    except OSError as exc:
        raise Fault("未找到本次上传的部署包，请重新选择文件") from exc
    require(data and q.get("sha256")==digest(data),"站点安装包校验失败，请重新上传")
    return data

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
            if act in ("install","upgrade"):
                data=consume_package(q)
                site=discover(q)
                if act=="install":
                    require(not site and not os.path.lexists(SITE),"检测到已有站点或目录，禁止覆盖")
                    params(q)
                else:
                    require(site,"未找到可更新的站点，请核对安装目录")
                atomic(folder/"site.tar.gz",data)
            else:
                require("packageId" not in q and "sha256" not in q,"此操作不接受站点部署包")
            if act in ("install","codex"):
                atomic(folder/"agent.py",read_at(SSH_DIR,"agent.py",1000000,UID))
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

def local_console_login(host,port,origin,body):
    """Use the existing site's login endpoint over verified loopback TLS only."""
    import http.client
    from http.cookies import SimpleCookie
    ctx=ssl.create_default_context()
    with socket.create_connection(("127.0.0.1",port),timeout=10) as tcp,ctx.wrap_socket(tcp,server_hostname=host) as sock:
        head=("POST /api/auth/login HTTP/1.1\r\nHost: "+origin[8:]+"\r\nOrigin: "+origin+
              "\r\nX-Yundu: 1\r\nContent-Type: application/json\r\nAccept: application/json\r\nContent-Length: "+
              str(len(body))+"\r\nConnection: close\r\n\r\n")
        sock.sendall(head.encode("ascii")+body)
        with http.client.HTTPResponse(sock) as r:
            r.begin()
            require(r.status!=429,"管理登录过于频繁，请稍后再验证")
            require(r.status==200,"管理会话未建立，请核对站点状态与本机管理配置")
            cookies=r.headers.get_all("Set-Cookie") or []
            require(len(cookies)==1,"未取得唯一管理会话")
            cookie=SimpleCookie(cookies[0]).get("aistudio_admin")
            raw=r.read(32769)
            require(len(raw)<=32768,"管理会话响应过大")
            data=json.loads(raw)
            require(isinstance(data,dict) and data.get("enabled") is True and data.get("authenticated") is True and
                    cookie is not None and cookie["secure"] and cookie["httponly"] and cookie["path"]=="/api"
                    and not cookie["domain"] and re.fullmatch("[A-Za-z0-9_-]{16,192}",cookie.value),
                    "管理端未返回有效的受保护会话")
            return cookie.value

def console_session(q):
    # Only an authenticated SSH administrator can invoke this local action.
    # No HTTP token issuer, no disk-backed ticket and no password in the reply.
    require(set(q)<={"action","site","origin"},"管理会话请求无效")
    site=discover(q)
    require(site and site.resolve()==site,"没有找到云渡站点，请先检查连接和部署目录")
    cfg=settings(site)
    host,port,origin=normalize(cfg.get("ORIGIN",""))
    require(normalize(q.get("origin",""))[2]==origin and str(port)==cfg.get("PORT"),
            "网页地址与站点配置不一致，已停止验证。请核对 HTTPS 地址和端口")
    try:
        conf={}
        for row in read_at(site,"studio-data/.env",128000).decode().splitlines():
            k,sep,v=row.partition("=")
            if sep and k in ("ADMIN_USERNAME","ADMIN_PASSWORD","ADMIN_AUTH_ENABLED"):
                require(k not in conf,"站点管理配置重复，请核对")
                v=v.strip()
                if len(v)>=2 and v[0]==v[-1] and v[0] in ("'",'"'):
                    v=v[1:-1]
                conf[k]=v
        require(conf.get("ADMIN_AUTH_ENABLED","").lower()=="true" and
                0<len(conf.get("ADMIN_USERNAME",""))<=160 and 0<len(conf.get("ADMIN_PASSWORD",""))<=512,
                "未找到已启用的管理配置。请检查当前站点的管理登录设置")
        body=encode(dict(username=conf["ADMIN_USERNAME"],password=conf["ADMIN_PASSWORD"],remember=False))
        token=local_console_login(host,port,origin,body)
        return dict(ok=True,consoleSession=token,consoleOrigin=origin)
    except Fault:
        raise
    except Exception:
        raise Fault("未能安全连接本机管理入口，请检查 HTTPS 证书、管理配置或网关状态") from None


def request(q):
    require(isinstance(q,dict),"请求无效")
    if q.get("action")=="status":
        return dict(ok=True,job=current_job())
    require(q.get("action") in ("health","console") or q.get("action") in ACTIONS,"未知部署操作")
    pw=q.pop("sudoPassword","") or ""
    if os.getuid():
        require(isinstance(pw,str) and not any(c in pw for c in "\n\r\x00"),"sudo 密码格式错误")
        args=["/usr/bin/sudo","-S" if pw else "-n","-p","","--","/usr/bin/python3","-I",
              str(Path(__file__).resolve()),"--root",str(os.getuid())]
        data=((pw+"\n").encode() if pw else b"")+encode(q)
        result=run(*args,stdin=data,timeout=55,error="请检查 sudo 管理权限及密码")
        return json.loads(result)
    if q.get("action")=="console":
        return console_session(q)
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
