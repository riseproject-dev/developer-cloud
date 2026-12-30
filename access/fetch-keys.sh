#!/usr/bin/env bash
# Render OpenSSH authorized_keys for a RISC-V Developer Cloud site.
#
# Usage:
#   ./access/fetch-keys.sh <site>
#       Global maintainers and <site> operators (humans only).
#       Use for infrastructure hosts at <site>.
#
#   ./access/fetch-keys.sh <site> --boards
#       The <site> keys above, plus <site> service accounts.
#       Use for base board OS images at <site>.
#
#   ./access/fetch-keys.sh <site> --board <board>
#       The <site> --boards keys above, plus timed guests whose grant for
#       <board> is active right now. Each guest key carries an OpenSSH
#       expiry-time. Use only for the named board, never for a base image.
#
#   ./access/fetch-keys.sh --global-only
#       Global maintainers only.
#
# Nothing is printed unless every fetch and check succeeds, so a failed run
# never leaves a partial key list. Write to a temporary file on the same
# filesystem and move it into place rather than redirecting straight into
# authorized_keys.

set -euo pipefail
export LC_ALL=C

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

HANDLE_RE='^[A-Za-z0-9]([A-Za-z0-9-]{0,37}[A-Za-z0-9])?$'
NAME_RE='^[a-z0-9][a-z0-9-]*$'
TIME_RE='^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'
KEY_TYPES='ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com'
BARE_KEY_RE="^(${KEY_TYPES}) [A-Za-z0-9+/]+={0,3}\$"
COMMENTED_KEY_RE="^(${KEY_TYPES}) [A-Za-z0-9+/]+={0,3}( .*)?\$"

usage() {
  sed -n '2,24p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

die() {
  echo "Error: $*" >&2
  exit 1
}

SITE=""
BOARD=""
BOARDS=0
GLOBAL_ONLY=0
while (($#)); do
  case "$1" in
    -h | --help)
      usage
      exit 0
      ;;
    --global-only)
      GLOBAL_ONLY=1
      ;;
    --boards)
      BOARDS=1
      ;;
    --board)
      [[ $# -ge 2 ]] || die "--board needs a board name"
      BOARD="$2"
      shift
      ;;
    -*)
      die "unknown option '$1' (see --help)"
      ;;
    *)
      [[ -z "$SITE" ]] || die "only one site may be given"
      SITE="$1"
      ;;
  esac
  shift
done

if ((GLOBAL_ONLY)); then
  [[ -z "$SITE" && -z "$BOARD" && "$BOARDS" -eq 0 ]] ||
    die "--global-only cannot be combined with a site, --boards, or --board"
else
  [[ -n "$SITE" ]] || die "a site is required (or pass --global-only); see --help"
  [[ "$SITE" =~ $NAME_RE ]] || die "invalid site name '${SITE}'"
  [[ -f "${SCRIPT_DIR}/sites/${SITE}.txt" ]] || die "unknown site '${SITE}' (missing access/sites/${SITE}.txt)"
  if ((BOARDS)) && [[ -n "$BOARD" ]]; then
    die "--boards cannot be combined with --board"
  fi
  if [[ -n "$BOARD" ]]; then
    [[ "$BOARD" =~ $NAME_RE ]] || die "invalid board name '${BOARD}'"
  fi
fi

OUT=""
KEY_COUNT=0
SEEN=" "
HANDLES=()

# Reads one GitHub handle per line into HANDLES.
read_handles() {
  local file="$1" line handle extra
  HANDLES=()
  [[ -f "$file" ]] || die "missing roster ${file}"
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%%#*}"
    line="${line//$'\r'/}"
    handle=""
    extra=""
    read -r handle extra <<< "$line" || true
    [[ -n "$handle" ]] || continue
    [[ -z "$extra" ]] || die "${file}: expected one handle per line, got '${line}'"
    [[ "$handle" =~ $HANDLE_RE ]] || die "${file}: invalid GitHub handle '${handle}'"
    HANDLES+=("$handle")
  done < "$file"
}

# Fetches a user's public keys from GitHub and appends them to OUT.
# An optional second argument is prepended to each line as key options.
append_user_keys() {
  local user="$1" options="${2:-}" keys line count=0
  keys="$(curl -fsS --proto '=https' --tlsv1.2 --connect-timeout 10 --max-time 30 \
    --retry 3 --retry-delay 2 "https://github.com/${user}.keys")" ||
    die "could not fetch keys for GitHub user '${user}'"
  while IFS= read -r line; do
    line="${line//$'\r'/}"
    [[ -n "$line" ]] || continue
    [[ "$line" =~ $BARE_KEY_RE ]] || die "unexpected key line from GitHub for '${user}'"
    OUT+="${options:+${options} }${line} ${user}"$'\n'
    count=$((count + 1))
  done <<< "$keys"
  if ((count == 0)); then
    echo "Warning: GitHub user '${user}' has no public SSH keys" >&2
  fi
  KEY_COUNT=$((KEY_COUNT + count))
}

append_roster() {
  local file="$1" handle lower
  read_handles "$file"
  for handle in ${HANDLES[@]+"${HANDLES[@]}"}; do
    lower="$(printf '%s' "$handle" | tr '[:upper:]' '[:lower:]')"
    case "$SEEN" in *" ${lower} "*) continue ;; esac
    SEEN+="${lower} "
    OUT+="# github:@${handle}"$'\n'
    append_user_keys "$handle"
  done
}

append_service_accounts() {
  local file="$1" line header=0
  [[ -f "$file" ]] || return 0
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line//$'\r'/}"
    [[ "$line" =~ ^[[:space:]]*(#.*)?$ ]] && continue
    [[ "$line" =~ $COMMENTED_KEY_RE ]] ||
      die "${file}: each line must be a public key with no options"
    if ((header == 0)); then
      OUT+="# service-accounts:${SITE}"$'\n'
      header=1
    fi
    OUT+="${line}"$'\n'
    KEY_COUNT=$((KEY_COUNT + 1))
  done < "$file"
}

# Prints one "github_username|site|board|starts_at|expires_at" line per guest entry.
# Accepts only the flat list-of-entries layout shown in timed-ssh-guests.yaml.
parse_guests() {
  awk '
    function fail(msg) {
      printf "line %d: %s\n", NR, msg > "/dev/stderr"
      bad = 1
      exit 1
    }
    function flush() {
      if (open) {
        printf "%s|%s|%s|%s|%s\n", f["github_username"], f["site"], f["board"], f["starts_at"], f["expires_at"]
      }
      open = 0
      delete f
    }
    { sub(/\r$/, ""); sub(/[[:space:]]*#.*$/, "") }
    /^[[:space:]]*$/ { next }
    /^guests:[[:space:]]*(\[\])?[[:space:]]*$/ { next }
    /^[[:space:]]*-[[:space:]]+/ {
      flush()
      open = 1
      sub(/^[[:space:]]*-[[:space:]]+/, "")
    }
    {
      if (!open) fail("expected a list entry starting with \"- github_username:\"")
      sub(/^[[:space:]]+/, "")
      i = index($0, ":")
      if (i == 0) fail("expected \"key: value\"")
      k = substr($0, 1, i - 1)
      v = substr($0, i + 1)
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", v)
      if ((v ~ /^".*"$/) || (v ~ /^\047.*\047$/)) v = substr(v, 2, length(v) - 2)
      if (k !~ /^(github_username|site|board|starts_at|expires_at|approved_by)$/) fail("unknown field \"" k "\"")
      f[k] = v
    }
    END { if (!bad) flush() }
  ' "$1"
}

# Returns 0 if a YYYY-MM-DDTHH:MM:SSZ timestamp is a valid UTC date and time.
is_valid_utc_time() {
  local ts="$1" parsed
  if parsed="$(date -u -d "$ts" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null)"; then
    [[ "$parsed" == "$ts" ]]
  elif parsed="$(date -u -j -f '%Y-%m-%dT%H:%M:%SZ' "$ts" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null)"; then
    [[ "$parsed" == "$ts" ]]
  else
    return 1
  fi
}

# Appends guests whose grant for SITE and BOARD is active now.
append_active_guests() {
  local file="$1" parsed now github site board starts expires extra digits
  [[ -f "$file" ]] || die "missing ${file}"
  parsed="$(parse_guests "$file")" || die "could not parse ${file}"
  now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  while IFS='|' read -r github site board starts expires extra; do
    [[ -n "${github}${site}${board}${starts}${expires}" ]] || continue
    [[ -z "$extra" && "$github" =~ $HANDLE_RE && "$site" =~ $NAME_RE &&
      "$board" =~ $NAME_RE && "$starts" =~ $TIME_RE && "$expires" =~ $TIME_RE ]] ||
      die "${file}: invalid guest entry for '${github}'"
    [[ -f "${SCRIPT_DIR}/sites/${site}.txt" ]] ||
      die "${file}: unknown site '${site}' for '${github}' (missing access/sites/${site}.txt)"
    is_valid_utc_time "$starts" && is_valid_utc_time "$expires" ||
      die "${file}: invalid UTC timestamp for '${github}'"
    [[ "$starts" < "$expires" ]] ||
      die "${file}: expires_at must be after starts_at for '${github}'"
    [[ "$site" == "$SITE" && "$board" == "$BOARD" ]] || continue
    [[ ! "$now" < "$starts" && "$now" < "$expires" ]] || continue
    digits="${expires//[^0-9]/}"
    OUT+="# timed-guest:@${github} board=${board} expires=${expires}"$'\n'
    append_user_keys "$github" "expiry-time=\"${digits}Z\""
  done <<< "$parsed"
}

append_roster "${SCRIPT_DIR}/global-maintainers.txt"

if [[ -n "$SITE" ]]; then
  append_roster "${SCRIPT_DIR}/sites/${SITE}.txt"
  if ((BOARDS)) || [[ -n "$BOARD" ]]; then
    append_service_accounts "${SCRIPT_DIR}/service-accounts/${SITE}.keys"
  fi
  if [[ -n "$BOARD" ]]; then
    append_active_guests "${SCRIPT_DIR}/timed-ssh-guests.yaml"
  fi
fi

((KEY_COUNT > 0)) || die "no keys resolved"
printf '%s' "$OUT"
