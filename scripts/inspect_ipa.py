import hashlib,io,sys,zipfile,tarfile,struct,plistlib
from pathlib import Path
ipa=Path(sys.argv[1])
with zipfile.ZipFile(ipa) as z:
    prefix="Payload/YunDu.app/"
    names=z.namelist()
    assert z.testzip() is None and len(names)==len(set(names))
    assert all(n.startswith("Payload/") and ".." not in Path(n).parts for n in names)
    assert not any("_CodeSignature" in n or "embedded.mobileprovision" in n for n in names)
    p=plistlib.loads(z.read(prefix+"Info.plist"))
    assert p["CFBundleShortVersionString"]=="4.2.3" and p["CFBundleExecutable"]=="YunDu"
    assert str(p["CFBundleVersion"])=="425" and p["MinimumOSVersion"]=="17.0"
    assert p["DTPlatformName"]=="iphoneos" and set(p["UIDeviceFamily"])=={1,2}
    assert p["CFBundleIdentifier"]=="com.rfjiuguan.yundu.console"
    assert isinstance(p.get("NSFaceIDUsageDescription"), str) and p["NSFaceIDUsageDescription"].strip()
    assert z.getinfo(prefix+"YunDu").external_attr>>16&0o111
    print(p["CFBundleIdentifier"], p["CFBundleShortVersionString"], "build",p["CFBundleVersion"],"iOS",p["MinimumOSVersion"])
    binary=z.read(prefix+"YunDu")
    for marker in (b"YUNDU_GRANT_CHECK", b"YUNDU_MANUAL_TAP", b"workbench.grant.passed", b"YUNDU_RUN_NAVIGATION_CHECK"):
        assert marker not in binary, "Simulator-only check in production binary"
    assert b"workbench.panel.title" in binary
    assert b"YDBiometricRequest" in binary and b"beginWithReason:marker:interactive:" in binary
    assert b".oneShotBiometry" not in binary and b"Biometry callback rejected" not in binary
    print("Face ID usage description present and simulator markers absent")
    magic,cpu,sub,kind,count=struct.unpack_from("<IIIII",binary)
    assert magic==0xfeedfacf and cpu==0x100000c and kind==2
    pos=32
    for _ in range(count):
        cmd,size=struct.unpack_from("<II",binary,pos)
        assert cmd!=0x1d and size>=8 and pos+size<=len(binary)
        pos+=size
    print("Mach-O arm64 unsigned",len(binary),"bytes")
    for item in ("hero.jpg","Assets.car","agent.py.txt","deploy.py.txt","site.tar.gz"):
        b=z.read(prefix+item)
        assert len(b)>500
        print(item,len(b),hashlib.sha256(b).hexdigest())
        if ".py." in item:
            compile(b,item,"exec")
            assert b==Path("server",item[:-4]).read_bytes()
        if item=="hero.jpg": assert b==Path("Resources",item).read_bytes()
    with tarfile.open(fileobj=io.BytesIO(b),mode="r:gz") as t:
        assert {"gateway.py","manage.py","web/index.html","web/moon.png","web/app.js","compose.yaml","web/moon.webp"}<=set(t.getnames())
        for f in t:
            assert f.isfile() and not (set(Path(f.name).parts)&{".env","private","state","..","tls","studio-data"})
            assert t.extractfile(f).read()==Path("site",f.name).read_bytes()
        print(len(t.getnames()),"web and gateway resources verified")
print("IPA SHA256",hashlib.sha256(ipa.read_bytes()).hexdigest())
