@echo off
rem Double click: asks which model to start (Qwen3.8 IQ3_XXS or Qwen4 Compact), then serves it on 127.0.0.1:38181.
rem Closing this window stops the model.
powershell.exe -NoProfile -ExecutionPolicy Bypass -STA -File "%~dp0start_model_qwen.ps1" -Choose
if errorlevel 1 pause
