#!/bin/bash
# 编译并安装到 /Applications（保持同一固定签名证书）
set -e
cd "$(dirname "$0")"
./build.sh
pkill -f MCodeRemoteHost 2>/dev/null || true
sleep 0.5
rm -rf /Applications/MCodeRemoteHost.app
cp -R build/MCodeRemoteHost.app /Applications/
xattr -cr /Applications/MCodeRemoteHost.app 2>/dev/null || true
if ! codesign --verify --strict /Applications/MCodeRemoteHost.app 2>/dev/null; then
  echo "[deploy] re-signing installed copy in place..."
  IDENTITY="$(security find-identity -v -p codesigning "$HOME/Library/Keychains/login.keychain-db" 2>/dev/null | grep -F '"MCode Remote Dev"' | head -1 | awk '{print $2}')"
  xattr -cr /Applications/MCodeRemoteHost.app 2>/dev/null || true
  rm -rf /Applications/MCodeRemoteHost.app/Contents/_CodeSignature
  codesign --force --sign "$IDENTITY" --identifier com.mcode.remotehost /Applications/MCodeRemoteHost.app
  codesign --verify --strict /Applications/MCodeRemoteHost.app
fi
echo "[deploy] designated requirement:"
codesign -dr - /Applications/MCodeRemoteHost.app 2>&1 | tail -1
open /Applications/MCodeRemoteHost.app
echo "[deploy] deployed and started"
