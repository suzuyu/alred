# 単一サイトの構成図

[6 台の共通サンプル](../../../containerlab/examples/single-site-fabric/README.md)で生成した After の図です。Mermaid に対応した Markdown ビューアーで開いてください。

| 確認したいこと | ファイル | 読み方 |
|---|---|---|
| どの機器がつながるか | [物理構成図](offline/topology-graph.md) | Spine と Leaf の間に 8 本、Leaf ペア内に 2 本の結線があります。 |
| ポートと IP の対応 | [Underlay](offline/topology_underlay.md) | インターフェースと両端のアドレスを照合します。 |
| EVPN の接続設定 | [EVPN](offline/topology_evpn.md) ／ [セッション一覧](offline/evpn-session-links.csv) | 各 Leaf が Spine 2 台を参照します。設定上の 8 組で、セッションの稼働は未確認です。 |
| VRF と VNI の配置 | [Overlay](offline/topology_overlay_service.md) ／ [tenant-blue の詳細](offline/tenant-blue.md) | L3VNI 19001 と L2VNI 10100 が 4 台に配置され、ペア間で VLAN が異なります。 |
| 図を編集する | [draw.io](offline/topology-graph-all.drawio) | ファイルをダウンロードして diagrams.net で開きます。 |

LLDP 取得結果がないため、結線の診断は `UNKNOWN` です。表示した線は Containerlab の設計上の接続です。

<!-- end-public-manual -->
