#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_SHARE="${HOME}/.local/share/applications"
BIN_DIR="${HOME}/.local/bin"
DESKTOP_FILE="${APP_SHARE}/kryptos-core.desktop"

mkdir -p "${APP_SHARE}" "${BIN_DIR}"

echo "=== Kryptos Core installation for this user ==="

if command -v uv >/dev/null 2>&1 && [[ -f "${REPO_ROOT}/pyproject.toml" ]]; then
  echo "[1/3] Installing kryptos-core & kryptos-desktop via 'uv tool install'..."
  # Editable: the web UI, model catalog and prompts are read from this folder, so keep it after installing.
  uv tool install --force --editable "${REPO_ROOT}[ocr]"
elif [[ -x "${REPO_ROOT}/KryptosCore" ]]; then
  echo "[1/3] Linking extracted KryptosCore bundle into ${BIN_DIR}..."
  ln -sf "${REPO_ROOT}/KryptosCore" "${BIN_DIR}/kryptos-desktop"
else
  echo "[1/3] Installing with python3 -m pip --user..."
  python3 -m pip install --user --editable "${REPO_ROOT}[ocr]"
fi

EXEC_CMD="${BIN_DIR}/kryptos-desktop"
cat > "${DESKTOP_FILE}" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Kryptos Core
Comment=Local AI workspace
Exec=${EXEC_CMD}
Categories=Development;Utility;
Terminal=false
DESKTOP

echo "[2/3] Desktop entry registered at ${DESKTOP_FILE}"
echo "[3/3] Which window can be used:"
if python3 -c "import gi; gi.require_version('WebKit2', '4.1')" >/dev/null 2>&1; then
  echo "  - WebKit2GTK found: Kryptos Core opens its own window."
elif command -v chromium >/dev/null 2>&1 || command -v google-chrome >/dev/null 2>&1 || command -v chromium-browser >/dev/null 2>&1; then
  echo "  - Chromium or Chrome found: Kryptos Core opens in a separate browser window."
else
  echo "  - No WebKit2GTK or Chrome found: use 'kryptos-core serve' and 'kryptos-core chat'."
fi

echo ""
case ":${PATH}:" in
  *":${BIN_DIR}:"*) ;;
  *) echo "Note: ${BIN_DIR} is not in PATH. Add it, or run ${BIN_DIR}/kryptos-core directly."; echo "" ;;
esac
echo "Installed. Commands:"
echo "  kryptos-core doctor          # Graphics card, memory and engines"
echo "  kryptos-core models list     # Models that suit this computer"
echo "  kryptos-core serve           # Start the gateway without a window"
echo "  kryptos-desktop              # Open the window"
