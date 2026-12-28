#!/bin/sh
# Keep Airoha PPE HW offload for wired 10G/1G ports ONLY (lan2/lan3/lan4/wan).
# Excludes phy0.* Wi-Fi interfaces from flowtable ft so MT7996 NPU TX is not
# overrun by PPE wire-speed bursts during Apple N1 AWDL off-channel hops.
. /lib/functions/system.sh
[ "$(board_name)" = "gemtek,xr1710g-ubi" ] || exit 0

set -eu
nft list flowtable inet fw4 ft >/dev/null 2>&1 || exit 0
FWD_RULES="$(nft list chain inet fw4 forward | sed -n 's/^[[:space:]]*//p' | grep -vE '^(table|chain|type |flow add|.*flow add @ft|}|\{)' || true)"
TMP_NFT="/tmp/xr1710g-wired-ft.$$.nft"
{
    echo 'flush chain inet fw4 forward'
    echo 'delete flowtable inet fw4 ft'
    echo 'table inet fw4 {'
    echo '    flowtable ft {'
    echo '        hook ingress priority filter'
    echo '        devices = { "lan2", "lan3", "lan4", "wan" }'
    echo '        flags offload'
    echo '        counter'
    echo '    }'
    echo '    chain forward {'
    echo '        type filter hook forward priority filter; policy accept;'
    echo '        meta l4proto { tcp, udp } flow add @ft'
    printf '%s\n' "$FWD_RULES" | sed '/^$/d; s/^/        /'
    echo '    }'
    echo '}'
} > "$TMP_NFT"
nft -f "$TMP_NFT"
rm -f "$TMP_NFT"
