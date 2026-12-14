#!/usr/bin/env bash
# Install the scanner toolchain ARTEX workers call.
# Versions + checksum-asset names resolved from the GitHub releases API on 2026-12-14.
#
# Staging happens on disk (never /tmp: tmpfs there is capped at 100 MB and the
# zips blow past it -> curl "disk full" mid-transfer).
set -u
BIN="${ARTEX_TOOLS_BIN:-/opt/tools/bin}"
STAGE="${ARTEX_STAGE_DIR:-$BIN/.stage}"
mkdir -p "$BIN" "$STAGE"
cd "$STAGE" || exit 1

FAILED=""
log() { echo "[install_tools] $*"; }

fetch() { curl -fsSL --retry 3 --retry-delay 2 --max-time 300 -o "$2" "$1"; }

verify() { # verify <file> <checksums-file>
  local f="$1" sums="$2" want got
  got=$(sha256sum "$f" | cut -d' ' -f1)
  if [ ! -f "$sums" ]; then log "no checksum file for $(basename "$f") (sha256=$got)"; return 0; fi
  # last field = filename (strip binary-mode '*' and './' prefix); tolerate any layout
  want=$(awk -v t="$(basename "$f")" '{n=split($0,a," "); fn=a[n]; sub(/^\*/,"",fn); sub(/^\.\//,"",fn); if (fn==t) {print a[1]; exit}}' "$sums")
  if [ -n "$want" ] && [ "$want" = "$got" ]; then
    log "checksum OK: $(basename "$f")"
    return 0
  fi
  log "CHECKSUM MISMATCH: $(basename "$f") want=$want got=$got"
  return 1
}

flatten() { # some tarballs nest the binary in a versioned dir -> flatten to $BIN/<name>
  local name="$1" found
  [ -x "$BIN/$name" ] && return 0
  found=$(find "$BIN" -maxdepth 3 -type f -name "$name" ! -path "$STAGE/*" 2>/dev/null | head -1)
  [ -n "$found" ] || return 1
  mv "$found" "$BIN/$name"
  find "$BIN" -mindepth 1 -maxdepth 1 -type d -empty -delete 2>/dev/null || true
  log "flattened $name"
}

install() { # install <name> <asset-url> <checksum-url>
  local name="$1" url="$2" cksurl="$3" asset
  asset="$(basename "$url")"
  log "$name <- $url"
  if ! fetch "$url" "$asset"; then log "FAIL download $name"; FAILED="$FAILED $name"; return 1; fi
  if [ -n "$cksurl" ] && fetch "$cksurl" "$asset.checksums"; then
    if ! verify "$asset" "$asset.checksums"; then
      log "SKIP $name (checksum mismatch)"; rm -f "$asset"; FAILED="$FAILED $name"; return 1
    fi
  fi
  case "$asset" in
    *.zip)    unzip -o -q "$asset" -d "$BIN" </dev/null || { log "FAIL unzip $name"; FAILED="$FAILED $name"; rm -f "$asset"; return 1; } ;;
    *.tar.gz) tar -xzf "$asset" -C "$BIN" || { log "FAIL untar $name"; FAILED="$FAILED $name"; rm -f "$asset"; return 1; } ;;
  esac
  flatten "$name" || { log "FAIL locate $name after extract"; FAILED="$FAILED $name"; return 1; }
  chmod +x "$BIN/$name" 2>/dev/null || true
  rm -f "$asset" "$asset.checksums"
  return 0
}

PD=https://github.com/projectdiscovery
install nuclei  "$PD/nuclei/releases/download/v3.11.1/nuclei_3.11.1_linux_amd64.zip" \
                "$PD/nuclei/releases/download/v3.11.1/nuclei_3.11.1_checksums.txt"
install httpx  "$PD/httpx/releases/download/v1.13.1/httpx_1.13.1_linux_amd64.zip" \
                "$PD/httpx/releases/download/v1.13.1/httpx_1.13.1_checksums.txt"
install katana "$PD/katana/releases/download/v1.9.0/katana_1.9.0_linux_amd64.zip" \
                "$PD/katana/releases/download/v1.9.0/katana-1.9.0-checksums.txt"
install ffuf   "https://github.com/ffuf/ffuf/releases/download/v2.3.0/ffuf_2.3.0_linux_amd64.tar.gz" \
                "https://github.com/ffuf/ffuf/releases/download/v2.3.0/ffuf_2.3.0_checksums.txt"
install dalfox "https://github.com/hahwul/dalfox/releases/download/v3.3.0/dalfox-v3.3.0-linux-x86_64-musl.tar.gz" \
                "https://github.com/hahwul/dalfox/releases/download/v3.3.0/dalfox-v3.3.0-linux-x86_64-musl.tar.gz.sha256"

rm -rf "$STAGE"

log "tool status:"
for t in nuclei httpx katana ffuf dalfox nmap sqlmap; do
  if [ -x "$BIN/$t" ]; then
    printf '  %-8s %s\n' "$t" "$BIN/$t"
  elif command -v "$t" >/dev/null 2>&1; then
    printf '  %-8s %s (system)\n' "$t" "$(command -v "$t")"
  else
    printf '  %-8s MISSING\n' "$t"
  fi
done
if [ -n "$FAILED" ]; then
  log "FAILED:$FAILED"
  exit 1
fi
log "all tools installed"
