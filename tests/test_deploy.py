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


def archive(entries=None, *, version="3.3.0", edits=None, mutate=None):
    if entries is None:
        files={name:(SHIP/"site"/name).read_bytes() for name in sorted(d.SITE_FILES)}
        files["operations.py"]=files["operations.py"].replace(b'release="3.3.0"',b'release="'+version.encode()+b'"')
        files.update(edits or {})
        files[d.PACKAGE_MANIFEST]=d.encode({"format":"yundu-site-v1","version":version,"files":d.hash_map(files)})
        if mutate:
            mutate(files)
        entries=list(files.items())
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz",format=tarfile.USTAR_FORMAT) as tf:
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
            worker.write_text('VERSION = "4.1"')
            self.assertEqual(d.installed_version(), "4.1")
            worker.write_bytes((SHIP/"server/agent.py").read_bytes())
            self.assertEqual(d.installed_version(), "4.2")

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

    def test_reject_invalid_package_before_any_extraction(self):
        original=archive()
        cases=[
            original[:-4], original+original,
            archive([("gateway.py",b"first"),("gateway.py",b"second")]),
            archive([("gateway.py",None)]),
            archive(mutate=lambda files:files.pop(d.PACKAGE_MANIFEST)),
            archive(mutate=lambda files:files.update({"web/app.js":b"tampered"})),
            archive(mutate=lambda files:files.update({d.PACKAGE_MANIFEST:b'{"format":"v1","format":"v2"}'})),
            archive(version="3.2.3"),
            archive(version="3.2.4"),  # Current sources cannot claim the old release number.
            archive(edits={"web/app.js": b"changed after release"}),
            archive(version="3.2.5",edits={"operations.py":b'release="3.2.6"'}),
            archive(version="3.2.5",edits={"manage.py":b"# changed installer"}),
            archive(version="3.2.5",edits={"Dockerfile":b"# changed image"}),
            archive(version="3.2.5",edits={"web/.env":b"no"}),
        ]
        for idx,blob in enumerate(cases):
            with self.subTest(case=idx), self.assertRaises(d.Fault):
                d.unpack(blob,self.site,d.digest(blob))
            self.assertFalse(list(self.site.iterdir()))

    def test_site_upload_is_one_shot_and_bound_to_transfer(self):
        ident=str(uuid.uuid4()).upper()
        payload=b"one"
        req=dict(packageId=ident,sha256=d.digest(payload))
        upload=self.ssh/"inbox"/(ident+".bin")
        upload.write_bytes(payload)
        (self.ssh/"site.tar.gz").write_bytes(payload)
        with self.assertRaises(d.Fault):
            d.consume_package(dict(req,packageId="../private"))
        self.assertTrue(upload.is_file())
        self.assertEqual(d.consume_package(req),payload)
        self.assertFalse(upload.exists())
        with self.assertRaises(d.Fault):
            d.consume_package(req)
        upload.write_bytes(b"other")
        with self.assertRaisesRegex(d.Fault,"校验"):
            d.consume_package(req)
        self.assertFalse(upload.exists())

    def test_empty_host_dependencies_do_not_install_codex_or_site(self):
        d.ROOT.mkdir()
        d.JOB.update(logs=[])
        with patch.object(d,"discover",return_value=None),patch.object(d,"setup_codex") as setup, \
             patch.object(d,"fresh") as fresh,patch.object(d,"apt") as apt,patch.object(d,"run",return_value="ok") as run, \
             patch.object(d.shutil,"which",return_value="/usr/bin/found"),patch.object(Path,"is_file",return_value=True):
            d.process({"action":"environment"},self.base)
            setup.assert_not_called()
            fresh.assert_not_called()
            apt.assert_not_called()
            self.assertTrue(all(c.args[:2] in (("git","--version"),("bwrap","--version"),
                    ("docker","compose"),("docker","info")) for c in run.call_args_list))
        with patch.object(d,"discover",return_value=self.site),patch.object(d,"prepare_environment") as prep:
            with self.assertRaisesRegex(d.Fault,"已有站点"):
                d.process({"action":"environment"},self.base)
            prep.assert_not_called()

    def test_install_requires_verified_file_and_empty_host(self):
        d.ROOT.mkdir()
        d.JOB.update(logs=[])
        q=dict(action="install",origin="https://example.com",agree=True,
               adminPassword="Very-long-fake",email="user@example.com")
        with patch.object(d,"setup_codex") as setup,patch.object(d,"fresh") as fresh:
            with patch.object(d,"discover",return_value=self.site),self.assertRaisesRegex(d.Fault,"已有站点"):
                d.process(q,self.base)
            self.site.rmdir()
            (self.base/"site.tar.gz").write_bytes(b"broken")
            with patch.object(d,"discover",return_value=None),self.assertRaisesRegex(d.Fault,"损坏"):
                d.process(dict(q,sha256=d.digest(b"broken")),self.base)
            setup.assert_not_called()
            fresh.assert_not_called()

    def test_upgrade_consumes_only_selected_file_on_submission(self):
        self.mock_site()
        blob=archive()
        ident=str(uuid.uuid4()).upper()
        req=dict(action="upgrade",packageId=ident,sha256=d.digest(blob),site=str(self.site))
        upload=self.ssh/"inbox"/(ident+".bin")
        upload.write_bytes(blob)
        with patch.object(Path,"is_dir",return_value=True),patch.object(d,"run",return_value=""):
            with self.assertRaisesRegex(d.Fault,"选择"):
                d.kickoff({"action":"upgrade","sha256":req["sha256"]})
            result=d.kickoff(req)
        self.assertFalse(upload.exists())
        staged=d.RUN/result["job"]["id"]
        self.assertEqual((staged/"site.tar.gz").read_bytes(),blob)
        self.assertFalse((staged/"agent.py").exists())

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

    def test_independent_package_and_retained_release_fingerprints(self):
        # The old standalone 3.2.3 -> 3.2.4 installer contains exactly eight
        # files. Reconstruct BOTH old application fingerprints from its manifest
        # and these historical, unchanged entries. Never use today's sources
        # to "update" that installer or assume they still match 3.2.4.
        unchanged = {
            "account_routes.py": "7bd66e14768152f4fd618624cf8a6cef75e676d1ec7d4ceed596f5097c86639a",
            "egress.py": "6b6271a91ab0bb41980c9331e03cc55215764be83fe9b40c6294a48342dd5c1b",
            "inspector.py": "2bed9948d2bc62661a7e950e8edd62f0754c92909cd8f247fd91f819a9fee979",
            "monitor.py": "f705d18acce945dfa49d4245172929004d4e87c66c7616395dd11937199c7446",
            "netcheck.py": "1f54ab1a1b83a45fcadf7b922bb0801aad2b9b140aaba41dc6fea9cb8b3fea3a",
            "network_setup.py": "710af8962bce2d632af81e99094b626225fea306d2f91eb9f7b1090de4a1cf86",
            "proxy_transport.py": "94c59de70cfc6c5000658afbfeb988c19cc041174a522382a0906d24738da38a",
            "route_lock.py": "c112b06746ff17d653670442ab4cdf113c813e95aec789df412906fe4855e1f5",
            "studio_admin.py": "f4c09c2079b9457071358a886423306939874acb5a1dd3092a40bf00c7c20921",
            "vitals.py": "db4ee02f1c9cfd52bbb16f4e1aad2f16529eb206723e130bbba21ef7ad67ba69",
            "web/app.webmanifest": "48319f50d4e433b940f79e77f72cfed8f6f3c40daa3d23ccbb102aa4b5b20a38",
            "web/boot.js": "e3da87d28c9243d9dc90eb268a4e86ee70a5a868332d2bd0f54a2c00396fda5e",
            "web/egress.css": "ccee99b3c8852e125c21de01636934e3e44fcd2fc903c49f87db98d1baea1fea",
            "web/egress.js": "5449ae4cac0271d79c1219ae54a91194b1179d99e2d7d939d6712996195edd4d",
            "web/icon.png": "97760f5fa3d8767f951790187182cec8c8abf811654b47ab448ef352653687d0",
            "web/icon.svg": "f650cc73e955627fd2bf24ed4a63752b44188b768ed8549f11c2587bf6a156ba",
            "web/moon.png": "95308f1c8fa3513f803745d802e3cca2ef6b379b94c334670b06dc9c75ec4eb3",
            "web/moon.webp": "c45a4fa13d23dd71e2c8dc3117b86d616147602a17ae6b154166848a43e45b3d",
            "web/tide.svg": "57a7745dbc558a6038971d2eb960d3dbbe016dfa8747cdb48f3ca4dc9b5ef62a",
            "web/viewer.css": "08138d6c6e74217e1a050a2cd54f8ee6cee35fbe5e9cd8ca5028fecc8d2bb99e",
            "web/viewer.js": "c9c5f910c36bc94bec7b1cd7b229b1586ad6b1346097f243adf4fffe8572c488",
        }
        manifest = json.loads((SHIP/"manifest.json").read_bytes())
        self.assertEqual(len(manifest), 8)
        self.assertEqual(set(manifest) - {d.EDGE_TEMPLATE}, d.APP - set(unchanged))
        self.assertEqual(set(manifest) - d.APP, {d.EDGE_TEMPLATE})
        for key, expected in (("old", d.SITE_323), ("new", d.SITE_324)):
            release = unchanged | {n: row[key] for n, row in manifest.items() if n in d.APP}
            self.assertEqual(d.fingerprint(release), expected)
            self.assertTrue(d.known_release(self.base/"no-receipt", release))
        current = d.code(SHIP/"site")
        self.assertEqual(d.site_version(current["operations.py"]), (3, 3, 0))
        self.assertEqual(d.fingerprint(d.hash_map(current)), d.SITE_330)
        self.assertTrue(d.known_release(self.base/"no-receipt", d.hash_map(current)))
        self.assertNotEqual(d.SITE_324, d.SITE_330)
        self.assertEqual(d.model_rule((SHIP/"site"/d.EDGE_TEMPLATE).read_bytes()), d.NEW_MODELS)

    def legacy(self):
        self.mock_site()
        d.JOB.update(id=uuid.uuid4().hex,action="upgrade",logs=[])
        previous=(self.site/d.EDGE_TEMPLATE).read_bytes().replace(d.NEW_MODELS,d.OLD_MODELS)
        (self.site/d.EDGE_TEMPLATE).write_bytes(previous)
        edge=b"# keep custom host directives\n"+previous.replace(b"__HOST__",b"example.com:8443")
        (self.site/"edge.conf").write_bytes(edge)
        (self.site/"operations.py").write_text('release="3.2.3"\n')
        (self.site/"gateway.py").write_text("# 3.2.3\n")
        (self.site/"web/index.html").write_text("3.2.3")
        code=d.code(self.site)
        for name,data in code.items():
            path=d.WORK/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(data)
        loc=d.store(self.site)
        loc.mkdir()
        (loc/"baseline.json").write_bytes(d.encode(d.hash_map(code)))
        (d.ROOT/"workspace-site").write_text(str(self.site))
        def mirror(*args,stdin=None,**kw):
            subprocess.run([sys.executable,*args[1:]],input=stdin,check=True,timeout=5)
        for override in (
                patch.object(d,"SITE_323",d.fingerprint(d.hash_map(code))),
                patch.object(d.pwd,"getpwnam",return_value=d.pwd.getpwuid(os.getuid())),
                patch.object(d,"as_worker",side_effect=mirror),patch.object(d,"validate")):
            override.start()
            self.addCleanup(override.stop)
        return edge

    def test_upgrade_existing_and_reapply_preserve_custom_edge(self):
        edge=self.legacy()
        blob=archive()
        req=dict(action="upgrade",sha256=d.digest(blob))
        with patch.object(d,"verify"),patch.object(d,"dc") as dc:
            d.change(self.site,req,blob)
            dc.assert_any_call(self.site,"build","console",timeout=850)
            self.assertTrue(any("edge" in call.args and "console" in call.args for call in dc.call_args_list))
            self.assertTrue(all("egress" not in call.args for call in dc.call_args_list))
            self.assertEqual((self.site/"edge.conf").read_bytes(),edge.replace(d.OLD_MODELS,d.NEW_MODELS))
            self.assertEqual(d.code(self.site),d.code(d.WORK))
            self.assertEqual(d.code(self.site),d.code(SHIP/"site"))
            self.assertEqual((self.site/"private/tavo").read_text(),"private_value")
            dc.reset_mock()
            d.change(self.site,req,blob)
            dc.assert_not_called()
            db=sqlite3.connect(self.site/"state/dispatch.sqlite")
            try:
                db.executescript("CREATE TABLE model_catalog(id,catalog);INSERT INTO model_catalog VALUES(1,'[]');"
                                 "CREATE TABLE model_grants(subject);INSERT INTO model_grants VALUES('key:mock');")
                with self.assertRaisesRegex(d.Fault,"限制"):
                    d.change(self.site,dict(action="rollback"),None)
                db.execute("DELETE FROM model_grants")
                db.commit()
            finally:
                db.close()
            d.change(self.site,dict(action="rollback"),None)
            self.assertEqual((self.site/"edge.conf").read_bytes(),edge)
            self.assertEqual(d.model_rule((self.site/d.EDGE_TEMPLATE).read_bytes()),d.OLD_MODELS)

    def test_standalone_update_keeps_edited_drafts_and_blocks_stale_publish(self):
        self.legacy()
        draft=d.WORK/"web/index.html"
        draft.write_text("old custom draft")
        shutil.copytree(SHIP/"site",self.site,dirs_exist_ok=True)
        d.seed(self.site,d.pwd.getpwuid(os.getuid()))
        self.assertEqual(draft.read_text(),"old custom draft")
        self.assertEqual((d.WORK/"operations.py").read_bytes(),(self.site/"operations.py").read_bytes())
        self.assertEqual(json.loads((d.store(self.site)/"baseline.json").read_bytes()),d.hash_map(d.code(self.site)))
        with self.assertRaisesRegex(d.Fault,"先合并"):
            d.change(self.site,dict(action="publish"),None)

    def test_upgrade_rejects_custom_regex_and_failure_restores_edge_and_code(self):
        edge=self.legacy()
        code=d.code(self.site)
        blob=archive()
        req=dict(action="upgrade",sha256=d.digest(blob))
        (self.site/"edge.conf").write_bytes(edge.replace(d.OLD_MODELS,b"# edited"))
        with self.assertRaisesRegex(d.Fault,"模型路径"):
            d.change(self.site,req,blob)
        self.assertEqual(d.code(self.site),code)
        (self.site/"edge.conf").write_bytes(edge)
        with patch.object(d,"verify",side_effect=[d.Fault("bad"),None]),patch.object(d,"dc"):
            with self.assertRaisesRegex(d.Fault,"已恢复"):
                d.change(self.site,req,blob)
        self.assertEqual((self.site/"edge.conf").read_bytes(),edge)
        self.assertEqual(d.code(self.site),code)
        self.assertEqual(d.code(d.WORK),code)

    def test_package_upgrade_forward_only_and_rollback_preserves_drafts(self):
        self.legacy()
        def install(version):
            data=archive(version=version)
            d.change(self.site,dict(action="upgrade",sha256=d.digest(data)),data)
        with patch.object(d,"verify"), patch.object(d,"dc"):
            install("3.3.0")
            install("3.3.1")
            self.assertEqual(d.code(self.site),d.code(d.WORK))
            with self.assertRaisesRegex(d.Fault,"禁止降级"):
                install("3.3.0")
            draft=d.WORK/"operations.py"
            draft.write_text("# local unpublished change")
            install("3.4.0")
            self.assertEqual(draft.read_text(),"# local unpublished change")
            with self.assertRaisesRegex(d.Fault,"先合并"):
                d.change(self.site,dict(action="publish"),None)
            d.change(self.site,dict(action="rollback"),None)
            self.assertEqual(d.site_version((self.site/"operations.py").read_bytes()),(3,3,1))
            self.assertEqual(draft.read_text(),"# local unpublished change")
            install("3.4.0")
            self.assertEqual(draft.read_text(),"# local unpublished change")
            (self.site/"gateway.py").write_text("# deployed custom")
            with self.assertRaisesRegex(d.Fault,"本地定制"):
                install("3.5.0")
            self.assertEqual((self.site/"gateway.py").read_text(),"# deployed custom")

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
        q=dict(action="codex", site=str(self.site), sudoPassword="SECRET")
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
