$ErrorActionPreference = 'Stop'
$base = 'https://qacc-chatbox.onrender.com'
$ok = $true
function Check($label, $cond, $extra) {
  if ($cond) { Write-Host "PASS $label" } else { Write-Host "FAIL $label -> $extra"; $script:ok = $false }
}

$reg = Invoke-RestMethod -Uri "$base/api/auth/register" -Method Post -ContentType 'application/json' `
        -Body (@{username=('v'+(Get-Random));password='x';promo='ANON'} | ConvertTo-Json) -TimeoutSec 90
$tok = $reg.token
$H = @{ 'X-Session-Token' = $tok }
Check 'register ANON unlimited' ($reg.unlimited -eq $true) 'unlimited flag'

# --- chat / captain ---
$c = Invoke-RestMethod -Uri "$base/api/chat" -Method Post -ContentType 'application/json' -Headers $H `
      -Body (@{message='Define a GHZ state briefly.';agent='almo'} | ConvertTo-Json) -TimeoutSec 240
Check 'chat deepseek reply' ($c.source -eq 'deepseek' -and $c.text.Length -gt 60) $c.source
Check 'chat label Almo 0.1' ($c.label -eq 'Almo 0.1') $c.label
$cap = Invoke-RestMethod -Uri "$base/api/captain" -Method Post -ContentType 'application/json' -Headers $H `
      -Body (@{objective='What is quantum advantage?';entity='agent:metis'} | ConvertTo-Json) -TimeoutSec 240
Check '/api/captain alias -> metis' ($cap.agent -eq 'metis') $cap.agent

# --- sessions ---
$hist = Invoke-RestMethod -Uri "$base/api/sessions/history" -Headers $H -TimeoutSec 60
Check 'session history rows' ($hist.history.Count -ge 4) $hist.history.Count

# --- files ---
$f = Invoke-RestMethod -Uri "$base/api/files" -Method Post -ContentType 'application/json' -Headers $H `
      -Body (@{name='live.txt';content='hello live';type='text/plain'} | ConvertTo-Json) -TimeoutSec 60
Check 'file create' ([bool]$f.file.id) $f.error
$fl = Invoke-RestMethod -Uri "$base/api/files" -Headers $H -TimeoutSec 60
Check 'file listed' (@($fl.files | Where-Object { $_.name -eq 'live.txt' }).Count -ge 1) $fl.files.Count
$dl = Invoke-RestMethod -Uri "$base/api/files" -Headers $H -TimeoutSec 60
Check 'file content roundtrip' ((@($dl.files | Where-Object { $_.name -eq 'live.txt' })[0]).content -eq 'hello live') 'mismatch'
$d = Invoke-RestMethod -Uri "$base/api/files/$($f.file.id)" -Method Delete -Headers $H -TimeoutSec 60
Check 'file delete' ($d.ok -eq $true) $d.error

# --- discoveries ---
$nd = Invoke-RestMethod -Uri "$base/api/discoveries" -Method Post -ContentType 'application/json' -Headers $H `
      -Body (@{title='Live check discovery';summary='live';details='live';tags=@('live');visibility='public';attr_username='QACC'} | ConvertTo-Json) -TimeoutSec 60
Check 'discovery create' ([bool]$nd.discovery.id) $nd.error
$ad = Invoke-RestMethod -Uri "$base/api/discoveries/all" -Headers $H -TimeoutSec 60
Check 'discoveries/all lists it' (@($ad.discoveries | Where-Object { $_.title -eq 'Live check discovery' }).Count -ge 1) $ad.discoveries.Count
$pd = Invoke-RestMethod -Uri "$base/api/discoveries/$($nd.discovery.id)" -Method Patch -ContentType 'application/json' -Headers $H `
      -Body (@{summary='patched'} | ConvertTo-Json) -TimeoutSec 60
Check 'discovery patch' ($pd.discovery.summary -eq 'patched') $pd.error

# --- plugins + TOR payout ---
$np = Invoke-RestMethod -Uri "$base/api/plugins" -Method Post -ContentType 'application/json' -Headers $H `
      -Body (@{name='live-plugin';description='live';tor_wallet='TORlivewallet123';public=$true} | ConvertTo-Json) -TimeoutSec 60
Check 'plugin publish' ([bool]$np.plugin.id) $np.error
$pl = Invoke-RestMethod -Uri "$base/api/plugins" -TimeoutSec 60
Check 'plugin public listed' (@($pl.plugins | Where-Object { $_.name -eq 'live-plugin' }).Count -ge 1) $pl.plugins.Count
$inst = Invoke-RestMethod -Uri "$base/api/plugins/$($np.plugin.id)/install" -Method Post -Headers $H -TimeoutSec 60
# 'TORlivewallet123' is not a real TOR address: the payout must be refused
# and the refusal reported.  The old code answered paid=True here without
# moving any money.
Check 'plugin install counts the download' ($inst.ok -eq $true -and $inst.downloads -eq 1) $inst.message
Check 'plugin install refuses to pay an invalid wallet' ($inst.paid -eq $false -and [bool]$inst.payout_error) $inst.payout_error

# --- homepage ---
$html = (Invoke-WebRequest -Uri "$base/" -UseBasicParsing -TimeoutSec 60).Content
Check 'homepage branded Almo 0.1' ($html -match 'Almo 0\.1') 'no Almo string'
Check 'homepage has chat + left panel' ($html -match 'chatLog' -and $html -match 'tabBody') 'missing UI hooks'

Write-Host ''
Write-Host ("RESULT: " + $(if ($ok) { 'ALL PASS' } else { 'FAILURES PRESENT' }))
