"""Offline checks for the model update using temporary files and mocked Docker."""
from contextlib import closing, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
import update_models as u


class ModelUpdate(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.base = Path(root.name).resolve()
        self.site = self.base/"live"
        self.package = self.base/"pkg"
        self.rule = u.OLD.replace(b"0,151", b"0,191")
        self.old = {n:b"# original\n" for n in u.FILES}
        self.old[u.TEMPLATE] = b"# ng\n" + u.OLD + b"\n}\n"
        self.new = {n:b"# changed\n" for n in u.FILES}
        self.new[u.TEMPLATE] = self.old[u.TEMPLATE].replace(u.OLD, self.rule)
        self.conf = b"# host-specific customization\n"+self.old[u.TEMPLATE]
        self.extra = {"edge.conf":self.conf, "compose.yaml":b"custom", "Dockerfile":b"custom",
                      ".dockerignore":b"*", ".env":b"ORIGIN=https://example.invalid",
                      "private/tavo":b"never-output", "state/extra":b"unchanged"}
        for folder,files in ((self.site, self.old | self.extra), (self.package/"site", self.new)):
            for k,b in files.items():
                (folder/k).parent.mkdir(parents=True,exist_ok=True)
                (folder/k).write_bytes(b)
        self.db=self.site/"state/dispatch.sqlite"
        self.insert("before")
        (self.package/"manifest.json").write_text(json.dumps({
            n:dict(old=u.sha(self.old[n]),new=u.sha(self.new[n])) for n in u.FILES}))
        self.calls=[]
        def docker(site,*args,**kwargs):
            self.assertEqual(self.site,site)
            self.calls.append(args)
            if args[0] == "inspect":
                return str(self.site)
            if "--services" in args:
                return "console\nstudio\negress\nedge"
            if args[:2] == ("compose","ps"):
                return "a"*64
            return ""
        self.out=io.StringIO()
        for ctx in (patch.object(u,"PACKAGE",self.package),patch.object(u,"docker",side_effect=docker),
                    redirect_stdout(self.out)):
            ctx.__enter__()
            self.addCleanup(ctx.__exit__,None,None,None)
        mock=patch.object(u,"verify")
        self.verify=mock.start()
        self.addCleanup(mock.stop)

    def insert(self,text):
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("CREATE TABLE IF NOT EXISTS tokens(marker)")
            db.execute("INSERT INTO tokens VALUES(?)",(text,))

    def test_cli_check_read_only_and_apply_and_rollback(self):
        saved=os.umask(0o077)
        try:
            with patch.object(sys,"argv",["installer","--site",str(self.site),"--check"]),patch.object(os,"geteuid",return_value=0):
                u.main()
        finally:
            os.umask(saved)
        self.assertEqual(set(self.base.iterdir()),{self.site,self.package})
        self.assertFalse(any("build" in command or "up" in command for command in self.calls))
        u.update(self.site,"apply")
        for name,data in self.new.items():
            self.assertEqual((self.site/name).read_bytes(),data)
        self.assertEqual((self.site/"edge.conf").read_bytes(),self.conf.replace(u.OLD,self.rule))
        self.assertIn(("compose","build","console"),self.calls)
        self.assertFalse(any("up" in c and {"studio","egress"} & set(c) for c in self.calls))
        u.update(self.site,"apply")
        self.assertEqual(self.calls.count(("compose","build","console")),1)
        self.insert("new")
        snapshot=next(self.base.glob(".yundu-models-*/snapshot-*/dispatch.sqlite"))
        with closing(sqlite3.connect(snapshot)) as db:
            self.assertEqual(db.execute("SELECT * FROM tokens").fetchall(),[("before",)])
        self.assertEqual(snapshot.parent.stat().st_mode & 0o777,0o700)
        u.update(self.site,"rollback")
        for name,data in (self.old | self.extra).items():
            self.assertEqual((self.site/name).read_bytes(),data)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT * FROM tokens").fetchall(),[("before",),("new",)])
        self.assertNotIn("never-output",self.out.getvalue())
        self.assertNotIn("example.invalid",self.out.getvalue())

    def test_legacy_installer_cannot_treat_current_sources_as_324(self):
        checkout = Path(__file__).resolve().parents[1]
        manifest = json.loads((checkout / "manifest.json").read_bytes())
        self.assertEqual(set(manifest), u.FILES | {"web/index.html"})
        with patch.object(u, "PACKAGE", checkout):
            with self.assertRaisesRegex(u.Error, "校验失败"):
                u.package()
        self.assertFalse(self.calls)

    def test_bad_upgrade_auto_restores_before_and_rechecks(self):
        self.verify.side_effect=[None,u.Error("new check failed"),None]
        with self.assertRaisesRegex(u.Error,"已恢复到操作前"):
            u.update(self.site,"apply")
        self.assertEqual(self.verify.call_count,3)
        self.assertEqual(self.calls.count(("compose","build","console")),2)
        for name,data in (self.old | self.extra).items():
            self.assertEqual((self.site/name).read_bytes(),data)

    def test_never_replace_unknown_changes(self):
        for path in ("gateway.py","web/app.js","edge.conf"):
            with self.subTest(path=path):
                data=(self.site/path).read_bytes()
                (self.site/path).write_bytes(b"# custom")
                with self.assertRaisesRegex(u.Error,path):
                    u.update(self.site,"apply")
                self.assertEqual((self.site/path).read_bytes(),b"# custom")
                (self.site/path).write_bytes(data)
        (self.package/"site/native.py").write_bytes(b"# tampered")
        with self.assertRaisesRegex(u.Error,"校验失败"):
            u.update(self.site,"apply")
        self.assertFalse(self.calls)

    def test_rollback_rejects_subsequent_edits(self):
        u.update(self.site,"apply")
        (self.site/"edge.conf").write_bytes(b"# new site customizations")
        with self.assertRaisesRegex(u.Error,"edge.conf"):
            u.update(self.site,"rollback")
        self.assertEqual((self.site/"edge.conf").read_bytes(),b"# new site customizations")


if __name__ == "__main__":
    unittest.main()
