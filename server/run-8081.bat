@echo off
REM Start the Heurena server on 8081, detached.
REM
REM Why a .bat and not a one-liner: `Start-Process` does not inherit
REM PYTHONPATH from this shell, so the module is not importable. Setting it
REM here keeps the launch command in one place -- the same shape the operator
REM used by hand.
set PYTHONPATH=D:\Fatalis\Projects\Heurena\server\src
cd /d D:\Fatalis\Projects\Heurena\server

start "" /b "D:\Fatalis\Projects\Heurena\server\.venv-win\Scripts\python.exe" ^
  -m heurena_server ^
  --db C:/Users/robot/heurena-data/heurena.db ^
  --problems-dir problems ^
  --static-dir D:/Fatalis/Projects/Heurena/web/dist ^
  --models-dir C:/Users/robot/heurena-data/models ^
  --host 0.0.0.0 --port 8081 --log-level info ^
  >> C:\Users\robot\heurena-data\server.log 2>&1