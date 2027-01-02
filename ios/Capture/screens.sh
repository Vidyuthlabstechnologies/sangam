#!/bin/bash
# Simulator only. Work on disposable copies. Never sign in or send network requests.
set -euo pipefail
cd "$(dirname "$0")/.."
root=$PWD
work=$(mktemp -d)
cd "$work"
device=$(xcrun simctl list devices available -j | python3 -c 'import json,sys; print(next(d["udid"] for ds in json.load(sys.stdin)["devices"].values() for d in ds if d["name"].startswith("iPhone") and "SE" not in d["name"]))')
xcrun simctl boot "$device" || true
xcrun simctl bootstatus "$device" -b
cp "$root"/Sources/*.swift .
# Only replace the networking, auth and app entry point. Screen bodies are the app sources.
sed -i '' '/^import Firebase/d' *.swift
sed -i '' '/^struct DeskAPI {/,$d' DeskAPI.swift
sed -i '' '1,/^struct AccessView: View {/c\
import SwiftUI\
struct AccessView: View {
' SangamitraApp.swift
sed -i '' 's/TabView {/TabView(selection: .constant(captureTab)) {/;s/\.tabItem { Label("Agent"/.tag(0).tabItem { Label("Agent"/;s/\.tabItem { Label("Calls"/.tag(1).tabItem { Label("Calls"/;s/\.tabItem { Label("Campaigns"/.tag(2).tabItem { Label("Campaigns"/;s/\.tabItem { Label("Business"/.tag(3).tabItem { Label("Business"/;s/var callbacks = false/var callbacks = captureCallbacks/' OwnerTabs.swift
cp "$root"/Capture/Fixtures.swift .
mkdir Preview.app
cat >Preview.app/Info.plist <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>com.sangam.capture</string>
<key>CFBundleExecutable</key><string>Preview</string>
<key>CFBundleName</key><string>Sangamitra</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleVersion</key><string>1</string>
<key>CFBundleShortVersionString</key><string>1.0</string>
<key>LSRequiresIPhoneOS</key><true/>
<key>UILaunchScreen</key><dict/>
<key>MinimumOSVersion</key><string>16.0</string>
</dict></plist>
PLIST
xcrun --sdk iphonesimulator swiftc -swift-version 5 -target "$(uname -m)-apple-ios16.0-simulator" -sdk "$(xcrun --sdk iphonesimulator --show-sdk-path)" *.swift -o Preview.app/Preview
xcrun simctl install "$device" Preview.app
mkdir -p "$root/captures"
for screen in login setup agent calls callbacks campaigns business verify; do
  xcrun simctl launch --terminate-running-process "$device" com.sangam.capture "$screen"
  sleep 3
  xcrun simctl io "$device" screenshot "$root/captures/$screen.png"
done
