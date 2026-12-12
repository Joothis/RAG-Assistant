# 0004 — One Makefile as the entry point, including on Windows

Status: accepted (2026-12-12)

## Context
The spec asks for one `make` / `docker compose` flow. Development is on Windows, where `make` is not
installed by default; CI runs on Ubuntu.

## Options
1. Makefile only, install GNU make on Windows (`winget install ezwinports.make`).
2. A second runner (`just`, PowerShell scripts) for Windows.
3. Python task runner.

## Choice
Option 1. Recipes only call `uv` and `docker compose` with `&&`, which behaves the same in cmd and
sh, so one file works on both. Setup steps that need logic (`make init`) are small Python scripts.

## Trade-off
Windows users need one extra install. Recipes must avoid shell-specific syntax, which keeps them
simple anyway.
