# 単一サイトで試す Fabric Overlay

Spine 2 台と Leaf 4 台の構成で、**同じ L2VNI を異なる VLAN に配置する**例です。Leaf 2 台を 1 組として、同じ組の中では VLAN をそろえます。機器やコンテナを起動せず、設定変換、変更内容、正常性確認の結果、構成図を順番に確認できます。

初めての方は [4 台の最小構成](../quick-start/README.md)で、機器台帳と設定の変換前後を確認できます。ここでは同じ機器名とアドレスを引き継ぎ、Leaf を 2 台追加します。

| 設定対象 | vPC ペア | VLAN | L2VNI | VRF | L3VNI |
|---|---|---:|---:|---|---:|
| `site1-leaf01`、`site1-leaf02` | 01 | 100 | 10100 | tenant-blue | 19001 |
| `site1-leaf03`、`site1-leaf04` | 02 | 10 | 10100 | tenant-blue | 19001 |

Before には VRF と L3VNI があり、L2VNI 10100 はありません。After の想定では全 Leaf で Gateway を `203.0.113.254/24`、`2001:db8:100::1/64`、リンクローカルを `fe80::1` にそろえます。Spine の設定は変わりません。

## ファイルを順に見る

1. [変換元の台帳](offline/hosts.source.example.yaml)と [Containerlab の結線](offline/topology.clab.example.yaml)で機器名を確認します。管理 IP は [最小構成と共通の変換ルール](../quick-start/lab-transform-parameters.example.yaml)で変わります。例えば [Leaf 01](offline/source-config/site1-leaf01_run.txt) は `192.0.2.21` から `172.20.20.21` に変わります。
2. [ChangeSet と投入・切り戻し Config](../../../network-ops/examples/overlay-changeset/offline/README.md) を開き、ペアごとの VLAN と共通の Gateway を比べます。
3. [VNI 差分](../../../network-ops/examples/overlay-changeset/offline/vni-map-diff.md)で `vlan` と `svi` の各行を確認します。端末の `Checklist` に出たファイルでは、取得できた情報と不足した情報を確認できます。
4. [構成図と VRF の詳細](../../../topology/examples/single-site-fabric/README.md)を開き、1 つの VRF に 4 台の配置があることを確認します。[役割](offline/roles.example.yaml)と[サイト](offline/sites.example.yaml)はすべての図で共通です。

## 手元で再生成する

[ソース環境の準備](../../../INSTALLATION.md#4-開発検証環境)を済ませ、リポジトリ直下から実行してください。出力先には存在しないディレクトリを指定します。

```bash
uv run --frozen python scripts/example_fabric.py ./site1-review
```

[再生成スクリプト](../../../../../scripts/example_fabric.py)は、次のファイルを出力先に作成します。

| ファイル | 確認する内容 |
|---|---|
| `hosts.lab.yaml`、`manifest.yaml`、`before/` | 変換した管理 IP、変換元と出力のハッシュ、変更前の設定 |
| `forward/`、`rollback/` | 製品の Config 生成処理で作成した Leaf ごとの変更と切り戻し |
| `after/` | Before に今回の追加設定を追記した比較用の入力 |
| `before-logs/`、`after-logs/` | 合成した `show version` と `show running-config` のログ |
| `operations/`、`vni-map-diff.md` | 正常性の判定と VNI の差分。原本へのローカルパスは操作記録内の完全版で確認 |
| `diagram/` | After を使った物理・Underlay・EVPN・Overlay の図と VRF 別の詳細 |

**この例では正常性確認は前後とも `UNKNOWN` です。** 稼働中の NVE、LLDP、BGP などのログを含まないためです。スクリプトはこの結果を確認して設定差分の表示まで進みます。実際の投入の可否や通信の成功は判定できません。

設定は説明用の抜粋で、イメージ名も架空です。vPC の keepalive、Underlay の経路制御など、実際の起動に必要な全設定は含みません。機器接続、承認、投入、切り戻しの送信、設定保存は行いません。実環境では[変更計画の前提条件](../../../network-ops/08_ALRED_OVERLAY_CHANGE_APPLY.md#2-前提条件)を確認し、新たに Before を収集してください。

<!-- end-public-manual -->
