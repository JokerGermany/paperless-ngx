**English** | [Deutsch](README.de.md)

# Delete permissions for Paperless-ngx

Unofficial extension for [Paperless-ngx](https://github.com/paperless-ngx/paperless-ngx): in addition to "View" and
"Edit", you can grant "Delete" permissions for individual documents, tags, etc. Delete includes edit and view.
Users with delete permissions can move documents to the trash and restore them, but not delete them permanently.

For every new Paperless-ngx release, this branch automatically builds a package for the
[LXC from the Proxmox community scripts](https://community-scripts.org/scripts?q=paperless&preview=paperless-ngx) with
PostgreSQL. You can find the packages under **Releases**.

The scripts, their options and their messages are in German.

## Setup

This branch is named `paket` ("package") and shares no history with the Paperless-ngx source code. It has to be the
**default branch** of the fork, because GitHub only runs schedules and "Run workflow" from there. **Actions** and
**Issues** also have to be enabled in the fork.

Releases are named `paket-v3.6.3` etc., so that they don't collide with the tags of Paperless-ngx.

## Installing and updating

Install the update script once, as root in the LXC:

```bash
curl -fsSL -o /usr/local/bin/paperless-update https://raw.githubusercontent.com/JokerGermany/paperless-ngx/paket/lxc/paperless-update
chmod +x /usr/local/bin/paperless-update
```

From then on, always run `paperless-update` instead of `update`. It only starts the community scripts' update if the
package for the new version is already available, and installs the package afterwards. `paperless-update --pruefen` only
checks and changes nothing. If there is a new build of the package for the installed version, it installs that as well.

Enable the feature under **Application Configuration → General Settings → Enable Delete Permissions**. This setting and
all granted permissions are kept across updates.

`install.sh` only changes anything if the version and checksums match exactly. It first backs up the database and files
to `/opt/paperless_loeschberechtigungen_backup` (keeping the three most recent database backups) and restores the
previous state if something goes wrong.

## Removing

```bash
paperless-update --entfernen                 # restore the original program and database schema
paperless-update --entfernen --mit-rechten   # also remove all granted delete permissions
```

This still works after an official update has replaced the program files. Without `--mit-rechten`, granted delete
permissions stay in the database: the original doesn't show them, but honors them when deleting through the API. The
folder with the backups is left in place.

## How the action works

Every four hours it checks for a new Paperless-ngx release. If there is one, it

1. applies the patch to the source code and connects its migrations with new ones from Paperless-ngx,
2. runs the tests related to permissions and builds the user interface (German and English),
3. installs the package in a replica of the LXC, uses it in a browser, simulates an update, removes it again and compares
   the files and database schema with the original,
4. publishes it as release `paket-v<version>`.

If something fails, there is no package but an issue. Only the latest release is built automatically. Older ones can be
built by entering their version number under **Run workflow**.

## When the patch no longer applies

If Paperless-ngx changes the same code, the patch has to be adapted manually. The issue links to the workflow run, which
lists the affected files. In a checkout of this branch, using 3.7.0 as an example:

```bash
NEW=3.7.0
git clone https://github.com/paperless-ngx/paperless-ngx /tmp/paperless
git -C /tmp/paperless switch -c delete-permissions "v$NEW"
git -C /tmp/paperless am --3way "$PWD/patches/programm.patch"
# Resolve the conflicts in /tmp/paperless, then run there: git add -A && git am --continue
git -C /tmp/paperless format-patch -1 --full-index --stdout > patches/programm.patch
echo "$NEW" >> patches/BASIS
git commit -am "Update patch for Paperless-ngx $NEW" && git push
```

The push builds the package right away and closes the issue if everything succeeds. `patches/BASIS` lists all versions
that parts of the patches were written for.

If only a test file from `patches/tests.patch` no longer applies, it is skipped and mentioned in the release.

## Building it yourself

```bash
skripte/bauen.sh 3.6.3                          # result in build/3.6.3/
sudo WEGWERF=ja skripte/paket_testen.sh 3.6.3   # only in a disposable environment
```

## Origin and license

The patch and scripts were written by Claude, an AI assistant. According to its
[AGENTS.md](https://github.com/paperless-ngx/paperless-ngx/blob/dev/AGENTS.md), Paperless-ngx does not accept pull
requests that are mostly AI-derived. Please also don't report bugs there that only occur with this extension.

License: GPL-3.0, like Paperless-ngx, see [LICENSE](LICENSE). No warranty.
