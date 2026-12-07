# VLAN 9 IPv6-only Lab Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deploy VLAN 9 (`ipv6-lab`) as an IPv6-only subnet: OPNsense L3 + SLAAC, Arista L2 + IPv6 SVI + DHCP snooping, so CloudVision can learn IPv6 endpoints via ND.

**Architecture:** OPNsense owns the `/64` gateway and RA (dnsmasq constructor SLAAC). Arista Access-Pod:1 carries VLAN 9 at L2, runs an IPv6-only SVI at `::254` for ND toward CloudVision, and extends `ip dhcp snooping vlan` to include 9. All switch changes go through CloudVision Campus Fabric / Access Interfaces draft workspaces and human-approved Change Control — never ad-hoc EOS `shutdown`.

**Tech Stack:** OPNsense MCP (`interface_device`, `dhcp`, `fw_rule`), CloudVision MCP (`studios`, `studios_write`, `device`, `endpoints`), CVP Change Control UI, Stash for apply-recipe memory.

**Spec:** `docs/superpowers/specs/2026-10-18-vlan9-ipv6-only-design.md`

## Global Constraints

- VLAN ID **9**, name **ipv6-lab**.
- Prefix **`2601:441:8483:b509::/64`** (Comcast PD track6 prefix-id **9**).
- OPNsense gateway **`::1`**; switch SVI **`::254`**; **no IPv4** on clients or SVI.
- Clients: dnsmasq constructor SLAAC only (not stateful DHCPv6 IA_NA).
- Do **not** invent `10.0.9.0/24` if Studio refuses IPv6-only SVI — stop and escalate.
- CVP writes: draft `ws-mcp-*` only; dry-run first; never submit/approve Change Control from MCP.
- Never `shutdown` / `no shutdown` switchports unless the user names device + interface.
- Do not place ZTP/Kea clients on VLAN 9.
- Do not touch VLAN 8 / 81 wifi renumber.
- Record full apply recipe in Stash after success (undo path).
- Commit plan/spec docs in `cloudvision-mcp` only when asked; live infra changes are not git commits.

## Systems / objects map

| System | Object | Responsibility |
| --- | --- | --- |
| OPNsense | `ax0_vlan9` device | 802.1Q tag 9 on `ax0` |
| OPNsense | new `optN` assignment | Interface identity for rules/DHCP |
| OPNsense | track6 id 9 | Live GUA `…:b509::1/64` (UI — MCP cannot set track6) |
| OPNsense | dnsmasq IPv6 range | SLAAC RA constructor |
| OPNsense | `labNets` + `noguests` + `trustedNets` | Group membership |
| OPNsense | `inet6` filter rule on new opt | Default lab allow (mirror opt3) |
| CVP Campus Fabric | `campusServices` SVI id 9 | VLAN + IPv6 `eosCli` SVI |
| CVP | `ip dhcp snooping vlan` | Include 9 (via `dhcpSnoopingForClientId` / designed config) |
| CVP Access / Interface | Po18, Po21, Po28, Eth27 | Trunk allow list includes 9 |
| Stash | `/homelab/network` fact | Full recipe for undo |

---

### Task 1: OPNsense VLAN device + assign

**Systems:** OPNsense MCP `interface_device`

**Interfaces:**
- Consumes: parent `ax0`, tag `9`
- Produces: VLAN device uuid; assigned interface id `optN` (record exact id for later tasks)

- [ ] **Step 1: Confirm VLAN 9 absent**

```text
opnsense-mcp interface_device action=list_vlans
```

Expected: no `tag: 9`. If present, stop and reconcile with live state before continuing.

- [ ] **Step 2: Create VLAN (dry defaults, then apply)**

```text
opnsense-mcp interface_device action=create_vlan parent=ax0 tag=9 description="VLAN 9 - ipv6-lab" apply=true
```

Expected: success; device like `ax0_vlan9`.

- [ ] **Step 3: Assign to free opt**

```text
opnsense-mcp interface_device action=assign device=ax0_vlan9 description="VLAN9ipv6_lab" apply=true
```

Expected: returns identifier (e.g. `opt14`). **Write that id down** as `OPT9` for all later steps.

- [ ] **Step 4: Verify device list**

```text
opnsense-mcp interface_device action=list_vlans
```

Expected: entry with `tag: 9` and description containing ipv6-lab.

---

### Task 2: OPNsense IPv6 addressing (track6) — human UI gate

**Systems:** OPNsense Web UI (or SSH config edit). MCP `set_address` is static-only and must **not** be used for track6.

**Interfaces:**
- Consumes: `OPT9` from Task 1
- Produces: live address `2601:441:8483:b509::1/64` on `OPT9`

- [ ] **Step 1: Open Interfaces → [OPT9] in OPNsense UI**

Set:
- Enable interface: checked
- Description: `VLAN9ipv6_lab`
- IPv4 Configuration Type: **None**
- IPv6 Configuration Type: **Track Interface**
- IPv6 Interface: **WAN**
- IPv6 Prefix ID: **9**
- Leave Manual Configuration unchecked (dnsmasq owns RA)

Save + Apply.

- [ ] **Step 2: Verify live address**

```text
opnsense-mcp diagnostics action=interfaces
```

Find `OPT9` / `ax0_vlan9`. Expected:
- `addr6` / ipv6 includes `2601:441:8483:b509::1/64`
- `addr4` empty
- `link_typev6`: `track6`
- `track6-prefix-id`: `9`

If prefix is wrong (PD rotated), stop and update Spec prefix before continuing.

---

### Task 3: OPNsense dnsmasq SLAAC constructor (DHCPv6/RA path)

**Systems:** OPNsense MCP `dhcp`

**Interfaces:**
- Consumes: `OPT9`
- Produces: IPv6 constructor range uuid; SLAAC RA on VLAN 9

- [ ] **Step 1: Dry-run create_range**

```text
opnsense-mcp dhcp action=create_range \
  interface=OPT9 \
  start_addr=::1000 \
  end_addr=::2000 \
  prefix_constructor=OPT9 \
  prefix_len=64 \
  ra_mode=slaac \
  domain=freeblizz.com \
  description="GUA VLAN9 ipv6-lab constructor RA" \
  set_tag=97f6eab8-edd3-4390-a721-dfe9584c6b73 \
  apply=false
```

Expected: dry-run preview OK. Do **not** create an IPv4 range.

- [ ] **Step 2: Apply create_range**

Same call with `apply=true`.

- [ ] **Step 3: Verify**

```text
opnsense-mcp dhcp action=list_ranges
```

Expected: one range on `OPT9` with `start_addr=::1000`, `constructor=OPT9`, `ra_mode=slaac`. No `10.0.9.x` range.

---

### Task 4: OPNsense groups + firewall

**Systems:** OPNsense MCP `fw_rule`

**Interfaces:**
- Consumes: `OPT9`
- Produces: `OPT9` in `labNets`, `noguests`, `trustedNets`; default allow rule on `OPT9`

- [ ] **Step 1: Add OPT9 to labNets**

Current members (as of plan write): `opt3`, `opt4`.

```text
opnsense-mcp fw_rule action=set_group \
  interface=labNets \
  members=["opt3","opt4","OPT9"] \
  apply=true
```

Replace `OPT9` with real id. Re-read live members first; include every current member plus `OPT9` (set_group replaces membership).

- [ ] **Step 2: Add OPT9 to noguests and trustedNets**

Same pattern: `list_groups` → copy current members → append `OPT9` → `set_group` with full list. Never drop existing members.

- [ ] **Step 3: Create default allow on OPT9 (mirror VLAN3LAB)**

```text
opnsense-mcp fw_rule action=create \
  interface=OPT9 \
  direction=in \
  ipprotocol=inet6 \
  protocol=any \
  source_net=any \
  destination_net=any \
  rule_action=pass \
  description="Default allow VLAN9 ipv6-lab to any" \
  enabled=true \
  apply=true
```

Use `inet6` only (IPv6-only VLAN). If `create` requires `inet46`, use `inet46` but keep no IPv4 on the interface.

- [ ] **Step 4: Verify**

```text
opnsense-mcp fw_rule action=list_groups
opnsense-mcp fw_rule action=list interface=OPT9
```

Expected: `OPT9` in the three groups; at least one enabled pass rule on `OPT9`.

---

### Task 5: CVP draft workspace + Campus Services SVI 9

**Systems:** CloudVision MCP `studios_write`, `studios`

**Interfaces:**
- Consumes: live `studios.inputs` for `studio-avd-campus-fabric` (sha / svis list)
- Produces: draft workspace with SVI id 9 IPv6-only via `eosCli`

- [ ] **Step 1: Snapshot current Campus Fabric inputs**

```text
cloudvision-mcp studios action=inputs studio_id=studio-avd-campus-fabric
```

Save: `inputs_sha256`, full `campusServices[0].inputs.campusServicesGroup.campusPodsServices[0].inputs.services.svis` array.

- [ ] **Step 2: Create draft workspace (dry-run then confirm)**

```text
cloudvision-mcp studios_write action=create_workspace \
  workspace_id=ws-mcp-vlan9-ipv6-lab \
  display_name="VLAN9 ipv6-lab" \
  description="IPv6-only VLAN 9 SVI + snooping + trunks" \
  confirm=false
```

Then confirm with returned `preview_token`.

- [ ] **Step 3: Draft SVI entry (IPv6-only)**

Build a new SVI object matching Campus schema, **without** IPv4 subnet / dhcpHelpers:

```json
{
  "id": 9,
  "name": "ipv6-lab",
  "enabled": "Yes",
  "routed": true,
  "vrf": "default",
  "multicast": {},
  "nodes": [],
  "devices": [
    {
      "enabled": null,
      "ipVirtualRouterSubnet": null,
      "tagQuery": { "tags": { "query": "Access-Pod:1" } }
    }
  ],
  "dhcpHelpers": [],
  "eosCli": "interface Vlan9\n   description ipv6-lab\n   ipv6 enable\n   ipv6 address 2601:441:8483:b509::254/64"
}
```

Do **not** set `ipVirtualRouterSubnet` to an IPv4 network. Do **not** add `ip helper-address` lines.

If `set_inputs` / build rejects missing IPv4 fields: **stop**. Do not invent `10.0.9.0/24`. Report schema error; revise Spec.

- [ ] **Step 4: set_inputs dry-run then confirm**

Replace the `svis` array at the exact non-root path returned by `studios.inputs` (path under `campusServices` → … → `services` → `svis`). Pass **full** svis list = existing entries + new id 9.

```text
cloudvision-mcp studios_write action=set_inputs \
  studio_id=studio-avd-campus-fabric \
  workspace_id=ws-mcp-vlan9-ipv6-lab \
  path_values=[...exact path...] \
  inputs={...full svis document...} \
  confirm=false
```

Confirm with `preview_token` only after reviewing diff.

- [ ] **Step 5: Build workspace (dry-run then confirm)**

```text
cloudvision-mcp studios_write action=build workspace_id=ws-mcp-vlan9-ipv6-lab confirm=false
```

Expected: build succeeds; designed config shows `vlan 9`, `interface Vlan9` with IPv6 only, and snooping VLAN list including `9` (because `dhcpSnoopingForClientId` is true).

If snooping list does **not** include 9 after build, add an explicit snooping edit in this workspace (Studio field or Static Config) before Change Control — do not ship without `9` in snooping.

---

### Task 6: Trunk allow VLAN 9

**Systems:** CloudVision MCP `studios_write` `set_trunk_vlans` and/or Campus Fabric inputs; live verify on `720xp-24`

**Target ports on `720xp-24` (serial `JPE19151499`):**

| Interface | Current allowed (live) | New allowed |
| --- | --- | --- |
| Port-Channel18 | `1-7,10,81` | `1-7,9-10,81` |
| Port-Channel21 | `1-7,10,81` | `1-7,9-10,81` |
| Port-Channel28 | `1-7,10,81` | `1-7,9-10,81` |
| Ethernet27 (TO_FW) | `1-7,10,81` | `1-7,9-10,81` |

Also ensure member leaves `710p` / `710p-02` / `720xp-48` uplink trunks allow 9 if their running-config is not regenerated solely from the core.

- [ ] **Step 1: Re-read live trunk allows**

```text
cloudvision-mcp device action=vlans device_id=720xp-24
```

Confirm current strings before compare-and-set.

- [ ] **Step 2: Prefer Access Interfaces `set_trunk_vlans` when the port is modeled there**

For each of Po18, Po21, Po28, Eth27 (and leaf uplinks if needed):

```text
cloudvision-mcp studios_write action=set_trunk_vlans \
  workspace_id=ws-mcp-vlan9-ipv6-lab \
  device_id=JPE19151499 \
  interface=Port-Channel18 \
  expected_current_trunk_vlans=1-7,10,81 \
  new_trunk_vlans=1-7,9-10,81 \
  confirm=false
```

Confirm each with matching `preview_token`. If the tool says the port is not in the access studio, update Campus Fabric / Interface Configuration for that locator instead — same final allowed list.

- [ ] **Step 3: Rebuild workspace**

```text
cloudvision-mcp studios_write action=build workspace_id=ws-mcp-vlan9-ipv6-lab confirm=true preview_token=...
```

Expected: designed config trunk allows include `9`.

---

### Task 7: Human Change Control + live verify (Arista)

**Systems:** CVP UI Change Control; CloudVision MCP read-only verify

- [ ] **Step 1: Operator submits workspace and executes Change Control in CVP UI**

Agent does **not** approve/execute. Wait for operator confirmation that CC completed.

- [ ] **Step 2: Verify VLAN + SVI + snooping on 720xp-24**

```text
cloudvision-mcp device action=vlans device_id=720xp-24
cloudvision-mcp device action=ip_interfaces device_id=720xp-24
cloudvision-mcp device action=config device_id=720xp-24 include_running_config=true
```

Expected in running-config:
- `vlan 9` / name `ipv6-lab`
- `interface Vlan9` with `ipv6 address 2601:441:8483:b509::254/64` and **no** `ip address`
- `ip dhcp snooping vlan` list includes `9`
- Po18/21/28 and Eth27 allowed list includes `9`

- [ ] **Step 3: Spot-check one leaf (710p)**

```text
cloudvision-mcp device action=vlans device_id=710p
```

Expected: VLAN 9 present if Access-Pod:1 fabric pushed it.

---

### Task 8: End-to-end client + CloudVision endpoints

**Systems:** test client on access port VLAN 9; OPNsense ping; CVP `endpoints`

- [ ] **Step 1: Place one IPv6-capable test host on an access port in VLAN 9**

(Operator: set port access VLAN 9 via CVP port profile or temporary access assignment — still no port shutdowns.)

- [ ] **Step 2: Confirm client SLAAC**

On client: GUA in `2601:441:8483:b509::/64`. Default route from OPNsense RA (not switch as router).

- [ ] **Step 3: Ping6 from OPNsense**

```text
opnsense-mcp diagnostics action=ping target=<client-gua> family=inet6 count=3
```

Expected: replies.

- [ ] **Step 4: CloudVision endpoint shows IPv6**

```text
cloudvision-mcp endpoints action=get search_term=<client-mac-or-gua>
```

Expected: endpoint with IPv6. Fingerprint/hostname from DHCPv4 may be empty — acceptable per Spec.

---

### Task 9: Record apply recipe (undo memory)

**Systems:** Stash `remember`

- [ ] **Step 1: Remember full recipe**

Include exact: `OPT9` id, VLAN uuid, dnsmasq range uuid, fw rule uuid, group memberships after change, CVP workspace id, CC id if known, SVI eosCli text, trunk old→new strings, prefix `2601:441:8483:b509::/64`.

```text
stash remember namespaces=/homelab/network content="<full recipe>"
```

- [ ] **Step 2: Quick undo checklist (document in same memory)**

1. Remove client from VLAN 9.
2. CVP: remove SVI 9; revert trunks; snooping without 9; CC.
3. OPNsense: delete dnsmasq range; remove fw rule; remove from groups; disable/delete assignment; delete VLAN device.
4. Verify no `b509` on fw or switches.

---

## Spec coverage (self-review)

| Spec requirement | Task |
| --- | --- |
| VLAN 9 on OPNsense + Arista | 1, 5, 7 |
| Gateway `::1`, track6 id 9, no IPv4 | 2 |
| SLAAC dnsmasq constructor | 3 |
| Switch IPv6-only `::254` SVI | 5, 7 |
| DHCP snooping includes 9 | 5, 7 |
| Trunks Po18/21/28 (+ Eth27) allow 9 | 6, 7 |
| CVP endpoint IPv6 via ND | 8 |
| labNets / firewall | 4 |
| No ZTP / no invent IPv4 / CVP CC only | Global Constraints |
| Stash recipe for undo | 9 |

## Placeholder / consistency check

- `OPT9` is a placeholder for the real opt id from Task 1 — always substitute before calls.
- Prefix and SVI address match Spec (`b509`, `::1` / `::254`).
- set_tag uuid matches lab trusted tag used on VLAN3 GUA ranges.
- No `10.0.9.0/24` anywhere in happy path.
