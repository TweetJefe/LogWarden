BACKUP_SCRIPT = r"""
umask 077
export LC_ALL=C
root=$1
project=$2
version=$3
environment=$4
expected=$5
operation=$6
token=$7
selected=$8
checksum=$9
uid=$(id -u)
pg=$project-postgres-1
api=$project-api-1
worker=$project-worker-1
beat=$project-beat-1
cd -- "$root"
[ "$(pwd -P)" = "$root" ] && [ "$(stat -c %u .)" = "$uid" ] || exit 20
[ -z "$(find . -maxdepth 0 -perm /022 -print)" ] || exit 20

private_file() {
    [ ! -L "$1" ] && [ -f "$1" ] && [ "$(stat -c '%u:%a:%h' "$1")" = "$uid:600:1" ]
}

private_dir() {
    [ ! -L "$1" ] && [ -d "$1" ] && [ "$(stat -c '%u:%a' "$1")" = "$uid:700" ]
}

digest() {
    sha256sum < "$1" | cut -d ' ' -f 1
}

check_target() {
    private_file .env && [ "$(digest .env)" = "$environment" ] || exit 20
    ids=$(docker container inspect --format '{{.Id}}' "$api" "$pg" "$project-redis-1") || exit 20
    [ "$ids" = "$expected" ] || exit 20
}

sql() {
    docker exec "$pg" psql -X -qAt -v ON_ERROR_STOP=1 -U logwarden -d "$1" -c "$2"
}

revision() {
    rev=$(sql "$1" "SELECT version_num FROM alembic_version") || exit 31
    [ "$(printf '%s' "$rev" | wc -l)" = 0 ] || exit 31
    printf '%s' "$rev" | grep -Eq '^[a-zA-Z0-9_]{1,64}$' || exit 31
    printf '%s' "$rev"
}

check_target
if [ "$operation" = list ] && [ ! -e backups ] && [ ! -L backups ]; then
    exit 0
fi
if [ "$operation" = create ]; then
    mkdir -p -- backups backup-secrets
fi
private_dir backups || exit 21
if [ "$operation" = list ]; then
    for meta in backups/*.meta; do
        [ -e "$meta" ] || continue
        private_file "$meta" && [ "$(stat -c %s "$meta")" -le 512 ] || exit 30
        stem=${meta%.meta}
        private_file "$stem.dump" || exit 30
        [ "$(cut -d '|' -f 1 "$meta")" = "${stem#backups/}" ] || exit 30
        cat -- "$meta"
    done
    exit 0
fi
if [ "$operation" = download ] || [ "$operation" = restore ]; then
    file=backups/$selected.dump
    meta=backups/$selected.meta
    private_file "$file" && private_file "$meta" || exit 30
    [ "$(stat -c %s "$meta")" -le 512 ] || exit 30
    [ "$(cut -d '|' -f 1 "$meta")" = "$selected" ] || exit 30
    [ "$(cut -d '|' -f 7 "$meta")" = "$checksum" ] && [ "$(digest "$file")" = "$checksum" ] || exit 30
    [ "$(cut -d '|' -f 8 "$meta")" = "$project" ] || exit 20
    if [ "$operation" = download ]; then
        exit 0
    fi
    [ "$(cut -d '|' -f 9 "$meta")" = "$environment" ] || exit 31
fi
private_dir backup-secrets || exit 21
work=$(mktemp -d backups/.pending.XXXXXXXX)
stage=lw_stage_$token
previous=lw_before_$token
staged=no
stopped=no
cleanup() {
    if [ "$stopped" = yes ]; then
        docker start "$api" "$worker" "$beat" >/dev/null 2>&1 || true
    fi
    if [ "$staged" = yes ]; then
        docker exec "$pg" dropdb -U logwarden --if-exists "$stage" >/dev/null 2>&1 || true
    fi
    rm -f -- "$work/data" "$work/meta" "$work/settings"
    rmdir -- "$work" || true
}
trap cleanup EXIT
trap 'exit 39' HUP TERM INT

snapshot() {
    dest=backups/$token
    [ ! -e "$dest.dump" ] && [ ! -L "$dest.dump" ] && [ ! -e "$dest.meta" ] && [ ! -L "$dest.meta" ] || exit 32
    settings=backup-secrets/$environment.env
    if [ ! -e "$settings" ] && [ ! -L "$settings" ]; then
        cat .env > "$work/settings"
        [ "$(digest "$work/settings")" = "$environment" ] || exit 20
        mv -Tn -- "$work/settings" "$settings"
    fi
    private_file "$settings" && [ "$(digest "$settings")" = "$environment" ] || exit 21
    created=$(date -u +%s)
    docker exec "$pg" pg_dump -U logwarden -d logwarden -Fc --no-owner --no-acl > "$work/data" || exit 32
    docker exec -i "$pg" pg_restore --list < "$work/data" >/dev/null || exit 32
    bytes=$(stat -c %s "$work/data")
    hash=$(digest "$work/data")
    [ "$bytes" -gt 0 ] && [ "${#hash}" = 64 ] || exit 32
    check_target
    printf '%s|%s|%s|%s|%s|%s|%s|%s|%s\n' "$token" "$created" "$1" "$version" "$schema" "$bytes" "$hash" "$project" "$environment" > "$work/meta"
    mv -T -- "$work/data" "$dest.dump"
    mv -T -- "$work/meta" "$dest.meta"
}

schema=$(revision logwarden) || exit 31
if [ "$operation" = create ]; then
    snapshot manual
    cat -- "$dest.meta"
    exit 0
fi
[ "$operation" = restore ] || exit 30
[ "$(cut -d '|' -f 5 "$meta")" = "$schema" ] || exit 31
docker exec "$pg" createdb -U logwarden -T template0 "$stage" || exit 33
staged=yes
docker exec -i "$pg" pg_restore --exit-on-error --single-transaction --no-owner --no-acl -U logwarden -d "$stage" < "$file" || exit 33
[ "$(revision "$stage")" = "$schema" ] || exit 31
[ "$(sql "$stage" "SELECT EXISTS(SELECT 1 FROM users WHERE role='admin' AND is_active)")" = t ] || exit 31
sql "$stage" "UPDATE auth_sessions SET revoked_at=now() WHERE revoked_at IS NULL;
    UPDATE services SET auto_investigation=false WHERE auto_investigation;
    UPDATE investigations SET status='cancelled', finished_at=now(), lease_until=NULL
    WHERE status='running' OR (status='pending' AND queued_at IS NOT NULL)" >/dev/null || exit 33
check_target
for service in worker beat; do
    owner=$(docker container inspect --format '{{index .Config.Labels "com.docker.compose.project"}}/{{index .Config.Labels "com.docker.compose.service"}}' "$project-$service-1") || exit 20
    [ "$owner" = "$project/$service" ] || exit 20
done
stopped=yes
docker stop --timeout 60 "$beat" "$worker" "$api" >/dev/null || exit 34
snapshot safety
sql postgres "BEGIN; ALTER DATABASE logwarden RENAME TO $previous; ALTER DATABASE $stage RENAME TO logwarden; COMMIT" >/dev/null || exit 35
staged=no
docker start "$api" "$worker" "$beat" >/dev/null || exit 36
stopped=no
for attempt in $(seq 1 90); do
    health=$(docker container inspect --format '{{.State.Health.Status}}' "$api" "$worker" "$beat") || exit 36
    if [ "$(printf '%s\n' "$health" | grep -cx healthy)" = 3 ]; then
        docker exec "$pg" dropdb -U logwarden "$previous" || exit 37
        cat -- "$dest.meta"
        exit 0
    fi
    sleep 2
done
exit 36
""".strip()
