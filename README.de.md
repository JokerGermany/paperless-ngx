[English](README.md) | **Deutsch**

# Löschberechtigungen für Paperless-ngx

Inoffizielle Erweiterung für [Paperless-ngx](https://github.com/paperless-ngx/paperless-ngx): Neben „Anzeigen“ und
„Bearbeiten“ lässt sich auch „Löschen“ für einzelne Dokumente, Tags usw. vergeben. Löschen schließt Bearbeiten und
Anzeigen ein. Wer nur das Löschrecht hat, kann Dokumente in den Papierkorb legen und wiederherstellen, aber nicht
endgültig löschen.

Dieser Branch baut zu jedem neuen Paperless-Release automatisch ein Paket für den
[LXC der Proxmox-Community-Scripts](https://community-scripts.org/scripts?q=paperless&preview=paperless-ngx) mit
PostgreSQL. Die Pakete liegen unter **Releases**.

## Einrichten

Dieser Branch heißt `paket` und hat mit dem Quelltext von Paperless keine gemeinsame Geschichte. Er muss der
**Standardbranch** des Forks sein, weil GitHub Zeitpläne und „Run workflow“ nur dort ausführt. Außerdem müssen im Fork
**Actions** und **Issues** eingeschaltet sein.

Die Releases heißen `paket-v3.6.3` usw., damit sie nicht mit den Tags von Paperless kollidieren.

## Einspielen und aktualisieren

Einmalig als root im LXC das Update-Skript installieren:

```bash
curl -fsSL -o /usr/local/bin/paperless-update https://raw.githubusercontent.com/JokerGermany/paperless-ngx/paket/lxc/paperless-update
chmod +x /usr/local/bin/paperless-update
```

Danach statt `update` immer `paperless-update` aufrufen. Es startet das Update der Community-Scripts nur, wenn das Paket
für die neue Version schon da ist, und spielt es anschließend ein. `paperless-update --pruefen` sieht nur nach.
Gibt es für die installierte Version eine neue Fassung des Pakets, spielt es auch diese ein.

Der Schalter steht unter **Konfiguration → Allgemeine Einstellungen → Löschberechtigungen aktivieren**. Er und alle
vergebenen Rechte bleiben über Updates hinweg erhalten.

`install.sh` ändert nur etwas, wenn Version und Prüfsummen genau passen. Es sichert vorher Datenbank und Dateien nach
`/opt/paperless_loeschberechtigungen_backup` (die drei neuesten Datenbanksicherungen bleiben) und stellt bei einem
Fehler den alten Stand wieder her.

## Entfernen

```bash
paperless-update --entfernen                 # Programm und Datenbankstruktur zurück zum Original
paperless-update --entfernen --mit-rechten   # zusätzlich alle vergebenen Löschrechte
```

Das geht auch noch, nachdem ein offizielles Update die Programmdateien ersetzt hat. Ohne `--mit-rechten` bleiben
vergebene Löschrechte gespeichert: Das Original zeigt sie nicht an, beachtet sie aber beim Löschen über die API.
Übrig bleibt der Ordner mit den Sicherungen.

## So arbeitet die Action

Alle vier Stunden sieht sie nach, ob es ein neues Paperless-Release gibt. Dann

1. spielt sie den Patch in den Quelltext ein und verbindet seine Migrationen mit neuen von Paperless,
2. führt sie die Tests zu Berechtigungen aus und baut die Oberfläche (Deutsch und Englisch),
3. spielt sie das Paket in eine Nachbildung des LXC ein, bedient es im Browser, simuliert ein Update, entfernt es wieder
   und vergleicht Dateien und Datenbankstruktur mit dem Original,
4. veröffentlicht sie es als Release `paket-v<Version>`.

Schlägt etwas fehl, erscheint kein Paket, sondern ein Issue. Gebaut wird immer das neueste Release. Ältere lassen sich
über **Run workflow** mit Versionsnummer nachholen.

## Wenn der Patch nicht mehr passt

Ändert Paperless dieselben Codestellen, muss der Patch von Hand angepasst werden. Das Issue verlinkt den Lauf, dort
stehen die betroffenen Dateien. In einem Checkout dieses Branches, mit 3.7.0 als Beispiel:

```bash
NEU=3.7.0
git clone https://github.com/paperless-ngx/paperless-ngx /tmp/paperless
git -C /tmp/paperless switch -c loeschen "v$NEU"
git -C /tmp/paperless am --3way "$PWD/patches/programm.patch"
# Konflikte in /tmp/paperless lösen, dann dort: git add -A && git am --continue
git -C /tmp/paperless format-patch -1 --full-index --stdout > patches/programm.patch
echo "$NEU" >> patches/BASIS
git commit -am "Update patch for Paperless-ngx $NEU" && git push
```

Der Push baut das Paket sofort und schließt das Issue, wenn alles gelingt. `patches/BASIS` nennt alle Versionen, für die
Teile der Patches geschrieben wurden.

Passt nur eine Testdatei aus `patches/tests.patch` nicht mehr, wird sie übersprungen und im Release genannt.

## Selbst bauen

```bash
skripte/bauen.sh 3.6.3                          # Ergebnis in build/3.6.3/
sudo WEGWERF=ja skripte/paket_testen.sh 3.6.3   # nur in einer Wegwerf-Umgebung
```

## Herkunft und Lizenz

Patch und Skripte hat Claude, ein KI-Assistent, geschrieben. Paperless-ngx nimmt laut seiner
[AGENTS.md](https://github.com/paperless-ngx/paperless-ngx/blob/dev/AGENTS.md) keine überwiegend von KI erstellten Pull
Requests an. Bitte dort auch keine Fehler melden, die nur mit dieser Erweiterung auftreten.

Lizenz: GPL-3.0 wie Paperless-ngx, siehe [LICENSE](LICENSE). Ohne Gewähr.
