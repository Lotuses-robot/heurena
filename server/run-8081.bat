@echo off
REM Start the Heurena server on 8081, detached.
REM
REM Why a .bat and not a one-liner: `Start-Process` does not inherit
REM PYTHONPATH from this shell, so the module is not importable. Setting it
REM here keeps the launch command in one place -- the same shape the operator
REM used by hand.
REM --trust-forwarded-for: every request arrives through Caddy (public host)
REM and an SSH tunnel, so the socket address is always the tunnel. Without it
REM the login limiter sees one client for the whole site and the 50-attempt
REM budget is shared. Caddy's reverse_proxy sets X-Forwarded-For by default.
REM --driver-models-dir: the sandbox runs in WSL and reads the SAME directory
REM as /mnt/c/... -- but `os.path.isabs("C:/...")` is False on Linux, so
REM sending the server's own spelling made the driver reject every evaluation
REM that carried a model. One directory, two names; `modelRef` carries the
REM driver's.
set PYTHONPATH=D:\Fatalis\Projects\Heurena\server\src
cd /d D:\Fatalis\Projects\Heurena\server

start "" /b "D:\Fatalis\Projects\Heurena\server\.venv-win\Scripts\python.exe" ^
  -m heurena_server ^
  --db C:/Users/robot/heurena-data/heurena.db ^
  --problems-dir problems ^
  --static-dir D:/Fatalis/Projects/Heurena/web/dist ^
  --models-dir C:/Users/robot/heurena-data/models ^
  --driver-models-dir /mnt/c/Users/robot/heurena-data/models ^
  --host 0.0.0.0 --port 8081 --log-level info ^
  --trust-forwarded-for ^
  >> C:\Users\robot\heurena-data\server.log 2>&1