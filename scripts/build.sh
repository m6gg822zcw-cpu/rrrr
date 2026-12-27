#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3 scripts/prepare.py
xcodegen generate
mkdir -p out
derived="$PWD/.build/Derived"
xcodebuild -project YunDu.xcodeproj -scheme YunDu -configuration Release -destination 'generic/platform=iOS' -derivedDataPath "$derived" CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY="" COMPILER_INDEX_STORE_ENABLE=NO build >.build/xcode.log 2>&1 || {
  grep -E '(error:|warning:|fatal:|[Ff]ailed|[Cc]ould not|unresolved|not found)' .build/xcode.log | cut -c1-330 | tail -100 || true
  tail -18 .build/xcode.log | cut -c1-330
  exit 1
}
rm -rf .build/Payload
app=.build/Payload/YunDu.app
mkdir -p .build/Payload
ditto "$derived/Build/Products/Release-iphoneos/YunDu.app" "$app"
ls -lah "$app"
dwarfdump --uuid "$app/YunDu" | tee out/uuid.txt
symbols="$derived/Build/Products/Release-iphoneos/YunDu.app.dSYM"
if [[ -d "$symbols" ]]; then
    dwarfdump --uuid "$symbols"
    ditto -c -k --keepParent --norsrc "$symbols" out/YunDu-symbols.zip
fi
lipo "$app/YunDu" -verify_arch arm64
if codesign -dv "$app/YunDu" 2>/dev/null; then echo "Unexpected signing"; exit 1; fi
ipa=out/YunDu-4.4.0-unsigned.ipa
ditto -c -k --keepParent --norsrc .build/Payload "$ipa"
unzip -tq "$ipa"
python3 -I scripts/inspect_ipa.py "$ipa" | tee out/inspection.txt
