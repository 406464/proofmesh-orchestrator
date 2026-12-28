@echo off
rem @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
setlocal
pushd "%~dp0"
if not defined PM_BENCH_SERVER if exist "..\ProofMesh-Edge-Verifier\target\debug\pmev-server.exe" set "PM_BENCH_SERVER=..\ProofMesh-Edge-Verifier\target\debug\pmev-server.exe"
if defined PM_BENCH_SERVER (
    python -X utf8 -B -m proofmesh_orchestrator.bench --open --edge-server "%PM_BENCH_SERVER%" %*
) else (
    python -X utf8 -B -m proofmesh_orchestrator.bench --open %*
)
set "result=%errorlevel%"
popd
if not "%result%"=="0" pause
exit /b %result%
