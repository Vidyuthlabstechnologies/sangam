#!/usr/bin/env bash
# Build a simulator app without a certificate or an upload.
set -euo pipefail
cd "$(dirname "$0")"
for tool in xcodebuild xcodegen; do
    command -v "$tool" >/dev/null || { echo "Install $tool on macOS first." >&2; exit 1; }
done
if [[ ${1:-} == --staging ]]; then
    [[ ${API_BASE_URL:-} == https://* && "$API_BASE_URL" != *".invalid"* ]] || {
        echo 'Set API_BASE_URL to the staging HTTPS address.' >&2; exit 1;
    }
    [[ -s GoogleService-Info.plist ]] || { echo 'Missing iOS Firebase configuration.' >&2; exit 1; }
    /usr/bin/plutil -lint GoogleService-Info.plist
    [[ "$(/usr/libexec/PlistBuddy -c 'Print BUNDLE_ID' GoogleService-Info.plist)" == 'com.mldynamic.sangamitra' ]] || {
        echo 'Firebase bundle ID differs from the app.' >&2; exit 1;
    }
fi
mkdir -p Generated
spec=project.yml
if [[ ! -f GoogleService-Info.plist ]]; then
    # Xcode fails on a listed resource that is absent, so leave it out.
    spec=.project-without-firebase-config.yml
    trap 'rm -f "$PWD/$spec"' EXIT
    sed '/- path: GoogleService-Info.plist/,/buildPhase: resources/d' project.yml >"$spec"
fi
xcodegen generate --spec "$spec"
xcodebuild -project Sangamitra.xcodeproj -scheme Sangamitra -configuration Debug \
    -destination 'generic/platform=iOS Simulator' -derivedDataPath DerivedData \
    "API_BASE_URL=${API_BASE_URL:-https://api.unconfigured.invalid}" CODE_SIGNING_ALLOWED=NO build
