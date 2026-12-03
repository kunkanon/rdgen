#!/bin/bash
# Sign and optionally notarize a macOS RustDesk client for end-user distribution.
# Product-agnostic: works for any bundle name (e.g. TidraxAgent.app / TidraxConnect.app).
set -euo pipefail

RCODESIGN_VERSION="${RCODESIGN_VERSION:-0.29.0}"

usage() {
  cat <<'EOF'
Usage:
  macos-sign-notarize.sh sign <app-bundle> <p12-file> <p12-password>
  macos-sign-notarize.sh adhoc <app-bundle>
  macos-sign-notarize.sh notarize <dmg-file> <api-key-json-file>

Environment:
  ENTITLEMENTS_FILE  Optional entitlements plist applied to the main app (sign)
  SKIP_LOAD_TEST     Set to 1 to skip the post-sign launch smoke test
  RCODESIGN_BIN      Path to rcodesign (default: rcodesign in PATH, installed on demand)
  RCODESIGN_VERSION  apple-codesign release to install when missing (default: 0.29.0)
EOF
}

RCODESIGN_BIN="${RCODESIGN_BIN:-rcodesign}"
ACTION="${1:-}"
if [[ -z "$ACTION" ]]; then
  usage
  exit 1
fi
shift

require_args() {
  local expected="$1"
  local given="$2"
  if [[ "$given" -ne "$expected" ]]; then
    echo "Expected $expected arguments for '$ACTION', got $given" >&2
    usage
    exit 1
  fi
}

sign_app() {
  local app_path="$1"
  local p12_file="$2"
  local p12_password="$3"

  if [[ ! -d "$app_path" ]]; then
    echo "App bundle not found: $app_path"
    exit 1
  fi
  if [[ ! -f "$p12_file" ]]; then
    echo "Certificate file not found: $p12_file"
    exit 1
  fi

  local keychain="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/rdgen-signing.keychain-db"
  local keychain_password
  keychain_password="$(uuidgen)"
  # shellcheck disable=SC2064
  trap "security delete-keychain '$keychain' >/dev/null 2>&1 || true" EXIT

  echo "Importing certificate into temporary keychain..."
  security create-keychain -p "$keychain_password" "$keychain"
  security set-keychain-settings -lut 21600 "$keychain"
  security unlock-keychain -p "$keychain_password" "$keychain"
  security import "$p12_file" -k "$keychain" -P "$p12_password" \
    -T /usr/bin/codesign -T /usr/bin/security
  security set-key-partition-list -S apple-tool:,apple: -s \
    -k "$keychain_password" "$keychain" >/dev/null
  # Put the temporary keychain first in the user search list.
  # shellcheck disable=SC2046
  security list-keychains -d user -s "$keychain" $(security list-keychains -d user | tr -d '"')

  # Apple intermediate CAs: a fresh runner keychain may lack them, which makes
  # `find-identity -v` hide the identity ("0 valid identities"). Best effort.
  local tmpcer
  for cer in DeveloperIDG2CA.cer AppleWWDRCAG3.cer; do
    tmpcer="$(mktemp -t applecer).cer"
    if curl -fsSL --retry 3 -o "$tmpcer" "https://www.apple.com/certificateauthority/$cer"; then
      security import "$tmpcer" -k "$keychain" -T /usr/bin/codesign >/dev/null 2>&1 || true
    fi
    rm -f "$tmpcer"
  done

  echo "Identities in temporary keychain (all / valid only):"
  security find-identity -p codesigning "$keychain" || true
  security find-identity -v -p codesigning "$keychain" || true

  # Prefer a trusted ("valid") identity, but fall back to any imported identity:
  # `-v` also hides identities whose chain/trust cannot be verified on the runner,
  # even though codesign can still use them.
  # Hardened runtime (+ library validation) only works when every binary shares a
  # real Apple Team ID. A self-signed / untrusted certificate has no Team ID, so
  # with the runtime flag dyld refuses to load the bundled frameworks:
  #   "mapping process and mapped file (non-platform) have different Team IDs".
  local sign_mode="plain"
  local identity=""
  local flags
  for flags in "-v" ""; do
    # shellcheck disable=SC2086
    identity="$(security find-identity $flags -p codesigning "$keychain" \
      | awk '/Developer ID Application/ {print $2; exit}' || true)"
    if [[ -n "$identity" ]]; then
      [[ "$flags" == "-v" ]] && sign_mode="runtime"
      break
    fi
  done
  if [[ -z "$identity" ]]; then
    for flags in "-v" ""; do
      # shellcheck disable=SC2086
      identity="$(security find-identity $flags -p codesigning "$keychain" \
        | awk '$1 ~ /^[0-9]+\)$/ && $2 ~ /^[0-9A-F]{40}$/ {print $2; exit}' || true)"
      [[ -n "$identity" ]] && break
    done
    [[ -n "$identity" ]] && echo "warning: no 'Developer ID Application' identity found, using first available identity"
  fi
  if [[ -z "$identity" ]]; then
    echo "No code signing identity found in the .p12 certificate (check it contains the private key and is not expired)" >&2
    exit 1
  fi
  echo "Using signing identity: $identity (mode: $sign_mode)"
  if [[ "$sign_mode" != "runtime" ]]; then
    echo "note: identity is not a trusted Developer ID; signing WITHOUT hardened runtime so frameworks load (no notarization possible)."
  fi

  echo "Signing app bundle (inside-out): $app_path"
  sign_bundle_inside_out "$app_path" "$identity" "$sign_mode"

  verify_bundle_signature "$app_path" strict
  echo "App signed successfully."
}

# Ad-hoc sign (no Apple certificate). Every item ends up with no Team ID, which
# is consistent and therefore passes library validation.
adhoc_sign_app() {
  local app_path="$1"
  if [[ ! -d "$app_path" ]]; then
    echo "App bundle not found: $app_path"
    exit 1
  fi
  echo "Cleaning extended attributes..."
  xattr -cr "$app_path" || true
  echo "Ad-hoc signing $app_path ..."
  codesign --force --deep --sign - "$app_path"
  verify_bundle_signature "$app_path" adhoc
  echo "Ad-hoc signature applied (not suitable for professional distribution)."
}

# Print every Mach-O regular file (not symlinks) under a directory.
list_macho_files() {
  local root="$1"
  find "$root" -type f -print0 | while IFS= read -r -d '' f; do
    if file -b "$f" | grep -q 'Mach-O'; then
      printf '%s\n' "$f"
    fi
  done
}

# Sort paths deepest-first (more path components first).
sort_deepest_first() {
  awk '{ n = gsub("/", "/"); printf "%d\t%s\n", n, $0 }' | sort -rn | cut -f2-
}

# Sign every nested Mach-O and bundle first, the .app last, always with the same
# identity. Never uses --deep, so no nested item can keep a foreign signature
# (e.g. FlutterMacOS.framework signed with another Team ID).
sign_bundle_inside_out() {
  local app_path="$1"
  local identity="$2"
  local mode="${3:-runtime}"   # runtime => hardened runtime + secure timestamp
  local main_exe
  main_exe="$(bundle_main_executable "$app_path")" || {
    echo "Could not resolve the main executable of $app_path" >&2
    exit 1
  }

  local opts=(--force --sign "$identity")
  if [[ "$mode" == "runtime" ]]; then
    opts+=(--options runtime --timestamp)
  fi

  echo "Removing existing signatures..."
  xattr -cr "$app_path" || true
  local item
  while IFS= read -r item; do
    codesign --remove-signature "$item" >/dev/null 2>&1 || true
  done < <({ list_macho_files "$app_path"; \
             find "$app_path/Contents" -type d \( -name '*.framework' -o -name '*.xpc' -o -name '*.bundle' -o -name '*.app' \) ; } | sort_deepest_first)

  echo "Signing nested Mach-O files..."
  while IFS= read -r item; do
    [[ "$item" == "$main_exe" ]] && continue
    echo "  sign: ${item#"$app_path"/}"
    codesign "${opts[@]}" "$item"
  done < <(list_macho_files "$app_path/Contents" | sort_deepest_first)

  echo "Signing nested bundles..."
  while IFS= read -r item; do
    echo "  sign: ${item#"$app_path"/}"
    codesign "${opts[@]}" "$item"
  done < <(find "$app_path/Contents" -type d \( -name '*.framework' -o -name '*.xpc' -o -name '*.bundle' -o -name '*.app' \) | sort_deepest_first)

  echo "Signing app bundle..."
  local app_opts=("${opts[@]}")
  if [[ -n "${ENTITLEMENTS_FILE:-}" && -f "${ENTITLEMENTS_FILE}" ]]; then
    echo "  using entitlements: $ENTITLEMENTS_FILE"
    app_opts+=(--entitlements "$ENTITLEMENTS_FILE")
  fi
  codesign "${app_opts[@]}" "$app_path"
}

# Fail when the bundle mixes Team IDs (or signed with unsigned/ad-hoc items),
# when the signature is invalid, or when dyld cannot load the frameworks.
# mode: strict (also run spctl) | adhoc
verify_bundle_signature() {
  local app_path="$1"
  local mode="${2:-strict}"

  echo "Verifying signature of every Mach-O (TeamIdentifier)..."
  local f team teams=""
  while IFS= read -r f; do
    team="$(codesign -dv --verbose=2 "$f" 2>&1 | sed -n 's/^TeamIdentifier=//p' | head -n1)"
    [[ -n "$team" ]] || team="UNSIGNED"
    printf '  %-14s %s\n' "$team" "${f#"$app_path"/}"
    teams+="$team"$'\n'
  done < <(list_macho_files "$app_path")

  local distinct
  distinct="$(printf '%s' "$teams" | sort -u | grep -c . || true)"
  if [[ "$distinct" -ne 1 ]]; then
    echo "::error::Mixed Team IDs inside $app_path ($(printf '%s' "$teams" | sort -u | paste -sd, -)). dyld would refuse to load the frameworks." >&2
    exit 1
  fi
  if [[ "$(printf '%s' "$teams" | sort -u)" == "UNSIGNED" ]]; then
    echo "::error::Found unsigned Mach-O files in $app_path" >&2
    exit 1
  fi

  # Hardened runtime + no Team ID = dyld "different Team IDs" on end-user Macs
  # (the launch smoke test on the CI runner does not always catch it).
  local main_exe_check
  if main_exe_check="$(bundle_main_executable "$app_path")"; then
    local info
    info="$(codesign -dv --verbose=2 "$main_exe_check" 2>&1 || true)"
    if grep -q 'flags=.*runtime' <<<"$info" && ! grep -q '^TeamIdentifier=[A-Z0-9]\{10\}$' <<<"$info"; then
      echo "::error::Main executable uses hardened runtime but has no Team ID; frameworks would fail to load on user Macs." >&2
      exit 1
    fi
  fi

  codesign --verify --deep --strict --verbose=2 "$app_path"
  if [[ "$mode" == "strict" ]]; then
    spctl -a -vv "$app_path" 2>&1 || true
  fi

  smoke_test_launch "$app_path"
}

# Start the main executable briefly to catch dyld failures
# ("Library not loaded", Team ID mismatch) before the DMG is published.
smoke_test_launch() {
  local app_path="$1"
  [[ "${SKIP_LOAD_TEST:-0}" == "1" ]] && return 0
  local main_exe
  main_exe="$(bundle_main_executable "$app_path")" || return 0
  local log
  log="$(mktemp)"
  echo "Launch smoke test: $main_exe"
  "$main_exe" >"$log" 2>&1 &
  local pid=$!
  local i
  for i in 1 2 3 4 5 6 7 8; do
    kill -0 "$pid" >/dev/null 2>&1 || break
    sleep 1
  done
  kill "$pid" >/dev/null 2>&1 || true
  wait "$pid" >/dev/null 2>&1 || true
  if grep -qE 'Library not loaded|different Team IDs|code signature .* not valid' "$log"; then
    echo "::error::dyld failed to load the app:" >&2
    cat "$log" >&2
    rm -f "$log"
    exit 1
  fi
  rm -f "$log"
  echo "Launch smoke test passed (no dyld/library validation errors)."
}

# Print the path of the main Mach-O executable inside an .app bundle.
bundle_main_executable() {
  local app_path="$1"
  local plist="$app_path/Contents/Info.plist"
  local exe
  [[ -f "$plist" ]] || return 1
  exe="$(python3 - "$plist" <<'PY'
import plistlib, sys
with open(sys.argv[1], 'rb') as f:
    print(plistlib.load(f).get('CFBundleExecutable', ''))
PY
)"
  [[ -n "$exe" ]] || return 1
  printf '%s\n' "$app_path/Contents/MacOS/$exe"
}

notarize_dmg() {
  local dmg_path="$1"
  local api_key_file="$2"

  if [[ ! -f "$dmg_path" ]]; then
    echo "DMG not found: $dmg_path"
    exit 1
  fi
  if [[ ! -f "$api_key_file" ]]; then
    echo "App Store Connect API key file not found: $api_key_file"
    exit 1
  fi

  echo "Submitting DMG for notarization: $dmg_path"
  "$RCODESIGN_BIN" notary-submit \
    --api-key-file "$api_key_file" \
    --wait \
    --staple \
    "$dmg_path"

  # notary-submit --wait already fails when Apple rejects the DMG. These checks
  # are informational: `rcodesign verify` rejects non-Mach-O files such as DMGs.
  echo "Stapled ticket / signature info:"
  "$RCODESIGN_BIN" print-signature-info "$dmg_path" >/dev/null 2>&1 \
    || echo "warning: could not read signature info from $dmg_path"
  xcrun stapler validate "$dmg_path" 2>&1 || echo "warning: stapler validate did not pass"
  spctl -a -vv -t open --context context:primary-signature "$dmg_path" 2>&1 || true
  echo "DMG notarized and stapled successfully."
}

install_rcodesign() {
  if command -v "$RCODESIGN_BIN" >/dev/null 2>&1; then
    return
  fi

  # Install into a user-writable directory: no sudo, and no dependency on
  # /usr/local/bin existing or being writable on the runner.
  local install_dir="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/rcodesign-bin"
  local name="apple-codesign-${RCODESIGN_VERSION}-macos-universal"
  local tmp
  tmp=$(mktemp -d)

  echo "Installing rcodesign ${RCODESIGN_VERSION} into ${install_dir}..."
  mkdir -p "$install_dir"
  curl -fsSL --retry 5 --retry-delay 5 --retry-all-errors \
    -o "$tmp/apple-codesign.tar.gz" \
    "https://github.com/indygreg/apple-platform-rs/releases/download/apple-codesign%2F${RCODESIGN_VERSION}/${name}.tar.gz"
  tar -zxf "$tmp/apple-codesign.tar.gz" -C "$tmp"
  install -m 0755 "$tmp/${name}/rcodesign" "$install_dir/rcodesign"
  rm -rf "$tmp"

  RCODESIGN_BIN="$install_dir/rcodesign"
  "$RCODESIGN_BIN" --version
}

case "$ACTION" in
  sign)
    require_args 3 "$#"
    sign_app "$1" "$2" "$3"
    ;;
  adhoc)
    require_args 1 "$#"
    adhoc_sign_app "$1"
    ;;
  notarize)
    require_args 2 "$#"
    install_rcodesign
    notarize_dmg "$1" "$2"
    ;;
  *)
    usage
    exit 1
    ;;
esac
