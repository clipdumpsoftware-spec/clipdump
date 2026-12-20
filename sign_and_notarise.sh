#!/bin/bash
# Signs clipdump.app with your Apple Developer ID, puts it in a signed .dmg, sends the .dmg to Apple
# for notarisation, and "staples" Apple's approval to it. The result opens with a normal
# double-click on any Mac (macOS 12+, Apple silicon), with no "Apple could not verify…" warning.
#
# ONE-TIME SET-UP (you do these, not the script):
#   1. Join the Apple Developer Program and, in Xcode › Settings › Accounts › Manage Certificates,
#      create a "Developer ID Application" certificate. It lands in your login keychain.
#   2. Make an app-specific password at https://account.apple.com (Sign-In and Security).
#   3. Save your notarisation login in the keychain, so this script never sees the password:
#        xcrun notarytool store-credentials clipdump-notary --apple-id you@example.com --team-id ABCDE12345
#      (it asks for the app-specific password).
#
# EVERY RELEASE:
#   bash build_mac.sh
#   bash sign_and_notarise.sh
#
# Options (as environment variables in front of the command):
#   DEVELOPER_ID="Developer ID Application: Your Name (ABCDE12345)"   which certificate to use
#                    (only needed if you have more than one; otherwise it's found automatically)
#   NOTARY_PROFILE=clipdump-notary   the name you used with store-credentials
#
# TRY IT WITHOUT A CERTIFICATE:
#   bash sign_and_notarise.sh --test
#   Signs everything "ad hoc" with the same hardened-runtime settings, skips Apple, and runs the
#   app's self-check. That proves the app still works once hardened, before you pay for anything.

set -euo pipefail
cd "$(dirname "$0")"
NAME=$(sed -n 's/^APP_NAME = "\(.*\)"$/\1/p' clipsort/__init__.py)  # the app's name, typed once, in clipsort/__init__.py

APP="dist/$NAME.app"
DMG="dist/$NAME.dmg"
ENTITLEMENTS="entitlements.plist"
NOTARY_PROFILE="${NOTARY_PROFILE:-$NAME-notary}"
TEST_MODE=0
[ "${1:-}" = "--test" ] && TEST_MODE=1

step() { printf '\n\033[1m%s\033[0m\n' "$*"; }
fail() { printf '\n\033[31mStopped: %s\033[0m\n' "$*" >&2; exit 1; }

[ -d "$APP" ] || fail "$APP doesn't exist yet. Run: bash build_mac.sh"

# ---------------------------------------------------------------- 1. which certificate?
if [ $TEST_MODE = 1 ]; then
  IDENTITY="-"   # "-" means ad hoc: signed, but not by anyone Apple knows
  step "Test mode: signing ad hoc (no Developer ID, nothing sent to Apple)"
  # The hardened runtime only lets an app load libraries signed by the same team. Ad hoc
  # signatures have no team at all, so test mode has to switch that one check off. With a real
  # Developer ID everything shares your team, and this exception is not used.
  mkdir -p build
  cp "$ENTITLEMENTS" build/entitlements-test.plist
  /usr/libexec/PlistBuddy -c "Add :com.apple.security.cs.disable-library-validation bool true" build/entitlements-test.plist
  ENTITLEMENTS="build/entitlements-test.plist"
else
  IDENTITY="${DEVELOPER_ID:-}"
  if [ -z "$IDENTITY" ]; then
    FOUND=$(security find-identity -v -p codesigning | grep "Developer ID Application" | sed -E 's/.*"(.*)"/\1/' || true)
    COUNT=$(printf '%s' "$FOUND" | grep -c . || true)
    [ "$COUNT" = 0 ] && fail "No \"Developer ID Application\" certificate in your keychain. See the set-up notes at the top of this file, or try: bash sign_and_notarise.sh --test"
    [ "$COUNT" -gt 1 ] && fail "You have $COUNT Developer ID certificates. Pick one: DEVELOPER_ID=\"…\" bash sign_and_notarise.sh
$FOUND"
    IDENTITY="$FOUND"
  fi
  step "Signing with: $IDENTITY"
fi

# Every signature gets: hardened runtime (required for notarisation) and, for real certificates,
# a secure timestamp from Apple (also required) so the signature stays valid after the
# certificate expires.
SIGN=(codesign --force --options runtime --sign "$IDENTITY")
[ $TEST_MODE = 0 ] && SIGN+=(--timestamp)

# ---------------------------------------------------------------- 2. sign every piece of machine code, inside out
# A Mac app must be signed from the inside out: first every program and library tucked inside it
# (ffmpeg, libmediainfo, Python itself, the .so modules), then the app as a whole. Apple rejects
# notarisation if even one is missed, so we find them all by asking `file` which ones are Mach-O
# (Apple's format for machine code) rather than keeping a list by hand.
MAIN_EXE="$APP/Contents/MacOS/$NAME"
step "Signing the programs and libraries inside $NAME.app"
COUNT=0
while IFS= read -r -d '' f; do
  [ "$f" = "$MAIN_EXE" ] && continue          # the app's own launcher is signed last, with the app
  if file -b "$f" | grep -q "Mach-O"; then
    "${SIGN[@]}" "$f" 2>&1 | grep -v "replacing existing signature" || true
    echo "  signed  ${f#"$APP/Contents/"}"
    COUNT=$((COUNT + 1))
  fi
done < <(find "$APP/Contents" -type f -print0)   # -type f skips PyInstaller's symlinks, so nothing is signed twice
echo "  $COUNT files signed"

# Any .framework folders are signed as a unit after their contents (PyInstaller usually has none).
while IFS= read -r -d '' fw; do
  "${SIGN[@]}" "$fw" 2>&1 | grep -v "replacing existing signature" || true
  echo "  signed  ${fw#"$APP/Contents/"}"
done < <(find "$APP/Contents" -name "*.framework" -type d -print0)

step "Signing $NAME.app (with entitlements.plist)"
"${SIGN[@]}" --entitlements "$ENTITLEMENTS" "$APP" 2>&1 | grep -v "replacing existing signature" || true

step "Checking the signature"
codesign --verify --deep --strict "$APP" && echo "  signature is valid"

# ---------------------------------------------------------------- 3. does it still work once hardened?
# The hardened runtime blocks some things Python does. The self-check runs ffmpeg, MediaInfo,
# ExifTool and the speech detector from inside the signed app, so a problem shows up here,
# not on someone else's Mac.
step "Running $NAME's self-check inside the signed app"
"$MAIN_EXE" --check || fail "The signed app failed its self-check (see above)."

# ---------------------------------------------------------------- 4. the .dmg
step "Making $DMG"
rm -rf build/dmg "$DMG"
mkdir -p build/dmg
ditto "$APP" build/dmg/$NAME.app            # ditto keeps signatures and extended attributes intact
ln -s /Applications build/dmg/Applications
hdiutil create -volname $NAME -srcfolder build/dmg -ov -format UDZO "$DMG" >/dev/null
codesign --force --sign "$IDENTITY" $([ $TEST_MODE = 0 ] && echo --timestamp) "$DMG"

if [ $TEST_MODE = 1 ]; then
  step "Test signing finished. Everything is signed ad hoc and the self-check passed."
  echo "Not sent to Apple. Gatekeeper will still warn on other Macs until you sign with a Developer ID."
  exit 0
fi

# ---------------------------------------------------------------- 5. notarise
# Uploads the .dmg to Apple's automatic malware check and waits for the answer (usually a few minutes).
step "Sending $DMG to Apple for notarisation (this usually takes a few minutes)"
RESULT=$(xcrun notarytool submit "$DMG" --keychain-profile "$NOTARY_PROFILE" --wait --output-format json) \
  || fail "notarytool couldn't submit. Check the keychain profile \"$NOTARY_PROFILE\" exists (see set-up step 3)."
STATUS=$(printf '%s' "$RESULT" | plutil -extract status raw -o - - 2>/dev/null || echo "unknown")
SUBMISSION=$(printf '%s' "$RESULT" | plutil -extract id raw -o - - 2>/dev/null || echo "")
echo "  Apple says: $STATUS"
if [ "$STATUS" != "Accepted" ]; then
  # Apple's log lists every file it didn't like and why (usually a missing signature or timestamp).
  [ -n "$SUBMISSION" ] && xcrun notarytool log "$SUBMISSION" --keychain-profile "$NOTARY_PROFILE"
  fail "Notarisation wasn't accepted. Apple's reasons are listed above."
fi

# ---------------------------------------------------------------- 6. staple
# Attaches Apple's approval to the .dmg itself, so it opens without an internet connection too.
step "Stapling Apple's approval to $DMG"
xcrun stapler staple "$DMG"
xcrun stapler validate "$DMG"

step "Final Gatekeeper check (what another person's Mac will do)"
spctl --assess --type open --context context:primary-signature --verbose=2 "$DMG"

step "Done: $DMG is signed, notarised and stapled, ready to share."
