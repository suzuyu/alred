# Network Topology (OVERLAY SERVICE)

```mermaid
graph TD
  subgraph site_site_1[site-1]
    subgraph site_1_overlay_service[overlay-service]
    site_1_tenant_blue["site-1/tenant-blue<br/>VRF: tenant-blue<br/>L3VNI: 19001<br/>L2VNI: 1<br/>EVPN placements: 4<br/>Service edges: 0<br/>Status: configured"]
    end
  end

```
