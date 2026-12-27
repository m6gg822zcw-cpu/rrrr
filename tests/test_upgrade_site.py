"""Temporary directories, real archive, no root, sockets, Docker or model calls."""
import contextlib
import io
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

SHIP=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(SHIP/"server"),str(SHIP/"scripts")]
import deploy as d
import package_site
import upgrade_site as u


class TestUpdater(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _,cls.blob = package_site.pack()
        cls.digest = d.digest(cls.blob)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name).resolve()
        self.package=self.base/"site.tar.gz"
        self.package.write_bytes(self.blob)
        self.site=self.base/"existing"
        shutil.copytree(SHIP/"site",self.site)
        path=self.site/"operations.py"
        path.write_bytes(path.read_bytes().replace(b'release="3.3.0"',b'release="3.2.4"'))
        (self.site/".env").write_text("ORIGIN=https://example.org:8443\n")
        (self.site/"edge.conf").write_bytes((self.site/d.EDGE_TEMPLATE).read_bytes())
        (self.site/"private").mkdir()
        (self.site/"private/tavo").write_text("fixture")
        (self.site/"state").mkdir()
        self.initial=d.code(self.site)
        self.events=[]
        def docker(*args,**opts):
            if args[:2]==("docker","inspect"):
                return str(self.site)
            if args[0]=="node":
                return ""
            self.fail(str(args[:2]))
        def compose(site,*args,**opts):
            self.events.append(args[0])
            if args[0]=="ps":
                return "a"*64 if "--all" in args else "console studio edge egress"
            if args[0]=="exec":
                return json.dumps({n:d.digest((site/n).read_bytes()) for n in d.APP if n.endswith(".py")})
            if args[0] in {"config","up","build"}:
                return ""
            self.fail(str(args[:2]))
        # Assign a fixture fingerprint only within the sandbox.
        replace=patch.multiple(d,SITE_324=d.fingerprint(d.hash_map(self.initial)),
                      ROOT=self.base/"operations",SITE=self.site,WORK=self.base/"ws",
                      HOME=self.base/"workbench",dc=compose,run=docker,
                      verify=lambda site:self.events.append("verify"))
        replace.start()
        self.addCleanup(replace.stop)

    def invoke(self,mode="check"):
        stream=io.StringIO()
        with contextlib.redirect_stdout(stream):
            u.execute(mode,str(self.site),None if mode=="rollback" else self.package,self.digest)
        self.assertNotIn("fixture",stream.getvalue())
        return stream.getvalue()

    def test_pyz_help_and_trust(self):
        path=self.base/"upgrade.pyz"
        with zipfile.ZipFile(path,"w") as z:
            z.write(SHIP/"server/deploy.py","deploy.py")
            z.write(SHIP/"scripts/upgrade_site.py","__main__.py")
            z.writestr("trust.json",json.dumps({"sha256":self.digest}))
        self.assertEqual(u.trust(path),self.digest)
        result=subprocess.run([sys.executable,"-I",str(path),"--help"],capture_output=True,check=True)
        self.assertIn(b"--apply",result.stdout)
        bad=self.base/"bad.pyz"
        with zipfile.ZipFile(bad,"w") as z:
            z.writestr("trust.json",'{"sha256":"bad"}')
        self.assertRaises(d.Fault,u.trust,bad)

    def test_dry_run_does_not_mutate(self):
        def listing():
            return {str(x):x.stat().st_mtime_ns for x in self.base.rglob("*")}
        before=listing()
        self.assertIn("预检通过",self.invoke())
        self.assertEqual(before,listing())
        self.assertEqual(self.events,["config","ps","ps","ps","exec"])
        self.assertFalse(d.ROOT.exists())

    def test_apply_idempotence_and_rollback(self):
        self.invoke("apply")
        self.assertEqual(d.site_version((self.site/"operations.py").read_bytes()),u.TARGET)
        self.assertEqual(len(list(d.store(self.site).glob("snapshot-*"))),1)
        self.invoke("apply")
        self.assertEqual(len(list(d.store(self.site).glob("snapshot-*"))),1)
        (self.site/"private/tavo").write_text("new")
        self.invoke("rollback")
        self.assertEqual(d.code(self.site),self.initial)
        self.assertEqual((self.site/"private/tavo").read_text(),"new")
        self.assertEqual(self.events.count("up"),2)
        self.assertGreaterEqual(self.events.count("verify"),4)
        self.assertRaises(d.Fault,self.invoke,"rollback")

    def test_failed_runtime_check_restores_code(self):
        seen=[]
        def verify(site):
            seen.append(1)
            if len(seen)==2:
                raise d.Fault("failed")
        with patch.object(d,"verify",verify):
            with self.assertRaisesRegex(d.Fault,"已恢复原代码"):
                self.invoke("apply")
        self.assertEqual(len(seen),3)
        self.assertEqual(d.code(self.site),self.initial)

    def test_reject_tampered_package_and_live_customization(self):
        self.package.write_bytes(self.blob+b"bad")
        self.assertRaises(d.Fault,self.invoke,"apply")
        self.package.write_bytes(self.blob)
        (self.site/"gateway.py").write_bytes(self.initial["gateway.py"]+b"#custom")
        self.assertRaises(d.Fault,self.invoke,"apply")
        self.assertNotIn("up",self.events)
        (self.site/"gateway.py").write_bytes(self.initial["gateway.py"])
        (self.site/"Dockerfile").write_text("not original")
        self.assertRaises(d.Fault,self.invoke,"apply")
        self.assertNotIn("build",self.events)

    def test_refuse_concurrent_deployment(self):
        with u._lock(self.site,directory=True):
            self.assertRaises(d.Fault,self.invoke)
        d.ROOT.mkdir(mode=0o711)
        (d.ROOT/"active").write_text("0"*32)
        with patch.object(d,"busy",return_value=True):
            self.assertRaises(d.Fault,self.invoke)
        self.assertEqual(self.events,[])

    def test_running_workbench_task_in_wal_or_pending_request_stops_update(self):
        history=d.HOME/".workbench/history.db"
        history.parent.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(history)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE task(state TEXT)")
            db.execute("INSERT INTO task VALUES ('running')")
            db.commit()
            with self.assertRaisesRegex(d.Fault,"Codex"):
                self.invoke("apply")
            db.execute("UPDATE task SET state='completed'")
            db.commit()
            u.idle(self.site)
        with contextlib.closing(sqlite3.connect(self.site/"state/inspector.sqlite3")) as db:
            db.execute("CREATE TABLE trace(status INTEGER)")
            db.execute("INSERT INTO trace VALUES(0)")
            db.commit()
            with self.assertRaisesRegex(d.Fault,"模型请求"):
                self.invoke("apply")
        self.assertNotIn("up",self.events)

    def test_refuse_missing_site_and_incorrect_request(self):
        for mode,pkg in (("apply",None),("check",None),("rollback",self.package)):
            self.assertRaises(d.Fault,u.execute,mode,str(self.site),pkg,self.digest)
        self.assertRaises(d.Fault,u.execute,"apply",str(self.base/"missing"),self.package,self.digest)
        self.assertFalse((self.base/"missing").exists())
