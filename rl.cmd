@echo off
rem rotorlink dev CLI on Windows - see `rl help`. Needs Node >= 24 (runs the TypeScript directly).
node "%~dp0host\cli\src\main.ts" %*
