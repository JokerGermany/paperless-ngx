"""Datenbankteil von install.sh, läuft mit dem Python von Paperless in dessen src-Ordner."""

import os
import subprocess
import sys

sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "paperless.settings")

from django.conf import settings
from django.db import connection
from django.db import transaction

TABELLEN = [
    f"documents_workflowaction_{feld}"
    for feld in (
        "assign_delete_users",
        "assign_delete_groups",
        "remove_delete_users",
        "remove_delete_groups",
    )
]
MIGRATIONEN = [
    ("documents", "0032_workflowaction_assign_delete_groups_and_more"),
    ("paperless", "0019_applicationconfiguration_delete_permissions_enabled"),
]
RECHTE_TABELLEN = ["guardian_userobjectpermission", "guardian_groupobjectpermission"]
LOESCHRECHTE = r"""
    permission_id IN (
        SELECT p.id FROM auth_permission p
        JOIN django_content_type c ON c.id = p.content_type_id
        WHERE p.codename LIKE 'delete\_%' AND c.app_label IN ('documents', 'paperless_mail')
    )
"""


def schema():
    """Sind die Tabellen schon da, etwa von einer früheren Version?"""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM django_migrations WHERE app = %s AND name = %s",
            MIGRATIONEN[0],
        )
        print("ja" if cursor.fetchone() else "nein")


def sichern(ziel):
    db = settings.DATABASES["default"]
    befehl = ["pg_dump", "-Fc", "-f", ziel, "-U", db["USER"], "-d", db["NAME"]]
    if db.get("HOST"):
        befehl += ["-h", db["HOST"]]
    if db.get("PORT"):
        befehl += ["-p", str(db["PORT"])]
    umgebung = {**os.environ, "PGPASSWORD": db.get("PASSWORD") or ""}
    subprocess.run(befehl, check=True, env=umgebung)


def absichern():
    """
    Nach einem offiziellen Update kennt Paperless diese Tabellen nicht mehr. Damit
    es trotzdem Benutzer, Gruppen und Workflow-Aktionen löschen kann, die darin
    noch vorkommen, räumt die Datenbank die Einträge selbst auf.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid)
            FROM pg_constraint
            WHERE contype = 'f' AND confdeltype = 'a' AND conrelid::regclass::text = ANY(%s)
            """,
            [TABELLEN],
        )
        for tabelle, name, regel in cursor.fetchall():
            neu = regel.replace(" DEFERRABLE", " ON DELETE CASCADE DEFERRABLE", 1)
            cursor.execute(
                f'ALTER TABLE {tabelle} DROP CONSTRAINT "{name}", ADD CONSTRAINT "{name}" {neu}',
            )


def bereinigen(mit_rechten=None):
    """Entfernt alles, was die Löschberechtigungen in der Datenbank angelegt haben."""
    with transaction.atomic(), connection.cursor() as cursor:
        for tabelle in TABELLEN:
            cursor.execute(f"DROP TABLE IF EXISTS {tabelle}")
        cursor.execute(
            "ALTER TABLE paperless_applicationconfiguration"
            " DROP COLUMN IF EXISTS delete_permissions_enabled",
        )
        for migration in MIGRATIONEN:
            cursor.execute("DELETE FROM django_migrations WHERE app = %s AND name = %s", migration)
        cursor.execute(
            "DELETE FROM django_migrations WHERE name LIKE %s",
            [r"%\_merge\_delete\_permissions"],
        )
        if mit_rechten:
            for tabelle in RECHTE_TABELLEN:
                cursor.execute(f"DELETE FROM {tabelle} WHERE {LOESCHRECHTE}")
            cursor.execute(
                "UPDATE documents_uisettings SET settings = settings"
                " #- '{permissions,default_delete_users}' #- '{permissions,default_delete_groups}'"
                " WHERE settings #> '{permissions,default_delete_users}' IS NOT NULL"
                " OR settings #> '{permissions,default_delete_groups}' IS NOT NULL",
            )


def rechte():
    """Anzahl der vergebenen Löschrechte an einzelnen Objekten."""
    with connection.cursor() as cursor:
        summe = 0
        for tabelle in RECHTE_TABELLEN:
            cursor.execute(f"SELECT count(*) FROM {tabelle} WHERE {LOESCHRECHTE}")
            summe += cursor.fetchone()[0]
        print(summe)


if __name__ == "__main__":
    if connection.vendor != "postgresql":
        sys.exit(f"Nur PostgreSQL wird unterstützt, gefunden: {connection.vendor}")
    befehle = {f.__name__: f for f in (schema, sichern, absichern, bereinigen, rechte)}
    befehle[sys.argv[1]](*sys.argv[2:])
