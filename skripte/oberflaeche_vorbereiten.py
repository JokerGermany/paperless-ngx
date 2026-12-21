"""
Bereitet den Bau der Oberfläche vor, Aufruf im src-ui-Ordner von Paperless.

- Baut nur Englisch (US) und Deutsch, das spart viel Zeit.
- Ergänzt die deutschen Texte. Als Patch ginge das regelmäßig schief, weil sich
  die Übersetzungsdatei mit jeder Version an tausenden Stellen ändert.
"""

import json
import re
import sys
from pathlib import Path
from xml.sax.saxutils import escape

SPRACHE = "de-DE"

angular = Path("angular.json")
projekt = json.loads(angular.read_text())
i18n = next(iter(projekt["projects"].values()))["i18n"]
datei = Path(i18n["locales"][SPRACHE])
i18n["locales"] = {SPRACHE: str(datei)}
angular.write_text(json.dumps(projekt, indent=2) + "\n")

xlf = datei.read_text()
texte = json.loads(Path(sys.argv[1]).read_text())
neu = "".join(
    f'      <trans-unit id="{t["id"]}" datatype="html">\n'
    f"        <source>{escape(t['quelle'])}</source>\n"
    f'        <target state="final">{escape(t["text"])}</target>\n'
    "      </trans-unit>\n"
    for t in texte
    if f'<trans-unit id="{t["id"]}"' not in xlf
)
xlf, ersetzt = re.subn(r"(?=^ *</body>)", lambda _: neu, xlf, count=1, flags=re.MULTILINE)
if not ersetzt:
    sys.exit(f"{datei} hat einen unerwarteten Aufbau")
datei.write_text(xlf)
