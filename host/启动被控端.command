#!/bin/bash
# 启动 Mac 被控端（首次会先编译）
cd "$(dirname "$0")"
APP="build/MCodeRemoteHost.app"
if [ ! -x "$APP/Contents/MacOS/MCodeRemoteHost" ]; then
  echo "首次运行，正在编译被控端..."
  ./build.sh || { echo "编译失败，请把上面的错误信息发给开发者。"; read -r -p "按回车退出"; exit 1; }
fi
open "$APP"
sleep 1
echo "guang's 远程被控端已启动。"
echo "在屏幕右上角菜单栏找到「显示器」图标，可查看本机地址、权限状态和连接请求。"
sleep 2
