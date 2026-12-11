#!/bin/sh
# Sourced at the end of /etc/bash.bashrc for Orin PC interactive terminal logging.

case "$-" in
  *i*) ;;
  *) return 0 ;;
esac

if [ -z "${DISPLAY:-}" ]; then
  return 0
fi

if [ "$(id -u)" -eq 0 ]; then
  return 0
fi

if [ -n "${ORIN_PC_TERM_LOG:-}" ]; then
  return 0
fi

if [ -n "${BASH_EXECUTION_STRING:-}" ]; then
  return 0
fi

if [ ! -t 0 ] || [ ! -t 1 ]; then
  return 0
fi

if ! command -v script >/dev/null 2>&1; then
  return 0
fi

_orin_term_dir="$HOME/.orin-pc/term"
mkdir -p "$_orin_term_dir" 2>/dev/null || return 0
chmod 700 "$HOME/.orin-pc" "$_orin_term_dir" 2>/dev/null || true

# Rotate terminal logs: keep at most 19 previous logs (20 including the new one)
# and cap each retained log to 2 MiB (2097152 bytes).
_orin_max_prev=19
_orin_max_bytes=2097152
_orin_idx=0
for _orin_f in $(ls -1t "$_orin_term_dir"/*.log 2>/dev/null); do
  [ -f "$_orin_f" ] || continue
  _orin_idx=$((_orin_idx + 1))
  if [ "$_orin_idx" -gt "$_orin_max_prev" ]; then
    rm -f "$_orin_f" 2>/dev/null || true
  else
    _orin_sz=$(wc -c < "$_orin_f" 2>/dev/null || echo 0)
    if [ "${_orin_sz:-0}" -gt "$_orin_max_bytes" ]; then
      _orin_tmp="${_orin_f}.rot.$$"
      if tail -c "$_orin_max_bytes" "$_orin_f" > "$_orin_tmp" 2>/dev/null; then
        mv -f "$_orin_tmp" "$_orin_f" 2>/dev/null || rm -f "$_orin_tmp" 2>/dev/null || true
      else
        rm -f "$_orin_tmp" 2>/dev/null || true
      fi
    fi
  fi
done
unset _orin_max_prev _orin_max_bytes _orin_idx _orin_f _orin_sz _orin_tmp

export ORIN_PC_TERM_LOG="$_orin_term_dir/$(date +%s)-$$.log"
unset _orin_term_dir

exec script -q -f "$ORIN_PC_TERM_LOG"
