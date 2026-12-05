#!/usr/bin/env bash
set -euo pipefail

RIPGREP_VERSION="14.1.1"
RIPGREP_TARGET="x86_64-unknown-linux-musl"
RIPGREP_ARCHIVE="ripgrep-${RIPGREP_VERSION}-${RIPGREP_TARGET}.tar.gz"
RIPGREP_URL="https://github.com/BurntSushi/ripgrep/releases/download/${RIPGREP_VERSION}/${RIPGREP_ARCHIVE}"
RIPGREP_SHA256="4cf9f2741e6c465ffdb7c26f38056a59e2a2544b51f7cc128ef28337eeae4d8e"
EXPECTED_MEMBER="ripgrep-${RIPGREP_VERSION}-${RIPGREP_TARGET}/rg"

FORCE=0
if [ "${1:-}" = "--force" ]; then
  FORCE=1
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENDOR_DIR="$ROOT/packaging/vendor/ripgrep"
TARGET_BINARY="$VENDOR_DIR/rg"
VERSION_FILE="$VENDOR_DIR/.version"

sha256_file() {
  sha256sum "$1" | awk '{print $1}'
}

check_ripgrep_version() {
  local bin_path="$1"
  local output=""
  if ! output="$("$bin_path" --version 2>/dev/null)"; then
    return 1
  fi
  local first_line="${output%%$'\n'*}"
  first_line="${first_line%$'\r'}"
  case "$first_line" in
    "ripgrep ${RIPGREP_VERSION}"|"ripgrep ${RIPGREP_VERSION} "*)
      printf '%s\n' "$first_line"
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

if [ "$FORCE" -ne 1 ] && [ -f "$TARGET_BINARY" ] && [ ! -L "$TARGET_BINARY" ] && [ -x "$TARGET_BINARY" ] && [ -s "$TARGET_BINARY" ] && [ -f "$VERSION_FILE" ] && [ ! -L "$VERSION_FILE" ]; then
  CURRENT_STAMP="$(tr -d '\r\n' < "$VERSION_FILE" 2>/dev/null || true)"
  STORED_VER=""
  STORED_ARCHIVE_SHA=""
  STORED_BIN_SHA=""
  EXTRA_FIELDS=""
  read -r STORED_VER STORED_ARCHIVE_SHA STORED_BIN_SHA EXTRA_FIELDS <<< "$CURRENT_STAMP" || true
  if [ -z "$EXTRA_FIELDS" ] \
    && [ "$STORED_VER" = "$RIPGREP_VERSION" ] \
    && [ "$STORED_ARCHIVE_SHA" = "$RIPGREP_SHA256" ] \
    && [[ "$STORED_BIN_SHA" =~ ^[0-9a-f]{64}$ ]]; then
    ACTUAL_BIN_SHA="$(sha256_file "$TARGET_BINARY" 2>/dev/null || true)"
    if [ "$ACTUAL_BIN_SHA" = "$STORED_BIN_SHA" ] && check_ripgrep_version "$TARGET_BINARY" >/dev/null; then
      echo "ripgrep ${RIPGREP_VERSION} already present at ${TARGET_BINARY}"
      exit 0
    fi
  fi
  echo "Cached ripgrep failed integrity/version check; reinstalling..." >&2
fi

DOWNLOAD_DIR="$(mktemp -d)"
EXTRACT_DIR="$(mktemp -d)"
STAGED_BINARY=""
STAGED_VERSION=""

cleanup() {
  rm -rf "$DOWNLOAD_DIR" "$EXTRACT_DIR"
  if [ -n "$STAGED_BINARY" ]; then
    rm -f "$STAGED_BINARY"
  fi
  if [ -n "$STAGED_VERSION" ]; then
    rm -f "$STAGED_VERSION"
  fi
}
trap cleanup EXIT

ARCHIVE_PATH="$DOWNLOAD_DIR/$RIPGREP_ARCHIVE"
echo "Downloading ripgrep ${RIPGREP_VERSION} from ${RIPGREP_URL}"
curl -fsSL "$RIPGREP_URL" -o "$ARCHIVE_PATH"

printf '%s  %s\n' "$RIPGREP_SHA256" "$ARCHIVE_PATH" | sha256sum -c -

ARCHIVE_ENTRIES="$(tar -tzf "$ARCHIVE_PATH")"
MEMBER_FOUND=0
while IFS= read -r entry; do
  entry="${entry%$'\r'}"
  case "$entry" in
    /*|[A-Za-z]:*|*"\\"*|".."|"../"*|*"/.."|*"/../"*)
      echo "Refusing unsafe archive member path: ${entry}" >&2
      exit 1
      ;;
  esac
  if [ "$entry" = "$EXPECTED_MEMBER" ]; then
    MEMBER_FOUND=$((MEMBER_FOUND + 1))
  fi
done <<< "$ARCHIVE_ENTRIES"

if [ "$MEMBER_FOUND" -ne 1 ]; then
  echo "Expected exact archive member '${EXPECTED_MEMBER}' not found (matches=${MEMBER_FOUND}) inside ${RIPGREP_ARCHIVE}." >&2
  exit 1
fi

MEMBER_LISTING="$(tar -tvzf "$ARCHIVE_PATH" -- "$EXPECTED_MEMBER")"
MEMBER_LINE="${MEMBER_LISTING%%$'\n'*}"
case "$MEMBER_LINE" in
  -*)
    ;;
  *)
    echo "Refusing non-regular archive member '${EXPECTED_MEMBER}': ${MEMBER_LINE}" >&2
    exit 1
    ;;
esac

tar -xzf "$ARCHIVE_PATH" -C "$EXTRACT_DIR" -- "$EXPECTED_MEMBER"

EXTRACTED_BINARY="$EXTRACT_DIR/$EXPECTED_MEMBER"
if [ ! -f "$EXTRACTED_BINARY" ] || [ -L "$EXTRACTED_BINARY" ] || [ ! -s "$EXTRACTED_BINARY" ]; then
  echo "Extracted ripgrep binary is missing, empty, or a symlink: ${EXTRACTED_BINARY}" >&2
  exit 1
fi
chmod +x "$EXTRACTED_BINARY"

if ! VERSION_OUTPUT="$(check_ripgrep_version "$EXTRACTED_BINARY")"; then
  echo "Extracted ripgrep failed --version self-check (expected prefix 'ripgrep ${RIPGREP_VERSION}')." >&2
  exit 1
fi

BINARY_SHA256="$(sha256_file "$EXTRACTED_BINARY")"
NEW_STAMP="${RIPGREP_VERSION} ${RIPGREP_SHA256} ${BINARY_SHA256}"

mkdir -p "$VENDOR_DIR"
STAGED_BINARY="$VENDOR_DIR/.rg.tmp.$$"
STAGED_VERSION="$VENDOR_DIR/.version.tmp.$$"

install -m 0755 "$EXTRACTED_BINARY" "$STAGED_BINARY"
printf '%s' "$NEW_STAMP" > "$STAGED_VERSION"

mv -f "$STAGED_BINARY" "$TARGET_BINARY"
STAGED_BINARY=""
mv -f "$STAGED_VERSION" "$VERSION_FILE"
STAGED_VERSION=""

echo "Verified bundled ripgrep: ${VERSION_OUTPUT}"
