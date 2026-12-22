from logwarden.deployment.inventory import INSPECT_PROJECT

UNINSTALL_SCRIPT = INSPECT_PROJECT + r"""
case "$action" in preview|keep|purge) ;; *) exit 20 ;; esac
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
""".rstrip()
