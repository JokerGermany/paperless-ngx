#!/usr/bin/env bash
# Löschberechtigungen für Paperless-ngx @VERSION@ (inoffiziell),
# für den LXC der Proxmox-Community-Scripts
#
#   ./install.sh                             einspielen
#   ./install.sh --entfernen                 zurück zum Original
#   ./install.sh --entfernen --mit-rechten   zusätzlich alle vergebenen Löschrechte entfernen
set -euo pipefail

VERSION="@VERSION@"
HIER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP=/opt/paperless
SICHERUNG=/opt/paperless_loeschberechtigungen_backup
ORIGINALE="$SICHERUNG/$VERSION"
MERKMAL="$APP/src/documents/migrations/0032_workflowaction_assign_delete_groups_and_more.py"
DIENSTE=(paperless-consumer paperless-webserver paperless-scheduler paperless-task-queue)
PY="$APP/.venv/bin/python"

abbruch() {
  echo "FEHLER: $*" >&2
  exit 1
}
stimmt() { (cd "$1" 2>/dev/null && sha256sum --quiet --status -c "$2" 2>/dev/null); }
manage() { (cd "$APP/src" && "$PY" -W ignore manage.py "$@"); }
datenbank() { (cd "$APP/src" && "$PY" -W ignore "$HIER/datenbank.py" "$@"); }

starten() {
  local dienst
  echo "Starte Dienste ..."
  systemctl start "${DIENSTE[@]}" || true
  sleep 5
  for dienst in "${DIENSTE[@]}"; do
    systemctl is-active --quiet "$dienst" ||
      echo "WARNUNG: $dienst läuft nicht, siehe: journalctl -u $dienst" >&2
  done
}
stoppen() {
  echo "Stoppe Dienste ..."
  systemctl stop "${DIENSTE[@]}" || {
    starten
    abbruch "Die Dienste ließen sich nicht stoppen. Nichts geändert."
  }
}

neue_einspielen() {
  local f
  while read -r f; do
    install -Dm644 "$HIER/files/$f" "$APP/$f" || return 1
  done <"$HIER/dateien.txt"
}

originale_zurueck() {
  local f
  while read -r f; do
    if [[ -f "$ORIGINALE/$f" ]]; then
      cp -p "$ORIGINALE/$f" "$APP/$f" || return 1
    else
      rm -f "${APP:?}/${f:?}" || return 1
      find "$APP/$(dirname "$f")" -path "*/__pycache__/$(basename "$f" .py).*.pyc" -type f -delete || return 1
    fi
  done <"$HIER/dateien.txt"
  stimmt "$APP" "$HIER/original.sha256" && [[ ! -e "$MERKMAL" ]]
}

rueckgaengig() {
  set +e
  trap '' HUP INT TERM
  echo "FEHLER beim Einspielen, stelle den vorherigen Stand wieder her ..." >&2
  # Gab es die Tabellen schon vorher, bleiben sie samt Einstellungen erhalten
  if originale_zurueck && { [[ "$SCHEMA_VORHER" == ja ]] || datenbank bereinigen; }; then
    starten
    echo "Der vorherige Stand läuft wieder." >&2
  else
    echo "Wiederherstellung unvollständig, die Dienste bleiben gestoppt. Sicherung: $SICHERUNG" >&2
  fi
  exit 1
}

einspielen() {
  local f installiert dump
  if stimmt "$APP" "$HIER/neu.sha256"; then
    echo "Bereits eingespielt."
    return
  fi
  installiert="$(sed -n 's/^__version__.*(\(.*\)).*/\1/p' "$APP/src/paperless/version.py" | tr -d ' ' | tr ',' '.')"
  [[ "$installiert" == "$VERSION" ]] ||
    abbruch "Installiert ist Paperless ${installiert:-?}, dieses Paket ist für $VERSION. Nichts geändert."
  [[ ! -e "$MERKMAL" ]] ||
    abbruch "Es ist schon eine andere Fassung eingespielt. Bitte zuerst mit deren install.sh --entfernen zurücksetzen."
  stimmt "$APP" "$HIER/original.sha256" ||
    abbruch "Die Dateien unter $APP entsprechen nicht dem Original von $VERSION. Nichts geändert."
  SCHEMA_VORHER="$(datenbank schema)" || abbruch "Kein Zugriff auf die Datenbank. Nichts geändert."

  mkdir -p "$SICHERUNG"
  chmod 700 "$SICHERUNG"
  dump="$SICHERUNG/datenbank-$(date +%Y%m%d-%H%M%S).dump"
  stoppen
  echo "Sichere Datenbank nach $dump ..."
  datenbank sichern "$dump" || {
    starten
    abbruch "Die Datenbanksicherung ist fehlgeschlagen. Nichts geändert."
  }
  while read -r f; do
    if [[ -f "$APP/$f" ]]; then
      mkdir -p "$ORIGINALE/$(dirname "$f")" && cp -p "$APP/$f" "$ORIGINALE/$f"
    fi
  done <"$HIER/dateien.txt" || true
  stimmt "$ORIGINALE" "$HIER/original.sha256" || {
    starten
    abbruch "Die Dateisicherung ist fehlgeschlagen. Nichts geändert."
  }

  trap rueckgaengig HUP INT TERM
  echo "Spiele Dateien ein ..."
  { neue_einspielen && manage migrate --skip-checks && datenbank absichern; } || rueckgaengig
  trap - HUP INT TERM
  starten

  # Nur die drei neuesten Datenbanksicherungen dieses Skripts behalten
  find "$SICHERUNG" -maxdepth 1 -type f -name 'datenbank-*.dump' | sort -r | tail -n +4 |
    while read -r f; do find "$f" -maxdepth 0 -type f -delete; done
  echo "Fertig. Schalter: Konfiguration > Allgemeine Einstellungen > Löschberechtigungen aktivieren"
  echo "Browser einmal mit Strg+F5 neu laden."
}

entfernen() {
  local mit_rechten="${1:-}" rest
  if [[ -e "$MERKMAL" ]]; then
    stimmt "$APP" "$HIER/neu.sha256" ||
      abbruch "Eingespielt ist eine andere Fassung als dieses Paket. Bitte deren install.sh verwenden. Nichts geändert."
    stimmt "$ORIGINALE" "$HIER/original.sha256" ||
      abbruch "Die Sicherung $ORIGINALE fehlt oder ist unvollständig. Nichts geändert."
    stoppen
    originale_zurueck ||
      abbruch "Wiederherstellung unvollständig, die Dienste bleiben gestoppt. Sicherung: $SICHERUNG"
  else
    echo "Die Programmdateien sind schon im Original, nur die Datenbank wird bereinigt."
    stoppen
  fi
  # Nach den Dateien: Das Original läuft auch mit den Resten, umgekehrt nicht
  # shellcheck disable=SC2086 # leer oder genau eine Option
  datenbank bereinigen $mit_rechten || {
    starten
    abbruch "Die Programmdateien sind im Original, aber die Datenbank ließ sich nicht bereinigen."
  }
  starten
  echo "Entfernt."
  rest="$(datenbank rechte)"
  if [[ "$rest" != 0 ]]; then
    echo "Hinweis: $rest vergebene Löschrechte an einzelnen Objekten sind noch gespeichert. Das Original"
    echo "zeigt sie nicht an, beachtet sie aber beim Löschen über die API. Entfernen mit:"
    echo "  $0 --entfernen --mit-rechten"
  fi
  if [[ -d "$SICHERUNG" ]]; then
    echo "Die Sicherungen mit Datenbankinhalten liegen noch unter $SICHERUNG."
  fi
}

[[ $EUID -eq 0 ]] || abbruch "Bitte als root im Paperless-LXC ausführen."
[[ -x "$PY" && -f "$APP/src/manage.py" ]] || abbruch "Keine passende Installation unter $APP gefunden."
stimmt "$HIER/files" "$HIER/neu.sha256" || abbruch "Das Paket ist beschädigt."

case "$*" in
"") einspielen ;;
"--entfernen") entfernen ;;
"--entfernen --mit-rechten") entfernen --mit-rechten ;;
*) abbruch "Aufruf: $0 [--entfernen [--mit-rechten]]" ;;
esac
