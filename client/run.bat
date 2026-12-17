@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title guang's 远程

rem 已有可用环境且依赖完整时直接启动
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "import PySide6, PySide6.QtMultimedia, av, cryptography, numpy" >nul 2>nul
  if not errorlevel 1 goto run
)

if exist ".venv\Scripts\python.exe" goto deps

echo [guang's 远程] 首次运行，正在准备 Python 环境（需要联网，约 1 分钟）...
where py >nul 2>nul
if %errorlevel%==0 (
  py -3.12 -m venv .venv 2>nul
  if not exist ".venv\Scripts\python.exe" py -3 -m venv .venv
) else (
  python -m venv .venv
)
if not exist ".venv\Scripts\python.exe" (
  echo.
  echo 未找到可用的 Python。请先安装 Python 3.12（64 位），安装时勾选 "Add python.exe to PATH"：
  echo https://www.python.org/downloads/windows/
  echo.
  pause
  exit /b 1
)

:deps
echo.
echo ============================================================
echo Python 版本：
".venv\Scripts\python.exe" --version
echo [guang's 远程] 正在安装依赖（优先使用清华镜像，约 1-3 分钟，请稍候）...
echo ============================================================
echo.
".venv\Scripts\python.exe" -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple --timeout 30 --retries 1
".venv\Scripts\python.exe" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple --timeout 60
if not errorlevel 1 goto checkdeps

echo.
echo [guang's 远程] 清华镜像安装失败，改用官方源重试...
".venv\Scripts\python.exe" -m pip install -r requirements.txt --timeout 60
if not errorlevel 1 goto checkdeps

echo.
echo [guang's 远程] 固定版本安装失败，尝试安装最新兼容版本...
".venv\Scripts\python.exe" -m pip install PySide6 cryptography av numpy -i https://pypi.tuna.tsinghua.edu.cn/simple --timeout 60
if not errorlevel 1 goto checkdeps
".venv\Scripts\python.exe" -m pip install PySide6 cryptography av numpy --timeout 60
if errorlevel 1 goto installfail

:checkdeps
echo.
echo [guang's 远程] 校验依赖...
".venv\Scripts\python.exe" -c "import PySide6, PySide6.QtMultimedia, av, cryptography, numpy"
if errorlevel 1 goto installfail

:run
if /i "%1"=="debug" (
  ".venv\Scripts\python.exe" "%~dp0main.py"
  pause
  exit /b 0
)
rem 用 pythonw 无窗口启动；如果 4 秒内就退出说明启动报错，转为带控制台重跑以显示错误
powershell -NoProfile -ExecutionPolicy Bypass -Command "$p = Start-Process -FilePath '%~dp0.venv\Scripts\pythonw.exe' -ArgumentList 'main.py' -WorkingDirectory '%~dp0' -PassThru; if ($p.WaitForExit(4000)) { if ($p.ExitCode -eq 10) { exit 10 } else { exit 1 } } else { exit 0 }"
if errorlevel 10 (
  echo.
  echo [guang's 远程] 程序已在运行，已把已有窗口带到前台，不重复启动。
  exit /b 0
)
if errorlevel 1 goto startupfail
exit /b 0

:startupfail
echo.
echo [guang's 远程] 启动失败（程序刚启动就退出了），下面是错误信息：
echo.
".venv\Scripts\python.exe" "%~dp0main.py"
echo.
echo 请把上面的错误信息截图发给开发者。
pause
exit /b 1

:installfail
echo.
echo ============================================================
echo [guang's 远程] 依赖安装/校验失败！请把本窗口的全部内容拍照发给开发者。
echo ============================================================
echo.
echo ---- 环境信息 ----
".venv\Scripts\python.exe" --version
".venv\Scripts\python.exe" -c "import sys, platform; print(sys.executable); print(platform.architecture())"
echo ---- 已安装的包 ----
".venv\Scripts\python.exe" -m pip list
echo ---- 导入自检 ----
".venv\Scripts\python.exe" -c "import PySide6, PySide6.QtMultimedia, av, cryptography, numpy"
echo.
pause
exit /b 1
