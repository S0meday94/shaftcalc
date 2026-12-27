@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem ============================================================
rem  DIN 743 轴校核 —— Windows 一键启动（建 venv + 装依赖 + 起服务 + 自动开浏览器）
rem
rem   run.bat                  首次：问「要不要 FEM 功能」→ 建 .venv 装依赖 → 启动
rem   run.bat --no-browser     不自动开浏览器
rem   run.bat --port 9000      换端口（被占会自动往后找）
rem   run.bat --check          只自检（依赖 / 目录 / 功能矩阵），不启动
rem   run.bat --fem            使用 FEM 功能（gmsh + 云图 venv + ccx）
rem   run.bat --core-only      不使用 FEM 功能（不装 gmsh / ccx / PyVista）
rem
rem   前提：Python 3.12 或更高（安装时勾选 "Add python.exe to PATH"）
rem   国内网络慢可换镜像：  set PIP_ARGS=-i https://mirrors.aliyun.com/pypi/simple
rem   Linux / macOS / WSL 用 run.sh；两边共用 run_local.py 与 scripts\local_env.py
rem ============================================================

if "%PIP_ARGS%"=="" set "PIP_ARGS=-i https://pypi.tuna.tsinghua.edu.cn/simple"

rem ---- 1. 挑一个 >= 3.12 的解释器 ----
set "PYEXE="
for %%C in ("py -3.14" "py -3.13" "py -3.12" "py -3" "python") do (
  if not defined PYEXE (
    %%~C -c "import sys;sys.exit(0 if sys.version_info>=(3,12) else 1)" >nul 2>nul
    if not errorlevel 1 set "PYEXE=%%~C"
  )
)
if not defined PYEXE (
  echo [X] 没找到可用的 Python ^>= 3.12
  echo     请从 https://www.python.org/downloads/ 安装，安装时勾选 Add python.exe to PATH
  pause
  exit /b 1
)
echo == 解释器 ==
%PYEXE% -V

rem ---- 2. 虚拟环境（缺了或版本不对就重建）----
set "NEEDVENV=0"
if not exist ".venv\Scripts\python.exe" set "NEEDVENV=1"
if "%NEEDVENV%"=="0" (
  ".venv\Scripts\python.exe" -c "import sys;sys.exit(0 if sys.version_info>=(3,12) else 1)" >nul 2>nul
  if errorlevel 1 set "NEEDVENV=1"
)
if "%NEEDVENV%"=="1" (
  echo == 创建虚拟环境 .venv ==
  if exist ".venv" rmdir /s /q ".venv"
  %PYEXE% -m venv .venv
  if errorlevel 1 (
    echo [X] 创建虚拟环境失败
    pause
    exit /b 1
  )
)
set "VPY=.venv\Scripts\python.exe"

rem ---- 2b. FEM 功能要不要装（命令开关 > 已存选择 > 提问 > 默认不装）----
set "FEM_FLAG="
set "CORE_FLAG="
set "RUNARGS="
for %%A in (%*) do (
  if "%%~A"=="--fem" (
    set "FEM_FLAG=1"
  ) else (
    if "%%~A"=="--core-only" set "CORE_FLAG=1"
    set "RUNARGS=!RUNARGS! %%~A"
  )
)
if defined FEM_FLAG if defined CORE_FLAG (
  echo [X] --fem 与 --core-only 只能给一个
  pause
  exit /b 2
)

set "FEM="
set "PERSIST=0"
if defined FEM_FLAG (
  set "FEM=1"
  set "PERSIST=1"
)
if defined CORE_FLAG (
  set "FEM=0"
  set "PERSIST=1"
)
if not defined FEM (
  "%VPY%" scripts\local_env.py choice > "%TEMP%\shaftcalc_choice.txt"
  set /p STORED=<"%TEMP%\shaftcalc_choice.txt"
  if defined STORED (
    set "FEM=!STORED!"
  ) else (
    echo.
    echo 本工具的核心功能^(应力/疲劳/安全系数/三图^)不需要任何额外组件。
    echo FEM 功能^(缺口局部 Kt / 3D 整轴云图^)另需：gmsh + CalculiX^(ccx^) + PyVista/VTK（约 500 MB）。
    set /p ANS=是否安装 FEM 功能所需的依赖？ [1] 不使用^(默认，快^)  [2] 使用^(装 gmsh 等^): 
    if "!ANS!"=="2" (set "FEM=1") else (set "FEM=0")
    set "PERSIST=1"
  )
)
if "%FEM%"=="1" echo == FEM 功能：使用（需要 gmsh / ccx / PyVista）==
if "%FEM%"=="0" echo == FEM 功能：不使用（只装核心依赖；以后要装加 --fem）==

rem ---- 3. 装依赖（判据在 scripts\local_env.py：stamp + 核心 import + gmsh）----
set "NEEDFLAG=--core-only"
if "%FEM%"=="1" set "NEEDFLAG=--fem"

"%VPY%" scripts\local_env.py need %NEEDFLAG% >nul 2>nul
if not errorlevel 1 (
  echo == 安装依赖（backend\requirements.txt；已装则秒过）==
  "%VPY%" -m pip install --quiet --upgrade pip
  "%VPY%" scripts\local_env.py pin > "%TEMP%\shaftcalc_core_req.txt"
  "%VPY%" -m pip install %PIP_ARGS% -r "%TEMP%\shaftcalc_core_req.txt"
  if errorlevel 1 (
    echo [X] 依赖安装失败：检查网络，或用 PIP_ARGS 换镜像
    pause
    exit /b 1
  )
  if "%FEM%"=="1" (
    "%VPY%" -c "import gmsh" >nul 2>nul
    if errorlevel 1 (
      "%VPY%" scripts\local_env.py gmsh-pin > "%TEMP%\shaftcalc_gmsh_pin.txt"
      set /p GMSHPIN=<"%TEMP%\shaftcalc_gmsh_pin.txt"
      echo == 安装 gmsh ^(FEM 网格^) ==
      "%VPY%" -m pip install %PIP_ARGS% !GMSHPIN!
      if errorlevel 1 echo [警告] gmsh 安装失败：FEM 局部 Kt 页不可用，其余功能正常
    )
  )
  "%VPY%" -c "import fastapi, uvicorn, pydantic, numpy, scipy" >nul 2>nul
  if errorlevel 1 (
    echo [X] 依赖装完了但 import 失败（fastapi/uvicorn/pydantic/numpy/scipy）
    pause
    exit /b 1
  )
  "%VPY%" scripts\local_env.py write-stamp
) else (
  echo == 依赖未变化（跳过安装）==
)
if "%PERSIST%"=="1" "%VPY%" scripts\local_env.py write-choice %NEEDFLAG%

rem ---- 3b. FEM 附加组件（仅 FEM=1）：云图 venv（PyVista）+ ccx 提示 ----------
if "%FEM%"=="1" (
  if exist ".venv-viz\Scripts\python.exe" (
    rem 已就绪
  ) else if exist ".venv-viz\.failed" (
    echo [警告] 云图 venv 上次安装失败，本次跳过（删掉 .venv-viz 可重试）：FEM 3D 云图页不可用
  ) else (
    echo == 创建云图 venv .venv-viz（PyVista/VTK，约 500 MB，慢；Ctrl+C 可中断）==
    if exist ".venv-viz" rmdir /s /q ".venv-viz"
    %PYEXE% -m venv .venv-viz
    ".venv-viz\Scripts\python.exe" -m pip install --quiet --upgrade pip
    ".venv-viz\Scripts\python.exe" -m pip install %PIP_ARGS% -r backend\requirements-viz.txt
    if errorlevel 1 (
      if not exist ".venv-viz" mkdir ".venv-viz"
      > ".venv-viz\.failed" echo failed
      echo [警告] 云图 venv 安装失败：FEM 3D 云图页不可用（其余功能正常）
    )
  )
  where ccx >nul 2>nul
  if errorlevel 1 echo [警告] 未找到 CalculiX 求解器 ccx（FEM 局部 Kt 需要）：Windows 请自行安装 calculix-ccx 并加入 PATH
)

rem ---- 4. 启动 ----
echo == 启动 ==
"%VPY%" run_local.py !RUNARGS!
if errorlevel 1 pause
endlocal
