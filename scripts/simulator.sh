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
bundle=com.rfjiuguan.yundu.console
launch() { xcrun simctl launch "$id" "$bundle" | awk '{print $NF}'; }
pid=$(launch)
[[ "$pid" =~ ^[0-9]+$ ]]
sleep 6
for attempt in 1 2 3; do
    xcrun simctl launch "$id" com.apple.Preferences
    sleep 2
    test "$(launch)" = "$pid"
    sleep 2
    echo "Foreground cycle $attempt completed with PID $pid"
done
mkdir -p out
xcrun simctl io "$id" screenshot out/YunDu-4.1-iPhone.png
xcrun simctl terminate "$id" com.rfjiuguan.yundu.console
data=$(xcrun simctl get_app_container "$id" "$bundle" data)
marker="$data/Library/Caches/navigation-check"
rm -f "$marker"
xcrun simctl launch "$id" "$bundle" --check-empty-navigation
for attempt in $(seq 1 40); do
  if [[ -f "$marker" ]]; then break; fi
  sleep 1
done
grep -qx passed "$marker"
echo '15 tab changes plus server editor open and close passed'
xcrun simctl terminate "$id" "$bundle"
