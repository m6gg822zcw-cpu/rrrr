#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3 scripts/prepare.py
xcodegen generate
id=$(xcrun simctl list devices available -j | python3 -c '
import json,re,sys
d=json.load(sys.stdin)["devices"]
def rank(runtime):
    numbers=tuple(map(int,re.findall(r"\d+",runtime.rsplit(".",1)[-1])))
    return (numbers[:1]==(18,),numbers)
runtimes=sorted(d,key=rank,reverse=True)
print(next(v["udid"] for k in runtimes if "iOS" in k
           for v in d[k] if v["name"].startswith("iPhone") and "Max" not in v["name"]))')
xcrun simctl list devices available | grep -E -e "^-- iOS" -e "$id" || true
# Let the simulator boot while SwiftPM is resolving dependencies. The
# bootstatus call below still waits for a complete, successful startup.
xcrun simctl boot "$id" || echo 'Checking whether this simulator is already running'
xcodebuild -project YunDu.xcodeproj -scheme YunDu -configuration Release -destination "platform=iOS Simulator,id=$id" -derivedDataPath "$PWD/.build/Sim" COMPILER_INDEX_STORE_ENABLE=NO ONLY_ACTIVE_ARCH=YES 'SWIFT_ACTIVE_COMPILATION_CONDITIONS=$(inherited) YUNDU_NAVIGATION_TEST' build >.build/sim.log 2>&1 || {
  tail -60 .build/sim.log | cut -c1-350
  exit 1
}
app=.build/Sim/Build/Products/Release-iphonesimulator/YunDu.app
python3 - "$app" <<'CHECK'
from pathlib import Path
import sys
images=[p.read_bytes() for p in Path(sys.argv[1]).glob("YunDu*") if p.is_file()]
for marker in (b"YUNDU_RUN_NAVIGATION_CHECK", b"YUNDU_GRANT_CHECK", b"YUNDU_MANUAL_TAP"):
    assert any(marker in image for image in images), "Simulator check missing: "+marker.decode()
CHECK
xcrun simctl bootstatus "$id" -b
xcrun simctl install "$id" "$app"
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
xcrun simctl io "$id" screenshot out/YunDu-4.4.0-iPhone.png
xcrun simctl terminate "$id" com.rfjiuguan.yundu.console
data=$(xcrun simctl get_app_container "$id" "$bundle" data)
marker="$data/Documents/navigation-check"
rm -f "$marker"
pid=$(SIMCTL_CHILD_YUNDU_RUN_NAVIGATION_CHECK=1 xcrun simctl launch "$id" "$bundle" | awk '{print $NF}')
[[ "$pid" =~ ^[0-9]+$ ]]
echo "Navigation PID $pid"
for attempt in $(seq 1 85); do
  result=$(cat "$marker" 2>/dev/null || true)
  if [[ "$result" == passed ]]; then break; fi
  if [[ "$result" == *failed* ]]; then break; fi
  if (( attempt % 10 == 0 )); then echo "Navigation progress: $result"; fi
  sleep 1
done
if [[ "$result" != passed ]]; then
  xcrun simctl io "$id" screenshot out/NavigationFailure.png || true
  echo "Navigation not complete: $result"
  exit 1
fi
test "$(launch)" = "$pid"
echo 'Grant countdown, reset, token ID and 15 tab changes plus server editor open and close passed'
xcrun simctl terminate "$id" "$bundle"

# A separate process must report success after returning from risk confirmation.
# Never reuse the navigation check's marker or accept a crash followed by relaunch.
marker="$data/Documents/grant-check"
rm -f "$data/Documents/biometry-negative" "$data/Documents/long-prompt"
rm -f "$marker"
pid=$(SIMCTL_CHILD_YUNDU_GRANT_CHECK=1 xcrun simctl launch "$id" "$bundle" | awk '{print $NF}')
[[ "$pid" =~ ^[0-9]+$ ]]
echo "Grant confirmation PID $pid"
for attempt in $(seq 1 125); do
  result=$(cat "$marker" 2>/dev/null || true)
  if [[ "$result" == passed ]]; then break; fi
  if [[ "$result" == *failed* ]]; then break; fi
  if (( attempt % 10 == 0 )); then echo "Grant confirmation progress: $result"; fi
  sleep 1
done
if [[ "$result" != passed ]]; then
  xcrun simctl io "$id" screenshot out/GrantFailure.png || true
  cat "$data/Documents/biometry-negative" || true
  echo "Grant confirmation not complete: $result"
  exit 1
fi
sleep 2
test "$(launch)" = "$pid"
python3 - "$data/Documents/biometry-negative" <<'CALLBACK'
from pathlib import Path
import re,sys
result = Path(sys.argv[1]).read_text()
if not re.fullmatch(r"Biometry callback rejected -[1-9][0-9]*\n?", result):
    sys.exit("No verified rejection from the biometric callback")
print(result.rstrip())
CALLBACK
echo "Grant confirmation completed with the original process still running"
grep -Fx 'Long prompt 64000 OK' "$data/Documents/long-prompt"
xcrun simctl terminate "$id" "$bundle"

# Drive the visible confirmation buttons. Only the account, transport and
# authentication outcomes are simulated for this test.
rm -f "$marker"
echo "Starting XCUITest on the running simulator"
xcodebuild -project YunDu.xcodeproj -scheme YunDu -configuration Release \
    -destination "platform=iOS Simulator,id=$id" -derivedDataPath "$PWD/.build/Sim" \
    -destination-timeout 120 -parallel-testing-enabled NO -only-testing:YunDuGrantUITests/GrantConsentTests/testConsentAndRetry \
    COMPILER_INDEX_STORE_ENABLE=NO ONLY_ACTIVE_ARCH=YES \
    'SWIFT_ACTIVE_COMPILATION_CONDITIONS=$(inherited) YUNDU_NAVIGATION_TEST' \
    test >.build/grant-ui.log 2>&1 || {
    xcrun simctl io "$id" screenshot out/GrantTapFailure.png || true
    echo "Last grant marker:"
    cat "$marker" || true
    tail -90 .build/grant-ui.log | cut -c1-350
    exit 1
}
grep -E 'Test Case .*testConsentAndRetry.*passed|Executed 1 test, with 0 failures' .build/grant-ui.log || {
    tail -50 .build/grant-ui.log | cut -c1-350
    exit 1
}
echo 'XCUITest verified no system navigation bar, tapped both confirmations and saw the final in-app marker'
