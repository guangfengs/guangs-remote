#!/bin/bash
# 编译 Mac 被控端为 .app（使用固定自签名证书签名：重编译后 TCC 授权不会失效）
# 注意：工作目录（~/Documents）可能被 iCloud 文件同步服务重新附加 com.apple.FinderInfo 等扩展属性，
# 导致 codesign 报 "detritus not allowed"，所以先在 /tmp 里完成编译和签名，再拷回 build/。
set -e
cd "$(dirname "$0")"
OUT="build/MCodeRemoteHost.app"
WORK="$(mktemp -d /tmp/mcr_host_build.XXXXXX)"
trap 'rm -rf "$WORK"' EXIT
APP="$WORK/MCodeRemoteHost.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp Info.plist "$APP/Contents/Info.plist"
if [ -f "../assets/AppIcon.icns" ]; then cp "../assets/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"; fi
if [ -f "../assets/tray_mac.png" ]; then cp "../assets/tray_mac.png" "$APP/Contents/Resources/tray_mac.png"; fi
if [ -f "../assets/tray_mac@2x.png" ]; then cp "../assets/tray_mac@2x.png" "$APP/Contents/Resources/tray_mac@2x.png"; fi
echo "[build] compiling Swift sources..."
swiftc -O -swift-version 5 Sources/*.swift -o "$APP/Contents/MacOS/MCodeRemoteHost" 2>build/compile.log || { cat build/compile.log; exit 1; }

KEYCHAIN="$HOME/Library/Keychains/login.keychain-db"
find_identity() {
  security find-identity -v -p codesigning "$KEYCHAIN" 2>/dev/null | grep -F '"MCode Remote Dev"' | head -1 | awk '{print $2}'
}
IDENTITY="$(find_identity)"
if [ -z "$IDENTITY" ] && [ -f signing/mcr.p12 ]; then
  echo "[build] importing fixed signing identity..."
  # 密码不入库：优先环境变量 MCR_P12_PASS，其次本地被忽略的 signing/p12.pass，最后交互输入
  P12_PASS="${MCR_P12_PASS:-}"
  if [ -z "$P12_PASS" ] && [ -f signing/p12.pass ]; then P12_PASS="$(cat signing/p12.pass)"; fi
  if [ -z "$P12_PASS" ] && [ -t 0 ]; then read -r -s -p "signing/mcr.p12 密码: " P12_PASS; echo; fi
  if [ -n "$P12_PASS" ]; then
    security import signing/mcr.p12 -k "$KEYCHAIN" -P "$P12_PASS" -T /usr/bin/codesign -A >/dev/null 2>&1 || true
    unset P12_PASS
    security add-trusted-cert -r trustRoot -k "$KEYCHAIN" signing/mcr-cert.pem >/dev/null 2>&1 || true
    IDENTITY="$(find_identity)"
  else
    echo "[build] WARNING: 未提供 signing/mcr.p12 密码（MCR_P12_PASS / signing/p12.pass），跳过固定签名导入"
  fi
fi
sign_app() {
  local target="$1"
  local sign_id="$2"
  local i
  for i in 1 2 3; do
    xattr -cr "$target" 2>/dev/null || true
    rm -rf "$target/Contents/_CodeSignature"
    if [ -n "$sign_id" ]; then
      codesign --force --sign "$sign_id" --identifier com.mcode.remotehost "$target" && return 0
    else
      codesign --force --sign - "$target" && return 0
    fi
    sleep 0.3
  done
  return 1
}
if [ -n "$IDENTITY" ]; then
  echo "[build] signing with fixed identity MCode Remote Dev ($IDENTITY)..."
  sign_app "$APP" "$IDENTITY"
else
  echo "[build] WARNING: 固定签名证书未找到，回退 ad-hoc（重编译后需重新授权一次）"
  sign_app "$APP" ""
fi
codesign --verify --strict "$APP"
mkdir -p build
rm -rf "$OUT"
cp -R "$APP" "$OUT"
xattr -cr "$OUT" 2>/dev/null || true
# 工作目录在 ~/Documents 下可能被 iCloud 立刻重新附加扩展属性，验证失败不代表签名坏了（/tmp 里已验证过）。
if ! codesign --verify --strict "$OUT" 2>/dev/null; then
  echo "[build] note: workspace copy got re-attached extended attributes (iCloud); signature was verified in /tmp"
fi
echo "[build] done: $PWD/$OUT"
