@echo off
setlocal
cd /d "%~dp0"

echo [1/2] Checking local Strata server on 127.0.0.1:8080...
powershell -NoProfile -Command ^
  "$ok=$false; try { $c=New-Object System.Net.Sockets.TcpClient; $ar=$c.BeginConnect('127.0.0.1',8080,$null,$null); $ok=$ar.AsyncWaitHandle.WaitOne(400); $c.Close() } catch {}; " ^
  "if (-not $ok) { " ^
  "  $homeDir = if ($env:STRATA_DATA_DIR) { $env:STRATA_DATA_DIR } else { Join-Path $env:LOCALAPPDATA 'Strata' }; " ^
  "  $exe = (Get-Command strata -ErrorAction SilentlyContinue).Source; " ^
  "  if (-not $exe) { $exe = Join-Path $homeDir 'terminal\current\bin\strata.cmd'; if (-not (Test-Path $exe)) { $exe = Get-ChildItem (Join-Path $homeDir 'terminal') -Recurse -Filter 'strata.cmd' -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName } }; " ^
  "  $cfg = $null; $sPath = Join-Path (Get-Location) '.zhengli\settings.json'; " ^
  "  if (Test-Path $sPath) { try { $cp = (Get-Content $sPath -Raw | ConvertFrom-Json).strata_profile_path; if ($cp -and (Test-Path $cp)) { $cfg = $cp } } catch {} }; " ^
  "  if (-not $cfg) { $cfg = Get-ChildItem (Join-Path (Get-Location) '.zhengli') -Filter 'strata-*.json' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty FullName }; " ^
  "  if (-not $cfg) { $cfg = Get-ChildItem (Join-Path $homeDir 'install') -Filter '*.json' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty FullName }; " ^
  "  if ($exe -and $cfg) { " ^
  "    Write-Host ('Starting headless Strata server with profile: ' + (Split-Path $cfg -Leaf)); " ^
  "    Start-Process -FilePath 'cmd.exe' -ArgumentList @('/c', $exe, 'serve', '--profile', $cfg, '--host', '127.0.0.1', '--port', '8080', '--offline') -WindowStyle Hidden; " ^
  "    for ($i=0; $i -lt 20; $i++) { Start-Sleep -Milliseconds 500; try { $c=New-Object System.Net.Sockets.TcpClient; $ar=$c.BeginConnect('127.0.0.1',8080,$null,$null); if ($ar.AsyncWaitHandle.WaitOne(300)) { $c.Close(); Write-Host 'Strata is ready on 127.0.0.1:8080.'; break }; $c.Close() } catch {} } " ^
  "  } elseif ($exe) { " ^
  "    Write-Host 'Strata CLI found, but no MoE model is installed yet. Run: strata launch --family qwen36 --model UD-Q4_K_XL --vision on --context 32k --access local --port 8080 --no-tui --yes' " ^
  "  } else { Write-Host 'Strata not installed yet (Zhengli will still launch in offline fallback mode).' } " ^
  "} else { Write-Host 'Strata is already running on 127.0.0.1:8080.' }"

echo [2/2] Starting Zhengli (http://127.0.0.1:8765)...
uv run zhengli serve --port 8765
pause
