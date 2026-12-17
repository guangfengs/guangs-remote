@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 打包 guang's 远程 Windows 客户端

rem 只能在 Windows 上运行（PyInstaller 不支持跨平台打包 exe）
if not exist ".venv\Scripts\python.exe" (
  echo 请先双击运行 run.bat，等 Python 环境和依赖准备好后再打包。
  pause
  exit /b 1
)
echo [打包] 正在检查/安装 PyInstaller...
".venv\Scripts\python.exe" -m PyInstaller --version >nul 2>nul
if errorlevel 1 (
  ".venv\Scripts\python.exe" -m pip install pyinstaller -i https://pypi.tuna.tsinghua.edu.cn/simple --timeout 60
  if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install pyinstaller --timeout 60
  )
)
".venv\Scripts\python.exe" -m PyInstaller --version
if errorlevel 1 goto fail

echo [打包] 正在打包（约 1-3 分钟）...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean guangs_remote.spec
if errorlevel 1 goto fail

if not exist "dist\GuangsRemote.exe" goto fail
rem 复制为中文品牌文件名（onefile 可执行文件与自身文件名无关）
copy /y "dist\GuangsRemote.exe" "dist\guang's 远程.exe" >nul
echo.
echo ============================================================
echo 打包完成：
echo   %~dp0dist\guang's 远程.exe
echo 把该 exe 复制到 Windows 电脑上双击即可运行（无需安装 Python）。
echo ============================================================
pause
exit /b 0

:fail
echo.
echo [打包] 失败！请把上面的错误信息截图发给开发者。
pause
exit /b 1
