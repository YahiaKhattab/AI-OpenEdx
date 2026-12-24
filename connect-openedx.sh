#!/usr/bin/env bash
# Connects this folder to the Open edX that Tutor runs on this computer:
#   - Open edX uses the XBlock directly from here, so changes only need: tutor local restart lms cms
#   - Open edX and the backend share a secret
# Safe to run again. Nothing is deleted, and Tutor's old settings are copied first.
set -euo pipefail
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"

IN_CONTAINER=/mnt/adaptive-quiz-xblock
MOUNT="lms,cms,lms-worker,cms-worker:$PWD/adaptive-quiz-xblock:$IN_CONTAINER"
ENV_FILE=adaptive-quiz/.env
BACKUP="$HOME/adaptive-quiz-backup/$(date +%Y-%m-%d_%H-%M-%S)"

stop() { echo "Stopped: $1" >&2; exit 1; }
step() { printf '\n== %s\n' "$1"; }

command -v tutor > /dev/null || stop "the tutor command was not found."
docker info > /dev/null 2>&1 || stop "Docker is not running. Start Docker Desktop first."
[ -f "$ENV_FILE" ] || stop "$ENV_FILE is missing. Copy adaptive-quiz/.env.example to $ENV_FILE and fill it in."

step "1. Copying Tutor's current settings to $BACKUP"
(umask 077 && mkdir -p "$BACKUP" && cp "$(tutor config printroot)/config.yml" "$BACKUP/")
# Page templates that were changed by hand inside the containers would get lost when they are created again.
for container in tutor_local-lms-1 tutor_local-cms-1; do
    { docker diff "$container" 2> /dev/null || true; } | sed -n 's/^[AC] \(\/openedx\/\(edx-platform\/[a-z]*\/templates\|themes\)\/.*\.html\)$/\1/p' | while read -r file; do
        mkdir -p "$BACKUP/$container$(dirname "$file")"
        docker cp "$container:$file" "$BACKUP/$container$file" > /dev/null
        echo "$container:$file" >> "$BACKUP/changed-by-hand"
        echo "Kept a file changed by hand: $file"
    done
done

step "2. Setting up Tutor"
mkdir -p "$(tutor plugins printroot)"
cp tutor-plugin/adaptivequiz.yml "$(tutor plugins printroot)/"
tutor config printvalue PLUGINS | grep -q "'adaptivequiz'" || tutor plugins enable adaptivequiz
mounts() { tutor config printvalue MOUNTS | python3 -c "import ast, sys; print(*ast.literal_eval(sys.stdin.read()), sep='\n')"; }
mounts | { grep "adaptive-quiz-xblock" || true; } | while read -r old; do
    [ "$old" = "$MOUNT" ] || tutor mounts remove "$old"
done
mounts | grep -qxF -- "$MOUNT" || tutor mounts add "$MOUNT"
tutor config save

step "3. Sharing the secret with the backend"
secret="$(tutor config printvalue ADAPTIVEQUIZ_SECRET)"
if grep -qxF "BACKEND_SECRET=$secret" "$ENV_FILE"; then
    echo "Already done."
else
    # An older or empty line stays out of the way: the last one counts.
    printf '\nBACKEND_SECRET=%s\n' "$secret" >> "$ENV_FILE"
    echo "Added to $ENV_FILE."
fi

step "4. Starting Open edX with the new settings (a few minutes)"
tutor local start --detach
tutor local exec lms sh -c "cd $IN_CONTAINER && python setup.py --quiet egg_info"
if [ -f "$BACKUP/changed-by-hand" ]; then
    while read -r place; do
        if docker cp "$BACKUP/${place%%:*}${place#*:}" "$place" > /dev/null; then
            echo "Put back: ${place#*:}"
        else
            echo "Could not put back ${place#*:}. A copy is in $BACKUP."
        fi
    done < "$BACKUP/changed-by-hand"
fi
tutor local restart lms cms

step "5. Checking"
found="$(tutor local exec lms ./manage.py lms shell -c \
    "from xblock.core import XBlock; print('XBLOCK', XBlock.load_class('adaptivequiz').__name__)" 2>&1 || true)"
if [[ "$found" == *"XBLOCK AdaptiveQuizXBlock"* ]]; then
    echo "Open edX uses the XBlock from this folder. Now start the backend."
else
    tail -n 5 <<< "$found"
    echo "Open edX does not find the XBlock yet. To go back to the old settings:"
    echo "  cp $BACKUP/config.yml \"\$(tutor config printroot)/\" && tutor config save && tutor local start --detach"
    exit 1
fi
