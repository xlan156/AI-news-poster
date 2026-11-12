[CmdletBinding()]
param(
    [switch] $UiOnly
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$desktop = Join-Path $repo 'desktop'
$node = Get-Command node -CommandType Application -ErrorAction SilentlyContinue
if (-not $node) {
    throw 'Node.js is required. Install Node.js LTS, then reopen PowerShell.'
}

$vite = Join-Path $desktop 'node_modules/vite/bin/vite.js'
$tauri = Join-Path $desktop 'node_modules/@tauri-apps/cli/tauri.js'
if (-not (Test-Path -LiteralPath $vite) -or (-not $UiOnly -and -not (Test-Path -LiteralPath $tauri))) {
    throw 'Desktop dependencies are missing. Run pnpm install --frozen-lockfile in desktop.'
}

Push-Location -LiteralPath $desktop
try {
    if ($UiOnly) {
        & $node.Source $vite
    } else {
        if (-not (Get-Command cargo -CommandType Application -ErrorAction SilentlyContinue)) {
            throw 'Cargo is required for desktop development. Install stable Rust with rustup.'
        }
        $python = Join-Path $repo '.venv/Scripts/python.exe'
        if (-not (Test-Path -LiteralPath $python)) {
            throw 'The project Python environment is missing. Follow the setup in docs/phase4-desktop.md.'
        }
        $previousBytecode = $env:PYTHONDONTWRITEBYTECODE
        try {
            $env:PYTHONDONTWRITEBYTECODE = '1'
            & $node.Source $tauri dev --config (Join-Path $desktop 'tauri.dev.json') --additional-watch-folders (Join-Path $repo 'src/ai_news_desktop')
        } finally {
            $env:PYTHONDONTWRITEBYTECODE = $previousBytecode
        }
    }
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
