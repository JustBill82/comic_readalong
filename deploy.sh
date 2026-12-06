#!/usr/bin/env bash
# Copy finished read-along PDFs to a remote Linux PC over SSH and create an app-grid launcher
# for each book that opens straight into Okular presentation mode (which plays page-open sounds).
#
# Required environment variables:
#   COMIC_REMOTE_HOST   e.g. reader@192.168.1.50
#   COMIC_REMOTE_DEST   remote folder for PDFs, e.g. /home/reader/Documents/Comics
# Optional:
#   COMIC_SSH_KEY       path to SSH private key
#   COMIC_PYTHON        Python interpreter with pymupdf installed (default: .venv/bin/python or python3)
#
# Usage:
#   ./deploy.sh         deploy every out/*.pdf except pilots and tests
#   ./deploy.sh -n      dry run
set -euo pipefail

: "${COMIC_REMOTE_HOST:?Set COMIC_REMOTE_HOST (e.g. reader@192.168.1.50)}"
: "${COMIC_REMOTE_DEST:?Set COMIC_REMOTE_DEST (e.g. /home/reader/Documents/Comics)}"

SSH_OPTS=(-o StrictHostKeyChecking=yes -o ConnectTimeout=5)
if [ -n "${COMIC_SSH_KEY:-}" ]; then
  SSH_OPTS+=(-i "$COMIC_SSH_KEY")
fi
SSH=(ssh "${SSH_OPTS[@]}" "$COMIC_REMOTE_HOST")

cd "$(dirname "$(realpath "$0")")"
OUT="$PWD/out"
PY="${COMIC_PYTHON:-}"
if [ -z "$PY" ]; then
  if [ -x "$PWD/.venv/bin/python" ]; then PY="$PWD/.venv/bin/python"; else PY="python3"; fi
fi
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
DRY=""; [[ "${1:-}" == "-n" ]] && DRY=--dry-run

mapfile -t books < <(find "$OUT" -maxdepth 1 -name '*.pdf' ! -name 'pilot_*' ! -name 'test_*' ! -name '*.images.pdf' | sort)
(( ${#books[@]} )) || { echo "no finished PDFs in $OUT"; exit 1; }

"${SSH[@]}" true || { echo "Remote host $COMIC_REMOTE_HOST is not reachable"; exit 1; }
"${SSH[@]}" "mkdir -p '$COMIC_REMOTE_DEST' ~/.local/share/applications ~/.local/share/icons/comics"
rsync -av $DRY --partial -e "ssh ${SSH_OPTS[*]}" "${books[@]}" "$COMIC_REMOTE_HOST:$COMIC_REMOTE_DEST/"
[[ -n "$DRY" ]] && exit 0

# Prefer the Flatpak Okular if available; install per-user if missing.
"${SSH[@]}" 'flatpak info org.kde.okular >/dev/null 2>&1 || flatpak install --user -y --noninteractive flathub org.kde.okular'
REMOTE_HOME=$("${SSH[@]}" 'printf %s "$HOME"')

for book in "${books[@]}"; do
  name=$(basename "$book" .pdf)
  slug=$(echo "$name" | tr -cs 'A-Za-z0-9' '-' | tr 'A-Z' 'a-z' | sed 's/-$//')
  "$PY" -c "import pymupdf,sys; pymupdf.open(sys.argv[1])[0].get_pixmap(dpi=40).save(sys.argv[2])" "$book" "$TMP/$slug.png"
  scp -q "${SSH_OPTS[@]}" "$TMP/$slug.png" "$COMIC_REMOTE_HOST:.local/share/icons/comics/$slug.png"
  "${SSH[@]}" "cat > ~/.local/share/applications/comic-$slug.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=$name
Comment=Read-along comic
Exec=flatpak run --filesystem=$COMIC_REMOTE_DEST:ro org.kde.okular --presentation "$COMIC_REMOTE_DEST/$name.pdf"
Icon=$REMOTE_HOME/.local/share/icons/comics/$slug.png
Categories=Education;Graphics;
EOF
  echo "launcher: $name"
done
"${SSH[@]}" 'update-desktop-database ~/.local/share/applications 2>/dev/null || true'
