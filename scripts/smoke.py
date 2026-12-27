"""Run only on a fresh, ephemeral CI runner. Never logs in or submits a model request."""
import asyncio, os, sys, tempfile, subprocess
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server"))
import agent
import deploy

async def sandbox(home,mode):
    project=home/"workspace"
    project.mkdir(exist_ok=True,mode=0o700)
    proc=agent.RPC(project,home,mode,lambda *_:None)
    try:
        await proc.start()
        result=await proc.call("config/read",{"cwd":str(project),"includeLayers":False})
        agent.check_profile(result["config"],project,home,mode)
        reply=await proc.call("thread/start",{"cwd":str(project),"approvalPolicy":"never"})
        profile=reply.get("sandbox") or {}
        print("Thread",mode,profile.get("type"),"net",profile.get("networkAccess"),flush=True)
        assert profile.get("type")==("readOnly" if mode=="read" else "workspaceWrite")
        assert not profile.get("networkAccess") and reply.get("approvalPolicy")=="never"
    finally:
        await proc.close()

async def main():
    if os.getenv("GITHUB_ACTIONS")!="true" or os.getuid()==0:
        raise SystemExit("Requires a fresh non-root GitHub-hosted Linux runner")
    # Put the official binary and CLI companion files into a disposable folder.
    with tempfile.TemporaryDirectory(dir=Path.home()) as d:
        path=Path(d)
        deploy.COD=path/"bin/codex"
        deploy.install_binary()
        assert not os.path.lexists(agent.BINARY)
        # Match the installed path in :minimal. CODEX_HOME cannot be under /tmp.
        subprocess.run(["sudo","install","-m","0755",str(deploy.COD),agent.BINARY],check=True)
        print(deploy.run(agent.BINARY,"--version"),flush=True)
        (path/"workspace").mkdir(mode=0o700)
        workbench=agent.Workbench(path)
        assert workbench.project("") == path/"workspace"
        # Only this disposable, signed-out environment emits subprocess errors.
        original=asyncio.create_subprocess_exec
        async def debug(*a, **kwargs):
            kwargs["stderr"]=None
            return await original(*a, **kwargs)
        asyncio.create_subprocess_exec=debug
        baseline=agent.filesystem
        def corrected(root,home,mode):
            rules=baseline(root,home,mode)
            rules[str(home/".codex/tmp/arg0-linux")]="read"
            rules[agent.BINARY]="read"
            if strategy==2:
                del rules[str(home/".codex")]
                for item in ("auth.json","config.toml","sessions","archived_sessions","history.jsonl"):
                    rules[str(home/".codex"/item)]="deny"
            return rules
        agent.filesystem=corrected
        for strategy in (1,2):
            print("Checking helper access",strategy,flush=True)
            try:
                for mode in ["read","write"]:
                    await sandbox(path,mode)
            except Exception as e:
                print(str(e),flush=True)
            else:
                print("Verified helper policy",strategy,flush=True)
                return
        raise RuntimeError("No policy passed")

if __name__=="__main__":
    asyncio.run(main())
