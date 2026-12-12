# VNI Mapping Diff

- Change ID: CHG-2026-00123
- Before phase: before
- After phase: after
- Field changes: 53
- Display rows: 15

## L2VNI 10100 — VRF tenant-blue

| Change | Field | Devices | Before | After | Status |
|---|---|---|---|---|---|
| ADDED | nve_member | site1-leaf01, site1-leaf02, site1-leaf03, site1-leaf04 | - | true | UNKNOWN |
| ADDED | operational_state | site1-leaf01, site1-leaf02, site1-leaf03, site1-leaf04 | - | - | UNKNOWN |
| UNKNOWN | operational_state_unavailable | - | - | {"reason":"operational_state_unavailable","resource_type":"L2VNI","vni":10100,"vrf":"tenant-blue"} | UNKNOWN |
| ADDED | replication | site1-leaf01, site1-leaf02, site1-leaf03, site1-leaf04 | - | - | UNKNOWN |
| ADDED | svi.admin_enabled | site1-leaf01, site1-leaf02, site1-leaf03, site1-leaf04 | - | true | UNKNOWN |
| ADDED | svi.anycast_gateway | site1-leaf01, site1-leaf02, site1-leaf03, site1-leaf04 | - | true | UNKNOWN |
| ADDED | svi.ipv4_addresses | site1-leaf01, site1-leaf02, site1-leaf03, site1-leaf04 | - | ["203.0.113.254/24"] | UNKNOWN |
| ADDED | svi.ipv6_addresses | site1-leaf01, site1-leaf02, site1-leaf03, site1-leaf04 | - | ["2001:db8:100::1/64"] | UNKNOWN |
| ADDED | svi.ipv6_link_local | site1-leaf01, site1-leaf02, site1-leaf03, site1-leaf04 | - | fe80::1 | UNKNOWN |
| ADDED | svi.ipv6_nd_suppress_ra | site1-leaf01, site1-leaf02, site1-leaf03, site1-leaf04 | - | true | UNKNOWN |
| ADDED | svi.mtu | site1-leaf01, site1-leaf02, site1-leaf03, site1-leaf04 | - | 9216 | UNKNOWN |
| ADDED | svi.vrf | site1-leaf01, site1-leaf02, site1-leaf03, site1-leaf04 | - | tenant-blue | UNKNOWN |
| ADDED | vlan | site1-leaf01, site1-leaf02 | - | 100 | UNKNOWN |
| ADDED | vlan | site1-leaf03, site1-leaf04 | - | 10 | UNKNOWN |
| ADDED | vlan_name | site1-leaf01, site1-leaf02, site1-leaf03, site1-leaf04 | - | tenant-blue-server-seg1 | UNKNOWN |

## Field Source List

| Fields | Source | Verification command |
|---|---|---|
| operational_state, replication | Operational command output | `show nve vni` |
| nve_member, svi.admin_enabled, svi.anycast_gateway, svi.ipv4_addresses, svi.ipv6_addresses, svi.ipv6_link_local, svi.ipv6_nd_suppress_ra, svi.mtu, svi.vrf, vlan, vlan_name | Running configuration | `show running-config` |
