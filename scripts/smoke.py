"""CI-only, disposable installation. Does not sign in, send prompts or access live sites."""
import asyncio, json, os, shutil, subprocess, sys, time, uuid
from pathlib import Path

SSH = Path.home()/".yundu4"
LIB = Path("/usr/local/lib/yundu4")
HOME = Path("/var/lib/yundu4")

async def sandbox(agent,mode):
    project=HOME/"workspace"
    proc=agent.RPC(project,HOME,mode,lambda *_:None)
    try:
        await proc.start()
        result=await proc.call("config/read",{"cwd":str(project),"includeLayers":False})
        agent.check_profile(result["config"],project,HOME,mode)
        reply=await proc.call("thread/start",{"cwd":str(project),"approvalPolicy":"never"})
        profile=reply.get("sandbox") or {}
        print("Thread",mode,profile.get("type"),"net",profile.get("networkAccess"),flush=True)
        assert profile.get("type")==dict(read="readOnly",write="workspaceWrite",full="dangerFullAccess")[mode]
        assert mode=="full" or not profile.get("networkAccess")
        assert reply.get("approvalPolicy")=="never" and reply.get("cwd")==str(project)
    finally:
        await proc.close()

async def check_threads():
    sys.path.insert(0,str(LIB))
    import agent
    assert os.getuid()!=0 and os.getuid()==HOME.stat().st_uid
    assert (HOME/"agent.sock").is_socket() and not (HOME/".codex/auth.json").exists()
    check="import os; assert not os.path.exists('/var/lib/yundu4/agent.sock'); assert os.access('.',os.W_OK)"
    subprocess.run(agent.isolate(HOME/"workspace",HOME,["/usr/bin/python3","-I","-c",check]),check=True)
    for mode in ("read","write","full"):
        await sandbox(agent,mode)

def rpc(script,**req):
    rid=str(uuid.uuid4()).upper()
    path=SSH/"inbox"/(rid+".json")
    path.write_text(json.dumps(req))
    path.chmod(0o600)
    result=subprocess.run(["/usr/bin/python3","-I",str(SSH/(script+".py")),rid],
                          capture_output=True,check=True,timeout=75)
    reply=json.loads(result.stdout)
    assert reply.get("ok") and not path.exists(),reply.get("error","inbox")
    return reply

def main():
    if os.getenv("GITHUB_ACTIONS")!="true" or os.getenv("RUNNER_ENVIRONMENT")!="github-hosted" or os.getuid()==0:
        raise SystemExit("Requires a fresh non-root GitHub-hosted Linux runner")
    os.umask(0o077)
    helper=Path("/usr/local/bin/codex-code-mode-host")
    for p in (SSH,LIB,HOME,Path("/usr/local/bin/codex"),helper,Path("/usr/local/bin/codex-exec-server"),Path("/var/lib/yundu4-ops")):
        assert not os.path.lexists(p),p
    # GitHub images can give runner write access to /usr/local/bin. Only in
    # this ephemeral VM, prepare the root-owned bin used on a standard host.
    assert helper.parent.resolve()==helper.parent
    subprocess.run(["stat","-c","Before smoke: %n %U:%G %a",str(helper.parent)],check=True)
    subprocess.run(["sudo","install","-d","-o","root","-g","root","-m","0755",str(helper.parent)],check=True)
    SSH.mkdir(mode=0o700)
    (SSH/"inbox").mkdir(mode=0o700)
    for f in ("agent.py","deploy.py"):
        shutil.copyfile(Path(__file__).resolve().parents[1]/"server"/f, SSH/f)
    assert not rpc("agent",op="status")["installed"]
    job=rpc("deploy",action="codex")["job"]
    deadline=time.monotonic()+295
    while job["state"]=="running" and time.monotonic()<deadline:
        time.sleep(2)
        job=rpc("deploy",action="status")["job"]
    print(job["state"],job["logs"],flush=True)
    assert job["state"]=="done"
    health=rpc("deploy",action="health")["health"]
    print(health["codex"],"Bridge",health["bridge"],flush=True)
    assert health["bridge"]=="4.2" and health["codex"]
    assert health["codexReady"] and not health["codexIssue"]
    original=Path("/usr/local/bin/codex").stat().st_ino
    subprocess.run(["sudo","mv",str(helper),str(LIB/"held-host")],check=True)
    failure=rpc("deploy",action="health")["health"]
    assert not failure["codexReady"] and failure["codexIssue"]
    job=rpc("deploy",action="codex")["job"]
    deadline=time.monotonic()+295
    while job["state"]=="running" and time.monotonic()<deadline:
        time.sleep(2)
        job=rpc("deploy",action="status")["job"]
    print("Host repair",job["state"],job["logs"],flush=True)
    assert job["state"]=="done"
    assert rpc("deploy",action="health")["health"]["codexReady"]
    assert Path("/usr/local/bin/codex").stat().st_ino==original
    info=rpc("agent",op="status")
    assert info["installed"] and info["apiVersion"]=="4.2" and info["fullAccess"]
    assert info["persistentSupported"] and not info["persistentId"]
    assert not info["authenticated"] and not rpc("agent",op="history")["tasks"]
    subprocess.run(["sudo","install","-m","0644",__file__,str(LIB/"smoke.py")],check=True)
    subprocess.run(["sudo","systemd-run","--quiet","--wait","--pipe","--collect",
                    "-p","User=yundu-codex","-p","Group=yundu-codex","-p","NoNewPrivileges=true",
                    "-p","ProtectSystem=strict","-p","ProtectHome=true","-p","PrivateTmp=true",
                    "-p","ReadWritePaths=/var/lib/yundu4","-p","UMask=0077","-p","WorkingDirectory=/var/lib/yundu4",
                    "/usr/bin/python3","-I",str(LIB/"smoke.py"),"--worker"],check=True,timeout=170)

if __name__=="__main__":
    if sys.argv[1:]==["--worker"]:
        asyncio.run(check_threads())
    else:
        main()
