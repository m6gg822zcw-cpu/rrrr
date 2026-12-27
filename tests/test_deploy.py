"""Offline deployment tests; use disposable files only. No root, Docker or network required."""
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import uuid

SHIP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SHIP / "server"))
import deploy as d


def archive(entries=None):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tf:
        if entries is None:
            for path in sorted((SHIP/"site").rglob("*")):
                if path.is_file() and "__pycache__" not in path.parts:
                    tf.add(path, arcname="./"+str(path.relative_to(SHIP/"site")), recursive=False)
        else:
            for name, payload in entries:
                info = tarfile.TarInfo(name)
                if payload is None:
                    info.type = tarfile.SYMTYPE
                    info.linkname = "../escape"
                    tf.addfile(info)
                else:
                    info.size = len(payload)
                    tf.addfile(info, io.BytesIO(payload))
    return data.getvalue()


class Deploy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.site = self.base/"web"
        self.site.mkdir()
        self.ssh = self.base/".yundu4"
        (self.ssh/"inbox").mkdir(parents=True)
        override = patch.multiple(d, ROOT=self.base/"ops", RUN=self.base/"run", SITE=self.site,
                                  JOB={}, SSH_DIR=self.ssh, WORK=self.base/"ws", COD=self.base/"codex")
        override.start()
        self.addCleanup(override.stop)

    def mock_site(self):
        shutil.copytree(SHIP/"site", self.site, dirs_exist_ok=True)
        for name in ["private", "state", "studio-data"]:
            (self.site/name).mkdir()
        (self.site/".env").write_text("ORIGIN=https://example.com:8443\n")
        (self.site/"private/tavo").write_text("private_value")
        (self.site/"edge.conf").write_text("template")
        d.ROOT.mkdir()

    def test_bridge_version_detects_legacy_and_updated_workers(self):
        with patch.object(d, "LIB", self.base):
            self.assertEqual(d.installed_version(), "")
            worker=self.base/"agent.py"
            worker.write_text("import os")
            self.assertEqual(d.installed_version(), "4.0")
            worker.write_bytes((SHIP/"server/agent.py").read_bytes())
            self.assertEqual(d.installed_version(), "4.1")

    def test_failed_worker_upgrade_restores_previous_program_and_unit(self):
        worker=self.base/"agent.py"
        unit=self.base/"service"
        worker.write_bytes(b"prev")
        unit.write_bytes(b"old")
        with patch.object(d, "run", return_value="active"), patch.object(d.time,"sleep"), \
             patch.object(Path,"is_socket",return_value=True), patch.object(d,"as_worker",return_value='{"ok":false}'):
            with self.assertRaisesRegex(d.Fault,"已恢复原程序"):
                d.install_worker(worker,unit,b"new",b"prev",b"old",True)
        self.assertEqual(worker.read_bytes(),b"prev")
        self.assertEqual(unit.read_bytes(),b"old")

    def test_inbox_consumed_without_secret_output(self):
        for data in (b'{"action":"status","sudoPassword":"SECRET"}', b'{"action":"bogus","k":"SECRET"}', b'SECRET'):
            ident = str(uuid.uuid4()).upper()
            path = self.ssh/"inbox"/(ident+".json")
            path.write_bytes(data)
            p = subprocess.run([sys.executable, "-B", d.__file__, ident], capture_output=True, check=True,
                               env={**os.environ, "HOME":str(self.base)})
            self.assertFalse(path.exists())
            self.assertNotIn(b"SECRET", p.stdout+p.stderr)
            result = json.loads(p.stdout)
            self.assertEqual(result["ok"], b"status" in data)

    def test_archive(self):
        blob = archive()
        with self.assertRaises(d.Fault):
            d.unpack(blob, self.site, "0"*64)
        d.unpack(blob, self.site, d.digest(blob))
        d.validate(d.code(self.site))
        self.assertEqual(d.code(self.site), d.code(SHIP/"site"))

    def test_bad_archive(self):
        for name,data in [("../escape",b"bad"),("/escape",b"x"),("a",None),(".env",b"secret"),("state/w",b"s")]:
            blob = archive([(name,data)])
            with self.assertRaises(d.Fault):
                d.unpack(blob,self.site,d.digest(blob))
        self.assertFalse((self.base/"escape").exists())
        self.assertFalse(list(self.site.iterdir()))

    def test_host_and_password(self):
        q = dict(origin="https://API.Example.com:8443/nebula/",agree=True,
                 email="user@example.com",adminPassword="Very-long-fake")
        self.assertEqual(d.params(q),("api.example.com",8443,"https://api.example.com:8443"))
        for host in ("http://example.com","https://user:pw@example.com","https://example.com:80",
                     "https://127.0.0.1", "https://example.com/?x=1","https://example.com/x"):
            with self.assertRaises(d.Fault):
                d.normalize(host)
        for invalid in (dict(agree=False),dict(adminPassword="injected\nA=B"),dict(email="")):
            with self.assertRaises(d.Fault):
                d.params({**q,**invalid})

    def test_workspace_does_not_read_links(self):
        p = self.site/"w"
        p.write_text("secret")
        (self.site/"x").symlink_to(p)
        with self.assertRaises(OSError):
            d.read_at(self.site,"x")
        os.link(p,self.site/"y")
        with self.assertRaises(d.Fault):
            d.read_at(self.site,"y")
        with self.assertRaises(d.Fault):
            d.read_at(self.site,"../w")

    def test_backup_health_and_read_only_attach(self):
        self.mock_site()
        db = sqlite3.connect(self.site/"state/demo.db")
        db.execute("create table info(n text)")
        db.commit()
        db.close()
        original = d.hash_map(d.code(self.site))
        backup = d.snapshot(self.site)
        self.assertTrue((backup/"private/tavo").is_file())
        self.assertTrue((backup/"state/demo.db").is_file())
        with patch.object(d,"run",return_value="studio running\nconsole running\nprivate_value") as run:
            result = d.health(d.discover(dict(site=str(self.site))))
            self.assertEqual(len(result["containers"]),2)
            self.assertTrue(result["backup"])
            self.assertNotIn("private_value",str(result))
            self.assertEqual(result["origin"],"https://example.com:8443")
            self.assertTrue(all(call.args[:2]==("docker","ps") for call in run.call_args_list))
        self.assertEqual(d.hash_map(d.code(self.site)),original)

    def test_failing_release_restores_old_code(self):
        self.mock_site()
        old = d.code(self.site)
        new = {**old,"web/index.html":b"modified"}
        with patch.object(d,"verify",side_effect=[d.Fault("health"),None]) as verify:
            with self.assertRaisesRegex(d.Fault,"已恢复"):
                d.switch(self.site,old,new)
            self.assertEqual(verify.call_count,2)
        self.assertEqual(d.code(self.site),old)
        self.assertEqual((self.site/"private/tavo").read_text(),"private_value")

    def test_stale_job_recovers_after_reboot(self):
        d.ROOT.mkdir()
        d.JOB.update(id=uuid.uuid4().hex,action="install",logs=[])
        d.report(24,"preparing")
        os.utime(d.jobfile(),(1,1))
        with patch.object(d,"run",return_value=""):
            self.assertEqual(d.current_job()["state"],"failed")
        with patch.object(d,"run",return_value="x.service loaded active running job"):
            self.assertEqual(d.current_job()["state"],"running")

    def test_workspace_bound_to_one_site(self):
        self.mock_site()
        d.WORK.mkdir()
        entry=d.pwd.getpwuid(os.getuid())
        def mirror(*args,stdin=None):
            dest=Path(args[-1])
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes(stdin)
        with patch.object(d,"as_worker",side_effect=mirror):
            d.seed(self.site,entry)
            self.assertEqual(d.code(d.WORK),d.code(self.site))
            self.assertFalse((d.WORK/".env").exists())
            self.assertFalse((d.WORK/"private").exists())
            self.assertFalse((d.WORK/"studio-data").exists())
            with self.assertRaises(d.Fault):
                d.seed(SHIP/"site",entry)

    def test_local_publish_and_rollback(self):
        self.mock_site()
        original=d.code(self.site)
        old=original["web/index.html"]
        edited=old+b"\n<!-- deployed -->"
        for name,content in original.items():
            dst=d.WORK/name
            dst.parent.mkdir(exist_ok=True,parents=True)
            dst.write_bytes(content)
        (d.WORK/"web/index.html").write_bytes(edited)
        d.store(self.site).mkdir()
        (d.store(self.site)/"baseline.json").write_bytes(d.encode(d.hash_map(original)))
        (d.ROOT/"workspace-site").write_text(str(self.site))
        d.JOB.update(id=uuid.uuid4().hex,action="publish",logs=[])
        entry=d.pwd.getpwuid(os.getuid())
        with patch.object(d.pwd,"getpwnam",return_value=entry),patch.object(d,"verify"):
            d.change(self.site,dict(action="publish"),None)
            self.assertEqual((self.site/"web/index.html").read_bytes(),edited)
            (self.site/"private/tavo").write_text("changed_between_deployments")
            d.change(self.site,dict(action="rollback"),None)
            self.assertEqual((self.site/"web/index.html").read_bytes(),old)
            self.assertEqual((self.site/"private/tavo").read_text(),"changed_between_deployments")

    def test_ssh_job_runs_offline_after_return(self):
        self.mock_site()
        (self.ssh/"agent.py").write_bytes(b"placeholder")
        q=dict(action="install", site=str(self.site), sudoPassword="SECRET")
        with patch.object(d.os,"getuid",return_value=0),patch.object(Path,"is_dir",return_value=True), \
               patch.object(d,"run",return_value="") as command:
            result=d.request(q)
            self.assertEqual(command.call_args.args[0],"systemd-run")
            self.assertNotIn("SECRET",str(command.call_args))
        ident=result["job"]["id"]
        folder=d.RUN/ident
        package=json.loads((folder/"request.json").read_bytes())
        self.assertNotIn("sudoPassword",package["q"])
        self.assertEqual(d.read_job()["state"],"running")
        real=d.read_at
        def read_fake(folder,name,*args,**kw):
            kw.pop("owner",None)
            return real(folder,name,*args,**kw)
        with patch.object(d.os,"getuid",return_value=0),patch.object(d,"setup_codex") as setup, \
                patch.object(d,"fresh") as fresh,patch.object(d,"read_at",side_effect=read_fake):
            d.worker(ident)
            setup.assert_called_once_with(b"placeholder",self.site)
            fresh.assert_not_called()
        self.assertEqual(d.read_job()["state"],"done")
        self.assertFalse(folder.exists())


if __name__=="__main__":
    unittest.main()
