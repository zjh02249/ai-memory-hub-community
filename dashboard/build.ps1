[CmdletBinding()]
param([string]$Target = (Join-Path $PSScriptRoot 'target'))
$ErrorActionPreference = 'Stop'
$initialFlags = $env:CARGO_ENCODED_RUSTFLAGS
$initialLib = $env:LIB
$manifest = Join-Path $PSScriptRoot 'Cargo.toml'
try {
    $flags = @('-C', 'target-feature=+crt-static', '-C', 'link-arg=/Brepro', '-C', 'link-arg=/DEBUG:NONE')
    # A legacy x64 SDK can also provide the import libraries for rust-lld.
    if (-not $env:LIB -and $env:VS120COMNTOOLS -and -not (Get-Command link.exe -ErrorAction SilentlyContinue)) {
        $crt = [IO.Path]::GetFullPath((Join-Path $env:VS120COMNTOOLS '..\..\VC\lib\amd64'))
        $sdk = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Windows Kits\8.1\Lib\winv6.3\um\x64'
        if ((Test-Path -LiteralPath (Join-Path $crt 'libcmt.lib')) -and (Test-Path -LiteralPath (Join-Path $sdk 'kernel32.lib'))) {
            $env:LIB = "$crt;$sdk"
            $flags += @('-C', 'linker=rust-lld.exe')
        }
    }
    $flags += @("--remap-path-prefix=$PSScriptRoot=/memory-atlas", "--remap-path-prefix=$env:USERPROFILE=/home/build")
    if ($env:CARGO_ENCODED_RUSTFLAGS) { throw 'Use a clean shell without CARGO_ENCODED_RUSTFLAGS.' }
    $env:CARGO_ENCODED_RUSTFLAGS = $flags -join [char]31
    $options = @('--manifest-path', $manifest, '--target-dir', $Target, '--locked', '--offline')
    & cargo test @options
    if ($LASTEXITCODE) { throw 'Dashboard tests failed.' }
    & cargo build @options --release
    if ($LASTEXITCODE) { throw 'Dashboard compilation failed.' }
    Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $Target 'release\memory-atlas.exe')
}
finally {
    $env:CARGO_ENCODED_RUSTFLAGS = $initialFlags
    $env:LIB = $initialLib
}
