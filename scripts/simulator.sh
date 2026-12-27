#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3 scripts/prepare.py
xcodegen generate
id=$(xcrun simctl list devices available -j | python3 -c '
import json,sys
d=json.load(sys.stdin)["devices"]
print(next(v["udid"] for k in sorted(d,reverse=True) if "iOS" in k
           for v in d[k] if v["name"].startswith("iPhone") and "Max" not in v["name"]))')
xcrun simctl boot "$id" || xcrun simctl bootstatus "$id" -b
xcodebuild -project YunDu.xcodeproj -scheme YunDu -configuration Debug -destination "platform=iOS Simulator,id=$id" -derivedDataPath "$PWD/.build/Sim" COMPILER_INDEX_STORE_ENABLE=NO ONLY_ACTIVE_ARCH=YES build >.build/sim.log 2>&1 || {
  grep 'error:' .build/sim.log | cut -c1-350 | tail -45
  exit 1
}
xcrun simctl bootstatus "$id" -b
xcrun simctl install "$id" .build/Sim/Build/Products/Debug-iphonesimulator/YunDu.app
xcrun simctl launch "$id" com.rfjiuguan.yundu.console
sleep 6
mkdir -p out
xcrun simctl io "$id" screenshot out/YunDu-4.0-iPhone.png
xcrun simctl terminate "$id" com.rfjiuguan.yundu.console
