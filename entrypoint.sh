#!/usr/bin/env bash
# ARTEX on a big Railway overlay: PostgreSQL 16 (tuned for a 1 GB cgroup) +
# ttyd operator shell + the ARTEX panel.
#
# Disk layout
#   /opt/pgdata     PostgreSQL cluster   -> overlay (big, ephemeral)
#   /opt/artex/data ARTEX data dir       -> overlay (big, ephemeral)
#   /opt/artex/keys JWT key material     -> /root (persistent volume) when available
#   /root           persistent volume     -> small (434 MB), keeps Railway on
#                                          the legacy stacker (2.9 TB overlay)
set -u
log() { echo "[entrypoint] $*"; }

PGBIN="${ARTEX_PGBIN:-/usr/lib/postgresql/16/bin}"
PGDATA="${ARTEX_PGDATA:-/opt/pgdata}"
APPDIR="${ARTEX_APP_DIR:-/opt/artex}"
TTYD_PORT="${TTYD_PORT:-8081}"
ARTEX_PORT="${ARTEX_PORT:-8789}"
PROXY_PORT="${PROXY_PORT:-8787}"
TTYD_PW="${ROOT_PASSWORD:-railway}"
export ARTEX_JWT_KEY_DIR="${ARTEX_JWT_KEY_DIR:-$APPDIR/keys}"

# ---------- PostgreSQL ----------
# initdb refuses any non-empty target, so PGDATA must contain nothing at all
# before the first init (a stray "$PGDATA/run" dir is enough to break it).
if [ ! -s "$PGDATA/PG_VERSION" ]; then
  log "initdb -> $PGDATA"
  rm -rf "$PGDATA"
  mkdir -p "$PGDATA"
  chown postgres:postgres "$PGDATA"
  chmod 700 "$PGDATA"
  su postgres -s /bin/bash -c "$PGBIN/initdb -D '$PGDATA' -U postgres --auth-local=trust --auth-host=trust" >/dev/null \
    || { log "INITDB FAILED"; exit 1; }
  # 1 GB RAM budget: keep Postgres tiny, the agent is the memory hog
  cat >> "$PGDATA/postgresql.conf" <<'EOF'
shared_buffers = 16MB
work_mem = 1MB
maintenance_work_mem = 16MB
max_connections = 20
effective_cache_size = 64MB
listen_addresses = '127.0.0.1'
port = 5432
fsync = off
synchronous_commit = off
full_page_writes = off
EOF
  chown postgres:postgres "$PGDATA/postgresql.conf"
fi

if ! su postgres -s /bin/bash -c "$PGBIN/pg_ctl -D '$PGDATA' -l /tmp/pg.log -o '-p 5432 -c listen_addresses=127.0.0.1' -w start"; then
  log "POSTGRES FAILED"
  [ -f /tmp/pg.log ] && tail -20 /tmp/pg.log
  exit 1
fi
log "postgres up"

for _ in $(seq 1 30); do
  su postgres -s /bin/bash -c "$PGBIN/psql -p 5432 -tAc 'SELECT 1'" >/dev/null 2>&1 && break
  sleep 1
done

# role + database (idempotent)
# Real password comes from the ARTEX_PG_PASSWORD env var (injected by deploy);
# the fallback is random-at-boot so no credential is ever committed.
PGPASS="${ARTEX_PG_PASSWORD:-$(head -c 24 /dev/urandom | base64 | tr -d '/+=')}"
psql_su() { su postgres -s /bin/bash -c "$PGBIN/psql -p 5432 -tAc \"$1\""; }
[ "$(psql_su "SELECT 1 FROM pg_roles WHERE rolname='artex'")" = "1" ] \
  || su postgres -s /bin/bash -c "$PGBIN/psql -p 5432 -c \"CREATE ROLE artex LOGIN PASSWORD '$PGPASS' SUPERUSER\"" >/dev/null
[ "$(psql_su "SELECT 1 FROM pg_database WHERE datname='artex'")" = "1" ] \
  || su postgres -s /bin/bash -c "$PGBIN/psql -p 5432 -c 'CREATE DATABASE artex OWNER artex'" >/dev/null
log "postgres ready (role artex, db artex)"

# ---------- keys ----------
mkdir -p "$ARTEX_JWT_KEY_DIR" "$APPDIR/data"
chmod 700 "$ARTEX_JWT_KEY_DIR"
if [ ! -f "$ARTEX_JWT_KEY_DIR/secret.key" ]; then
  # 32 bytes, base64 - same format ARTEX accepts for ARTEX_SECRET_KEY
  head -c 32 /dev/urandom | base64 -w0 > "$ARTEX_JWT_KEY_DIR/secret.key"
  chmod 600 "$ARTEX_JWT_KEY_DIR/secret.key"
  log "generated keys/secret.key"
fi

# ---------- ttyd operator shell ----------
if [ -x /usr/local/bin/ttyd ]; then
  (
    while true; do
      /usr/local/bin/ttyd -W -i 0.0.0.0 -p "$TTYD_PORT" -b /ttyd -c "root:${TTYD_PW}" /bin/bash
      echo "[entrypoint] ttyd exited rc=$? -> restart in 1s"
      sleep 1
    done
  ) &
  log "ttyd shell on :$TTYD_PORT (background)"
fi

# ---------- disk banner ----------
log "disk: $(df -h / | tail -1)"

# ---------- ARTEX ----------
# ARTEX runs on 8789 (internal), the single public port 8787 is the router:
#   /ttyd* -> ttyd shell,  /* -> ARTEX panel
cd "$APPDIR" || exit 1
export ARTEX_SANDBOX="${ARTEX_SANDBOX:-off}"
export ARTEX_ALLOW_UNISOLATED="${ARTEX_ALLOW_UNISOLATED:-1}"
export ARTEX_BIND_ADDR="${ARTEX_BIND_ADDR:-0.0.0.0}"
export ARTEX_NOISE_PROFILE="${ARTEX_NOISE_PROFILE:-quiet}"
log "starting ARTEX (sandbox=$ARTEX_SANDBOX, addr=${ARTEX_BIND_ADDR}:8789)"

(
  cd "$APPDIR" || exit 1
  while true; do
    ./start.sh -addr "${ARTEX_BIND_ADDR}:8789" -proxy 127.0.0.1:8788
    echo "[entrypoint] artex exited rc=$? -> restart in 2s"
    sleep 2
  done
) &
ARTEX_PID=$!
log "artex supervisor pid=$ARTEX_PID"

# wait for the panel to answer before the router starts accepting traffic
for _ in $(seq 1 60); do
  if curl -sf -m 3 -o /dev/null "http://127.0.0.1:8789/" 2>/dev/null; then
    log "artex panel responding on 8789"
    break
  fi
  sleep 2
done

log "router on :8787 (/ttyd -> shell, / -> panel)"
exec python3 /opt/boot/proxy_artex.py
