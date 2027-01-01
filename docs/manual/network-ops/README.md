# ネットワーク運用ガイド

機器の状態を調べるときは「収集と正常性確認」、2 時点の経路表を比べるときは「経路比較」から始めてください。初めて alred を使う場合は、[インストールと初回起動](../common/GETTING_STARTED.md)を先に確認してください。

## 収集と正常性確認

| やりたいこと | CLI | WebUI |
|---|---|---|
| 機器から情報を収集する | [最初の 1 台から設定と LLDP の隣接情報を取得する](../common/TARGET_HOSTS.md#最初の-1-台を読み取り収集する) | [Project と機器を登録する](../common/WEBUI_GUIDE.md#project-と機器を登録する) → [読み取り収集で正常性を確認する](../common/WEBUI_GUIDE.md#読み取り収集で正常性を確認する) |
| 機器に接続せずに結果を調べる | [取得済みログで正常性を判定する](../common/TARGET_HOSTS.md#機器に接続せずに正常性確認を試す) | [保存済みの結果を開いて比較する](../common/WEBUI_GUIDE.md#保存済みの結果を開いて比較する) |

基本の正常性確認では、Cisco NX-OS には `network-baseline-nxos`、Arista EOS には `network-baseline-eos` を選びます。以下の経路比較と Fabric Overlay の手順は Cisco NX-OS 向けです。

## 経路比較

Cisco NX-OS の IPv4／IPv6 経路表を比較して、prefix の追加・削除、コスト、next-hop の変化を確認できます。

- **CLI** で比較して HTML レポートを開く手順は、[Route Diff 利用ガイド](13_ROUTE_DIFF_GUIDE.md)を参照してください。
- **WebUI** では「収集・診断・比較」→「経路比較（Route Diff）」を開きます。[手元のログで経路比較を試す](../common/WEBUI_GUIDE.md#機器に接続せずに経路比較を試す)

作業前後の正常性確認と一緒に経路を比較する場合は、Before の収集で `--profile network-baseline-nxos --profile route-diff-nxos` を指定します。After は同じ変更 ID で実行し、端末の `Route Diff:` に表示されるレポートを開きます。[Before と After の対象機器の指定](../common/TARGET_HOSTS.md#4-health-check-の-beforeafter-と-retry)

## Fabric Overlay の変更

WebUI で Cisco NX-OS の L2VNI／L3VNI を変更する場合は、[計画の作成・承認から設定投入・切り戻しまで](../common/WEBUI_GUIDE.md#overlay-の変更を申請して実施する)を参照してください。既存のルートリークで対象 prefix を変更する場合は、[リークセグメントの編集と生成 Config の確認](../common/WEBUI_GUIDE.md#ルートリークの-prefix-を編集する)から始めます。

利用する版で検証した機種・操作と制限は、[リリースノート一覧](../../releases/README.md)から確認できます。

CLI で変更を進める場合は [ChangeSet の準備](07_OVERLAY_CHANGESET_GUIDE.md) → [変更の流れ](11_OVERLAY_CONFIGURATION_QUICK_START.md) → [承認・投入・切り戻しの詳細](08_ALRED_OVERLAY_CHANGE_APPLY.md)の順に確認します。初めての場合は [実機に接続しない設定差分の例](examples/overlay-changeset/offline/README.md)から始めてください。

## Quick Start

CLI で実施する作業に合わせて選んでください。

| 文書 | 対象 | 内容 |
|---|---|---|
| [01 Health Check Quick Start](./01_QUICK_START.md) | 情報収集と正常性確認を始める人 | before、after、最初に確認する出力 |
| [12 Direct Config Push Quick Start](./12_DIRECT_CONFIG_PUSH_QUICK_START.md) | 既存 config を直接投入する人 | before、`push-config-dir`、after、明示的な save |

## 詳細ガイド

| 文書 | 対象 | 内容 |
|---|---|---|
| [00 Common Preparation](./00_COMMON_PREPARATION.md) | すべての利用者 | 実行環境、timezone、認証、inventory、入力方式、保存先 |
| [02 Health Check Operations](./02_HEALTH_CHECK_OPERATIONS.md) | 作業実施者 | 直接収集、既存ログ解析、時間範囲、rollback確認 |
| [03 Profile Guide](./03_PROFILE_GUIDE.md) | 判定条件を管理する人 | profile の指定・合成、独自 profile、logging 範囲、実効閾値の確認 |
| [Baseline Profile Guide](./profiles/network-baseline-nxos.md) | 共通チェックの内容を確認する人 | 全 22 check ID の目的・判定閾値、Status 解析の参照先、制約 |
| [EOS 基本正常性確認](./profiles/network-baseline-eos.md) | Arista EOS の機器を確認する人 | EOS 用プロファイルの指定、MLAG などの判定項目、機種・リリースの検証範囲 |
| [Overlay Profile Guide](./profiles/nxos-overlay.md) | Overlay チェックの内容を確認する人 | 組み込み 9 check と role/function 別出力の目的・判定条件、制約 |
| [04 Output Guide](./04_OUTPUT_GUIDE.md) | 結果をレビューする人 | 端末、Checklist、JSON、判定と終了code |
| [05 Troubleshooting](./05_TROUBLESHOOTING.md) | 異常を切り分ける人 | UNKNOWN、入力不足、profile不一致、再解析 |
| [06 NX-OS Overlay Health Check](./06_NXOS_OVERLAY_HEALTH_CHECK.md) | EVPN/VXLAN作業者 | nxos-overlay、VNI map、作業前後の確認 |
| [09 VNI Map Guide](./09_VNI_MAP_GUIDE.md) | VNI 一覧を作成・確認する人 | Health Check／running config からの VNI 一覧、legacy CSV |
| [IPAM と IP・VNI・VLAN 割当管理](./RESOURCE_ALLOCATION.md) | ネットワーク運用者・プール管理者 | [IP の利用状況・接続先・履歴](./RESOURCE_ALLOCATION.md#ip-アドレスを一覧とブロック図で確認する)、CLI／Web 共通の予約・取消・解除 |
| [10 push-config-dir Guide](./10_PUSH_CONFIG_DIR.md) | host 別 config を直接投入する人 | NX-OS 接続保護 filter、投入前表示、`--force`、投入後確認 |

## 最短の利用経路

初回は [共通の準備](00_COMMON_PREPARATION.md)で台帳・認証・保存先を確認し、[正常性確認の実行例](01_QUICK_START.md)に沿って Before を取得します。端末に表示された Checklist を開き、WARN・FAIL・UNKNOWN の項目は[出力の読み方](04_OUTPUT_GUIDE.md)と[トラブルシューティング](05_TROUBLESHOOTING.md)で根拠を確認してください。作業前後や切り戻し後の経路まで比較する手順は、[正常性確認で Route Diff を使う方法](13_ROUTE_DIFF_GUIDE.md#正常性確認で経路を比較する)にあります。

## コマンド表記

本文ではインストール済みコマンドを次のように表記します。

```bash
alred health-check before --help
```

## 出力例の読み方

本文の端末出力、YAML、JSON、Checklistは、現行実装の形式に合わせてhostnameや事象を匿名化した
説明用の例です。実行時は対象台数、check数、時刻、パス、判定、messageが環境に応じて変わります。
値をそのまま期待するのではなく、項目の意味と確認順を把握するために使用してください。

## 対象範囲

基本の正常性確認で取得できる情報と判定項目は OS によって異なります。[NX-OS の判定項目](profiles/network-baseline-nxos.md)と [EOS の判定項目・制約](profiles/network-baseline-eos.md)を参照してください。

## サンプル

再利用可能なprofile例:

- [NX-OS baseline・logging 3日](../../../alred/sample_configs/health-check-profile.network-baseline-logging-3days.example.yaml)

<!-- end-public-manual -->
