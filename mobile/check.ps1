$ErrorActionPreference='Stop'
Push-Location -LiteralPath $PSScriptRoot
$oldJavaOptions=$env:JAVA_TOOL_OPTIONS
$oldPythonUTF8=$env:PYTHONUTF8
try {
$env:JAVA_TOOL_OPTIONS='-Dfile.encoding=UTF-8 -Xmx256m'
$env:PYTHONUTF8='1'
New-Item -Type Directory -Force -Path 'build\qa'|Out-Null
$src='android\src\io\pine\dive'
$qr='vendor\qrcodegen-1.8.0.jar'
& javac --release 8 -Xlint:-options -encoding UTF-8 -classpath $qr -d build\qa "$src\Plan.java" "$src\Spoken.java" "$src\Flight.java" "$src\Link.java" tests\Check.java
if($LASTEXITCODE){throw 'Test compilation failed'}
& java -cp "build\qa;$qr" io.pine.dive.Check
if($LASTEXITCODE){throw 'Check failed'}
& python -m unittest discover -s tests -p 'test_*.py'
if($LASTEXITCODE){throw 'Link tests failed'}
} finally {
    $env:JAVA_TOOL_OPTIONS=$oldJavaOptions
    $env:PYTHONUTF8=$oldPythonUTF8
    Pop-Location
}
