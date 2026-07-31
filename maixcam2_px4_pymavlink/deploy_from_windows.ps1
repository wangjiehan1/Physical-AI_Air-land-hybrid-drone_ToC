param(
    [Parameter(Mandatory = $false)]
    [string]$DeviceIP
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectName = Split-Path -Leaf $ProjectDir

if ([string]::IsNullOrWhiteSpace($DeviceIP)) {
    $DeviceIP = Read-Host "请输入 MaixCAM2 IP 地址"
}

if (-not (Get-Command scp -ErrorAction SilentlyContinue)) {
    throw "未找到 scp。请在 Windows 可选功能中安装 OpenSSH 客户端。"
}
if (-not (Get-Command ssh -ErrorAction SilentlyContinue)) {
    throw "未找到 ssh。请在 Windows 可选功能中安装 OpenSSH 客户端。"
}

Write-Host "[1/2] 上传项目到 root@$DeviceIP:/root/"
scp -r $ProjectDir "root@${DeviceIP}:/root/"

Write-Host "[2/2] 安装依赖并启动"
ssh -t "root@$DeviceIP" `
    "cd /root/$ProjectName && chmod +x *.sh && ./install_and_run.sh"
