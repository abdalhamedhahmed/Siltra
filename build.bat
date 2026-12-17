@echo off
setlocal EnableExtensions
cd /d "%~dp0"

rem One-command build: PyInstaller (slitra.spec) -> Inno Setup (installer.iss).
rem Non-interactive: safe to run as  cmd /c "build.bat < nul"

if exist ".venv\Scripts\python.exe" (
    set "PY=.venv\Scripts\python.exe"
) else (
    set "PY=python"
)

set "APP_VERSION="
for /f "usebackq delims=" %%V in ("latest_version.txt") do if not defined APP_VERSION set "APP_VERSION=%%V"

if exist "build" rmdir /s /q "build"
if exist "dist" rmdir /s /q "dist"
if exist "installer_output" rmdir /s /q "installer_output"

echo [1/3] Freezing Slitra with PyInstaller...
"%PY%" -m PyInstaller --noconfirm --clean slitra.spec
if errorlevel 1 goto :failed
if not exist "dist\Slitra\Slitra.exe" (
    echo ERROR: PyInstaller did not produce dist\Slitra\Slitra.exe
    goto :failed
)

set "ISCC="
for %%I in (iscc.exe) do if not defined ISCC set "ISCC=%%~$PATH:I"
if not defined ISCC if exist "%ProgramFiles%\Inno Setup 7\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 7\ISCC.exe"
if not defined ISCC if exist "%ProgramFiles(x86)%\Inno Setup 7\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 7\ISCC.exe"
if not defined ISCC if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC (
    echo ERROR: Inno Setup 6 or 7 ^(ISCC.exe^) was not found on PATH or in Program Files.
    goto :failed
)

echo [2/3] Compiling installer with "%ISCC%"...
"%ISCC%" "installer.iss"
if errorlevel 1 goto :failed

set "SETUP=installer_output\SlitraSetup-%APP_VERSION%.exe"
if not exist "%SETUP%" (
    echo ERROR: installer was not produced at %SETUP%
    goto :failed
)

echo [3/3] Build complete:
echo   Application : dist\Slitra\Slitra.exe
echo   Installer   : %SETUP%
endlocal
exit /b 0

:failed
echo BUILD FAILED
endlocal
exit /b 1
