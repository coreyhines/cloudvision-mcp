# VLAN 9 IPv6-only lab design

**Date:** 2026-10-18
**Status:** Approved
**Related systems:** OPNsense, CloudVision Campus Fabric (`studio-avd-campus-fabric`), EOS Access-Pod:1
**Prior context:** Homelab IPv6-only VLAN feasibility (2026-10-18)

## Goal

Stand up **VLAN 9** (`ipv6-lab`) as an IPv6-only client subnet across OPNsense (L3) and Arista campus switches (L2 + IPv6 SVI), with DHCP snooping enabled on that VLAN and an IPv6 SVI so CloudVision can source IPv6 endpoint information via ND.

## Success criteria

1. VLAN 9 exists on OPNsense (`ax0_vlan9`) and Access-Pod:1 EOS devices.
2. OPNsense is the IPv6 gateway at `2601:441:8483:b509::1/64` (track6 prefix-id **9**); no IPv4 on that interface.
3. Clients obtain GUA via SLAAC (dnsmasq constructor, same pattern as other VLANs).
4. Switch SVIs are IPv6-only at `2601:441:8483:b509::254/64` (no IPv4 address, no IPv4 helpers).
5. `ip dhcp snooping vlan` includes **9** on devices that already run snooping.
6. Trunks that carry house VLANs allow **9** (Po18, Po21, Po28); fw trunk Eth27 already allows all VLANs.
7. A test host on VLAN 9 appears in CloudVision Endpoints with MAC and IPv6 (ND path). No requirement for DHCPv4 fingerprints on this VLAN.

## Non-goals

- IPv4 addressing or DHCPv4 on VLAN 9 (clients or SVI).
- Dual-stack SVI for CVP DHCP fingerprint richness (rejected; option A locked).
- Placing Arista ZTP / Kea clients on VLAN 9.
- VLAN 81 → 8 wifi renumber.
- HE `2001:470:c0f6::/48` cutover (stay on live Comcast PD `/60`).
- Enabling global `ipv6 dhcp snooping` fabric-wide (optional later; clients use SLAAC).

## Decisions (locked)

| Topic | Choice |
|-------|--------|
| VLAN ID / name | `9` / `ipv6-lab` |
| Client stack | IPv6-only |
| Prefix | `2601:441:8483:b509::/64` (Comcast PD, track6 id 9) |
| OPNsense gateway | `::1` |
| Switch SVI | IPv6-only `::254/64` + `ipv6 enable` |
| CVP endpoint path | ND via IPv6 SVI + MAC table; not DHCPv4 helper to `127.0.0.1` |
| DHCP snooping | Extend existing `ip dhcp snooping vlan 1-7,10,81` → include `9` |
| Arista apply path | Campus Fabric Services SVI + `eosCli` (same pattern as Vlan1 IPv6) via CVP Change Control |
| Scope | Access-Pod:1: `720xp-24`, `710p`, `710p-02`, `720xp-48` |

## Current state (evidence)

- OPNsense WAN PD: `2601:441:8483:b500::/60`; track6 ids **0–8** used; **9** free.
- Existing VLANs are dual-stack; no IPv6-only VLAN yet.
- `720xp-24`: `ip dhcp snooping vlan 1-7,10,81`; SVIs IPv4 `.254` + helpers; only **Vlan1** has IPv6 via Campus Services `eosCli` (stale ULA `fdc0:ffee:cafe:1::254`).
- Campus `dhcpSnoopingForClientId` already `true`.
- Egress to fw: `vlans: all` on Eth27.

## Architecture

```text
Client (SLAAC)
    |
    | 802.1Q tag 9
    v
Arista access / trunk  -- L2 VLAN 9
    |                    Vlan9 SVI: 2601:441:8483:b509::254/64 (ND for CVP)
    |                    ip dhcp snooping vlan ...9
    v
Trunk to OPNsense ax0
    v
OPNsense ax0_vlan9     -- L3: ::1/64, track6 id 9, no IPv4
    |                    dnsmasq SLAAC constructor
    v
WAN / other VLANs (inet6 firewall)
```

OPNsense remains the default router for clients. Switch SVI is for ND / endpoint visibility, not client default gateway.

## Components

### OPNsense

1. Create 802.1Q device: parent `ax0`, tag `9`, description VLAN9 ipv6-lab.
2. Assign to a free `optN`.
3. Addressing: IPv4 **none**; IPv6 **Track Interface** WAN, prefix-id **9** (UI/config — MCP cannot set track6).
4. dnsmasq: IPv6 constructor range `::1000`–`::2000`, `ra_mode=slaac`, constructor = that interface. No IPv4 DHCP range.
5. Firewall: put the interface in `labNets` (same as VLAN3/5); add `inet6` rules consistent with other lab nets.
6. DNS: reservations/overrides AAAA-only if needed; no Pi-hole local records.

### Arista / CloudVision

1. **Campus Fabric → campusServices → svis:** add entry `id: 9`, `name: ipv6-lab`, Access-Pod:1, **no** IPv4 `ipVirtualRouterSubnet` / dhcpHelpers (or Studio minimum required fields satisfied without advertising IPv4 to clients — prefer `eosCli`-driven IPv6-only SVI mirroring Vlan1’s IPv6 block, without adding IPv4).
2. **eosCli** on that SVI (intent):

   ```text
   interface Vlan9
      description ipv6-lab
      ipv6 enable
      ipv6 address 2601:441:8483:b509::254/64
   ```

   Do **not** add `ip address`, `ip helper-address`, or RA as default router (OPNsense owns RA).
3. Ensure snooping VLAN list includes `9` (Studio `dhcpSnoopingForClientId` / designed config — verify after build).
4. Update trunk allowed VLANs on Po18, Po21, Po28 from `1-7,10,81` to include `9` (e.g. `1-7,9-10,81`).
5. Apply only via CVP Workspace → review → Change Control. No ad-hoc port shutdowns.

### Homelable / memory (optional apply follow-up)

- Document VLAN 9 on freeblizz design if inventory is updated.
- Stash/Cognee: record full apply recipe for undo.

## Error handling / risks

| Risk | Mitigation |
|------|------------|
| Studio requires IPv4 subnet on every SVI | Use `eosCli`-only IPv6 like Vlan1; if Studio refuses empty IPv4, stop and revise (do not silently add `10.0.9.0/24`) |
| Comcast PD shrink or rotate | Prefix-id 9 stays; address changes with PD — document like other track6 VLANs |
| Clients with no IPv6 stack | Out of scope; do not add IPv4 |
| Accidental default-gateway on switch SVI | No RA lifetime / no ND RA as router on Vlan9; OPNsense only |
| Incomplete trunk allow | Verify Po18/21/28 and any AP trunks that should carry lab SSID later |

## Verification

1. OPNsense: interface shows `2601:441:8483:b509::1/64`; no IPv4.
2. EOS: `show vlan 9`, `show ipv6 interface brief | grep Vlan9`, `show ip dhcp snooping` includes 9.
3. Client: SLAAC GUA in `b509::/64`; default route is OPNsense link-local / RA from fw, not switch.
4. CloudVision Endpoints: test MAC shows IPv6.
5. Ping6 client ↔ `::1` and off-net IPv6 if firewall allows.

## Apply order

1. OPNsense VLAN + addressing + SLAAC + firewall (L3 ready).
2. CVP draft: VLAN 9 + IPv6 SVI + snooping + trunks; build; Change Control execute.
3. Place one test client; verify ND and CVP.
4. Record recipe in Stash for undo.

## Undo (high level)

Reverse every object on the apply path: remove Campus SVI 9 / trunk 9 / snooping 9; remove OPNsense dnsmasq range, rules, assignment, VLAN device; confirm prefix-id 9 unused. Do not leave inverted or partial state.
