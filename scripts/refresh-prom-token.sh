#!/usr/bin/env bash
# Save your Prometheus token for one Ascender workspace, then check it.
#
# Only the owner runs this, from their own terminal. No agent session may
# run it. The workspace's guard rules block it in sessions started there
# (`ascender bootstrap guard`).
# Run it for the first token (setup step B, "logins") and again each time
# the token expires (the daily run then says "token looks expired").
#
#   oc login ...                      # to the cluster the workspace watches
#   ~/git/ascender/scripts/refresh-prom-token.sh --workspace <folder>
#
# What it does:
#   1. Reads the workspace's cluster.yaml with Ascender's own loader:
#      prometheus.token_file, prometheus.url and kubernetes.server.
#   2. Stops, and writes nothing, if `oc` is missing, if there is no login
#      token, or if `oc` is logged in to another cluster than
#      kubernetes.server.
#   3. Reads your login token with `oc whoami -t` (only your local login;
#      nothing is sent) and writes it to token_file: a private temp file
#      next to it, then a move, then chmod 600. The token is never printed.
#   4. Runs Ascender's logins check (`ascender bootstrap status`). It looks
#      at the token file's size, owner and mode (it never opens it), checks
#      that the kubeconfig knows the cluster, and checks that no write
#      credential is set in this shell. It sends nothing.
#
# About read-only: this saves your own `oc` login token. It works, but it
# can do anything your account can do. A read-only service-account token
# (for example with `cluster-monitoring-view`) is safer. Put that one in the
# file by hand instead if you have it.
#
# The workspace comes from --workspace, or from ASCENDER_WORKSPACE.
# Exit codes: 0 saved and the check passes; 2 stopped, nothing written
# (an old token file stays as it was);
# 4 saved, but the check does not pass (it says why).

{ set +x; } 2>/dev/null          # a trace would print the token
set -euo pipefail

stop() {
  echo "STOPPED: $*" >&2
  echo "Nothing was written." >&2
  exit 2
}

usage() {
  echo "usage: $(basename "$0") --workspace <folder>   (or set ASCENDER_WORKSPACE)"
}

ws="${ASCENDER_WORKSPACE:-}"
while [ $# -gt 0 ]; do
  case "$1" in
    --workspace) [ $# -ge 2 ] || stop "--workspace needs a folder."; ws="$2"; shift 2 ;;
    --workspace=*) ws="${1#--workspace=}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; stop "unknown argument: $1" ;;
  esac
done
[ -n "$ws" ] || { usage >&2; stop "give --workspace <folder> (or set ASCENDER_WORKSPACE)."; }
case "$ws" in "~"|"~/"*) ws="$HOME${ws#"~"}" ;; esac
[ -d "$ws" ] || stop "the workspace $ws is not a folder."
[ -f "$ws/cluster.yaml" ] || stop "$ws has no cluster.yaml yet. Set that up first (setup step B)."

# This checkout, found through any link to this script.
src="$0"
while [ -L "$src" ]; do
  link="$(readlink "$src")"
  case "$link" in /*) src="$link" ;; *) src="$(dirname "$src")/$link" ;; esac
done
root="$(cd "$(dirname "$src")/.." && pwd)"
py="$root/.venv/bin/python"
ascender="$root/.venv/bin/ascender"
[ -x "$py" ] && [ -x "$ascender" ] \
  || stop "no Ascender .venv in $root. Install Ascender first (setup step A)."

# Step 1: the three settings, from Ascender's own cluster.yaml loader.
read_settings='
import os, sys
from pathlib import Path


def stop(msg):
    print("STOPPED: " + msg, file=sys.stderr)
    print("Nothing was written.", file=sys.stderr)
    sys.exit(2)


try:
    import yaml
    from ascender import unattended
    from ascender.collect import kube
    from detectors.core import scope
except ImportError as exc:
    stop(f"the .venv cannot load Ascender ({exc}). Install it again (setup step A).")
try:
    flag = unattended.which(None)
except (Exception, SystemExit) as exc:     # the old flag name stops with SystemExit
    stop(str(exc) or "the unattended flag cannot be read.")
if flag:
    stop(f"{flag} is set, so this is an unattended session. Only the owner saves the "
         "token, from their own terminal.")
path = Path(sys.argv[1]) / "cluster.yaml"
try:
    cluster = scope.load_cluster(path)
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    k = doc.get("kubernetes") if isinstance(doc, dict) else None
    if not isinstance(k, dict) or not k.get("server"):
        stop("cluster.yaml has no kubernetes.server, so this script cannot check which "
             "cluster your oc login is for. Add it to cluster.yaml, or put the token in "
             "the file by hand (chmod 600).")
    server = kube.settings_from(doc, cluster.namespaces()).server
except (scope.ScopeError, kube.KubeSetupError, yaml.YAMLError, OSError) as exc:
    stop(f"cluster.yaml: {exc}")
prom = dict(cluster.prometheus or {})
tf = str(prom.get("token_file") or "").strip()
url = str(prom.get("url") or "").strip()
if not tf:
    stop("cluster.yaml names no prometheus.token_file.")
if not url:
    stop("cluster.yaml names no prometheus.url.")
target = Path(os.path.expanduser(tf))
if not target.is_absolute():
    stop(f"prometheus.token_file must be a full path, not {tf}.")
for v in (str(target), url, server):
    if "\n" in v or "\r" in v:
        stop("cluster.yaml holds a line break in token_file, url or kubernetes.server.")
print(target)
print(url)
print(server)
'
settings="$("$py" -I -c "$read_settings" "$ws")" || exit 2
{ IFS= read -r target; IFS= read -r prom_url; IFS= read -r want_server; } <<< "$settings"

# Step 2: the oc login must be for the cluster this workspace watches.
command -v oc >/dev/null 2>&1 || stop "'oc' is not installed or not on PATH."
have_server="$(oc whoami --show-server 2>/dev/null)" || have_server=""
while [ "${have_server%/}" != "$have_server" ]; do have_server="${have_server%/}"; done
[ -n "$have_server" ] || stop "oc is not logged in. Run 'oc login $want_server' first."
if [ "$have_server" != "$want_server" ]; then
  stop "oc is logged in to $have_server, but this workspace watches $want_server" \
       "(kubernetes.server in cluster.yaml). Run 'oc login $want_server', then run this again."
fi

if [ -L "$target" ]; then
  stop "$target is a link. Point prometheus.token_file at the real file."
elif [ -e "$target" ] && [ ! -f "$target" ]; then
  stop "$target is there but is not a file."
fi
dir="$(dirname "$target")"
[ -d "$dir" ] || stop "the folder $dir is not there. Make it first: mkdir -p '$dir' && chmod 700 '$dir'"

# Step 3: the token, written so a half-written or readable file never exists.
if ! token="$(oc whoami -t 2>/dev/null)" || [ -z "$token" ]; then
  unset token
  stop "no login token. Run 'oc login $want_server' first, then run this again."
fi
case "$token" in
  *[[:space:]]*) unset token; stop "the token from 'oc whoami -t' has spaces in it, so it is not one token." ;;
esac
umask 077
tmp="$(mktemp "${target}.XXXXXX")" || { unset token; stop "cannot make a temp file in $dir."; }
trap 'rm -f "$tmp"' EXIT
trap 'exit 130' INT TERM HUP
# printf is built in: the token is never a program argument.
printf '%s\n' "$token" > "$tmp" || { unset token; stop "cannot write the temp file in $dir."; }
unset token
mv -f "$tmp" "$target" || stop "cannot move the new token into $target."
trap - EXIT INT TERM HUP
chmod 600 "$target" || { echo "FAILED: the token is saved, but 'chmod 600 $target' failed." >&2; exit 4; }
echo "Token saved to $target (only you can read it). It was not printed."
echo "Ascender reads Prometheus at $prom_url with it."

# Step 4: Ascender's own logins check. It does not use the token; it sends nothing.
echo "Checking with Ascender's logins check ..."
verdict='
import json, sys
try:
    doc = json.load(sys.stdin)
    row = next(r for r in doc["steps"] if r["step"] == "logins")
except Exception:
    print("FAILED: Ascender'"'"'s status did not answer (see above).")
    sys.exit(1)
ok = row.get("state") == "done"
print(("OK: " if ok else "FAILED: ") + str(row.get("why") or ""))
for n in row.get("notes") or []:
    print(f"  (note: {n})")
sys.exit(0 if ok else 1)
'
status_json="$("$ascender" bootstrap status --workspace "$ws" --json)" || true
if printf '%s' "$status_json" | "$py" -I -c "$verdict"; then
  ok=1
else
  ok=0
fi

echo
echo "Note: this is your own oc login token. It works, but it can do anything your"
echo "account can do. A read-only service-account token (for example with"
echo "cluster-monitoring-view) is safer. Put that one in the file by hand instead if"
echo "you have it."
if [ "$ok" = 1 ]; then
  echo
  echo "The check does not use the token. The next Prometheus read (ascender record"
  echo "probe, or the daily run) is the first to use it. If that read says 401 or 403,"
  echo "Prometheus refused it: log in again and run this again."
  exit 0
fi
echo "FAILED: the token is saved, but Ascender's logins check does not pass. Fix what" >&2
echo "it says above, then run 'ascender bootstrap status' again." >&2
exit 4
