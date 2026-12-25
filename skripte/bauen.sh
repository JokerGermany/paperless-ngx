#!/usr/bin/env bash
# Baut das Paket für eine Version von Paperless-ngx:  skripte/bauen.sh 3.6.3
#
# Benötigt git, curl, uv und Node.js mit corepack. Ergebnis in build/<Version>/.
# Zum Ausprobieren lassen sich Quelle und Release-Archiv ersetzen:
#   PAPERLESS_GIT=/pfad/zum/repo PAPERLESS_ARCHIV=/pfad/archiv.tar.xz skripte/bauen.sh 9.9.9
set -euo pipefail

abbruch() {
  echo "FEHLER: $*" >&2
  # Erscheint auf GitHub direkt in der Übersicht des Laufs
  echo "**Fehler:** $*" >>"${GITHUB_STEP_SUMMARY:-/dev/null}"
  exit 1
}
schritt() { printf '\n=== %s\n' "$*"; }

VERSION="${1:-}"
VERSION="${VERSION#v}"
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || abbruch "Aufruf: $0 VERSION, zum Beispiel 3.6.3"

WURZEL="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
GIT_URL="${PAPERLESS_GIT:-https://github.com/paperless-ngx/paperless-ngx}"
REPO_URL="${GITHUB_REPOSITORY:+${GITHUB_SERVER_URL:-https://github.com}/$GITHUB_REPOSITORY}"
REPO_URL="${REPO_URL:-selbst gebaut}"
PYTHON_VERSION="${PYTHON_VERSION:-3.13}" # wie im Community-Script
NAME="paperless-$VERSION-loeschberechtigungen"
BAU="$WURZEL/build/$VERSION"
QUELLE="$BAU/quelle"
OFFIZIELL="$BAU/paperless-ngx"
PAKET="$BAU/$NAME"

[[ ! -e "$BAU" ]] || abbruch "$BAU gibt es schon, bitte vorher löschen."
mkdir -p "$BAU"

schritt "Quelltext von v$VERSION holen und Patch einspielen"
git init -q "$QUELLE"
cd "$QUELLE"
# Die Versionen, für die die Patches geschrieben sind, braucht git zum Zusammenführen
sort -u "$WURZEL/patches/BASIS" - <<<"$VERSION" | sed 's#.*#+refs/tags/v&:refs/tags/v&#' |
  xargs git fetch -q --depth 1 "$GIT_URL"
git checkout -q --detach "v$VERSION"
if [[ -e src/documents/tests/test_delete_permissions.py ]]; then
  abbruch "Paperless $VERSION bringt schon eigene Löschberechtigungen mit."
fi
if ! git -c user.name=bau -c user.email=bau@localhost am --3way "$WURZEL/patches/programm.patch"; then
  abbruch "Der Patch passt nicht mehr auf v$VERSION. Konflikte in: $(git diff --name-only --diff-filter=U | paste -sd' ')"
fi
# Diese Liste wurde nach v3.6.3 komplett umgebaut. Zu ändern ist darin nur, wer
# löschen darf, das geht unabhängig vom Aufbau.
OCR_LISTE=src-ui/src/app/components/manage/ocr-templates/ocr-templates.component.html
grep -q 'permissionsService\.currentUserOwnsObject(template)' "$OCR_LISTE" ||
  abbruch "In $OCR_LISTE von v$VERSION ist die Prüfung zum Löschen nicht mehr zu finden."
sed -i 's/permissionsService\.currentUserOwnsObject(template)/userCanDelete(template)/g' "$OCR_LISTE"
git add "$OCR_LISTE"
git -c user.name=bau -c user.email=bau@localhost commit -q --amend --no-edit
# Seine Testdateien baut Paperless oft um. Passt eine nicht mehr, entfällt nur sie:
# Was wichtig ist, prüfen auch test_delete_permissions.py und paket_testen.sh.
TESTDATEIEN=()
while read -r f; do
  if git apply --3way --include="$f" "$WURZEL/patches/tests.patch" 2>/dev/null; then
    TESTDATEIEN+=("$f")
  else
    git reset -q -- "$f"
    git checkout -q -- "$f" 2>/dev/null || true
    echo "- $f" >>"$BAU/entfallene-tests.txt"
  fi
done < <(git apply --numstat "$WURZEL/patches/tests.patch" | cut -f3)
if [[ -e "$BAU/entfallene-tests.txt" ]]; then
  echo "Diese Testdateien passen nicht mehr und entfallen:"
  cat "$BAU/entfallene-tests.txt"
fi

schritt "Python-Umgebung einrichten"
# torch wird nur für KI-Funktionen gebraucht und ist sehr groß
uv sync --quiet --frozen --python "$PYTHON_VERSION" --group testing --no-install-package torch
PY="$QUELLE/.venv/bin/python"
export PAPERLESS_SECRET_KEY=nur-zum-bauen PAPERLESS_STATICDIR="$BAU/static"
export PAPERLESS_DATA_DIR="$BAU/daten" PAPERLESS_MEDIA_ROOT="$BAU/daten" PAPERLESS_CONSUMPTION_DIR="$BAU/daten"
mkdir -p "$BAU/daten"

schritt "Migrationen prüfen"
cd "$QUELLE/src"
"$PY" -W ignore "$WURZEL/skripte/migrationen_verbinden.py"
"$PY" -W ignore manage.py makemigrations --skip-checks --check --dry-run ||
  abbruch "Die Migrationen passen nicht mehr zu den Modellen von v$VERSION."

schritt "Backend-Tests"
# Die Testdateien aus dem Patch und die übrigen zu Berechtigungen
TESTS=()
for f in "${TESTDATEIEN[@]}"; do
  [[ "$f" == src/*/tests/test_*.py ]] && TESTS+=("${f#src/}")
done
[[ " ${TESTS[*]} " == *" documents/tests/test_delete_permissions.py "* ]] ||
  abbruch "Der Test der Löschberechtigungen fehlt."
for f in api_permissions api_bulk_edit bulk_edit api_trash api_objects api_workflows; do
  [[ -e "documents/tests/test_$f.py" ]] && TESTS+=("documents/tests/test_$f.py")
done
env -u PAPERLESS_STATICDIR -u PAPERLESS_DATA_DIR -u PAPERLESS_MEDIA_ROOT -u PAPERLESS_CONSUMPTION_DIR \
  "$PY" -m pytest -q --no-cov -p no:sugar "${TESTS[@]}" || abbruch "Backend-Tests sind fehlgeschlagen."

schritt "Oberfläche bauen"
cd "$QUELLE/src-ui"
export COREPACK_ENABLE_DOWNLOAD_PROMPT=0 NG_CLI_ANALYTICS=false CI=true
"$PY" "$WURZEL/skripte/oberflaeche_vorbereiten.py" "$WURZEL/patches/uebersetzung-de-DE.json"
corepack pnpm install --frozen-lockfile --reporter=append-only
corepack pnpm exec ng build --configuration production
FRONTEND="$QUELLE/src/documents/static/frontend"
"$PY" - "$WURZEL/patches/uebersetzung-de-DE.json" "$FRONTEND" <<'EOF' || abbruch "In der gebauten Oberfläche fehlen Texte."
import json, sys
from pathlib import Path
texte = json.loads(Path(sys.argv[1]).read_text())
for sprache, feld in (("de-DE", "text"), ("en-US", "quelle")):
    js = "".join(f.read_text() for f in (Path(sys.argv[2]) / sprache).glob("*.js"))
    if fehlt := [t[feld] for t in texte if t[feld] not in js]:
        sys.exit(f"{sprache}: {fehlt}")
EOF

schritt "Tests der Oberfläche"
SPECS="$(printf '%s\n' "${TESTDATEIEN[@]}" | sed -n 's#^src-ui/src/\(.*\.spec\.ts\)$#\1#p' | paste -sd'|')"
if [[ -n "$SPECS" ]]; then
  corepack pnpm exec ng test --coverage=false --test-path-patterns "$SPECS" ||
    abbruch "Tests der Oberfläche sind fehlgeschlagen."
fi

schritt "Offizielles Release holen"
cd "$BAU"
if [[ -n "${PAPERLESS_ARCHIV:-}" ]]; then
  cp "$PAPERLESS_ARCHIV" release.tar.xz
else
  curl -fsSL --retry 3 -o release.tar.xz "$GIT_URL/releases/download/v$VERSION/paperless-ngx-v$VERSION.tar.xz"
fi
tar xf release.tar.xz
[[ -d "$OFFIZIELL/src/documents" && -d "$OFFIZIELL/static/frontend" ]] ||
  abbruch "Das Release-Archiv ist anders aufgebaut als erwartet."

schritt "Paket zusammenstellen"
cd "$QUELLE/src"
"$PY" -W ignore manage.py collectstatic --no-input --skip-checks --verbosity 0
mkdir -p "$PAKET/files"
# Geänderte und neue Programmdateien, ohne Tests
git add -A -- '*/migrations/*'
git diff --cached --name-only --relative "v$VERSION" -- . | grep -v '/tests/' | while read -r f; do
  # Das Archiv muss dieselbe Datei enthalten, auf der der Patch aufbaut
  if git cat-file -e "v$VERSION:./$f" 2>/dev/null; then
    git show "v$VERSION:./$f" | cmp -s - "$OFFIZIELL/src/$f" || {
      echo "$f weicht im Release-Archiv vom Quelltext ab" >&2
      exit 1
    }
  fi
  install -Dm644 "$f" "$PAKET/files/src/$f" || exit 1
done || abbruch "Release-Archiv und Quelltext von v$VERSION passen nicht zusammen."
# Oberfläche: nur Dateien, die vom Release abweichen
for ziel in src/documents/static static; do
  [[ "$ziel" == static ]] && von="$BAU/static" || von="$QUELLE/$ziel"
  (cd "$von" && find frontend/de-DE frontend/en-US -type f ! -name '*.gz' ! -name '*.br') | while read -r f; do
    cmp -s "$von/$f" "$OFFIZIELL/$ziel/$f" && continue
    for datei in "$f" "$f.gz" "$f.br"; do
      if [[ -e "$von/$datei" ]]; then install -Dm644 "$von/$datei" "$PAKET/files/$ziel/$datei"; fi
    done
  done
done

cd "$PAKET/files"
find . -type f -printf '%P\n' | sort >../dateien.txt
xargs -d '\n' sha256sum <../dateien.txt >../neu.sha256
cd "$OFFIZIELL"
while read -r f; do
  if [[ -e "$f" ]]; then sha256sum "$f"; fi
done <"$PAKET/dateien.txt" >"$PAKET/original.sha256"
for f in install.sh LIESMICH.txt; do
  sed -e "s#@VERSION@#$VERSION#g" -e "s#@REPO@#$REPO_URL#g" "$WURZEL/paket/$f" >"$PAKET/$f"
done
chmod +x "$PAKET/install.sh"
cp "$WURZEL/paket/datenbank.py" "$WURZEL/LICENSE" "$PAKET/"
cd "$BAU"
tar --owner=0 --group=0 -czf "$NAME.tar.gz" "$NAME"
sha256sum "$NAME.tar.gz" >"$NAME.tar.gz.sha256"
schritt "Fertig: $BAU/$NAME.tar.gz ($(du -h "$NAME.tar.gz" | cut -f1), $(wc -l <"$PAKET/dateien.txt") Dateien)"
