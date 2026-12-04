#!/bin/sh
#
# Serialized, idempotent bridge-netfilter policy helper for Gemtek XR1710G.
#
# Linux br_netfilter enables ip(6)tables hooks on a bridge whenever EITHER
# the namespace sysctl (net.bridge.bridge-nf-call-ip(6)tables) OR the
# per-bridge sysfs flag (br-lan/bridge/nf_call_ip(6)tables) is 1.
#
# Policy contract:
# - When /etc/init.d/firewall is enabled, nftables tables are active, or
#   nftables state cannot be verified (missing/failing nft), keep both
#   namespace and br-lan flags at 1 so bridged IP traffic reaches fw4 /
#   nft_flow_offload.
# - Only when the administrator has disabled /etc/init.d/firewall AND
#   `nft list tables` succeeds with empty output (unfirewalled dumb AP),
#   set both flags to 0 so kernel speculative bridge PPE offload can bind
#   bridged flows directly. Native `bridge`-family nftables hooks always
#   remain active and veto speculative offload regardless of these
#   ip(6)tables call flags.

. /lib/functions/system.sh

[ "$(board_name)" = "gemtek,xr1710g-ubi" ] || exit 0

lock_file=/var/lock/xr1710g-bridge-nf.lock
sysctl_conf=/etc/sysctl.d/20-xr1710g-dumb-ap-bridge.conf
tmp_conf=""

cleanup() {
	[ -n "$tmp_conf" ] && rm -f "$tmp_conf"
}

trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

want_bridge_nf() {
	if [ -x /etc/init.d/firewall ] && /etc/init.d/firewall enabled; then
		return 0
	fi
	command -v nft >/dev/null 2>&1 || return 0
	nft_out="$(nft list tables 2>/dev/null)" || return 0
	[ -n "$nft_out" ]
}

write_knob() {
	cur="$(cat "$1" 2>/dev/null)" || return 1
	[ "$cur" = "$2" ] && return 0
	printf '%s\n' "$2" > "$1"
}

apply_family_knobs() {
	fam="$1"
	target="$2"
	ns_knob="/proc/sys/net/bridge/bridge-nf-call-${fam}"
	br_knob="/sys/devices/virtual/net/br-lan/bridge/nf_call_${fam}"
	applied=0
	fam_rc=0

	if [ -e "$ns_knob" ]; then
		write_knob "$ns_knob" "$target" || fam_rc=1
		applied=1
	fi
	if [ -e "$br_knob" ]; then
		write_knob "$br_knob" "$target" || fam_rc=1
		applied=1
	fi
	if [ "$target" = "1" ] &&
	   [ -d /proc/sys/net/bridge ] &&
	   [ -d /sys/devices/virtual/net/br-lan/bridge ] &&
	   [ "$applied" -eq 0 ]; then
		return 1
	fi
	return "$fam_rc"
}

mkdir -p /var/lock /etc/sysctl.d || exit 1

# Kernel FD-owned lock: automatically released by the kernel on any exit or
# termination signal, preventing a stranded lockfile.
exec 9>"$lock_file" || exit 1
flock 9 || exit 1

rc=0

if want_bridge_nf; then
	val=1
	if [ -f "$sysctl_conf" ]; then
		rm -f "$sysctl_conf" || rc=1
	fi
else
	val=0
	want_conf="$(printf '%s\n%s\n' \
		'net.bridge.bridge-nf-call-iptables=0' \
		'net.bridge.bridge-nf-call-ip6tables=0')"
	if [ ! -f "$sysctl_conf" ] ||
	   [ "$(cat "$sysctl_conf" 2>/dev/null)" != "$want_conf" ]; then
		tmp_conf="$(mktemp /etc/sysctl.d/.20-xr1710g-dumb-ap-bridge.conf.XXXXXX)" || rc=1
		if [ "$rc" -eq 0 ]; then
			if printf '%s\n' "$want_conf" > "$tmp_conf" &&
			   chmod 0644 "$tmp_conf" &&
			   mv -f "$tmp_conf" "$sysctl_conf"; then
				tmp_conf=""
			else
				rm -f "$tmp_conf"
				tmp_conf=""
				rc=1
			fi
		fi
	fi
fi

apply_family_knobs iptables "$val" || rc=1
apply_family_knobs ip6tables "$val" || rc=1

exit "$rc"
