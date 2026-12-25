#!/usr/bin/env bash
# Spielt ein gebautes Paket in eine Nachbildung des Paperless-LXC ein, benutzt und entfernt es:
#   sudo WEGWERF=ja skripte/paket_testen.sh 3.6.3
#
# NUR für Wegwerf-Umgebungen wie GitHub Actions, denn es legt /opt/paperless an.
# Benötigt PostgreSQL, redis-server, curl, uv, Node.js und Google Chrome. Dienste laufen ohne systemd.
set -euo pipefail

abbruch() {
  echo "FEHLER: $*" >&2
  echo "**Fehler im Installationstest:** $*" >>"${GITHUB_STEP_SUMMARY:-/dev/null}"
  exit 1
}
schritt() { printf '\n=== %s\n' "$*"; }
erwarte() {
  [[ "$2" == "$3" ]] || abbruch "$1: $2 statt $3"
  echo "ok  $1"
}

VERSION="${1:?Aufruf: $0 VERSION}"
VERSION="${VERSION#v}"
WURZEL="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BAU="$WURZEL/build/$VERSION"
PAKET="$BAU/paperless-$VERSION-loeschberechtigungen"
APP=/opt/paperless
SICHERUNG=/opt/paperless_loeschberechtigungen_backup
URL=http://127.0.0.1:8000

[[ $EUID -eq 0 ]] || abbruch "Bitte als root ausführen."
[[ "${WEGWERF:-}" == ja ]] || abbruch "Nur in einer Wegwerf-Umgebung mit WEGWERF=ja ausführen."
[[ ! -e "$APP" && ! -e "$SICHERUNG" ]] || abbruch "Hier gibt es schon eine Installation unter $APP."

ARBEIT="$(mktemp -d)"
chmod 755 "$ARBEIT"
PG_BIN="$(find /usr/lib/postgresql -maxdepth 2 -name bin | sort -V | tail -n 1)"
[[ -n "$PG_BIN" ]] || abbruch "PostgreSQL fehlt."
export PATH="$ARBEIT/bin:$PG_BIN:$PATH"

aufraeumen() {
  systemctl stop || true
  redis-cli -p 56379 shutdown nosave 2>/dev/null || true
  runuser -u postgres -- "$PG_BIN/pg_ctl" -D "$ARBEIT/pg" -m immediate stop >/dev/null 2>&1 || true
}

schritt "Nachbildung aufbauen"
mkdir "$ARBEIT/bin" "$ARBEIT/daten"
# Statt systemd: startet und stoppt den Webserver wie die Unit des Community-Scripts
cat >"$ARBEIT/bin/systemctl" <<SH
#!/usr/bin/env bash
pid="$ARBEIT/webserver.pid"
case "\$1" in
start)
  cd "$APP/src"
  GRANIAN_HOST=127.0.0.1 GRANIAN_PORT=8000 GRANIAN_WORKERS=1 PATH="$APP/.venv/bin:\$PATH" \\
    setsid granian --interface asginl --ws --loop uvloop paperless.asgi:application \\
    >>"$ARBEIT/webserver.log" 2>&1 </dev/null &
  echo \$! >"\$pid"
  ;;
stop)
  [[ -e "\$pid" ]] || exit 0
  kill "\$(<"\$pid")" 2>/dev/null
  while kill -0 "\$(<"\$pid")" 2>/dev/null; do sleep 0.2; done
  ;;
is-active) kill -0 "\$(<"\$pid")" 2>/dev/null ;;
esac
exit \$?
SH
chmod +x "$ARBEIT/bin/systemctl"
trap aufraeumen EXIT

install -d -o postgres -g postgres "$ARBEIT/pg"
runuser -u postgres -- "$PG_BIN/initdb" -D "$ARBEIT/pg" --auth=trust -E UTF8 --locale=C.UTF-8 >/dev/null
runuser -u postgres -- "$PG_BIN/pg_ctl" -D "$ARBEIT/pg" -l "$ARBEIT/pg/log" -w start \
  -o "-p 55432 -c listen_addresses=127.0.0.1 -c unix_socket_directories=$ARBEIT/pg" >/dev/null
sql() { psql -h 127.0.0.1 -p 55432 -U "$1" -d "$2" -v ON_ERROR_STOP=1 -Atqc "$3"; }
sql postgres postgres "CREATE ROLE paperless LOGIN PASSWORD 'geheim'"
sql postgres postgres "CREATE DATABASE paperlessdb OWNER paperless"
redis-server --port 56379 --save "" --daemonize yes >/dev/null

cp -a "$BAU/paperless-ngx" "$APP"
chown -R root:root "$APP"
cd "$APP"
uv sync --quiet --frozen --no-dev --extra webserver --no-install-package torch --python "${PYTHON_VERSION:-3.13}"
psycopg="$(sed -n '/^name = "psycopg"$/{n;s/version = "\(.*\)"/\1/p}' uv.lock)"
uv pip install --quiet --python .venv/bin/python "psycopg[binary,pool]==$psycopg"
cat >>paperless.conf <<CONF
PAPERLESS_REDIS=redis://127.0.0.1:56379
PAPERLESS_DBENGINE=postgresql
PAPERLESS_DBHOST=127.0.0.1
PAPERLESS_DBPORT=55432
PAPERLESS_DBNAME=paperlessdb
PAPERLESS_DBUSER=paperless
PAPERLESS_DBPASS=geheim
PAPERLESS_SECRET_KEY=nur-ein-test
PAPERLESS_CONSUMPTION_DIR=$ARBEIT/daten/consume
PAPERLESS_DATA_DIR=$ARBEIT/daten/data
PAPERLESS_MEDIA_ROOT=$ARBEIT/daten/media
PAPERLESS_STATICDIR=$APP/static
CONF
mkdir -p "$ARBEIT"/daten/{consume,data,media}

manage() { (cd "$APP/src" && "$APP/.venv/bin/python" -W ignore manage.py "$@"); }
schema() { pg_dump -h 127.0.0.1 -p 55432 -U paperless -d paperlessdb --schema-only | grep -v '^\\\(un\)\?restrict '; }
dateien_original() {
  diff -rq "$BAU/paperless-ngx/src" "$APP/src" -x __pycache__ &&
    diff -rq "$BAU/paperless-ngx/static" "$APP/static" &&
    [[ -z "$(find "$APP" -name '0032_workflowaction_assign_delete*' -o -name '*merge_delete_permissions*')" ]]
}
# api BENUTZER METHODE PFAD [JSON]: gibt den Status aus, die Antwort landet in antwort.json
api() {
  curl -sS -o "$ARBEIT/antwort.json" -w '%{http_code}' -u "$1:$1" -X "$2" \
    -H 'Accept: application/json' -H 'Content-Type: application/json' ${4:+--data "$4"} "$URL$3"
}
feld() { "$APP/.venv/bin/python" -c "import json,sys; print(json.load(open('$ARBEIT/antwort.json'))$1)"; }
warten() {
  for _ in $(seq 60); do
    curl -fsS -o /dev/null "$URL/accounts/login/" 2>/dev/null && return
    sleep 1
  done
  tail -n 40 "$ARBEIT/webserver.log" >&2
  abbruch "Der Webserver antwortet nicht."
}

manage migrate --skip-checks --verbosity 0
manage shell --verbosity 0 >/dev/null 2>"$ARBEIT/shell.log" <<PY || { tail -n 20 "$ARBEIT/shell.log"; abbruch "Testdaten fehlgeschlagen."; }
import shutil
from django.conf import settings
from django.contrib.auth.models import Permission, User
from documents.models import Document
from documents.permissions import set_permissions_for_objects
User.objects.create_superuser("admin", password="admin")
namen = {}
for name in ("anna", "ben", "dora"):
    namen[name] = User.objects.create_user(name, password=name)
    namen[name].user_permissions.set(Permission.objects.all())
settings.ORIGINALS_DIR.mkdir(parents=True, exist_ok=True)
shutil.copy("paperless_testing/sample_files/simple-digital.pdf", settings.ORIGINALS_DIR / "1.pdf")
d = Document.objects.create(title="Vertrag", content="x", checksum="1", mime_type="application/pdf", filename="1.pdf", owner=namen["anna"])
set_permissions_for_objects({"change": {"users": [namen["ben"].pk]}}, Document, [d.pk])
PY
DOKUMENT="$(sql paperless paperlessdb "SELECT id FROM documents_document")"
BEN="$(sql paperless paperlessdb "SELECT id FROM auth_user WHERE username = 'ben'")"
DORA="$(sql paperless paperlessdb "SELECT id FROM auth_user WHERE username = 'dora'")"
schema >"$ARBEIT/schema-original.sql"
systemctl start
warten

schritt "Fehlschlag beim Einspielen wird zurückgenommen"
cp -a "$PAKET" "$ARBEIT/kaputt"
sed -i 's/manage migrate --skip-checks \&\&/manage migrate --skip-checks \&\& false \&\&/' "$ARBEIT/kaputt/install.sh"
if "$ARBEIT/kaputt/install.sh"; then abbruch "Der absichtliche Fehler blieb unbemerkt."; fi
dateien_original || abbruch "Dateien nach dem Fehlschlag nicht im Original."
schema | diff "$ARBEIT/schema-original.sql" - || abbruch "Datenbank nach dem Fehlschlag nicht im Original."
warten
echo "ok  Dateien und Datenbank wie vorher"

schritt "Einspielen"
"$PAKET/install.sh"
warten
erwarte "zweiter Aufruf ändert nichts" "$("$PAKET/install.sh")" "Bereits eingespielt."
for kodierung in identity gzip br; do
  curl -fsS -H "Accept-Encoding: $kodierung" -o "$ARBEIT/main.js" "$URL/static/frontend/de-DE/main.js"
  "$APP/.venv/bin/python" - "$ARBEIT/main.js" "$kodierung" <<'PY' || abbruch "Oberfläche ($kodierung) ohne Löschberechtigungen."
import gzip, sys
daten = open(sys.argv[1], "rb").read()
if sys.argv[2] == "gzip":
    daten = gzip.decompress(daten)
elif sys.argv[2] == "br":
    import brotli
    daten = brotli.decompress(daten)
sys.exit("Standard-Löschberechtigungen" not in daten.decode())
PY
done
echo "ok  neue Oberfläche wird ausgeliefert"

RECHTE="{\"set_permissions\": {\"delete\": {\"users\": [$BEN], \"groups\": []}}}"
erwarte "Schalter aus: Löschen verboten" "$(api ben DELETE "/api/documents/$DOKUMENT/")" 403
erwarte "Schalter aus: Vergabe abgelehnt" "$(api anna PATCH "/api/documents/$DOKUMENT/" "$RECHTE")" 400
node "$WURZEL/skripte/oberflaeche_testen.mjs" "$URL" "$DOKUMENT" "$BAU/quelle/src-ui" ||
  abbruch "Die Oberfläche funktioniert nicht wie erwartet."
erwarte "Dokument abrufen" "$(api ben GET "/api/documents/$DOKUMENT/")" 200
erwarte "user_can_delete" "$(feld '["user_can_delete"]')" True
erwarte "mit Löschrecht: Löschen erlaubt" "$(api ben DELETE "/api/documents/$DOKUMENT/")" 204
erwarte "endgültig löschen verboten" "$(api ben POST /api/trash/ "{\"documents\": [$DOKUMENT], \"action\": \"empty\"}")" 403
erwarte "Papierkorb leeren trifft nur Eigenes" "$(api ben POST /api/trash/ '{"action": "empty"}')" 200
erwarte "Wiederherstellen aus dem Papierkorb" "$(api ben POST /api/trash/ "{\"documents\": [$DOKUMENT], \"action\": \"restore\"}")" 200
WORKFLOW="{\"name\": \"Test\", \"order\": 1, \"triggers\": [{\"type\": 1, \"sources\": [1], \"filter_filename\": \"*\"}], \"actions\": [{\"type\": 1, \"assign_title\": \"x\", \"assign_delete_users\": [$DORA]}]}"
erwarte "Workflow mit Löschrecht anlegen" "$(api admin POST /api/workflows/ "$WORKFLOW")" 201
WORKFLOW_ID="$(feld '["id"]')"

schritt "Andere Fassung derselben Version ersetzt die eingespielte"
cp -a "$PAKET" "$ARBEIT/andere"
echo "# andere Fassung" >>"$ARBEIT/andere/files/src/documents/views.py"
(cd "$ARBEIT/andere/files" && xargs -d '\n' sha256sum <../dateien.txt >../neu.sha256)
"$ARBEIT/andere/install.sh"
warten
erwarte "Fassung ersetzt" "$(tail -n 1 "$APP/src/documents/views.py")" "# andere Fassung"
"$PAKET/install.sh"
warten
erwarte "Konfiguration lesen" "$(api admin GET /api/config/)" 200
erwarte "Schalter ist noch an" "$(feld '[0]["delete_permissions_enabled"]')" True

schritt "Offizielles Update ersetzt die Programmdateien"
systemctl stop
find "$APP/src" "$APP/static" -mindepth 1 -delete
cp -a "$BAU/paperless-ngx/src/." "$APP/src/"
cp -a "$BAU/paperless-ngx/static/." "$APP/static/"
manage migrate --skip-checks --verbosity 0
systemctl start
warten
erwarte "Original: Benutzer aus dem Workflow löschen" "$(api admin DELETE "/api/users/$DORA/")" 204
erwarte "Original: Workflow löschen" "$(api admin DELETE "/api/workflows/$WORKFLOW_ID/")" 204
erwarte "Original: neuen Workflow anlegen" "$(api admin POST /api/workflows/ "${WORKFLOW/, \"assign_delete_users\": \[$DORA\]/}")" 201

schritt "Paket nach dem Update erneut einspielen"
"$PAKET/install.sh"
warten
erwarte "Konfiguration lesen" "$(api admin GET /api/config/)" 200
erwarte "Schalter ist noch an" "$(feld '[0]["delete_permissions_enabled"]')" True
erwarte "Dokument abrufen" "$(api ben GET "/api/documents/$DOKUMENT/")" 200
erwarte "Löschrecht ist noch da" "$(feld '["user_can_delete"]')" True

schritt "Entfernen"
"$PAKET/install.sh" --entfernen
warten
dateien_original || abbruch "Dateien nach dem Entfernen nicht im Original."
schema | diff "$ARBEIT/schema-original.sql" - || abbruch "Datenbank nach dem Entfernen nicht im Original."
echo "ok  Dateien und Datenbankstruktur wie vor dem Einspielen"
LOESCHRECHTE="SELECT count(*) FROM guardian_userobjectpermission u JOIN auth_permission p ON p.id = u.permission_id WHERE p.codename LIKE 'delete%'"
erwarte "vergebenes Löschrecht noch gespeichert" "$(sql paperless paperlessdb "$LOESCHRECHTE")" 1
"$PAKET/install.sh" --entfernen --mit-rechten
warten
erwarte "auch die Löschrechte sind weg" "$(sql paperless paperlessdb "$LOESCHRECHTE")" 0
manage migrate --skip-checks --check || abbruch "Das Original meldet offene Migrationen."
erwarte "Original läuft" "$(api ben GET "/api/documents/$DOKUMENT/")" 200
if grep -E "Traceback|Internal Server Error" "$ARBEIT/webserver.log"; then abbruch "Fehler im Protokoll des Webservers."; fi

schritt "Installationstest für $VERSION bestanden"
