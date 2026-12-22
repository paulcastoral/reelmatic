#!/bin/zsh
# Builds "Reelmatic.app" in ~/Applications so videos can be opened with
# right-click → Open With → Reelmatic (and from Spotlight / the Dock).
set -e
HERE="${0:A:h}"
BUNDLE="$HOME/Applications/Reelmatic.app"
mkdir -p "$HOME/Applications"
chmod +x "$HERE"/*.sh "$HERE/Reelmatic.command" 2>/dev/null || true
TMP="$(mktemp -d)"

# 1. a small AppleScript app: it receives files from Finder's Open With and hands them to the picker
cat > "$TMP/Reelmatic.applescript" <<'AS'
on run
	launchPicker("")
end run
on open theItems
	set args to ""
	repeat with f in theItems
		set args to args & " " & quoted form of (POSIX path of f)
	end repeat
	launchPicker(args)
end open
on launchPicker(args)
	set sh to "@HERE@/open-picker.sh"
	do shell script "/bin/zsh " & quoted form of sh & args & " > /dev/null 2>&1 &"
end launchPicker
AS
# (the app remembers where this folder is — run install.sh again if you move it)
AS_HERE="${HERE//\\/\\\\}"; AS_HERE="${AS_HERE//\"/\\\"}"
AS_SRC="$(<"$TMP/Reelmatic.applescript")"
print -r -- "${AS_SRC//@HERE@/$AS_HERE}" > "$TMP/Reelmatic.applescript"
rm -rf "$BUNDLE"
osacompile -o "$BUNDLE" "$TMP/Reelmatic.applescript"

# 2. name, id, and the video types it offers to open (as an alternative, never the default)
PL="$BUNDLE/Contents/Info.plist"
plutil -replace CFBundleName -string "Reelmatic" "$PL"
plutil -replace CFBundleDisplayName -string "Reelmatic" "$PL"
plutil -replace CFBundleIdentifier -string "local.reelmatic" "$PL"
plutil -replace CFBundleShortVersionString -string "1.0" "$PL"
plutil -replace CFBundleDocumentTypes -json '[
  {"CFBundleTypeName":"Video","CFBundleTypeRole":"Viewer","LSHandlerRank":"Alternate",
   "LSItemContentTypes":["public.movie","public.video","public.mpeg-4","com.apple.quicktime-movie",
     "com.apple.m4v-video","public.avi","public.mpeg","public.mpeg-2-video","public.mpeg-2-transport-stream",
     "public.avchd-mpeg-2-transport-stream","org.matroska.mkv","org.webmproject.webm","com.microsoft.windows-media-wmv",
     "com.adobe.flash.video"]}]' "$PL"
plutil -replace UTImportedTypeDeclarations -json '[
  {"UTTypeIdentifier":"org.matroska.mkv","UTTypeDescription":"Matroska video","UTTypeConformsTo":["public.movie"],
   "UTTypeTagSpecification":{"public.filename-extension":["mkv"],"public.mime-type":["video/x-matroska"]}},
  {"UTTypeIdentifier":"org.webmproject.webm","UTTypeDescription":"WebM video","UTTypeConformsTo":["public.movie"],
   "UTTypeTagSpecification":{"public.filename-extension":["webm"],"public.mime-type":["video/webm"]}}]' "$PL"
plutil -remove CFBundleIconName "$PL" 2>/dev/null || true
plutil -replace CFBundleIconFile -string "applet" "$PL"

# 3. icon
if [[ -f "$HERE/icon.png" ]]; then
  SET="$TMP/AppIcon.iconset"; mkdir -p "$SET"
  for z in 16 32 128 256 512; do
    sips -z $z $z "$HERE/icon.png" --out "$SET/icon_${z}x${z}.png" >/dev/null
    sips -z $((z*2)) $((z*2)) "$HERE/icon.png" --out "$SET/icon_${z}x${z}@2x.png" >/dev/null
  done
  iconutil -c icns "$SET" -o "$BUNDLE/Contents/Resources/applet.icns"
  rm -f "$BUNDLE/Contents/Resources/Assets.car"
fi

# 4. re-sign (editing the bundle breaks the original signature) and tell Finder about it
xattr -cr "$BUNDLE" 2>/dev/null || true
codesign --force --deep --sign - "$BUNDLE" >/dev/null 2>&1
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$BUNDLE"
touch "$BUNDLE"

# (this app used to be called Video Picker: take the old copy away so Open With doesn't list both)
OLD="$HOME/Applications/Video Picker.app"
if [[ "$(plutil -extract CFBundleIdentifier raw "$OLD/Contents/Info.plist" 2>/dev/null)" == "local.videobits.picker" ]]; then
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -u "$OLD" 2>/dev/null || true
  rm -rf "$OLD"
fi

# 5. the old Quick Action is replaced by Open With
rm -rf "$HOME/Library/Services/Open in Video Picker.workflow"
/System/Library/CoreServices/pbs -flush 2>/dev/null || true
rm -rf "$TMP"

echo "✔ Reelmatic.app → ~/Applications"
echo "  Right-click a video → Open With → Reelmatic"
echo "  (or find it with Spotlight, or drag it to the Dock)"
command -v ffmpeg >/dev/null || echo "! ffmpeg isn't installed yet — run: brew install ffmpeg"
