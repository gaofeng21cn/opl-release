#!/bin/zsh
set -euo pipefail

DMG_PATH=""
CHECKSUM_PATH=""
APPCAST_PATH=""
APP_NAME=""
EXPECTED_TEAM_ID=""
EXPECTED_BUNDLE_ID=""
EXPECTED_DISPLAY_NAME=""
EXPECTED_VERSION=""
EXPECTED_FEED_URL=""
EXPECTED_REPO=""
VERIFY_BINARIES=""
REQUIRE_APPCAST=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dmg)
      DMG_PATH="$2"
      shift 2
      ;;
    --checksum)
      CHECKSUM_PATH="$2"
      shift 2
      ;;
    --appcast)
      APPCAST_PATH="$2"
      shift 2
      ;;
    --app-name)
      APP_NAME="$2"
      shift 2
      ;;
    --expected-team-id)
      EXPECTED_TEAM_ID="$2"
      shift 2
      ;;
    --bundle-id)
      EXPECTED_BUNDLE_ID="$2"
      shift 2
      ;;
    --display-name)
      EXPECTED_DISPLAY_NAME="$2"
      shift 2
      ;;
    --expected-version)
      EXPECTED_VERSION="$2"
      shift 2
      ;;
    --expected-feed-url)
      EXPECTED_FEED_URL="$2"
      shift 2
      ;;
    --expected-repo)
      EXPECTED_REPO="$2"
      shift 2
      ;;
    --verify-binaries)
      VERIFY_BINARIES="$2"
      shift 2
      ;;
    --require-appcast)
      REQUIRE_APPCAST=1
      shift
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

if [[ -z "$DMG_PATH" || -z "$APP_NAME" || -z "$EXPECTED_TEAM_ID" || -z "$EXPECTED_BUNDLE_ID" || -z "$EXPECTED_FEED_URL" ]]; then
  echo "--dmg, --app-name, --expected-team-id, --bundle-id, and --expected-feed-url are required." >&2
  exit 1
fi
if [[ -z "$CHECKSUM_PATH" ]]; then
  CHECKSUM_PATH="$DMG_PATH.sha256"
fi
if [[ -z "$APPCAST_PATH" ]]; then
  APPCAST_PATH="${DMG_PATH:h}/appcast.xml"
fi

MOUNT_POINT="$(mktemp -d "${TMPDIR:-/tmp}/opl-macos-verify.XXXXXX")"
ATTACHED=0
cleanup() {
  if [[ "$ATTACHED" == "1" ]]; then
    hdiutil detach "$MOUNT_POINT" -quiet >/dev/null 2>&1 || true
  fi
  rm -rf "$MOUNT_POINT"
}
trap cleanup EXIT INT TERM

if [[ ! -f "$DMG_PATH" || ! -f "$CHECKSUM_PATH" ]]; then
  echo "Release DMG or checksum is missing." >&2
  exit 1
fi

(
  cd "${DMG_PATH:h}"
  shasum -a 256 -c "${CHECKSUM_PATH:t}"
)
hdiutil verify "$DMG_PATH"
codesign --verify --verbose=2 "$DMG_PATH"
xcrun stapler validate "$DMG_PATH"
spctl --assess --type open --context context:primary-signature --verbose=4 "$DMG_PATH"

hdiutil attach "$DMG_PATH" -readonly -nobrowse -mountpoint "$MOUNT_POINT" -quiet
ATTACHED=1
APP_PATH="$MOUNT_POINT/$APP_NAME"
if [[ ! -d "$APP_PATH" ]]; then
  echo "$APP_NAME is missing from the DMG." >&2
  exit 1
fi

codesign --verify --deep --strict --verbose=2 "$APP_PATH"
xcrun stapler validate "$APP_PATH"
SIGNATURE_DETAILS="$(codesign -dv --verbose=4 "$APP_PATH" 2>&1)"
ACTUAL_TEAM_ID="$(sed -n 's/^TeamIdentifier=//p' <<<"$SIGNATURE_DETAILS")"
ACTUAL_BUNDLE_ID="$(sed -n 's/^Identifier=//p' <<<"$SIGNATURE_DETAILS")"
ACTUAL_VERSION="$(plutil -extract CFBundleShortVersionString raw "$APP_PATH/Contents/Info.plist")"
ACTUAL_BUILD="$(plutil -extract CFBundleVersion raw "$APP_PATH/Contents/Info.plist")"
DISPLAY_NAME="$(plutil -extract CFBundleDisplayName raw "$APP_PATH/Contents/Info.plist")"
ACTUAL_FEED_URL="$(plutil -extract SUFeedURL raw "$APP_PATH/Contents/Info.plist")"
ACTUAL_PUBLIC_ED_KEY="$(plutil -extract SUPublicEDKey raw "$APP_PATH/Contents/Info.plist")"
ACTUAL_AUTO_CHECKS="$(plutil -extract SUEnableAutomaticChecks raw "$APP_PATH/Contents/Info.plist")"
ACTUAL_MIXED_L10N="$(plutil -extract CFBundleAllowMixedLocalizations raw "$APP_PATH/Contents/Info.plist" 2>/dev/null || true)"
SPARKLE_FRAMEWORK="$APP_PATH/Contents/Frameworks/Sparkle.framework"
SPARKLE_BIN="$SPARKLE_FRAMEWORK/Versions/B/Sparkle"

if [[ "$ACTUAL_TEAM_ID" != "$EXPECTED_TEAM_ID" ]]; then
  echo "Expected Team ID $EXPECTED_TEAM_ID, got ${ACTUAL_TEAM_ID:-none}." >&2
  exit 1
fi
if [[ "$ACTUAL_BUNDLE_ID" != "$EXPECTED_BUNDLE_ID" ]]; then
  echo "Expected bundle ID $EXPECTED_BUNDLE_ID, got ${ACTUAL_BUNDLE_ID:-none}." >&2
  exit 1
fi
if [[ -n "$EXPECTED_VERSION" && "$ACTUAL_VERSION" != "$EXPECTED_VERSION" ]]; then
  echo "Expected version $EXPECTED_VERSION, got $ACTUAL_VERSION." >&2
  exit 1
fi
if [[ -n "$EXPECTED_DISPLAY_NAME" && "$DISPLAY_NAME" != "$EXPECTED_DISPLAY_NAME" ]]; then
  echo "Expected display name $EXPECTED_DISPLAY_NAME, got $DISPLAY_NAME." >&2
  exit 1
fi
if [[ "$ACTUAL_FEED_URL" != "$EXPECTED_FEED_URL" ]]; then
  echo "Expected SUFeedURL $EXPECTED_FEED_URL, got ${ACTUAL_FEED_URL:-none}." >&2
  exit 1
fi
if [[ -z "$ACTUAL_PUBLIC_ED_KEY" ]]; then
  echo "SUPublicEDKey is missing from Info.plist." >&2
  exit 1
fi
if [[ "$ACTUAL_AUTO_CHECKS" != "true" ]]; then
  echo "Expected SUEnableAutomaticChecks=true, got ${ACTUAL_AUTO_CHECKS:-none}." >&2
  exit 1
fi
if [[ "$ACTUAL_MIXED_L10N" != "true" ]]; then
  echo "Expected CFBundleAllowMixedLocalizations=true, got ${ACTUAL_MIXED_L10N:-none}." >&2
  exit 1
fi
python3 - "$APP_PATH/Contents/Info.plist" <<'PY'
import plistlib
from pathlib import Path
import sys

info = plistlib.loads(Path(sys.argv[1]).read_bytes())
region = info.get("CFBundleDevelopmentRegion")
if not isinstance(region, str) or not region.strip():
    raise SystemExit("CFBundleDevelopmentRegion is missing or empty in Info.plist.")
localizations = info.get("CFBundleLocalizations")
if not isinstance(localizations, list) or not {"zh-Hans", "zh_CN", "en"}.issubset(localizations):
    raise SystemExit("CFBundleLocalizations must include zh-Hans, zh_CN, and en.")
PY
if [[ ! -d "$SPARKLE_FRAMEWORK" || ! -f "$SPARKLE_BIN" ]]; then
  echo "Sparkle.framework is missing from the app bundle." >&2
  exit 1
fi

for SPARKLE_COMPONENT in \
  "$SPARKLE_FRAMEWORK/Versions/B/XPCServices/Installer.xpc" \
  "$SPARKLE_FRAMEWORK/Versions/B/XPCServices/Downloader.xpc" \
  "$SPARKLE_FRAMEWORK/Versions/B/Autoupdate" \
  "$SPARKLE_FRAMEWORK/Versions/B/Updater.app" \
  "$SPARKLE_FRAMEWORK"
do
  codesign --verify --strict --verbose=2 "$SPARKLE_COMPONENT"
done

grep -q '^Authority=Developer ID Application:' <<<"$SIGNATURE_DETAILS"
grep -q 'flags=.*runtime' <<<"$SIGNATURE_DETAILS"
grep -q '^Timestamp=' <<<"$SIGNATURE_DETAILS"
spctl --assess --type execute --verbose=4 "$APP_PATH"

verify_universal_binary() {
  local bin_path="$1"
  if [[ ! -f "$bin_path" ]]; then
    echo "Expected binary missing from app bundle: $bin_path" >&2
    exit 1
  fi
  /usr/bin/lipo "$bin_path" -verify_arch arm64
  /usr/bin/lipo "$bin_path" -verify_arch x86_64
}

verify_universal_binary "$SPARKLE_BIN"
if [[ -n "$VERIFY_BINARIES" ]]; then
  IFS=',' read -rA REL_BINS <<<"$VERIFY_BINARIES"
  for REL_BIN in "${REL_BINS[@]}"; do
    [[ -z "$REL_BIN" ]] && continue
    verify_universal_binary "$APP_PATH/$REL_BIN"
  done
fi

if [[ "$REQUIRE_APPCAST" == "1" || -f "$APPCAST_PATH" ]]; then
  if [[ ! -f "$APPCAST_PATH" ]]; then
    echo "Release appcast is missing: $APPCAST_PATH" >&2
    exit 1
  fi
  DMG_LENGTH="$(stat -f%z "$DMG_PATH")"
  python3 - "$APPCAST_PATH" "$ACTUAL_VERSION" "$ACTUAL_BUILD" "$DMG_LENGTH" "${DMG_PATH:t}" "$EXPECTED_REPO" "$EXPECTED_FEED_URL" <<'PY'
import re
import sys
import xml.etree.ElementTree as ET

appcast_path, version, build, dmg_length, dmg_name, expected_repo, expected_feed_url = sys.argv[1:8]
sparkle_ns = "http://www.andymatuschak.org/xml-namespaces/sparkle"
ns = {"sparkle": sparkle_ns}

root = ET.parse(appcast_path).getroot()
items = root.findall("./channel/item")
if len(items) != 1:
    raise SystemExit(f"Expected 1 appcast item, got {len(items)}")

item = items[0]
if item.findtext("sparkle:shortVersionString", namespaces=ns) != version:
    raise SystemExit("appcast shortVersionString does not match app bundle")
if item.findtext("sparkle:version", namespaces=ns) != build:
    raise SystemExit("appcast version does not match CFBundleVersion")
if item.findtext("sparkle:hardwareRequirements", namespaces=ns):
    raise SystemExit("Universal release appcast must not set hardwareRequirements")

enclosure = item.find("enclosure")
if enclosure is None:
    raise SystemExit("appcast item is missing enclosure")
url = enclosure.attrib.get("url", "")
repo_pin = expected_repo.strip()
if not repo_pin:
    m_feed = re.match(r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/", expected_feed_url.strip())
    if m_feed:
        repo_pin = m_feed.group(1)
if repo_pin:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo_pin):
        raise SystemExit(f"Invalid expected GitHub repository: {repo_pin!r}")
    expected_url = f"https://github.com/{repo_pin}/releases/download/v{version}/{dmg_name}"
    if url != expected_url:
        raise SystemExit(f"Appcast enclosure URL mismatch: expected {expected_url}, got {url}")
else:
    pattern = rf"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/releases/download/v{re.escape(version)}/{re.escape(dmg_name)}$"
    if not re.fullmatch(pattern, url):
        raise SystemExit(f"Unexpected appcast enclosure URL: {url}")
if enclosure.attrib.get("length") != dmg_length:
    raise SystemExit("appcast enclosure length does not match DMG size")
if not enclosure.attrib.get(f"{{{sparkle_ns}}}edSignature"):
    raise SystemExit("appcast enclosure is missing sparkle:edSignature")
PY
fi

echo "Verified notarized $APP_NAME $ACTUAL_VERSION (build $ACTUAL_BUILD) with Sparkle for Team $ACTUAL_TEAM_ID."
