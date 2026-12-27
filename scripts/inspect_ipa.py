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
    assert p["CFBundleShortVersionString"]=="4.0.0" and p["CFBundleExecutable"]=="YunDu"
    print(p["CFBundleIdentifier"], p["CFBundleShortVersionString"], "build",p["CFBundleVersion"],"iOS",p["MinimumOSVersion"])
    binary=z.read(prefix+"YunDu")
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
    with tarfile.open(fileobj=io.BytesIO(b),mode="r:gz") as t:
        assert {"gateway.py","manage.py","web/index.html","web/moon.png","web/app.js","compose.yaml","web/moon.webp"}<=set(t.getnames())
        for f in t:
            assert f.isfile() and not (set(Path(f.name).parts)&{".env","private","state","..","tls","studio-data"})
        print(len(t.getnames()),"web and gateway resources verified")
print("IPA SHA256",hashlib.sha256(ipa.read_bytes()).hexdigest())
