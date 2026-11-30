#!/usr/bin/env bash
# Platform preflight only. --functional is for a disposable Linux VM.
set -uo pipefail
export LC_ALL=C
unset PYTHONOPTIMIZE
mode="${1:---inventory}"
case "$mode" in --inventory|--functional) ;; *) exit 2 ;; esac
here=$(cd -- "$(dirname -- "$0")" && pwd)
printf 'kernel=%s mode=%s\n' "$(uname -r)" "$mode"

if [[ "$mode" == --inventory ]]; then
    printf 'apparmor_enabled='
    cat /sys/module/apparmor/parameters/enabled 2>/dev/null || printf 'unknown\n'
    printf 'active_lsm='
    cat /sys/kernel/security/lsm 2>/dev/null || printf 'unknown\n'
    printf 'cgroup_controllers='
    cat /sys/fs/cgroup/cgroup.controllers 2>/dev/null || printf 'unknown\n'
    config="/boot/config-$(uname -r)"
    pattern='^(CONFIG_(FS_VERITY|DM_VERITY|SECURITY_APPARMOR|SECCOMP_FILTER)=|# CONFIG_(FS_VERITY|DM_VERITY|SECURITY_APPARMOR|SECCOMP_FILTER) is not set)'
    if [[ -r "$config" ]]; then
        grep -E "$pattern" "$config"
    elif [[ -r /proc/config.gz ]]; then
        zgrep -E "$pattern" /proc/config.gz
    fi
    printf '%s\n' 'inventory_only: enforcing and verity gates require functional mode'
    exit 0
fi

if uname -r | grep -qi microsoft || [[ -n "${WSL_DISTRO_NAME:-}" ]]; then
    printf '%s\n' 'Functional mode refuses WSL.' >&2
    exit 2
fi
if [[ "$EUID" != 0 ]]; then
    printf '%s\n' 'Functional mode requires root inside a disposable Linux VM.' >&2
    exit 2
fi
if [[ "${ADR03_GITHUB_HOSTED_VM:-}" != 1 ]] ||
    ! systemd-detect-virt --vm --quiet ||
    systemd-detect-virt --container --quiet; then
    printf '%s\n' 'Functional mode requires the disposable GitHub-hosted VM.' >&2
    exit 2
fi
printf '%s\n' 'direct_vm_without_containers=PASS'
scratch=$(mktemp -d /tmp/adr03-preflight.XXXXXXXX) || exit 2
profile="adr03-preflight-${scratch##*.}"
mapping="$profile"
mounted=0
mapped=0
loaded=0
cleanup() {
    local status=$? cleanup_failed=0
    trap - EXIT
    if (( mounted )); then umount "$scratch/ext4" || cleanup_failed=1; fi
    if (( mapped )); then veritysetup close "$mapping" || cleanup_failed=1; fi
    if (( loaded )); then apparmor_parser -R "$scratch/apparmor" || cleanup_failed=1; fi
    if (( cleanup_failed )); then
        printf '%s\n' 'temporary preflight resource cleanup failed' >&2
        exit 1
    fi
    rm -rf -- "$scratch" || exit 1
    exit "$status"
}
trap cleanup EXIT
trap 'exit 2' HUP INT TERM

check_apparmor() {
    [[ "$(cat /sys/module/apparmor/parameters/enabled)" == Y ]] || return 1
    printf 'ok\n' > "$scratch/readable" || return 1
    printf 'marker\n' > "$scratch/blocked" || return 1
    [[ "$(cat "$scratch/blocked")" == marker ]] || return 1
    cat > "$scratch/apparmor" <<PROFILE
profile $profile {
  file,
  audit deny "$scratch/blocked" r,
}
PROFILE
    apparmor_parser -a --skip-cache "$scratch/apparmor" || return 1
    loaded=1
    grep -Fx "$profile (enforce)" /sys/kernel/security/apparmor/profiles || return 1
    local label
    label=$(aa-exec -p "$profile" -- /bin/cat /proc/self/attr/current) || return 1
    [[ "$label" == "$profile (enforce)" ]] || return 1
    [[ "$(aa-exec -p "$profile" -- /bin/cat "$scratch/readable")" == ok ]] || return 1
    if aa-exec -p "$profile" -- /bin/cat "$scratch/blocked" 2>"$scratch/denied"; then
        return 1
    fi
    grep -qF 'Permission denied' "$scratch/denied"
}

check_primitive() {
    setpriv --reuid=65534 --regid=65534 --clear-groups --no-new-privs \
        --bounding-set=-all --inh-caps=-all --ambient-caps=-all \
        /usr/bin/python3 -I - "$1" < "$here/preflight-primitives.py"
}

check_cgroup() {
    [[ "$(stat -fc %T /sys/fs/cgroup)" == cgroup2fs ]] || return 1
    systemd-run --quiet --wait --collect --pipe -p RuntimeMaxSec=10s \
        -p CPUQuota=100% -p CPUQuotaPeriodSec=100ms -p MemoryMax=2048M \
        -p MemorySwapMax=0 -p TasksMax=32 -- /bin/bash -euc '
        group=$(sed -n "s/^0:://p" /proc/self/cgroup)
        [[ "$group" == /* && "$group" != / ]]
        root="/sys/fs/cgroup$group"
        [[ $(cat "$root/cpu.max") == "100000 100000" ]]
        [[ $(cat "$root/memory.max") == 2147483648 ]]
        [[ $(cat "$root/memory.swap.max") == 0 ]]
        [[ $(cat "$root/pids.max") == 32 ]]
        for f in cpu.stat memory.peak memory.events memory.swap.current pids.events; do
            test -r "$root/$f"
        done
    '
}

check_dm_verity() {
    truncate -s 4M "$scratch/data.img" "$scratch/hash.img" || return 1
    veritysetup format --root-hash-file "$scratch/root-hash" \
        "$scratch/data.img" "$scratch/hash.img" >/dev/null || return 1
    veritysetup open --root-hash-file "$scratch/root-hash" \
        "$scratch/data.img" "$mapping" "$scratch/hash.img" || return 1
    mapped=1
    dd if="/dev/mapper/$mapping" of=/dev/null bs=4096 count=1 iflag=direct status=none ||
        return 1
    veritysetup close "$mapping" || return 1
    mapped=0
    printf x | dd of="$scratch/data.img" bs=1 count=1 conv=notrunc,fsync status=none ||
        return 1
    veritysetup open --root-hash-file "$scratch/root-hash" \
        "$scratch/data.img" "$mapping" "$scratch/hash.img" || return 1
    mapped=1
    if dd if="/dev/mapper/$mapping" of=/dev/null bs=4096 count=1 iflag=direct \
        status=none 2>"$scratch/verity-error"; then
        return 1
    fi
    grep -qF 'Input/output error' "$scratch/verity-error"
}

check_fs_verity() {
    truncate -s 32M "$scratch/ext4.img" || return 1
    mkfs.ext4 -q -O verity "$scratch/ext4.img" || return 1
    mkdir "$scratch/ext4" || return 1
    mount -o loop,nosuid,nodev,noexec "$scratch/ext4.img" "$scratch/ext4" || return 1
    mounted=1
    local f="$scratch/ext4/marker" expected actual
    printf 'private test marker\n' > "$f" || return 1
    expected=$(fsverity digest "$f" | awk 'NR == 1 {print $1}') || return 1
    [[ "$expected" =~ ^sha256:[0-9a-f]{64}$ ]] || return 1
    fsverity enable "$f" || return 1
    actual=$(fsverity measure "$f" | awk 'NR == 1 {print $1}') || return 1
    [[ "$actual" == "$expected" && "$(cat "$f")" == 'private test marker' ]] || return 1
    /usr/bin/python3 -I - "$f" <<'PY'
import errno
import os
import sys

try:
    fd = os.open(sys.argv[1], os.O_WRONLY)
except OSError as error:
    if error.errno not in {errno.EPERM, errno.EACCES}:
        raise
else:
    os.close(fd)
    raise SystemExit("fs-verity allowed a writable open")
PY
}

status=0
run_check() {
    local name=$1
    shift
    if "$@"; then
        printf '%s=PASS\n' "$name"
    else
        printf '%s=FAIL\n' "$name"
        status=1
    fi
}
run_check apparmor_enforcing check_apparmor
run_check seccomp check_primitive seccomp
run_check pidfd check_primitive pidfd
run_check cgroup_v2 check_cgroup
run_check dm_verity check_dm_verity
run_check fs_verity check_fs_verity
exit "$status"
