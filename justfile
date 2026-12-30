set shell := ["bash", "-euo", "pipefail", "-c"]

# Prompt for GPG password via pass, inject secrets in RAM, and start containers
up *args="-d":
    #!/usr/bin/env bash
    set -euo pipefail
    while IFS='=' read -r var path || [[ -n "$var" ]]; do
      [[ -z "$var" || "$var" == \#* || -z "$path" ]] && continue
      export "$var"="$(pass show "$path")"
    done < secrets.env
    docker compose up {{args}}

# Stop containers
down *args:
    docker compose down {{args}}

# Recreate containers with fresh secrets from pass
restart *args:
    #!/usr/bin/env bash
    set -euo pipefail
    while IFS='=' read -r var path || [[ -n "$var" ]]; do
      [[ -z "$var" || "$var" == \#* || -z "$path" ]] && continue
      export "$var"="$(pass show "$path")"
    done < secrets.env
    docker compose up -d --force-recreate {{args}}

# Build Docker image
build *args:
    ./scripts/build.sh {{args}}

# Run tests, rebuild image, load secrets from pass, and redeploy containers
deploy *args:
    ./scripts/deploy.sh {{args}}

# Tail container logs
logs *args="-f":
    docker compose logs {{args}}

# Show container status
status:
    docker compose ps

# Run unit and end-to-end API tests
test:
    python3 -m unittest discover -s tests -v

# Regex-only dry run against IMAP mailboxes (zero LLM cost, DB untouched) to estimate tokens & bandwidth
dry-run *args="--max-emails 100":
    #!/usr/bin/env bash
    set -euo pipefail
    while IFS='=' read -r var path || [[ -n "$var" ]]; do
      [[ -z "$var" || "$var" == \#* || -z "$path" ]] && continue
      export "$var"="$(pass show "$path")"
    done < secrets.env
    python3 scripts/dry_run_estimate.py {{args}}
