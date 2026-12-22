UNINSTALL_SCRIPT = r"""
export LC_ALL=C
root=$1
project=$2
environment=$3
expected_ids=$4
action=$5
expected_inventory=$6
volume=${project}_postgres_data
network=${project}_default
uid=$(id -u)
cd -- "$root" || exit 20

check_root() {
    [ "$(pwd -P)" = "$root" ] && [ "$(stat -c %u .)" = "$uid" ] || exit 20
    writable=$(find . -maxdepth 0 -perm /022 -print) || exit 20
    [ -z "$writable" ] && [ ! -L .env ] && [ -f .env ] || exit 20
    [ "$(stat -c '%u:%a:%h' .env)" = "$uid:600:1" ] || exit 20
    [ "$(head -n 1 .env)" = "COMPOSE_PROJECT_NAME=$project" ] || exit 20
    [ "$(sha256sum .env | cut -d ' ' -f 1)" = "$environment" ] || exit 20
}

volume_info() {
    docker volume inspect --format '{{.Name}}|{{.Driver}}|{{index .Labels "com.docker.compose.project"}}|{{index .Labels "com.docker.compose.volume"}}|{{.CreatedAt}}' "$volume"
}

project_containers() {
    docker container ls --all --no-trunc --quiet --filter "label=com.docker.compose.project=$project"
}

check_root
case "$action" in preview|keep|purge) ;; *) exit 20 ;; esac
format='{{.Id}}|{{.Name}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}|{{index .Config.Labels "com.docker.compose.project.working_dir"}}'
prefix="$root/releases/"
set --
for service in api postgres redis worker beat migrations; do
    name="$project-$service-1"
    info=$(docker container inspect --format "$format" "$name") || exit 20
    id=${info%%|*}
    printf '%s' "$id" | grep -Eq '^[0-9a-f]{64}$' || exit 20
    start="$id|/$name|$project|$service|$prefix"
    release=${info#"$start"}
    [ "$release" != "$info" ] || exit 20
    printf '%s' "$release" | grep -Eq '^v?[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}-[a-f0-9]{64}$' || exit 20
    set -- "$@" "$id"
done
[ "$(printf '%s\n' "$1" "$2" "$3")" = "$expected_ids" ] || exit 20
members=$(project_containers) || exit 20
[ "$(printf '%s\n' "$members" | sort)" = "$(printf '%s\n' "$@" | sort -u)" ] || exit 20
pg_mount=$(docker container inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql"}}{{.Type}}/{{.Name}}{{end}}{{end}}' "$2") || exit 20
[ "$pg_mount" = "volume/$volume" ] || exit 20
redis_mounts=$(docker container inspect --format '{{range .Mounts}}{{.Type}}:{{.Destination}}:{{.Name}};{{end}}' "$3") || exit 20
[ -z "$redis_mounts" ] || printf '%s' "$redis_mounts" | grep -Eq '^volume:/data:[0-9a-f]{64};$' || exit 20
db=$(volume_info) || exit 20
case "$db" in "$volume|local|$project|postgres_data|"?*) ;; *) exit 20 ;; esac
net=$(docker network inspect --format '{{.Id}}|{{.Name}}|{{index .Labels "com.docker.compose.project"}}|{{index .Labels "com.docker.compose.network"}}' "$network") || exit 20
network_id=${net%%|*}
printf '%s' "$network_id" | grep -Eq '^[0-9a-f]{64}$' || exit 20
[ "$net" = "$network_id|$network|$project|default" ] || exit 20
attached=$(docker network inspect --format '{{range $id, $_ := .Containers}}{{println $id}}{{end}}' "$network_id") || exit 20
set -f
for member in $attached; do
    case "$member" in "$1"|"$2"|"$3"|"$4"|"$5"|"$6") ;; *) exit 20 ;; esac
done
inventory=$(printf '%s\n' "$environment" "$net" "$db" "$@" | sha256sum | cut -d ' ' -f 1)
[ "${#inventory}" = 64 ] || exit 20
if [ "$action" = preview ]; then
    printf '%s\n' "$inventory"
    exit 0
fi
[ "$inventory" = "$expected_inventory" ] || exit 20
if [ "$action" = purge ]; then
    users=$(docker container ls --all --no-trunc --quiet --filter "volume=$volume") || exit 20
    [ "$users" = "$2" ] || exit 20
fi
check_root
docker container stop --timeout 60 "$5" "$1" "$4" "$6" >/dev/null || exit 40
docker container stop --timeout 60 "$3" "$2" >/dev/null || exit 40
docker container rm "$5" "$4" "$1" "$6" "$2" >/dev/null || exit 41
docker container rm --volumes "$3" >/dev/null || exit 41
docker network rm "$network_id" >/dev/null || exit 41
remaining=$(project_containers) || exit 41
[ -z "$remaining" ] || exit 41
[ "$(volume_info)" = "$db" ] || exit 42
if [ "$action" = purge ]; then
    check_root
    docker volume rm "$volume" >/dev/null || exit 43
    (check_root) || exit 44
    unlink .env || exit 44
fi
printf '%s\n' "$action"
""".strip()
