@echo off
setlocal
cd /d "%~dp0"

powershell -NoProfile -WindowStyle Hidden -Command ^
  "$ok=$false; try { $c=New-Object System.Net.Sockets.TcpClient; $ar=$c.BeginConnect('127.0.0.1',8080,$null,$null); $ok=$ar.AsyncWaitHandle.WaitOne(400); $c.Close() } catch {}; " ^
  "if (-not $ok) { " ^
  "  $homeDir = if ($env:STRATA_DATA_DIR) { $env:STRATA_DATA_DIR } else { Join-Path $env:LOCALAPPDATA 'Strata' }; " ^
  "  $exe = (Get-Command strata -ErrorAction SilentlyContinue).Source; " ^
  "  if (-not $exe) { $exe = Join-Path $homeDir 'terminal\current\bin\strata.cmd'; if (-not (Test-Path $exe)) { $exe = Get-ChildItem (Join-Path $homeDir 'terminal') -Recurse -Filter 'strata.cmd' -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName } }; " ^
  "  $cfg = $null; $sPath = Join-Path (Get-Location) '.zhengli\settings.json'; " ^
  "  if (Test-Path $sPath) { try { $cp = (Get-Content $sPath -Raw | ConvertFrom-Json).strata_profile_path; if ($cp -and (Test-Path $cp)) { $cfg = $cp } } catch {} }; " ^
  "  if (-not $cfg) { $cfg = Get-ChildItem (Join-Path (Get-Location) '.zhengli') -Filter 'strata-*.json' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty FullName }; " ^
  "  if (-not $cfg) { $cfg = Get-ChildItem (Join-Path $homeDir 'install') -Filter '*.json' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty FullName }; " ^
  "  if ($exe -and $cfg) { Start-Process -FilePath 'cmd.exe' -ArgumentList @('/c', $exe, 'serve', '--profile', $cfg, '--host', '127.0.0.1', '--port', '8080', '--offline') -WindowStyle Hidden } " ^
  "}"

start "" /b uv run zhengli tray --port 8765
