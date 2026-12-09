#!/usr/bin/env bash
# Start a throwaway BookStack (linuxserver image) with MariaDB and PostgreSQL (pgvector image) in
# docker, all data on tmpfs, and write the admin API token to .bookstack.env.
# Test instance only: the token and passwords below are not secrets.
set -euo pipefail
BS_IMAGE=${BS_IMAGE:-lscr.io/linuxserver/bookstack:version-v26.12}
DB_IMAGE=${DB_IMAGE:-mariadb:11.4}
PG_IMAGE=${PG_IMAGE:-pgvector/pgvector:pg16}
NET=${BS_NETWORK:-bsr}
PORT=${BS_PORT:-6875}
PGPORT=${PGPORT:-15460}
HOOKPORT=${HOOK_PORT:-8099}

docker network inspect "$NET" >/dev/null 2>&1 || docker network create --subnet 172.31.250.0/24 "$NET" >/dev/null
docker rm -f bsr-app bsr-db bsr-pg >/dev/null 2>&1 || true
docker run -d --name bsr-db --network "$NET" --tmpfs /var/lib/mysql \
  -e MARIADB_ROOT_PASSWORD=root -e MARIADB_DATABASE=bookstack \
  -e MARIADB_USER=bookstack -e MARIADB_PASSWORD=bookstack "$DB_IMAGE" >/dev/null
docker run -d --name bsr-pg -p 127.0.0.1:$PGPORT:5432 --tmpfs /var/lib/postgresql/data \
  -e POSTGRES_PASSWORD=pw "$PG_IMAGE" >/dev/null
for i in $(seq 1 60); do
  docker exec bsr-db mariadb -ubookstack -pbookstack -e 'select 1' bookstack >/dev/null 2>&1 && break; sleep 2
done
docker run -d --name bsr-app --network "$NET" -p 127.0.0.1:$PORT:80 \
  --add-host=host.docker.internal:host-gateway \
  -e PUID=1000 -e PGID=1000 -e APP_URL=http://127.0.0.1:$PORT \
  -e APP_KEY=base64:MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY= \
  -e DB_HOST=bsr-db -e DB_PORT=3306 -e DB_DATABASE=bookstack -e DB_USERNAME=bookstack -e DB_PASSWORD=bookstack \
  -e API_REQUESTS_PER_MIN=100000 -e ALLOWED_SSR_HOSTS='*' "$BS_IMAGE" >/dev/null
code=000
for i in $(seq 1 90); do
  code=$(timeout 5 curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:$PORT/login || true)
  [ "$code" = 200 ] && break; sleep 2
done
[ "$code" = 200 ] || { docker logs bsr-app | tail -30; echo "BookStack did not start" >&2; exit 1; }
for i in $(seq 1 30); do
  docker exec bsr-pg pg_isready -U postgres >/dev/null 2>&1 && break; sleep 1
done
echo "BookStack $(docker exec bsr-app cat /app/www/version) on http://127.0.0.1:$PORT"
cat > .bookstack.env <<ENV
BS_URL=http://127.0.0.1:$PORT
BS_APP_CONTAINER=bsr-app
BS_DB_CONTAINER=bsr-db
PERMSYNC_DSN=postgresql://postgres:pw@127.0.0.1:$PGPORT/postgres
HOOK_PORT=$HOOKPORT
HOOK_URL=http://host.docker.internal:$HOOKPORT/hook
ENV
