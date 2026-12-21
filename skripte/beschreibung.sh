#!/usr/bin/env bash
# Schreibt die Beschreibung des GitHub-Releases für ein gebautes Paket
set -euo pipefail

VERSION="${1:?Aufruf: $0 VERSION}"
VERSION="${VERSION#v}"
BAU="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/build/$VERSION"
NAME="paperless-$VERSION-loeschberechtigungen"
REPO="${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY:-JokerGermany/paperless-ngx}"

cat <<MD
Inoffizielle Erweiterung **nur für Paperless-ngx $VERSION** im LXC der Proxmox-Community-Scripts.

Als root im Container:

\`\`\`bash
cd /root
curl -fsSLO $REPO/releases/download/paket-v$VERSION/$NAME.tar.gz
tar xzf $NAME.tar.gz
$NAME/install.sh
\`\`\`

Danach den Browser mit Strg+F5 neu laden. Zurück zum Original geht es mit \`$NAME/install.sh --entfernen\`.
MD
if [[ -e "$BAU/entfallene-tests.txt" ]]; then
  printf '\n%s\n\n' "Paperless hat diese Testdateien umgebaut, sie wurden bei diesem Bau nicht ausgeführt:"
  cat "$BAU/entfallene-tests.txt"
fi
