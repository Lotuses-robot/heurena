@echo off
REM Watch the Heurena service and its sandbox in one window.
REM
REM     heurena-watch.bat          status, then follow both logs
REM     heurena-watch.bat status   one-shot status, no log following
REM
REM Double-click it, or run it from Windows Terminal. It does not need
REM administrator rights: the sandbox runs in WSL, whose systemd is already
REM running, and the server is an ordinary process.

setlocal

set "SERVER_DIR=%~dp0"
set "DATA_DIR=C:\Users\robot\heurena-data"
set "SCRIPT=%SERVER_DIR%heurena-service.sh"
set "WSL_DISTRO=Ubuntu-24.04"
set "PORT=8443"

REM Git Bash, not WSL's bash.exe. `C:\Windows\System32\bash.exe` is the WSL
REM launcher and would run the script inside the distro, where the paths and
REM the Windows python are both wrong. This machine has Git on D:, so the
REM usual C: location is checked too and then `where`.
set "BASH="
for %%P in (
    "D:\Program Files\Git\bin\bash.exe"
    "D:\Program Files\Git\usr\bin\bash.exe"
    "C:\Program Files\Git\bin\bash.exe"
    "C:\Program Files\Git\usr\bin\bash.exe"
) do (
    if exist %%P if not defined BASH set "BASH=%%~P"
)
if not defined BASH (
    for /f "delims=" %%P in ('where bash.exe 2^>nul') do (
        echo %%P | findstr /i "Windows\\System32\\bash.exe" >nul || (
            if not defined BASH set "BASH=%%P"
        )
    )
)

if not defined BASH (
    echo Git Bash not found. Install Git for Windows, or set BASH= near the
    echo top of this file to the full path of its bash.exe.
    pause
    exit /b 2
)

if not exist "%SCRIPT%" (
    echo Missing "%SCRIPT%".
    pause
    exit /b 2
)

REM One-shot: print the status and stop.
if /i "%~1"=="status" (
    "%BASH%" "%SCRIPT%" status
    exit /b 0
)

REM The status block first, so a window opened just to check is enough.
"%BASH%" "%SCRIPT%" status
echo.
echo ---------------------------------------------------------------
echo  Following logs. Ctrl-C stops the watch; the service keeps running.
echo ---------------------------------------------------------------
echo.

REM Two streams in one window. The server log follows in a second tab-window;
REM the sandbox log follows here. Interleaving both in one window was the
REM first attempt, but mixing two `tail -f` calls in a batch file means one of
REM them blocks and the other never starts -- and a dispatch problem is
REM usually visible in one log or the other, not needing them side by side.
start "heurena server log" "%BASH%" -lc "tail -f \"$(cygpath -u '%DATA_DIR%')/server.log\""
"%BASH%" -lc "wsl -d %WSL_DISTRO% --user root -- bash -c 'journalctl -u heurena-sandbox -f -n 40'"

endlocal