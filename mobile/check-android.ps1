param(
    [string]$Gradle = 'gradle',
    [string]$Sdk = '',
    [string]$Scratch = [System.IO.Path]::GetTempPath(),
    [switch]$Offline,
    [string]$Board = '',
    [string]$Lan = '',
    [string]$Identity = '',
    [switch]$WithModel,
    [ValidateSet('/maixapp/apps/pinespark_live','/tmp/pd_live_02qa')]
    [string]$BoardApp = '/maixapp/apps/pinespark_live'
)
# Without -Board nothing speaks to an actual device. -WithModel uses the bundled
# synthetic views, sentence and receipt only. No camera or phone screen capture.
$ErrorActionPreference='Stop'
if($WithModel -and !$Board){throw 'Pass -Board, -Lan and -Identity for the synthetic on-board model test.'}
if($Board){
    if($Board -notmatch '^[A-Za-z0-9_]+@[0-9.]+$' -or $Lan -notmatch '^[0-9.]+$' -or !$Identity){
        throw 'Use -Board user@IPv4 -Lan localIPv4 -Identity path-to-your-SSH-key.'
    }
    $Identity=(Resolve-Path -LiteralPath $Identity).Path
}
$platforms=@($Sdk,$env:ANDROID_HOME,$env:ANDROID_SDK_ROOT,(Join-Path $env:USERPROFILE '.codex\toolchains\android-sdk'),(Join-Path $env:LOCALAPPDATA 'Android\Sdk'))
$Sdk=$platforms|Where-Object {$_ -and (Test-Path -LiteralPath (Join-Path $_ 'platforms\android-35\android.jar'))}|Select-Object -First 1
if(!$Sdk){throw 'Android SDK 35 with build-tools 35.0.0 required.'}
$launcher=Get-Command -Name $Gradle -ErrorAction Stop
$envNames='ANDROID_HOME','ANDROID_SDK_ROOT','PINE_TEST_BOARD','PINE_TEST_LAN','PINE_TEST_KEY','PINE_TEST_APP','PINE_TEST_MODEL'
$prior=@{}
foreach($n in $envNames){$prior[$n]=[Environment]::GetEnvironmentVariable($n,'Process')}
$runDir=Join-Path $Scratch ('PineDiveCheck-'+[Guid]::NewGuid().ToString('N').Substring(0,10))
if($runDir -match '[^\x20-\x7E]'){throw 'Choose an ASCII-only -Scratch directory for the Android and JDK classpath.'}
$testProject=Join-Path $runDir 'android-test'
try{
    $env:ANDROID_HOME=$Sdk
    $env:ANDROID_SDK_ROOT=$Sdk
    $env:PINE_TEST_BOARD=$Board
    $env:PINE_TEST_KEY=$Identity
    $env:PINE_TEST_LAN=$Lan
    $env:PINE_TEST_APP=$BoardApp
    $env:PINE_TEST_MODEL=if($WithModel){'1'}else{'0'}
    New-Item -ItemType Directory -Path $testProject -Force | Out-Null
    $parts='android','vendor','test-receipt.jpg','sample-event.png','sample-timer.png','android-test/src','android-test/board.py','android-test/build.gradle','android-test/settings.gradle','android-test/gradle.properties'
    foreach($part in $parts){
        $source=Join-Path $PSScriptRoot $part
        $dest=Split-Path -Parent (Join-Path $runDir $part)
        Copy-Item -LiteralPath $source -Destination $dest -Recurse -Force
    }
    $params=@('--console=plain','-p',$testProject,'testDebugUnitTest')
    if($Offline){$params=@('--offline')+$params}
    & $launcher.Source @params
    if($LASTEXITCODE){throw "Android tests failed. Reports under $testProject"}
    $passed=0;$skipped=0
    foreach($suite in Get-ChildItem -Path "$testProject\build\test-results\testDebugUnitTest" -Filter 'TEST-*.xml'){
        [xml]$result=Get-Content -LiteralPath $suite.FullName -Encoding UTF8 -Raw
        $test=$result.testsuite
        $passed+=[int]$test.tests-[int]$test.skipped-[int]$test.failures-[int]$test.errors
        $skipped+=[int]$test.skipped
    }
    if(!$passed -or ($Board -and $skipped)){throw "Some requested tests did not run. Inspect $testProject"}
    Write-Host "Android assertions passed in $passed cases, $skipped skipped. Test renders under $testProject\build\evidence"
}finally{
    foreach($n in $envNames){[Environment]::SetEnvironmentVariable($n,$prior[$n],'Process')}
}
