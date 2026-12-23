# Tells Windows that Plain PDF opens PDFs, for this user only. Undo with: register.ps1 -Remove
# Windows lets only the user pick the default app, so this ends at its page in Settings.
param([switch]$Remove)
$exe = Join-Path $PSScriptRoot 'PlainPDF.exe'
$classes = 'HKCU:\Software\Classes'
$caps = 'HKCU:\Software\PlainPDF\Capabilities'
$apps = 'HKCU:\Software\RegisteredApplications'
if ($Remove) {
    Remove-Item "$classes\PlainPDF.Document", "$classes\Applications\PlainPDF.exe", 'HKCU:\Software\PlainPDF' -Recurse -Force -ErrorAction SilentlyContinue
    Remove-ItemProperty $apps 'Plain PDF' -ErrorAction SilentlyContinue
    Remove-ItemProperty "$classes\.pdf\OpenWithProgids" 'PlainPDF.Document' -ErrorAction SilentlyContinue
} else {
    function Set-Key($path, $name, $value) {
        if (-not (Test-Path $path)) { New-Item $path -Force | Out-Null }
        Set-ItemProperty $path $name $value
    }
    foreach ($k in "$classes\PlainPDF.Document", "$classes\Applications\PlainPDF.exe") {
        Set-Key "$k\shell\open\command" '(default)' "`"$exe`" `"%1`""
        Set-Key "$k\shell\print\command" '(default)' "`"$exe`" --print `"%1`""
        Set-Key "$k\DefaultIcon" '(default)' "`"$exe`",0"
    }
    Set-Key "$classes\PlainPDF.Document" '(default)' 'PDF document'
    Set-Key "$classes\Applications\PlainPDF.exe" 'FriendlyAppName' 'Plain PDF'
    Set-Key "$classes\Applications\PlainPDF.exe\SupportedTypes" '.pdf' ''
    Set-Key "$classes\.pdf\OpenWithProgids" 'PlainPDF.Document' ''
    Set-Key $caps 'ApplicationName' 'Plain PDF'
    Set-Key $caps 'ApplicationDescription' 'Read, edit, scan and print PDFs'
    Set-Key $caps 'ApplicationIcon' "`"$exe`",0"
    Set-Key "$caps\FileAssociations" '.pdf' 'PlainPDF.Document'
    Set-Key $apps 'Plain PDF' 'Software\PlainPDF\Capabilities'
}
Add-Type -Namespace Shell -Name Api -MemberDefinition '[DllImport("shell32.dll")] public static extern void SHChangeNotify(int e, uint f, IntPtr a, IntPtr b);'
[Shell.Api]::SHChangeNotify(0x08000000, 0, [IntPtr]::Zero, [IntPtr]::Zero)
if ($Remove) { 'Plain PDF is no longer registered.' } else { 'Plain PDF is registered.' }
