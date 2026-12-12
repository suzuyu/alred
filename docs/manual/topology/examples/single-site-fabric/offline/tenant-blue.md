# Overlay Service: site-1/tenant-blue

- Site: `site-1`
- VRF: `tenant-blue`
- L3VNI: `19001`
- L3VNI Mode: `Traditional VLAN/SVI`
- RD: `auto`
- Status: `configured`

## Route Targets

- Import: `65000:19001 (auto)`
- Export: `65000:19001 (auto)`

## EVPN Placements

| Node | Type | VTEP | vPC shared VTEP | NVE L3 member |
|---|---|---|---|---|
| site1-leaf01 | evpn-vtep | 10.255.1.21, 10.255.2.1 | 10.255.2.1 | true |
| site1-leaf02 | evpn-vtep | 10.255.1.22, 10.255.2.1 | 10.255.2.1 | true |
| site1-leaf03 | evpn-vtep | 10.255.1.23, 10.255.2.2 | 10.255.2.2 | true |
| site1-leaf04 | evpn-vtep | 10.255.1.24, 10.255.2.2 | 10.255.2.2 | true |

## L3VNI Interfaces

| Node | L3VNI | L3VNI Mode | VLAN | SVI | SVI behavior | NVE associate-vrf | IPv4 | IPv6 |
|---|---:|---|---:|---|---|---|---|---|
| site1-leaf01 | 19001 | Traditional VLAN/SVI | 901 | Vlan901 | ip-forward | true | - | - |
| site1-leaf02 | 19001 | Traditional VLAN/SVI | 901 | Vlan901 | ip-forward | true | - | - |
| site1-leaf03 | 19001 | Traditional VLAN/SVI | 901 | Vlan901 | ip-forward | true | - | - |
| site1-leaf04 | 19001 | Traditional VLAN/SVI | 901 | Vlan901 | ip-forward | true | - | - |

## L2 Services

| L2VNI | Node | VLAN | SVI | Gateway | IPv4 SVI address | IPv6 SVI address | NVE member |
|---:|---|---:|---|---|---|---|---|
| 10100 | site1-leaf01 | 100 | Vlan100 | yes | 203.0.113.254/24 | 2001:db8:100::1/64 | true |
| 10100 | site1-leaf02 | 100 | Vlan100 | yes | 203.0.113.254/24 | 2001:db8:100::1/64 | true |
| 10100 | site1-leaf03 | 10 | Vlan10 | yes | 203.0.113.254/24 | 2001:db8:100::1/64 | true |
| 10100 | site1-leaf04 | 10 | Vlan10 | yes | 203.0.113.254/24 | 2001:db8:100::1/64 | true |

## Route Leaks

| Direction | Peer Service | AF | RT | Policy | Operational | Scope |
|---|---|---|---|---|---|---|
