#!/bin/sh
# Install unisolate system-wide.
#
#     sudo ./install.sh
#
# Copies the package to the interpreter's site directory and the checker to
# /usr/local/bin. Nothing else: the uid pool, the work dir and the cgroup root
# are created on first use by unisolate itself, because cgroupfs does not
# survive a reboot and accounts do not need a build step to exist.
#
# Idempotent. Run it again after editing anything under src/ -- and in
# particular after editing shim.py, which is read from the installed copy on
# every spawn, never from this repo.
#
#   UNISOLATE_PREFIX   override the site directory (default: sysconfig purelib)

set -eu

REPO=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PYTHON=${PYTHON:-python3}

say() { printf '%s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

say "unisolate installer"
say "==================="

# --- 1. preconditions ------------------------------------------------------

[ "$(id -u)" -eq 0 ] || die "must run as root:  sudo $0"

command -v "$PYTHON" >/dev/null 2>&1 || die "$PYTHON not found"

if ! "$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)'; then
    die "$PYTHON is $("$PYTHON" -V 2>&1); unisolate needs 3.10 or newer"
fi

[ -f /sys/fs/cgroup/cgroup.controllers ] \
    || die "cgroup v2 is not mounted (no /sys/fs/cgroup/cgroup.controllers)"

[ -f "$REPO/src/unisolate/__init__.py" ] \
    || die "does not look like the unisolate repo: $REPO/src/unisolate missing"

# --- 2. destination --------------------------------------------------------

SITE=${UNISOLATE_PREFIX:-$("$PYTHON" -c 'import sysconfig; print(sysconfig.get_path("purelib"))')}
DEST="$SITE/unisolate"

say "  python     $(command -v "$PYTHON") ($("$PYTHON" -V 2>&1))"
say "  source     $REPO"
say "  install to $DEST"
say ""

# The installed package must be on a native filesystem. Measured: reading the
# shim from /mnt (9p) costs 89 ms per spawn instead of 22 ms, and it is read
# on every spawn. The SOURCE may live on /mnt; only the installed copy matters.
case "$DEST" in
    /mnt/*)
        die "site directory $DEST is on a 9p mount; every spawn would pay a 4x penalty.
       Set UNISOLATE_PREFIX to a native path, e.g.:
         sudo UNISOLATE_PREFIX=/usr/local/lib/unisolate-pkg $0
       (any directory already on PYTHONPATH works), or run install.sh from a
       copy of the repo on the native filesystem:  cp -r \"$REPO\" ~/unisolate"
        ;;
esac

# --- 3. copy the package ---------------------------------------------------

# Recreate rather than merge: a rename across filesystems cannot be atomic,
# and a stale .pyc from a removed module would shadow nothing but confuse.
rm -rf "$DEST"
mkdir -p "$DEST"

find "$REPO/src/unisolate" -name '*.py' -type f | while read -r f; do
    rel=${f#"$REPO/src/unisolate/"}
    mkdir -p "$DEST/$(dirname "$rel")"
    cp "$f" "$DEST/$rel"
done

# root-owned, not writable by group or other: this package contains the shim,
# which runs as root. A pool uid that can write it gets root on the next spawn.
chown -R root:root "$DEST"
chmod -R u=rwX,go=rX "$DEST"

say "  package    $(find "$DEST" -name '*.py' | wc -l) files, root-owned, go-w"

# --- 4. copy the checker ---------------------------------------------------

install -o root -g root -m 0755 "$REPO/bin/unisolate-check" /usr/local/bin/unisolate-check
say "  checker    /usr/local/bin/unisolate-check"

# --- 5. prove the import works --------------------------------------------

if "$PYTHON" -c 'import unisolate, sys; sys.exit(0 if unisolate.__version__ else 1)' 2>/dev/null; then
    VER=$("$PYTHON" -c 'import unisolate; print(unisolate.__version__)')
    say ""
    say "installed unisolate $VER"
    say ""
    say "next:  sudo unisolate-check   (read-only; reports what this host can do)"
    say "note:  the uid pool, the work dir and the cgroup root are created on first spawn"
else
    die "installed, but 'import unisolate' fails -- check PYTHONPATH / site directory"
fi
