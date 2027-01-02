#!/bin/sh

. /lib/functions.sh
. /lib/functions/system.sh

mode="$1"
steering_flows="$(uci -q get 'network.@globals[0].steering_flows')"
opts=""

case "$steering_flows" in
	''|*[!0-9]*) ;;
	*) [ "$steering_flows" -gt 0 ] && opts="-l $steering_flows" ;;
esac

/usr/libexec/network/packet-steering.uc $opts "$mode"

[ "$mode" != "0" ] || exit 0
[ "$(board_name)" = "gemtek,xr1710g-ubi" ] || exit 0

cpu_count=0
for cpu_path in /sys/devices/system/cpu/cpu[0-9]*; do
	[ -d "$cpu_path" ] || continue
	[ "$(cat "$cpu_path/online" 2>/dev/null)" = "0" ] && continue
	cpu_count=$((cpu_count + 1))
done

# On 4-core AN7581 + MT7996 (XR1710G), pinning mt76-tx to CPU2 collides with
# round-robined napi/phy0-0 TX-done workers on CPU2 (~97-99% saturation under
# soft-forwarded / non-PPE Wi-Fi loads). Split hard IRQs and threaded NAPI:
#   CPU0: mt76-tx phy* (plus read-only PCI-MSI mt7996e IRQs)
#   CPU1: airoha_eth.* IRQs + napi/qdma_eth-*
#   CPU2: mt76-npu.0 IRQ + napi/phy* round-robin (1..3)
#   CPU3: mt76-npu.1 IRQ
# Disable cross-core RPS on Wi-Fi VAPs (0) to avoid NPU IRQ amplification,
# while steering wired RX queues to CPUs 0,2,3 (mask 0xd, avoiding CPU1 eth).
[ "$cpu_count" -gt 1 ] || exit 0

write_sysfs() {
	local path="$1" val="$2"
	[ -w "$path" ] || return 0
	echo "$val" > "$path" 2>/dev/null || true
}

if [ "$cpu_count" -ge 4 ]; then
	# Keep RFS disabled by default (adds overhead on pure bridge/forwarding)
	[ -z "$opts" ] && write_sysfs /proc/sys/net/core/rps_sock_flow_entries 0

	# Split Ethernet & MT76-NPU IRQs across CPU1/2/3
	for irq_dir in /proc/irq/[0-9]*; do
		[ -d "$irq_dir" ] || continue
		irq_id="${irq_dir##*/}"
		irq_name="$(awk -v id="${irq_id}:" '$1 == id {print $NF}' /proc/interrupts 2>/dev/null)"
		case "$irq_name" in
			airoha_eth.*) write_sysfs "$irq_dir/smp_affinity_list" 1 ;;
			mt76-npu.0)   write_sysfs "$irq_dir/smp_affinity_list" 2 ;;
			mt76-npu.1)   write_sysfs "$irq_dir/smp_affinity_list" 3 ;;
		esac
	done

	# Netdev RPS: Wi-Fi VAPs=0, wired interfaces=d (CPUs 0,2,3)
	for dev_path in /sys/class/net/*; do
		[ -d "$dev_path/queues" ] || continue
		dev="${dev_path##*/}"
		case "$dev" in
			phy*)
				for q in "$dev_path"/queues/rx-*; do
					[ -d "$q" ] || continue
					write_sysfs "$q/rps_cpus" 0
					[ -z "$opts" ] && write_sysfs "$q/rps_flow_cnt" 0
				done
				;;
			wan|lan[0-9]*|eth[0-9]*)
				for q in "$dev_path"/queues/rx-*; do
					[ -d "$q" ] || continue
					write_sysfs "$q/rps_cpus" d
					[ -z "$opts" ] && write_sysfs "$q/rps_flow_cnt" 0
				done
				;;
		esac
	done
fi

next_cpu=1
tx_cpu=1
if [ "$cpu_count" -ge 4 ]; then
	tx_cpu=0
elif [ "$cpu_count" -gt 2 ]; then
	tx_cpu=2
fi

for comm in /proc/[0-9]*/task/[0-9]*/comm; do
	[ -r "$comm" ] || continue
	read -r name < "$comm"
	task="${comm%/comm}"
	tid="${task##*/}"

	case "$name" in
		napi/phy*)
			taskset -pc "$next_cpu" "$tid" >/dev/null 2>&1
			next_cpu=$((next_cpu + 1))
			[ "$next_cpu" -lt "$cpu_count" ] || next_cpu=1
			;;
		mt76-tx\ phy*)
			taskset -pc "$tx_cpu" "$tid" >/dev/null 2>&1
			;;
		napi/qdma_eth-*)
			[ "$cpu_count" -ge 4 ] && taskset -pc 1 "$tid" >/dev/null 2>&1
			;;
	esac
done

exit 0
