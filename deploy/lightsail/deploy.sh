#!/usr/bin/env bash
# Deploy one CI-tested API image and one published data release on the Lightsail host.
#
# Installed outside the checkout as ~ubuntu/kakarayan-deploy, the forced command of the
# restricted deploy key. It can also be run on the host:
#   kakarayan-deploy deploy <commit> <release-id> < api-image.tar.gz
#   kakarayan-deploy status
# The image is read from stdin only when it is not already loaded. Any failure after the
# first change restores the previous checkout, .env, data generation, and containers.
# A successful deploy installs the deployed commit's copy of this script.
set -Eeuo pipefail

main() {
  repo=${KAKARAYAN_REPO:-/opt/kakarayan}
  cd "$repo/deploy/lightsail"
  api=http://127.0.0.1:7860
  releases=${KAKARAYAN_RELEASES_URL:-https://github.com/FormosanBank/kakarayan/releases/download}
  smoke=${KAKARAYAN_SMOKE_QUERY:-mama}
  read -r -a args <<< "${SSH_ORIGINAL_COMMAND:-$*}"

  status() {
    curl -fsS --max-time 5 "$api/readyz" || echo "readyz unavailable"
    echo
    docker compose ps --format '{{.Service}}: {{.Status}}'
    df -h --output=avail / | tail -1 | xargs echo "free disk:"
  }

  case "${args[0]:-}" in
    status) status; exit 0 ;;
    deploy) ;;
    *) echo "usage: deploy <commit> <release-id> | status" >&2; exit 2 ;;
  esac
  commit=${args[1]:-}
  release=${args[2]:-}
  [[ $commit =~ ^[0-9a-f]{40}$ ]] || { echo "invalid commit: $commit" >&2; exit 2; }
  [[ $release =~ ^fb-[0-9]{8}-[0-9a-f]{7,12}$ ]] || { echo "invalid release: $release" >&2; exit 2; }
  image="kakarayan-api:$commit"
  manifest_url() {
    echo "$releases/data-$1/release-manifest.json"
  }
  # The API opens the selected data generation at startup. Recreate it even when its image
  # is unchanged, as in a data-only release, then apply any other service changes.
  start_services() {
    docker compose up -d --no-deps --force-recreate api
    docker compose up -d --remove-orphans
  }

  exec 9> "$repo/.deploy.lock"
  flock -n 9 || { echo "another deploy is running" >&2; exit 1; }

  if ! docker image inspect "$image" > /dev/null 2>&1; then
    echo "loading $image"
    gunzip | docker load > /dev/null
  fi
  revision=$(docker image inspect "$image" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')
  [ "$revision" = "$commit" ] || { echo "$image was built from $revision" >&2; exit 1; }

  previous_commit=$(git -C "$repo" rev-parse HEAD)
  previous_release=$(curl -fsS --max-time 5 "$api/readyz" | jq -r '.release_id // empty' || true)
  cp .env .env.previous

  rollback() {
    # Command substitutions inherit the trap; only the main shell restores, once.
    [[ $BASHPID == "$$" ]] || exit 1
    trap - ERR
    echo "deploy failed; restoring $previous_commit and ${previous_release:-the previous data}" >&2
    git -C "$repo" checkout -q --detach "$previous_commit"
    cp .env.previous .env
    if [ -n "$previous_release" ] && [ -d "data/generations/$previous_release" ]; then
      docker compose run --rm --no-deps api .venv/bin/python -m api.prepare_release \
        --manifest "$(manifest_url "$previous_release")" --data-root /data || true
    fi
    start_services
  }
  trap rollback ERR

  echo "checking out $commit"
  git -C "$repo" fetch -q origin
  git -C "$repo" checkout -q --detach "$commit"
  if grep -q '^KAKARAYAN_API_IMAGE=' .env; then
    sed -i "s|^KAKARAYAN_API_IMAGE=.*|KAKARAYAN_API_IMAGE=$image|" .env
  else
    echo "KAKARAYAN_API_IMAGE=$image" >> .env
  fi

  # The running container keeps its own files open, so it serves until the restart below.
  echo "activating $release"
  docker compose run --rm --no-deps api .venv/bin/python -m api.prepare_release \
    --manifest "$(manifest_url "$release")" --data-root /data
  start_services

  echo "waiting for readiness"
  for _ in $(seq 60); do
    if curl -fsS --max-time 3 "$api/readyz" 2> /dev/null \
      | jq -e --arg r "$release" --arg c "$commit" \
        '.release_id == $r and .image_commit == $c' > /dev/null; then
      break
    fi
    sleep 3
  done
  curl -fsS --max-time 3 "$api/readyz" \
    | jq -e --arg r "$release" --arg c "$commit" '.release_id == $r and .image_commit == $c'

  echo "running smoke queries"
  query="$api/v1/releases/$release"
  curl -fsS --max-time 15 "$query/dictionary?q=$smoke&language_id=lang_amis&match=exact" > /dev/null
  sentence=$(curl -fsS --max-time 15 \
    "$query/concordance?q=$smoke&language_id=lang_amis&match=contains&limit=1" | jq -er '.items[0].id')
  curl -fsS --max-time 15 "$query/sentences/$sentence" > /dev/null

  trap - ERR
  install -m 755 deploy.sh "$HOME/kakarayan-deploy"
  # The new release is serving, so a cleanup failure must not fail the deploy.
  docker compose run --rm --no-deps api .venv/bin/python -m api.prepare_release \
    --prune --data-root /data < /dev/null || echo "warning: old generations were not removed" >&2
  docker image ls kakarayan-api --format '{{.Tag}}' \
    | { grep -vxF -e "$commit" -e "$previous_commit" || true; } \
    | xargs -r -I{} docker image rm "kakarayan-api:{}" > /dev/null \
    || echo "warning: old images were not removed" >&2
  echo "deployed $image with $release"
  status
}

# Bash reads a function completely before running it, so replacing this file is safe.
main "$@"
