#!/usr/bin/env bash
set -euo pipefail

# This script starts the full local development environment:
# 1. Builds and starts all Docker containers, including the documentation site
# 2. Waits for GitLab to be ready
# 3. Sets up GitLab OAuth and tokens
# 4. Restarts Manytask with new environment variables

COMPOSE_FILE="${COMPOSE_FILE:-./compose/docker-compose.development.yml}"
GITLAB_URL="${GITLAB_URL:-http://localhost:8929}"
SETUP_SCRIPT="${SETUP_SCRIPT:-./scripts/setup_local_gitlab.sh}"

compose=(docker compose --env-file .env -f "${COMPOSE_FILE}")

log() { echo "[INFO] $*"; }
err() { echo "[ERROR] $*" >&2; }

check_requirements() {
    log "Checking requirements..."

    if ! command -v docker &> /dev/null; then
        err "Docker is not installed or not in PATH"
        exit 1
    fi

    if ! docker compose version &> /dev/null; then
        err "Docker Compose v2 is not available. Install it and use 'docker compose'."
        exit 1
    fi

    if [ ! -f "${COMPOSE_FILE}" ]; then
        err "Docker Compose file not found: ${COMPOSE_FILE}"
        exit 1
    fi

    if [ ! -f "${SETUP_SCRIPT}" ]; then
        err "Setup script not found: ${SETUP_SCRIPT}"
        exit 1
    fi

    log "All requirements satisfied."
}

ensure_env_file() {
    if [ -f .env ]; then
        return
    fi

    if [ ! -f .env.example ]; then
        err "Env file not found and no template available: .env.example"
        exit 1
    fi

    cp .env.example .env
    log "Created .env from .env.example"
}

start_containers() {
    log "Building and starting Docker containers..."
    "${compose[@]}" up --build -d
    log "Containers started."
}

wait_for_gitlab() {
    log "Waiting for GitLab to be ready (this may take 2-3 minutes)..."

    local max_attempts=60
    local attempt=0

    while [ $attempt -lt $max_attempts ]; do
        if curl -fsS "${GITLAB_URL}/users/sign_in" >/dev/null 2>&1; then
            log "GitLab is ready."
            return 0
        fi

        attempt=$((attempt + 1))

        if [ $((attempt % 5)) -eq 0 ]; then
            log "Still waiting for GitLab... (attempt ${attempt}/${max_attempts})"
        fi

        sleep 5
    done

    err "GitLab did not become ready in time (waited $((max_attempts * 5)) seconds)"
    err "Check GitLab logs: docker logs manytask_gitlab"
    exit 1
}

setup_gitlab() {
    log "Running GitLab setup script..."

    if ! bash "${SETUP_SCRIPT}"; then
        err "GitLab setup failed"
        exit 1
    fi

    log "GitLab setup completed."
}

restart_manytask() {
    log "Restarting Manytask with new environment variables..."
    "${compose[@]}" up -d manytask
    log "Manytask restarted."
}

show_success_message() {
    echo ""
    echo "=========================================="
    echo " Local development environment is ready!"
    echo "=========================================="
    echo ""
    echo "Services:"
    echo "  Manytask:    http://localhost:8081"
    echo "  Docs:        http://localhost:8082"
    echo "  GitLab:      http://localhost:8929"
    echo "  Registry:    localhost:5050"
    echo ""
    echo "GitLab credentials:"
    echo "  Username:    root"
    echo "  Password:    changeme123!"
    echo ""
    echo "Commands:"
    echo "  Check status: ${compose[*]} ps"
    echo "  View logs:    docker logs -f test-manytask"
    echo "                docker logs -f manytask_gitlab"
    echo "  Restart Manytask:"
    echo "                docker restart test-manytask"
    echo "  Rebuild and restart Manytask:"
    echo "                ${compose[*]} up --build --no-deps -d manytask"
    echo "  Rebuild and restart docs:"
    echo "                ${compose[*]} up --build --no-deps -d docs"
    echo "  Stop all:     ${compose[*]} down"
    echo ""
}

main() {
    if [[ $# -gt 1 || ( $# -eq 1 && "$1" != "--with-s3" ) ]]; then
        err "Usage: $0 [--with-s3]"
        exit 2
    fi

    log "Starting local development environment..."
    echo ""

    check_requirements
    ensure_env_file
    if [[ ${1:-} == --with-s3 ]]; then
        log "Preparing the local submission archive..."
        bash ./scripts/setup_local_s3.sh
        compose+=(-f ./compose/docker-compose.s3.yml)
    fi
    start_containers
    wait_for_gitlab
    setup_gitlab
    restart_manytask

    show_success_message
}

main "$@"
