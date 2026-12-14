#!/usr/bin/env bash
# ==============================================================================
# install-tiiny.sh — Zero-Root Native Installer for Tiiny Appliances & Linux
#
# Runs 100% in user space. Requires NO root, NO sudo, and NO Docker.
# Downloads the pinned public release ZipApp, verifies its SHA-256 hash and
# reported version (fail-closed), provisions a local Tiiny config referencing
# credentials by env-var name only, and supervises via systemd --user.
# ==============================================================================
set -euo pipefail

UA_VERSION="0.10.30"
UA_PYZ_SHA256="a80dc51a124a2b85e3069d9513c029a571001ab2eb65f06f6f71d4e8883630d2"
UA_PYZ_URL="https://github.com/garciacionet-alt/AI_Articles/releases/download/uncommon-agency-v${UA_VERSION}/uncommon-agency-${UA_VERSION}.pyz"

PORT="${UA_PORT:-8770}"
BIN_DIR="${HOME}/.local/bin"
CONF_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/uncommon-agency"
STATE_DIR="${HOME}/.local/share/uncommon-agency"
SYSTEMD_USER_DIR="${HOME}/.config/systemd/user"
PYZ_TARGET="${BIN_DIR}/uncommon-agency"
CONFIG_FILE="${CONF_DIR}/config.json"
ENV_FILE="${CONF_DIR}/env"

echo "=================================================================="
echo "Uncommon Agency v${UA_VERSION} — Zero-Root Native Installer"
echo "=================================================================="
echo ""
echo "Before you begin — details you may want handy after install:"
echo "  • Tiiny appliance(s):  a short name, IP address (for any additional"
echo "                         Tiinys), and your TiinyOS API / bearer token"
echo "                         (TiinyOS Settings -> API key, or"
echo "                         'tiiny auth key --device-address <ip>')."
echo "  • Cloud APIs (opt):    provider name(s) and API key env var names."
echo ""
echo "You do not need everything right now — you can add, edit, or change"
echo "any target, cloud fallback, or preference later in the app's"
echo "Settings tab (or via 'uncommon-agency --setup')."
echo ""

if [ -t 0 ] && [ "${UA_YES:-0}" != "1" ]; then
  while true; do
    printf "Ready to install? [C]ontinue / [W]ait / [Q]uit [C]: "
    read -r REPLY || REPLY="c"
    case "$(printf '%s' "${REPLY}" | tr '[:upper:]' '[:lower:]')" in
      ""|c|continue)
        break
        ;;
      w|wait)
        printf "Paused while you gather details. Press Enter to continue (or 'q' to quit): "
        read -r REPLY2 || REPLY2="c"
        case "$(printf '%s' "${REPLY2}" | tr '[:upper:]' '[:lower:]')" in
          q|quit)
            echo "Install cancelled — nothing was changed."
            exit 0
            ;;
        esac
        break
        ;;
      q|quit)
        echo "Install cancelled — nothing was changed."
        exit 0
        ;;
      *)
        echo "  Please enter C (continue), W (wait), or Q (quit)."
        ;;
    esac
  done
  echo ""
fi

# 1. Check required tools (fail closed)
if ! command -v python3 >/dev/null 2>&1; then
  echo "ERROR: python3 (3.9+) is required." >&2
  exit 1
fi
if ! command -v curl >/dev/null 2>&1; then
  echo "ERROR: curl is required." >&2
  exit 1
fi

PY_OK=$(python3 -c "import sys; print('1' if sys.version_info >= (3, 9) else '0')")
PY_VER=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
if [ "${PY_OK}" != "1" ]; then
  echo "ERROR: Python 3.9+ required, found ${PY_VER}." >&2
  exit 1
fi
echo "✓ Found Python ${PY_VER}"

sha256_file() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print $1}'
  else
    python3 -c "import hashlib, sys; print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())" "$1"
  fi
}

# 2. Setup directories
mkdir -p "${BIN_DIR}" "${CONF_DIR}" "${STATE_DIR}"

# 3. Download pinned public ZipApp and verify SHA-256 (fail closed)
TMP_PYZ="$(mktemp "${BIN_DIR}/.uncommon-agency.XXXXXX.pyz")"
trap 'rm -f "${TMP_PYZ}"' EXIT

echo "Downloading uncommon-agency-${UA_VERSION}.pyz..."
if ! curl -fsSL --retry 2 --max-time 60 -o "${TMP_PYZ}" "${UA_PYZ_URL}"; then
  echo "ERROR: Failed to download ${UA_PYZ_URL}" >&2
  exit 1
fi

ACTUAL_SHA="$(sha256_file "${TMP_PYZ}")"
if [ "${ACTUAL_SHA}" != "${UA_PYZ_SHA256}" ]; then
  echo "ERROR: SHA-256 mismatch for downloaded ZipApp!" >&2
  echo "  expected: ${UA_PYZ_SHA256}" >&2
  echo "  actual:   ${ACTUAL_SHA}" >&2
  exit 1
fi
echo "✓ Verified SHA-256 (${ACTUAL_SHA})"

chmod 0755 "${TMP_PYZ}"
mv -f "${TMP_PYZ}" "${PYZ_TARGET}"
trap - EXIT

# 4. Verify installed executable reports the exact pinned version (fail closed)
REPORTED_VER="$("${PYZ_TARGET}" --version)"
if [ "${REPORTED_VER}" != "${UA_VERSION}" ]; then
  echo "ERROR: Installed executable reported version '${REPORTED_VER}', expected '${UA_VERSION}'." >&2
  exit 1
fi
echo "✓ Installed ${PYZ_TARGET} (version ${REPORTED_VER})"

# 4b. Install companion console shims (uncommon-agency-doctor, uncommon-agency-reserve)
cat << EOF > "${BIN_DIR}/uncommon-agency-doctor"
#!/usr/bin/env bash
exec env PYTHONPATH="${PYZ_TARGET}\${PYTHONPATH:+:\$PYTHONPATH}" python3 -m uncommon_agency.tiiny_doctor "\$@"
EOF
chmod 0755 "${BIN_DIR}/uncommon-agency-doctor"

cat << EOF > "${BIN_DIR}/uncommon-agency-reserve"
#!/usr/bin/env bash
exec env PYTHONPATH="${PYZ_TARGET}\${PYTHONPATH:+:\$PYTHONPATH}" python3 -m uncommon_agency.tiiny_reserve "\$@"
EOF
chmod 0755 "${BIN_DIR}/uncommon-agency-reserve"
echo "✓ Installed companion commands: ${BIN_DIR}/uncommon-agency-doctor, ${BIN_DIR}/uncommon-agency-reserve"

# 5. Provision 0600 env file for credentials (referenced by name only; never inlined)
if [ ! -f "${ENV_FILE}" ]; then
  (
    umask 077
    cat << 'EOF' > "${ENV_FILE}"
# Uncommon Agency target credentials (mode 0600; never commit or share).
# Set TIINY_API_KEY to your TiinyOS API / bearer token:
#   - From TiinyOS Settings -> API key, or
#   - Via the Tiiny CLI: `tiiny auth key --device-address <appliance-ip>`
# Remove the leading `# ` on the line below, save, then restart the service:
#   systemctl --user restart uncommon-agency.service
# TIINY_API_KEY=
EOF
  )
  echo "✓ Created secret env file placeholder: ${ENV_FILE} (mode 0600)"
else
  echo "✓ Secret env file exists: ${ENV_FILE}"
fi

# 6. Provision local Tiiny configuration if missing (strictly local-only; no cloud secondary)
if [ ! -f "${CONFIG_FILE}" ]; then
  cat << 'EOF' > "${CONFIG_FILE}"
{
  "targets": {
    "local-tiiny": {
      "kind": "tiiny",
      "admin_url": "http://127.0.0.1:80",
      "base_url": "http://127.0.0.1:80/v1",
      "key_env": "TIINY_API_KEY",
      "priority": 10,
      "capabilities": ["chat", "vision"],
      "note": "Local Tiiny appliance (governed endpoint on port 80; set TIINY_API_KEY in env)"
    }
  },
  "policy": {
    "chat": {
      "primary": "local-tiiny"
    }
  },
  "auto_restore": true
}
EOF
  echo "✓ Created ${CONFIG_FILE} (local-only; no cloud fallback configured)"
else
  echo "✓ Configuration exists: ${CONFIG_FILE}"
fi

# 7. Supervise in user space (systemd --user on Linux/TiinyOS; optional skip for dry checks)
if [ "${UA_NO_START:-0}" = "1" ]; then
  echo "✓ UA_NO_START=1 set — skipped starting gateway."
  exit 0
fi

if command -v systemctl >/dev/null 2>&1 && systemctl --user status >/dev/null 2>&1; then
  echo "Configuring systemd user service..."
  mkdir -p "${SYSTEMD_USER_DIR}"
  cat << EOF > "${SYSTEMD_USER_DIR}/uncommon-agency.service"
[Unit]
Description=Uncommon Agency Control Plane (User Service)
After=network.target

[Service]
Type=simple
EnvironmentFile=-${ENV_FILE}
ExecStart=${PYZ_TARGET} --config ${CONFIG_FILE} --port ${PORT}
Restart=always
RestartSec=3
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now uncommon-agency.service
  systemctl --user restart uncommon-agency.service
  echo "✓ Enabled and started systemd user service: uncommon-agency.service"
else
  echo "systemctl --user not available; starting user background process..."
  # Load env file if present without printing values
  if [ -f "${ENV_FILE}" ]; then
    set -a
    # shellcheck disable=SC1090
    . "${ENV_FILE}"
    set +a
  fi
  nohup "${PYZ_TARGET}" --config "${CONFIG_FILE}" --port "${PORT}" > "${STATE_DIR}/uncommon-agency.log" 2>&1 &
  echo "✓ Started background process (PID: $!, log: ${STATE_DIR}/uncommon-agency.log)"
fi

# 8. Verify health AND exact version (fail closed)
echo "Verifying gateway on http://127.0.0.1:${PORT}/mesh/health ..."
HEALTH=""
for _i in 1 2 3 4 5 6 7 8 9 10; do
  HEALTH=$(curl -fsS --max-time 3 "http://127.0.0.1:${PORT}/mesh/health" 2>/dev/null || true)
  if echo "${HEALTH}" | grep -q '"ok": true' && echo "${HEALTH}" | grep -q "\"version\": \"${UA_VERSION}\""; then
    break
  fi
  sleep 1
done

if echo "${HEALTH}" | grep -q '"ok": true' && echo "${HEALTH}" | grep -q "\"version\": \"${UA_VERSION}\""; then
  echo "=================================================================="
  echo "SUCCESS: Uncommon Agency v${UA_VERSION} is running on http://127.0.0.1:${PORT}"
  echo "  Health:  ${HEALTH}"
  echo "  Panel:   http://127.0.0.1:${PORT}/ui"
  echo "  Config:  ${CONFIG_FILE}"
  echo "  Secrets: ${ENV_FILE} (set TIINY_API_KEY to your TiinyOS API token and restart service)"
  echo "  Wizard:  ${PYZ_TARGET} --setup --config ${CONFIG_FILE}"
  echo ""
  echo "  Next steps — connect your AI agent:"
  echo "    1. Export the agent skill into your harness's skills folder:"
  echo "         ${PYZ_TARGET} skill export <skills-dir>"
  echo "       (add --all to also export AGENT-GUIDE.md, ADAPTERS.md, CONFIGURING-OTHER-AGENTS.md)"
  echo "    2. Issue each agent its own scoped key:"
  echo "         ${PYZ_TARGET} agent issue my-agent --scope route --scope read"
  echo "    3. Hermes Agent users: run '${PYZ_TARGET} hermes setup'"
  echo "       Other harnesses: see CONFIGURING-OTHER-AGENTS.md and ADAPTERS.md (manual setup)."
  echo ""
  echo "  Note:    Zero-root user-space install. If a TiinyOS upgrade wipes"
  echo "           user space, simply re-run this installer."
  echo "=================================================================="
else
  echo "ERROR: Gateway did not report healthy version ${UA_VERSION} on port ${PORT}." >&2
  echo "  Last health response: ${HEALTH:-<none>}" >&2
  echo "  Check logs: journalctl --user -u uncommon-agency.service -n 50" >&2
  echo "           or ${STATE_DIR}/uncommon-agency.log" >&2
  exit 1
fi
