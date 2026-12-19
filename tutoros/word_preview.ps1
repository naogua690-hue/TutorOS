param([string]$Source, [string]$Destination)
$ErrorActionPreference = 'Stop'
$word = New-Object -ComObject Word.Application
$doc = $null
$noSave = 0
try {
    $word.Visible = $false
    $word.DisplayAlerts = 0
    $word.AutomationSecurity = 3
    $readOnly = $true
    $off = $false
    $doc = $word.Documents.Open([ref]$Source, [ref]$off, [ref]$readOnly, [ref]$off)
    $doc.ExportAsFixedFormat($Destination, 17)
} finally {
    try {
        if ($doc) { $doc.Close([ref]$noSave) }
    } finally {
        $word.Quit([ref]$noSave)
    }
}
