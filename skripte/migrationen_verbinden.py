"""
Verbindet die Migrationen der Löschberechtigungen mit denen neuerer Paperless-Versionen.

Die eigenen Migrationen behalten für immer Namen und Vorgänger, weil sie in
bestehenden Datenbanken schon als angewendet vermerkt sind. Bringt Paperless
weitere Migrationen mit, gibt es zwei Enden, und Django verweigert den Dienst.
Eine leere Merge-Migration führt beide zusammen.

Aufruf im src-Ordner von Paperless, nach dem Einspielen des Patches.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "paperless.settings")

import django

django.setup()

from django.apps import apps
from django.db.migrations.loader import MigrationLoader

EIGENE = {
    "documents": "0032_workflowaction_assign_delete_groups_and_more",
    "paperless": "0019_applicationconfiguration_delete_permissions_enabled",
}

VORLAGE = '''\
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("{app}", "{eigene}"),
        ("{app}", "{andere}"),
    ]

    operations = []
'''

for app, enden in MigrationLoader(None).detect_conflicts().items():
    eigene = EIGENE.get(app)
    andere = [name for name in enden if name != eigene]
    if eigene not in enden or len(andere) != 1:
        sys.exit(f"Unerwartete Migrationen in {app}: {', '.join(sorted(enden))}")
    # Die Nummer wächst mit der letzten Migration von Paperless, der Name ist
    # damit für jeden Stand eindeutig. datenbank.py erkennt ihn an der Endung.
    nummer = int(andere[0].split("_")[0]) + 1
    datei = Path(apps.get_app_config(app).path) / "migrations" / f"{nummer:04}_merge_delete_permissions.py"
    datei.write_text(VORLAGE.format(app=app, eigene=eigene, andere=andere[0]))
    print(f"{app}: {datei.name} verbindet {eigene} mit {andere[0]}")

if uebrig := MigrationLoader(None).detect_conflicts():
    sys.exit(f"Migrationen lassen sich nicht verbinden: {uebrig}")
