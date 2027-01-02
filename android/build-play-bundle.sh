#!/usr/bin/env bash
# Build locally or on a protected runner with the existing upload key. Never uploads.
set -euo pipefail
cd "$(dirname "$0")"
for name in API_BASE_URL VERSION_CODE VERSION_NAME SANGAM_KEYSTORE_PASSWORD SANGAM_KEY_PASSWORD UPLOAD_KEY_SHA1; do
    [[ -n "${!name:-}" ]] || { echo "Missing $name." >&2; exit 1; }
done
[[ "$VERSION_CODE" =~ ^[1-9][0-9]*$ ]] || { echo 'Use the next positive Play version code.' >&2; exit 1; }
[[ -s app/sangamitra-release.jks && -s app/google-services.json ]] || {
    echo 'Stage the upload keystore and Android Firebase file first.' >&2; exit 1;
}
./gradlew --no-daemon :app:bundleRelease -PVERSION_NAME="$VERSION_NAME" -PVERSION_CODE="$VERSION_CODE"
bundle=app/build/outputs/bundle/release/app-release.aab
[[ -s "$bundle" ]] || exit 1
jarsigner -verify "$bundle" >/dev/null
actual="$(keytool -J-Duser.language=en -printcert -jarfile "$bundle" | awk '/SHA1:/{print $2; exit}')"
normalize() { tr -d '[:space:]:' | tr '[:lower:]' '[:upper:]'; }
[[ -n "$actual" && "$(normalize <<< "$actual")" == "$(normalize <<< "$UPLOAD_KEY_SHA1")" ]] || {
    echo 'The signed bundle does not match the expected Play upload certificate.' >&2; exit 1;
}
printf 'Verified upload certificate for %s\n' "$bundle"
