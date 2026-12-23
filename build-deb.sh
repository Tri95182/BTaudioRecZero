#!/bin/sh
# Builds btaudiorec_<version>_<arch>.deb in this folder. Needs dpkg-deb
# (Debian, Ubuntu, WSL, or `brew install dpkg` on a Mac).
#
# Every file of the app goes in, sub-folders too; MAIN is the one the
# launcher runs.
set -eu
cd "$(dirname "$0")"
main=${MAIN:-app.py}
pkg=$(sed -n 's/^Package: //p' DEBIAN/control)
ver=$(sed -n 's/^Version: //p' DEBIAN/control)
arch=$(sed -n 's/^Architecture: //p' DEBIAN/control)
root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
chmod 0755 "$root"  # mktemp makes it 0700, and the deb's ./ would carry that

app=$root/usr/share/APPLaunch/apps/$pkg
install -d "$root/DEBIAN" \
  "$root/usr/share/APPLaunch/applications" \
  "$app" \
  "$root/usr/share/APPLaunch/bin" \
  "$root/usr/share/APPLaunch/share/images" "$root/usr/share/doc/$pkg"
install -m 0644 DEBIAN/control "$root/DEBIAN/control"
install -m 0644 "$pkg.desktop" "$root/usr/share/APPLaunch/applications/$pkg.desktop"
tar -cf - --exclude ./DEBIAN --exclude ./build-deb.sh --exclude ./README.md --exclude ./LICENSE \
  --exclude ./icon.png --exclude "./*.desktop" --exclude "./*.deb" \
  --exclude ./.git --exclude ./.claude --exclude ./docs --exclude ./tools --exclude ./.gitignore --exclude ./frames --exclude __pycache__ \
  --exclude ./.venv --exclude .DS_Store --exclude "./*.md" . | tar -xf - -C "$app"
# The top bar shows it.
echo "Version: $ver" > "$app/VERSION"
chmod 0644 "$app/VERSION"
install -m 0644 icon.png "$root/usr/share/APPLaunch/share/images/$pkg.png"
cat > "$root/usr/share/APPLaunch/bin/$pkg" <<SH
#!/bin/sh
exec python3 /usr/share/APPLaunch/apps/$pkg/$main "\$@"
SH
chmod 0755 "$root/usr/share/APPLaunch/bin/$pkg"
install -m 0644 LICENSE "$root/usr/share/doc/$pkg/copyright"

dpkg-deb -Zxz --root-owner-group --build "$root" "${pkg}_${ver}_${arch}.deb"
