# L2VNI 10100 を 2 組の Leaf に追加する

[単一サイトの共通サンプル](../../../../containerlab/examples/single-site-fabric/README.md)で生成した Config の抜粋です。実行せずに変更範囲を確認できます。

[標準の ChangeSet](desired-changes.yaml)では `default_vlan: 100` とし、[機器グループ](device-groups.fabric.yaml)のうち `site1-vpc-pair-02` だけを `vlan: 10` で上書きします。[既定値を省略する例](desired-changes.minimal.yaml)と[グループを内包する例](desired-changes.inline.yaml)でも全 4 台の生成内容は同じです。

| ペアの代表機器 | [変更前の構成](../../../../containerlab/examples/single-site-fabric/README.md)に加える設定 | 取り消す設定 |
|---|---|---|
| site1-leaf01 | [VLAN 100 の投入 Config](site1-leaf01.cfg) | [切り戻し Config](site1-leaf01-rollback.cfg) |
| site1-leaf03 | [VLAN 10 の投入 Config](site1-leaf03.cfg) | [切り戻し Config](site1-leaf03-rollback.cfg) |

[差分表](vni-map-diff.md)と [VRF の配置](../../../../topology/examples/single-site-fabric/offline/tenant-blue.md)を見比べます。切り戻しでは追加した NVE メンバー、EVPN の L2VNI、SVI、VLAN が対象です。既存の VRF と L3VNI 19001 は残します。切り戻しの送信や実機での復元確認は行いません。

実際の作業は [ChangeSet の書き方](../../../07_OVERLAY_CHANGESET_GUIDE.md)と [Overlay の変更手順](../../../11_OVERLAY_CONFIGURATION_QUICK_START.md)を参照してください。
