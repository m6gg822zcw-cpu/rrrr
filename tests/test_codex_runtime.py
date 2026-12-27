"""Offline runtime fixtures. No credentials, system writes or subprocess execution."""
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import deploy as d


def elf(arch, name):
    return (b"\x7fELF\x02\x01"+bytes(12)+(183 if arch=="aarch64" else 62).to_bytes(2,"little")
            +bytes(80)+name.encode())


def blob(rows):
    data=io.BytesIO()
    with tarfile.open(fileobj=data,mode="w:gz") as archive:
        for name,body in rows:
            info=tarfile.TarInfo(name)
            if body is None:
                info.type=tarfile.SYMTYPE
                info.linkname="../other"
                archive.addfile(info)
            else:
                info.size=len(body)
                archive.addfile(info,io.BytesIO(body))
    return data.getvalue()


class Runtime(unittest.TestCase):
    version="0.180.0"
    tag="rust-v"+version

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name)
        self.bin=self.base/"bin"
        self.bin.mkdir(mode=0o755)
        self.requests=[]
        self.probes=[]
        self.override={}
        self.machine="x86_64"
        self.sources()
        for item in (
            patch.multiple(d,ROOT=self.base,COD=self.bin/"codex",fetch=self.fetch,as_worker=self.worker),
            patch.object(d,"report"),patch.object(d.platform,"machine",side_effect=lambda:self.machine)):
            item.start()
            self.addCleanup(item.stop)

    def sources(self,arch="x86_64",bundle=False):
        self.arch=arch
        self.triple=arch+"-unknown-linux-musl"
        self.urls={}
        self.index=dict(tag_name=self.tag,assets=[])
        if bundle:
            self.add("codex-package",blob([("bin/"+n,elf(arch,n)) for n in d._RUNTIME]+[
                ("../should-not-write",b"no")]))
        else:
            for name in d._RUNTIME:
                self.add(name,blob([(name+"-"+self.triple,elf(arch,name))]))

    def add(self,name,content):
        filename=name+"-"+self.triple+".tar.gz"
        url="https://github.com/openai/codex/releases/download/"+self.tag+"/"+filename
        self.urls[url]=content
        self.index["assets"].append(dict(name=filename,browser_download_url=url,digest="sha256:"+d.digest(content)))

    def fetch(self,url,limit):
        self.requests.append(url)
        if url.startswith(d._RELEASES):
            return json.dumps(self.index).encode()
        return self.urls[url]

    def worker(self,path,flag,**kw):
        self.assertEqual(path.parent,self.bin)
        self.assertTrue(os.access(path,os.X_OK))
        self.probes.append((path.name,flag))
        self.assertEqual(kw["cwd"],"/")
        if path.name in self.override:
            return self.override[path.name]
        if path.name=="codex-code-mode-host":
            self.assertEqual(flag,"--help")
            return "Usage: codex-code-mode-host --listen URL"
        self.assertEqual(flag,"--version")
        return ("codex-cli" if path.name=="codex" else path.name)+" "+self.version

    def cli(self):
        d.COD.write_bytes(elf(self.arch,"codex"))
        d.COD.chmod(0o755)

    def test_old_cli_stays_in_place_and_repairs_both_siblings_from_same_tag(self):
        self.cli()
        before=d.COD.stat()
        self.assertIn("codex-code-mode-host",d._runtime_health()[2])
        d.install_binary()
        self.assertEqual(self.requests[0],d._RELEASES+"tags/"+self.tag)
        self.assertEqual(len(self.requests),3)
        self.assertTrue(all("codex-"+self.triple+".tar.gz" not in url for url in self.requests))
        self.assertEqual(before.st_ino,d.COD.stat().st_ino)
        self.assertEqual(d._runtime_health(),("codex-cli "+self.version,True,""))
        for n in d._RUNTIME:
            self.assertEqual((self.bin/n).stat().st_mode & 0o777,0o755)
            self.assertEqual((self.bin/n).read_bytes(),elf(self.arch,n))
        # Hot health checks are local. Rechecks of complete installations are offline.
        self.requests.clear()
        self.probes.clear()
        d.install_binary()
        self.assertFalse(self.requests)
        self.assertIn(("codex-code-mode-host","--help"),self.probes)
        self.assertIn(("codex-exec-server","--version"),self.probes)

    def test_fresh_then_single_missing_host(self):
        d.install_binary()
        self.assertEqual(self.requests[0],d._RELEASES+"latest")
        self.assertEqual(len(self.requests),4)
        (self.bin/"codex-code-mode-host").unlink()
        self.assertFalse(d._runtime_health()[1])
        self.requests.clear()
        d.install_binary()
        self.assertEqual(len(self.requests),2)
        self.assertTrue(self.requests[1].endswith("/codex-code-mode-host-"+self.triple+".tar.gz"))
        self.assertTrue(d._runtime_health()[1])

    def test_arm64_official_bundle_selects_only_known_bin_entries(self):
        self.machine="arm64"
        self.sources("aarch64",bundle=True)
        d.install_binary()
        self.assertEqual(len(self.requests),2)
        self.assertTrue(self.requests[-1].endswith("/codex-package-aarch64-unknown-linux-musl.tar.gz"))
        self.assertEqual({p.name for p in self.bin.iterdir()},set(d._RUNTIME))
        self.assertFalse((self.base/"should-not-write").exists())
        self.assertTrue(d._runtime_health()[1])

    def test_invalid_releases_untouched(self):
        self.cli()
        for fault in ("version","checksum","url","missing","architecture","link","duplicate"):
            with self.subTest(fault=fault):
                self.sources()
                entry=self.index["assets"][0]
                if fault=="version":
                    self.index["tag_name"]="rust-v0.181.0"
                if fault=="checksum":
                    entry["digest"]="sha256:"+"0"*64
                if fault=="url":
                    entry["browser_download_url"]="https://example.invalid/"+entry["name"]
                if fault=="missing":
                    self.index["assets"].pop(0)
                if fault in ("architecture","link","duplicate"):
                    name=d._EXECUTORS[0]
                    payload=None if fault=="link" else elf("aarch64" if fault=="architecture" else self.arch,name)
                    self.add(name,blob([(name+"-"+self.triple,payload)]*(2 if fault=="duplicate" else 1)))
                with self.assertRaises(d.Fault):
                    d.install_binary()
                self.assertEqual(list(self.bin.iterdir()),[d.COD])

    def test_helper_failures_revert_installation(self):
        for name,bad in [("codex-code-mode-host",None),("codex-exec-server","codex-exec-server 0.181.0")]:
            self.override={name:bad}
            with self.assertRaisesRegex(d.Fault,name):
                d.install_binary()
            self.assertFalse(list(self.bin.iterdir()))
            self.assertFalse((self.base/"codex-runtime.json").exists())

    def test_worker_upgrade_failure_reverts_new_files(self):
        self.cli()
        def fail():
            self.assertTrue(all((self.bin/n).is_file() for n in d._RUNTIME))
            raise d.Fault("worker failed")
        with self.assertRaisesRegex(d.Fault,"worker failed"):
            d.install_binary(fail)
        self.assertEqual(list(self.bin.iterdir()),[d.COD])
        self.assertFalse(d._runtime_health()[1])

    def test_do_not_clobber_foreign_file_or_symlink(self):
        self.cli()
        target=self.bin/"codex-code-mode-host"
        target.write_bytes(b"external")
        target.chmod(0o755)
        with self.assertRaisesRegex(d.Fault,"未覆盖"):
            d.install_binary()
        self.assertEqual(target.read_bytes(),b"external")
        target.unlink()
        target.symlink_to(d.COD)
        with self.assertRaises(d.Fault):
            d.install_binary()
        self.assertTrue(target.is_symlink())
        self.assertEqual(d.COD.read_bytes(),elf(self.arch,"codex"))

    def test_no_fallback_to_latest_if_cli_version_unreadable(self):
        self.cli()
        self.override={"codex":"unrecognised wrapper"}
        with self.assertRaises(d.Fault):
            d.install_binary()
        self.assertFalse(self.requests)

    def test_repair_nonexecutable_matching_helper(self):
        d.install_binary()
        helper=self.bin/"codex-code-mode-host"
        helper.chmod(0o644)
        self.assertFalse(d._runtime_health()[1])
        d.install_binary()
        self.assertTrue(d._runtime_health()[1])

if __name__=="__main__":
    unittest.main()
