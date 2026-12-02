# Fast build: sources are copied into a Docker named volume (Linux-native FS)
# and compiled there with ccache; only the flash artifacts land back in dist/.
# A Windows bind mount makes every compile step cross Docker's file-sharing
# layer, which is what made builds take 10+ minutes.
#
# Usage:
#   .\build.ps1                 build
#   .\build.ps1 -Port COM5      build, then flash
#   .\build.ps1 -Debug          layer sdkconfig.debug on top of the defaults
param([string]$Port = "", [switch]$Debug)

$defaults = "sdkconfig.defaults"
if ($Debug) { $defaults = "sdkconfig.defaults;sdkconfig.debug" }

# A linked Windows worktree's .git pointer is unreadable inside Linux.
$sourceVersion = $null
$rcpEpoch = $null
if (Get-Command git -ErrorAction SilentlyContinue) {
    $sourceVersion = git -C "$PSScriptRoot" rev-parse --short=7 HEAD 2>$null
    if ($sourceVersion) {
        git -C "$PSScriptRoot" diff --quiet HEAD
        if ($LASTEXITCODE -eq 1) { $sourceVersion += "*" }
        $rcpEpoch = git -C "$PSScriptRoot" log -1 --format=%ct -- rcp
    }
}
$buildVolume = "epskc-work-idf61"
$dist = Join-Path $PSScriptRoot "dist"
if ($env:CORES3_OPENTHREAD_CANDIDATE -eq "1") {
    $buildVolume = "epskc-openthread-dec26-work"
    $dist = Join-Path $dist "openthread-candidate"
}
docker run --rm -e IDF_CCACHE_ENABLE=1 `
    -e CORES3_OPENTHREAD_CANDIDATE -e "CORES3_SOURCE_VERSION=$sourceVersion" -e "CORES3_RCP_EPOCH=$rcpEpoch" `
    -v epskc-ccache:/root/.cache/ccache `
    -v "${buildVolume}:/work" `
    -v "${PSScriptRoot}:/host" `
    espressif/idf:v6.1.1 bash /host/build.sh $defaults
if ($LASTEXITCODE -ne 0) { exit 1 }

if ($Port) {
    $toolPath = & python "$PSScriptRoot/tools/prepare_esptool.py" --target "$PSScriptRoot/build/host-tools" --standalone
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $callerPythonPath = $env:PYTHONPATH
    Push-Location -LiteralPath $dist
    try {
        $env:PYTHONPATH = (@($toolPath, $callerPythonPath) | Where-Object { $_ }) -join [IO.Path]::PathSeparator
        python -m esptool --chip esp32s3 -p $Port -b 460800 --before default-reset --after hard-reset write-flash "@flash_args"
        $flashStatus = $LASTEXITCODE
    } finally {
        $env:PYTHONPATH = $callerPythonPath
        Pop-Location
    }
    exit $flashStatus
}
