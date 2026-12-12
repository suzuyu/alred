# Topology Manual

Evidence Package、Operation、または外部収集済みの LLDP／running config から link を正規化し、Mermaid topology、
Mermaid Underlay、EVPN control plane、Overlay Service、Graphviz、draw.io
形式の構成図を生成する利用者向け manual である。隔離環境では Evidence Package を標準経路とする。機器への収集、
Containerlab topology 生成、Terraform 生成は別の責務として扱う。

[最小構成の 4 台](examples/quick-start/README.md)と [Overlay を含む 6 台](examples/single-site-fabric/README.md)の例を参照できます。

## 読む順序

| 文書 | 対象 |
|---|---|
| [Preparation](00_PREPARATION.md) | 入力 source、前提条件、安全上の注意 |
| [Quick Start](01_QUICK_START.md) | Evidence Package から Physical／Underlay／EVPN／Overlay Service／draw.io を一括生成する標準手順 |
| [Link Normalization](02_LINK_NORMALIZATION.md) | LLDP／description、confirmed／candidate の確認方法 |
| [Diagram Rendering](03_DIAGRAM_RENDERING.md) | Mermaid、Graphviz、draw.io、構成資料の生成 |
| [Output and Troubleshooting](04_OUTPUT_AND_TROUBLESHOOTING.md) | 成果物、確認項目、代表的な問題 |
| [External Data to Topology](05_EXTERNAL_DATA_TO_TOPOLOGY.md) | alred 非依存の running config／transcript から生成する手順 |
| [Network Diagram Generation](06_NETWORK_DIAGRAM_GENERATION.md) | `generate-network-diagram` の内部処理、option、evidence 判定、規模別の使い分け |

## 責務境界

- 商用機器からの収集は [Network Operations Manual](../network-ops/README.md) を参照する。
- Containerlab YAML 生成は [Containerlab Manual](../containerlab/README.md) を参照する。
- Terraform `main.tf` 生成は link や diagram を使用しないため Topology Manual へ含めない。
- Evidence Package の verify 付き import は Portable Evidence、外部 running config の host 分割と identity 解決は
  External Running Config Import が所有する。Topology は検証済み入力からの link 正規化と描画を所有する。

保存済みの構成図を WebUI で開く手順は、[接続図と Overlay の配置を見る](../common/WEBUI_GUIDE.md#接続図と-overlay-の配置を見る)を参照してください。

## 保存済みデータから設置・ケーブル帳票を作成する（WebUI）

Project／機器範囲を選び、「トポロジー → 機器設置リスト」または「ケーブルリスト」で
固定した収集世代を生成・選択します。CSV／Markdown と生成元を確認できます。
UNKNOWN は未取得・判定不能を示し、設置なしや配線なしを意味しません。
ケーブルの最大速度は辞書上の値で、稼働リンク速度ではありません。

```bash
alred physical-inventory extract --project-dir ./projects/lab-a --latest-per-device
alred generate-network-diagram --project-dir ./projects/lab-a --latest-per-device --include-cables
```

設置リストの計画欄は観測値と別です。対象ホストと 9 項目を入力し、確認後に生成します。
CLI は出力された観測 CSV の設置欄を編集したコピー、または Web の計画 CSV ひな形を利用できます。

```bash
alred physical-inventory render-location-config   --project-dir ./projects/lab-a --latest-per-device   --locations ./location-plan.csv --output-dir ./output/location-plan
```

再現には同等 CLI に表示する `--source-snapshot` の固定入力を使用します。
`location-config.zip` と `location-rollback.zip` は別ファイルです。
投入用 ZIP を解凍するとホスト名ごとの `.cfg` を既存の「直接 Config 投入」で指定できます。
機器への自動投入や変更成功の判定は行いません。投入前に現在の location と計画の変更前値を確認してください。
計画の生成元を引き継いで投入直前に location を照合する場合は、[設置 Config の生成元を直接投入へ渡す](06_NETWORK_DIAGRAM_GENERATION.md#設置-config-の生成元を直接投入へ渡す)を参照してください。
