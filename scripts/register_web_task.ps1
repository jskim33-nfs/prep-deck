<#
.SYNOPSIS
  PC에 로그인하면 PREP 웹 서버(포트는 .env의 PREP_PORT, 기본 8002)가 저절로 뜨게 작업 스케줄러에 등록한다.

.DESCRIPTION
  - 현재 사용자가 로그인할 때 실행 (암호화 키가 Windows 자격 증명 관리자에 있어 로그인 세션이 필요 — 샅샅과 같은 이유).
  - scripts\serve_forever.py가 서버를 띄우고, 죽으면 다시 띄운다.
  - 창 없이 실행. 이미 실행 중이면 새로 시작하지 않는다. 실행 시간 제한 없음.
  - 공개 주소(Tailscale Funnel)는 따로 — 이 작업은 서버만 띄운다.
  - 다시 실행하면 같은 이름의 작업을 덮어쓴다. 지우려면 -Remove, 지금 바로 띄우려면 -StartNow.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\register_web_task.ps1 -StartNow
  powershell -ExecutionPolicy Bypass -File scripts\register_web_task.ps1 -Remove
#>
param(
    [switch]$StartNow,
    [switch]$Remove
)
$ErrorActionPreference = "Stop"
$name = "prep-web"

if ($Remove) {
    Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "작업 '$name'을(를) 지웠습니다."
    exit 0
}

$repo = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $repo ".venv\Scripts\pythonw.exe"
$script = Join-Path $repo "scripts\serve_forever.py"
if (-not (Test-Path $pythonw)) { throw "가상환경의 pythonw.exe가 없습니다: $pythonw" }
if (-not (Test-Path (Join-Path $repo ".env"))) { throw ".env가 없습니다. .env.example을 복사해 채우세요." }

$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$script`"" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -RestartCount 99 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Description "PREP 웹 서버 — 로그인하면 시작, 죽으면 다시" -Force | Out-Null
Write-Host "등록했습니다: '$name' · 로그인하면 시작"
if ($StartNow) { Start-ScheduledTask -TaskName $name; Write-Host "  지금 시작했습니다." }
