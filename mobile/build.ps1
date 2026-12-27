$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
$sdk=@($env:ANDROID_HOME,$env:ANDROID_SDK_ROOT,(Join-Path $env:USERPROFILE '.codex\toolchains\android-sdk'),(Join-Path $env:LOCALAPPDATA 'Android\Sdk')) | Where-Object {$_ -and (Test-Path (Join-Path $_ 'platforms\android-35\android.jar'))} | Select-Object -First 1
if(!$sdk){throw 'Android SDK platform 35 required'}
$tools=(Get-ChildItem "$sdk\build-tools" -Directory | Where-Object {Test-Path (Join-Path $_.FullName 'apksigner.bat')} | Sort-Object Name -Descending | Select-Object -First 1).FullName
$jar=Join-Path $sdk 'platforms\android-35\android.jar'
$qr=Join-Path $PSScriptRoot 'vendor\qrcodegen-1.8.0.jar'
if ((Get-FileHash -LiteralPath $qr).Hash -ne '1D1AEF3CAEA19387E7DD8034835054BAB83DB57A02B69CFC6DBC849746F0BE21'){throw 'QR library mismatch'}
function Invoke-CheckedBuild([string]$cmdline,[string[]]$parameters){
    & $cmdline @parameters
    if($LASTEXITCODE){throw "Failed: $cmdline"}
}
$out=Join-Path $PSScriptRoot 'build'
$step=Join-Path $out ([Guid]::NewGuid().ToString('N'))
foreach($d in @('obj','gen','dex')){New-Item -Type Directory -Force (Join-Path $step $d)|Out-Null}
$unsigned="$step\unsigned.apk"
Invoke-CheckedBuild "$tools\aapt.exe" @('package','-f','-m','-J',"$step\gen",'-M','android\AndroidManifest.xml','-S','android\res','-I',$jar,'-F',$unsigned)
$src=@(Get-ChildItem -Path 'android\src',"$step\gen" -Recurse -Filter '*.java'| ForEach-Object {$_.FullName})
Invoke-CheckedBuild 'javac' (@('-encoding','UTF-8','--release','8','-Xlint:-options','-classpath',"$jar;$qr",'-d',"$step\obj")+$src)
Invoke-CheckedBuild 'jar' @('cf',"$step\app.jar",'-C',"$step\obj",'.')
Invoke-CheckedBuild "$tools\d8.bat" @('--min-api','26','--lib',$jar,'--output',"$step\dex","$step\app.jar",$qr)
Push-Location "$step\dex"
try{Invoke-CheckedBuild "$tools\aapt.exe" @('add',$unsigned,'classes.dex')}finally{Pop-Location}
Invoke-CheckedBuild "$tools\zipalign.exe" @('-f','-p','4',$unsigned,"$step\aligned.apk")
$ks="$out\local-debug.jks"
if(!(Test-Path $ks)){Invoke-CheckedBuild 'keytool' @('-genkeypair','-keystore',$ks,'-storepass','android','-alias','androiddebugkey','-keypass','android','-keyalg','RSA','-keysize','2048','-validity','10000','-dname','CN=PineDive Local Debug')}
$apk=Join-Path $out 'PineDive-Live.apk'
Invoke-CheckedBuild "$tools\apksigner.bat" @('sign','--ks',$ks,'--ks-pass','pass:android','--ks-key-alias','androiddebugkey','--key-pass','pass:android','--out',$apk,"$step\aligned.apk")
Invoke-CheckedBuild "$tools\apksigner.bat" @('verify','--verbose',$apk)
Copy-Item -LiteralPath $apk -Destination (Join-Path $PSScriptRoot '..\apps\divelive\PineDive-Live.apk') -Force
Get-Item -LiteralPath $apk | Select-Object FullName,Length
} finally {
    Pop-Location
}
