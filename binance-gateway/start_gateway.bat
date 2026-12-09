@echo off
pushd "%~dp0"
python gateway.py %*
popd
pause
