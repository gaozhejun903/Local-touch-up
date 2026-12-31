# 设置 LocalRetouch 的 API Key 环境变量（默认写入当前用户，永久生效）
# 用法：右键用 PowerShell 运行，或执行  scripts\set_api_key.bat
param(
  [string]$Key,
  [ValidateSet('User', 'Process')][string]$Scope = 'User'
)
$ErrorActionPreference = 'Stop'

if (-not $Key) {
  $sec = Read-Host '粘贴中转站 API Key（输入内容不显示，粘贴后回车）' -AsSecureString
  $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
  try { $Key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}
$Key = ($Key -as [string]).Trim()
if (-not $Key) { Write-Host '未输入 Key，已取消。'; exit 1 }

[Environment]::SetEnvironmentVariable('LOCALRETOUCH_API_KEY', $Key, $Scope)
if ($Scope -eq 'User') { [Environment]::SetEnvironmentVariable('LOCALRETOUCH_API_KEY', $Key, 'Process') }

Write-Host "已设置环境变量 LOCALRETOUCH_API_KEY（作用域 $Scope，长度 $($Key.Length)）。"
if ($Scope -eq 'User') {
  Write-Host '重新打开 LocalRetouch.exe 后生效；已经打开的应用需要关掉再开。'
  Write-Host 'Key 只保存在当前 Windows 用户的环境变量里，不会写进软件目录或 config.json。'
}
