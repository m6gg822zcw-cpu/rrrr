import json, hashlib, shutil, tarfile
from pathlib import Path
out = Path(".build/Bundled")
if out.exists():
    shutil.rmtree(out)
out.mkdir(parents=True)
assets=out/"Assets.xcassets"
icon=assets/"AppIcon.appiconset"
color=assets/"LaunchColor.colorset"
icon.mkdir(parents=True)
color.mkdir(parents=True)
def catalog(folder, **kw):
    (folder/"Contents.json").write_text(json.dumps({"info":{"version":1,"author":"xcode"}, **kw}))
catalog(assets)
catalog(icon,images=[dict(filename="icon.png",idiom="universal",platform="ios",size="1024x1024")])
catalog(color,colors=[{"idiom":"universal","color":{"color-space":"srgb","components":{"red":"0.045","green":"0.055","blue":"0.120","alpha":"1.000"}}}])
shutil.copy("Resources/icon.png",icon)
shutil.copy("Resources/hero.jpg",out)
for file in ("agent.py","deploy.py"):
    src=Path("server",file)
    compile(src.read_bytes(),file,"exec")
    shutil.copy(src,out/(file+".txt"))
with tarfile.open(out/"site.tar.gz","w:gz",format=tarfile.USTAR_FORMAT) as tar:
    for file in sorted(Path("site").rglob("*")):
        if file.is_dir() or "__pycache__" in file.parts or file.suffix==".pyc":
            continue
        assert not file.is_symlink() and not set(file.parts)&{"private","state","studio-data","tls",".env",".git","egress-state","egress-control"}
        assert file.suffix not in (".pem",".key",".sqlite",".db",".p12")
        info=tar.gettarinfo(str(file),str(file.relative_to("site")))
        info.uid=info.gid=info.mtime=0
        info.uname=info.gname=""
        with file.open("rb") as f: tar.addfile(info,f)
print("Payload",hashlib.sha256((out/"site.tar.gz").read_bytes()).hexdigest())
