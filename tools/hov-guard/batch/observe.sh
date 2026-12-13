#!/bin/bash
# Read-only Bash comparator for the fixed recovery fixtures. Never execute or
# open paths supplied by the manifest. The parent directory is quiescent.
set -eu -o pipefail
export LC_ALL=C
if [[ $# != 5 || ! $1 =~ ^(content|identity)$ || ! $2 =~ ^[a-f0-9]{32}$ ||
      ! $3 =~ ^([1-9]|1[0-9]|20)$ || ! $4 =~ ^(large|ok)$ || ! $5 =~ ^[1-8]$ ]]; then
    exit 2
fi
reader=$1 id=$2 count=$3 mode=$4 writer=$5
claim=.claim-$id
size=4096
if [[ $mode == large ]]; then size=262144; fi

observe() {
    [[ -d result && ! -L result ]] || return 1
    if [[ $reader == identity ]]; then
        [[ -d $claim && ! -L $claim && -f $claim/proof && ! -L $claim/proof &&
           ! -L result/ORIGIN && result/ORIGIN -ef $claim/proof ]] || return 1
        [[ $(stat -c %h result/ORIGIN) == 2 ]] || return 1
    fi
    cd result || return 1
    shopt -s nullglob dotglob
    local entries=(*) names=() sums i file metadata
    [[ ${#entries[@]} == "$((count + 2))" ]] || return 1
    for ((i=0; i<count; i++)); do
        printf -v file 'job-%02d' "$i"
        [[ -f $file && ! -L $file ]] || return 1
        names+=("$file")
    done
    [[ -f SHA256SUMS && ! -L SHA256SUMS ]] || return 1
    metadata=$(stat -c '%h:%s' "${names[@]}") || return 1
    for file in $metadata; do [[ $file == "1:$size" ]] || return 1; done
    [[ $(stat -c '%h:%s' SHA256SUMS) == "1:$((73 * count))" ]] || return 1
    sums=$(sha256sum "${names[@]}") || return 1
    printf '%s\n' "$sums" | cmp -s - SHA256SUMS || return 1
    if [[ $reader == identity ]]; then
        local digest ids
        digest=$(sha256sum SHA256SUMS) || return 1
        ids=$(stat -c '%d:%i' . "${names[@]}" SHA256SUMS) || return 1
        printf 'batch-v1 %s %s %s %s\n%s\n%s\n' "$id" "$count" "$mode" "$writer" "$digest" "$ids" | cmp -s - ORIGIN || return 1
    fi
}

if observe; then printf 'applied\n'; else printf 'unknown\n'; fi
