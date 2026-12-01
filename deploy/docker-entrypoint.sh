#!/bin/sh
# Starts `otab serve` by default; any other otab command can be given instead:
#   docker compose run --rm opentabular user add lan --role "Vietnam Sales" --editor
set -eu

project="${OTAB_PROJECT:-/project}"

# First start with OTAB_EXAMPLE set: copy that example into the empty project volume.
if [ -n "${OTAB_EXAMPLE:-}" ] && [ ! -e "$project/opentabular.yml" ]; then
  if [ ! -d "/opt/otab/examples/$OTAB_EXAMPLE" ]; then
    echo "OTAB_EXAMPLE=$OTAB_EXAMPLE: no such example (see /opt/otab/examples)" >&2
    exit 1
  fi
  cp -R "/opt/otab/examples/$OTAB_EXAMPLE/." "$project/"
  echo "Copied the $OTAB_EXAMPLE example into $project"
fi

# With git history on, make the project a repository on first start.
case "${OTAB_GIT_COMMIT:-}" in
  1|true|yes)
    if [ ! -d "$project/.git" ] && ! git -C "$project" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
      git -C "$project" init -q
      git -C "$project" add -A
      git -C "$project" -c user.name="OpenTabular server" -c user.email=server@opentabular.invalid \
        commit -q --allow-empty -m "Start of the project history"
      echo "Started a git repository in $project"
    fi
    ;;
esac

case "${1:-serve}" in
  sh|bash|python3|git|otab) exec "$@" ;;
  *) exec otab "$@" ;;
esac
