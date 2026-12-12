# Network Topology (EVPN CONTROL PLANE)

```mermaid
graph TD
  subgraph site_site_1[site-1]
    subgraph site_1_spine[spine]
    site1_spine01["site1-spine01<br/>EVPN RR<br/>Router ID: 10.255.0.11"]
    site1_spine02["site1-spine02<br/>EVPN RR<br/>Router ID: 10.255.0.12"]
    end
    subgraph site_1_leaf[leaf]
    site1_leaf01["site1-leaf01<br/>Router ID: 10.255.0.21<br/>VTEP: 10.255.1.21<br/>VTEP (vPC shared): 10.255.2.1"]
    site1_leaf02["site1-leaf02<br/>Router ID: 10.255.0.22<br/>VTEP: 10.255.1.22<br/>VTEP (vPC shared): 10.255.2.1"]
    site1_leaf03["site1-leaf03<br/>Router ID: 10.255.0.23<br/>VTEP: 10.255.1.23<br/>VTEP (vPC shared): 10.255.2.2"]
    site1_leaf04["site1-leaf04<br/>Router ID: 10.255.0.24<br/>VTEP: 10.255.1.24<br/>VTEP (vPC shared): 10.255.2.2"]
    end
  end


  %% candidate links
  site1_spine01 -.->|"rr-client / configured"| site1_leaf01
  site1_spine01 -.->|"rr-client / configured"| site1_leaf02
  site1_spine01 -.->|"rr-client / configured"| site1_leaf03
  site1_spine01 -.->|"rr-client / configured"| site1_leaf04
  site1_spine02 -.->|"rr-client / configured"| site1_leaf01
  site1_spine02 -.->|"rr-client / configured"| site1_leaf02
  site1_spine02 -.->|"rr-client / configured"| site1_leaf03
  site1_spine02 -.->|"rr-client / configured"| site1_leaf04
```
