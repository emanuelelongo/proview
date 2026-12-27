#!/bin/bash
set -euo pipefail

input_dir=${1:?Expected the directory containing the macOS packages}
output_dir=${2:?Expected the output directory for notarized packages}
: "${RELEASE_TAG:?Missing RELEASE_TAG}"
: "${MACOS_CERTIFICATE_P12:?Missing MACOS_CERTIFICATE_P12 secret}"
: "${MACOS_CERTIFICATE_PASSWORD:?Missing MACOS_CERTIFICATE_PASSWORD secret}"
: "${APPLE_ACCOUNT:?Missing APPLE_ACCOUNT secret}"
: "${APPLE_TEAM_ID:?Missing APPLE_TEAM_ID secret}"
: "${APPLE_NOTARY_PASSWORD:?Missing APPLE_NOTARY_PASSWORD secret}"

umask 077
work_dir=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/proview-notarize.XXXXXX")
keychain="$work_dir/signing.keychain-db"
cleanup() {
  security delete-keychain "$keychain" 2>/dev/null || true
  rm -r -- "$work_dir"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

keychain_password=$(openssl rand -hex 32)
printf '%s' "$MACOS_CERTIFICATE_P12" | base64 -D > "$work_dir/signing.p12"
security create-keychain -p "$keychain_password" "$keychain"
security unlock-keychain -p "$keychain_password" "$keychain"
security import "$work_dir/signing.p12" -f pkcs12 -P "$MACOS_CERTIFICATE_PASSWORD" \
  -T /usr/bin/codesign -k "$keychain"
if ! security find-certificate -c 'Developer ID Certification Authority' "$keychain" >/dev/null 2>&1; then
  curl --fail --silent --show-error https://www.apple.com/certificateauthority/DeveloperIDG2CA.cer \
    -o "$work_dir/developer-id-g2.cer"
  security import "$work_dir/developer-id-g2.cer" -t cert -k "$keychain"
fi
security set-key-partition-list -S apple-tool:,apple: -s -k "$keychain_password" "$keychain" >/dev/null
identity=$(security find-identity -v -p codesigning "$keychain" |
  awk -v team="($APPLE_TEAM_ID)" '/Developer ID Application:/ && index($0, team) { print $2 }')
if [[ ! "$identity" =~ ^[0-9A-F]{40}$ ]]; then
  echo "Expected one valid Developer ID Application identity for the configured team." >&2
  exit 1
fi

for arch in arm64 amd64; do
  archive="Proview-$RELEASE_TAG-macos-$arch.zip"
  ditto -x -k "$input_dir/$archive" "$work_dir/apps/$arch"
  app="$work_dir/apps/$arch/Proview.app"
  codesign --force --options runtime --timestamp --keychain "$keychain" --sign "$identity" "$app"
  codesign --verify --deep --strict "$app"
done

# Keep the two same-named bundles in separate architecture folders for one submission.
ditto -c -k --sequesterRsrc "$work_dir/apps" "$work_dir/submission.zip"
notary_auth=(--apple-id "$APPLE_ACCOUNT" --team-id "$APPLE_TEAM_ID" --password "$APPLE_NOTARY_PASSWORD")
xcrun notarytool submit "$work_dir/submission.zip" "${notary_auth[@]}" \
  --wait --timeout 30m --output-format json > "$work_dir/status.json"
cat "$work_dir/status.json"
submission_id=$(plutil -extract id raw -o - "$work_dir/status.json")
xcrun notarytool log "$submission_id" "${notary_auth[@]}"
[[ $(plutil -extract status raw -o - "$work_dir/status.json") == Accepted ]]

mkdir -p "$output_dir"
for arch in arm64 amd64; do
  app="$work_dir/apps/$arch/Proview.app"
  xcrun stapler staple "$app"
  xcrun stapler validate "$app"
  syspolicy_check distribution "$app"
  ditto -c -k --sequesterRsrc --keepParent "$app" "$output_dir/Proview-$RELEASE_TAG-macos-$arch.zip"
done
