# Gemtek XR1710G Pure-L2 VLAN-Aware AP Field Findings & Mitigations (`xr1710g_261225`)

### Summary & Test Environment

Tested **`xr1710g_261225`** (`42c2108cf6f`, Linux `6.18.68`, `mt76 2026-12-17`, NPU `0.1111`, WM `20260721003035`) + **`http-uboot` `xr1710g_261226`** (`3197e6a23d5`) on **Gemtek XR1710G (UBI 439 MiB layout)** deployed as a **pure L2 VLAN-aware multi-SSID AP** behind a 10GBASE-T trunk uplink:

- **Topology (sanitized)**:
  - `wan` (10GBASE-T, RTL8261BE) ↔ 10G Intel X550 hypervisor trunk (`VLAN 1 untagged` + multiple tagged VLANs)
  - `lan2` (10GBASE-T, RTL8261BE) ↔ 10GBASE-T wired client (`VLAN 1 untagged`)
  - `radio0` (2.4G `HT20`), `radio1` (5G `EHT160`, `US` regdomain `29 dBm`), `radio2` (6G `EHT320`, `US` regdomain `30 dBm`)
  - Clients tested: Apple Silicon laptop (`Apple N1` Wi-Fi 7 `EHT160`), Apple desktop (`BCM4388` Wi-Fi 6E `HE160`), Android phone (`Wi-Fi 6E` 2.4G/5G/6G).

First, huge thanks for `xr1710g_261225` and `xr1710g_261226` — the 10GBASE-T PHY/PCS stack and NPU `0.1111` stability are rock-solid:
- **Wired 10G↔10G bridged (`lan2 ↔ wan`)**: **`9.40 Gbps`** bidirectional @ **`2.5%` CPU** (`sirq 0.0%`), **`0` RX/TX/CRC errors** across >230 GB sustained load.
- **NPU / Daemons**: `0` token leaks (`token_count: 0/8192`), stable `ubusd`/`rpcd` FD counts (`23`/`11`).

During end-to-end deployment and A/B testing, we reproduced and isolated **4 reproducible issues**, implemented clean workarounds on the device, and want to share the verified evidence and propose next steps.

---

### 1. Current Progress & Verified Findings

#### Finding A (High Impact): 10G→Wi-Fi DL Stalls (`0.0 Mbps`) When `phy0.*` Interfaces Are Included in `fw4` PPE `flowtable ft`
- **Symptom**: On an `Apple N1` (`EHT160`) laptop pulling TCP downlink (`iperf3 -R`) from a 10G wired host over `wan -> br-lan (VLAN 1 untagged) -> phy0.1-ap0`, throughput repeatedly collapsed to **`0.0 Mbps`**, 4-stream TCP retransmits spiked to **`36,955 / 15s`**, `tx_failed` exploded (`+16,270` in 6s, `tx_failed / tx_retries = 5.6–11×`), and rate collapsed to `EHT-MCS 1` (while uplink TX remained rock-solid at `1.29 Gbps` and an idle-AWDL `BCM4388` client hit `1.49 Gbps` with `0` retransmits).
- **Root Cause (Dual Mechanism)**:
  1. Active macOS `awdl0` (AirDrop/Continuity) periodically hops off-channel, causing brief RX gaps (`BA miss +34..82 / 15s`).
  2. Default `fw4` + `50-flow-offload-wifi` includes `phy0.*` VAPs in `flowtable inet fw4 ft` (`flags offload`), causing Airoha PPE to blast unpaced 10G wire-speed bursts directly into MT7996 NPU TX bypassing `mac80211`/AQL pacing during those off-channel windows.
- **Verified Workaround (Best of Both Worlds)**:
  - Keep `flow_offloading=1` + `flow_offloading_hw=1` active, but narrow `flowtable inet fw4 ft` `devices` to **wired ports only**: `{ "lan2", "lan3", "lan4", "wan" }` (via a `fw4_compatible='1'` include script).
  - **Before vs After (15s `iperf3 -R` from 10G host)**:
    - Wired 10G↔10G (`lan2 ↔ wan`, 4P TX/RX): **`9402.1 / 9400.2 Mbps`** (unchanged vs `1.8 Gbps` if disabling `flow_offloading_hw` globally)
    - `Apple N1` `EHT160` 4P DL: **`908.9 Mbps`**, retransmits **`36,955 → 127` (`-99.65%`)**, **`0` stalls (`lt10=0`)**, `tx_failed / tx_retries = 1.00×`, locked `EHT-MCS 11`
    - `Apple N1` `EHT160` 1P DL (×2): **`1016.1 Mbps` & `976.3 Mbps`**, **`0` stalls**, `1.07–1.10×` ratio

#### Finding B (Confirmed Upstream Bug): `openwrt/mt76#1220` MT7996 WM `MODE_EHT_MU` Mixed HE/EHT Stall
- Confirmed live on WM `20260721003035` when HE (`BCM4388` / Android) and EHT (`Apple N1`) clients share a radio.
- **Workaround verified**: Disable MU beamformer/beamformee (`mu_beamformer='0'`, `mu_beamformee='0'`, `he_mu_beamformer='0'`, `eht_mu_beamformer='0'`) on 5G & 6G while keeping SU beamformer ON.

#### Finding C (Empirical Proof): Tagged Bridge VLAN Offload (`bridge-nf-filter-vlan-tagged=1`) Breaks Asymmetric `wan:t ↔ wifi:u*` Flows
- On a pure L2 VLAN-aware bridge (`vlan_filtering='1'`, `wan:t` trunk ↔ `phy0.1-apX:u*` access VAP):
  - **Stage 1 (`net.bridge.bridge-nf-filter-vlan-tagged=0`)**: Bridged Wi-Fi tagged VLAN achieves **`775.4 Mbps` IPv4 `-R`**, **`745.8 Mbps` IPv4 TX**, **`1104.9 Mbps` IPv6 `-R`** (`3,185` retrans).
  - **Stage 2 (`net.bridge.bridge-nf-filter-vlan-tagged=1`)**: Bridged IPv4 TCP `-R` **fails 2/2 immediately with `0.0 MB` transferred** the instant the flow enters `[HW_OFFLOAD]` (server logs `Bad file descriptor`), and IPv6 `-R` retransmits jump **10.9× (`3,185 → 34,770`)**.
- Matches source inspection: `airoha_ppe.c` still treats `FLOW_ACTION_VLAN_POP` as a silent `break;`, bridge FOE hash omits VID, and PPE2 `REG_UPDMEM_CTRL(1)` IPv6 SMAC initialization is absent.
- **Current status**: Locked `net.bridge.bridge-nf-filter-vlan-tagged=0` in `/etc/sysctl.d/14-vlan-offload.conf` as mandatory baseline.

#### Finding D (Client Interop Notes on `wifi-scripts 1.0-r12`)
1. **macOS Broadcom `BCM4388` + `CCMP`-only RSN**: Rejects M1 before MIC check (`reason=5 Unicast cipher mismatch`) when AP advertises `CCMP`-only; solved by adding `list hostapd_bss_options 'wpa_pairwise=CCMP GCMP'` (keeps `CCMP` for legacy IoT while unblocking `BCM4388`).
2. **macOS ControlCenter Option+Click Wi-Fi menu**: Default `sae_ext_key=1` / `gcmp256=1` (`rsn_override_*_2` in `/usr/share/ucode/wifi/iface.uc`) causes Option+Click menu details to render blank on Apple Wi-Fi 7 (`N1`); setting `option sae_ext_key '0'` + `option gcmp256 '0'` cleanly removes all `rsn_override_*_2` lines on 5G VAPs.

---

### 2. Proposed Next Steps (Seeking Maintainer Guidance on Preferred PR Scope)

1. **Short-term (`fw4` / `50-flow-offload-wifi` / `xr1710g-bridge-nf.sh`)**:
   - Add an optional UCI/config toggle (e.g. `wired_only` or opt-out for `phy*-ap*` in `flowtable ft` / `50-flow-offload-wifi`) so 10G-backed AP deployments can retain 9.4 Gbps wired PPE offload without overrunning MT7996 NPU TX on bursty 10G→Wi-Fi downloads.
   - Ensure `xr1710g-bridge-nf.sh` documents / preserves `bridge-nf-filter-vlan-tagged=0` when `br-lan` has `vlan_filtering=1`.
2. **Medium-term (Kernel / `airoha_ppe` & `mt76`)**:
   - Reject asymmetric bridge VLAN `FLOW_ACTION_VLAN_POP` / VLAN-tagged bridge offload with `-EOPNOTSUPP` in `airoha_ppe_flow_offload_replace()` (instead of silent `break;`) until full VID-keyed bridge FOE hashing & VLAN push/pop are implemented.
   - Initialize PPE2 `REG_UPDMEM_CTRL(1)` for IPv6 SMAC offload on GDM2 (`wan` 10G).
   - Track MediaTek WM firmware update for `openwrt/mt76#1220` (`MODE_EHT_MU` fallthrough).
