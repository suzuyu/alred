# alred 利用者ガイド

初めて使う方は、[はじめての alred](common/GETTING_STARTED.md)で動作環境とインストール手順を確認してください。インストール後は、機器に接続せずにサンプルログで経路比較を試せます。

すでに利用中の方は、[WebUI の画面操作](#webui-を用途から探す)または [CLI のコマンド操作](#cli-を用途から探す)から目的を選んでください。正常性確認・経路比較・Overlay 変更の手順は、[ネットワーク運用ガイド](network-ops/README.md)で作業別に探せます。

## 機器に接続せずに試す

| 目的 | サンプル | 確認できるもの |
|---|---|---|
| 設定変換を試す | [Spine 2 台・Leaf 2 台](containerlab/examples/quick-start/README.md) | 管理 IP の変換前後と [4 台の構成図](topology/examples/quick-start/README.md) |
| Fabric の変更を追う | [Spine 2 台・Leaf 4 台](containerlab/examples/single-site-fabric/README.md) | [投入・切り戻し Config](network-ops/examples/overlay-changeset/offline/README.md)、正常性確認の読み方、[構成図](topology/examples/single-site-fabric/README.md) |

## WebUI を用途から探す

[AI Chat](common/AI_CHAT.md) では保存結果や操作方法を質問できます。アルファ版の機能で、既定では無効です。

初回は [WebUI の起動とログイン](common/GETTING_STARTED.md#webui)から始めます。ログイン後にどのメニューを開くかは、[WebUI 利用ガイド](common/WEBUI_GUIDE.md)で確認できます。

| やりたいこと | 操作手順 |
|---|---|
| Project を作成し、機器を登録する | [Project と機器台帳の準備](common/WEBUI_GUIDE.md#project-と機器を登録する) |
| 収集済みの設定から検証環境を作る | [Containerlab の生成・台帳公開から稼働先の確認まで](containerlab/10_WEBUI_AND_CLI_WORKFLOW.md#webui-の操作手順) |
| 機器の正常性を確認する、以前の結果と比較する | [読み取り収集](common/WEBUI_GUIDE.md#読み取り収集で正常性を確認する) ／ [保存済みの結果の比較](common/WEBUI_GUIDE.md#保存済みの結果を開いて比較する) |
| 収集済みの Config を取得する | [機器ごとのダウンロードと複数台の ZIP](common/WEBUI_GUIDE.md#config-と収集ログをダウンロードする) |
| IP の利用状況、MAC、学習ポートを調べる | [IPAM の操作ガイド](common/WEBUI_GUIDE.md#ipam-で利用状況と接続先を確認する) ／ [集計・観測履歴・資料の取得](network-ops/RESOURCE_ALLOCATION.md#ip-アドレスを一覧とブロック図で確認する) |
| 接続図や VLAN・VNI の配置を見る | [接続図と Overlay の配置](common/WEBUI_GUIDE.md#接続図と-overlay-の配置を見る) |
| Overlay の変更を申請・承認し、投入や切り戻しを行う | [Overlay の変更作業](common/WEBUI_GUIDE.md#overlay-の変更を申請して実施する) |
| 更新前に管理データを保全する | [バックアップと復元](common/WEBUI_BACKUP.md) |

## CLI を用途から探す

[目的別 CLI コマンド例](common/CLI_EXAMPLES.md)で、情報収集だけの単発点検、変更前後の比較、設定ファイルの単独投入、保存を選べます。

手元に機器やログがなくても、[サンプルログを作って経路を比較する](common/GETTING_STARTED.md#cli)ところから試せます。構成図を試したい方は、下表の「2 台の機器を結ぶ構成図を作る」から始めてください。

| やりたいこと | 用意するもの | 操作手順 |
|---|---|---|
| 最初の 1 台から設定と稼働状態を収集する | SSH で接続できる機器の管理 IP・ホスト名・読み取り用アカウント | [台帳を作り、設定と LLDP の隣接情報を取得する](common/TARGET_HOSTS.md#最初の-1-台を読み取り収集する) |
| 保存済みログで正常性を確認する | 機器台帳と取得済みログ。どちらもサンプルで作成できます | [台帳を作る](common/TARGET_HOSTS.md#手元で台帳を用意する) → [ログを読み込んで判定結果を見る](common/TARGET_HOSTS.md#機器に接続せずに正常性確認を試す) |
| 経路の変化を調べる | 同じ機器・VRF の 2 時点の経路ログ | [Route Diff で比較してレポートを開く](network-ops/13_ROUTE_DIFF_GUIDE.md) |
| 2 台の機器を結ぶ構成図を作る | 機器名と両端のポート名。手順の例をそのまま使えます | [台帳と結線表を作る](containerlab/07_OUTPUT_GUIDE.md#機器台帳と結線表を作る) → [構成を YAML に変換する](containerlab/07_OUTPUT_GUIDE.md#台帳と結線表からトポロジーを生成する) → [図を開く](topology/04_OUTPUT_AND_TROUBLESHOOTING.md#結線表から物理構成図を生成する) |
| Containerlab の構成ファイルを作る | 構成図と同じ台帳・結線表 | [入力ファイルの作成からトポロジー YAML の確認まで](containerlab/07_OUTPUT_GUIDE.md#機器台帳と結線表を作る) |
| 収集結果から検証環境を再現する | digital-twin Evidence Package、変換設定、Lab 用 Image | [実行サーバーでの単独生成と Project 管理の手順](containerlab/10_WEBUI_AND_CLI_WORKFLOW.md) |

## 詳しい手順を分野から探す

| 分野 | ガイド |
|---|---|
| 導入・接続 | [インストール方法とオフライン環境への持ち込み](INSTALLATION.md) ／ [ソース環境での WebUI 起動と認証](common/WEBUI_STARTUP.md) |
| 台帳・対象機器 | [Project 作成・機器台帳・Fabric 公開](common/PROJECT_WORKSPACE.md) ／ [対象ホストの指定](common/TARGET_HOSTS.md) ／ [SSH 踏み台経由の収集・設定変更](common/SSH_BASTION_COLLECTION.md) |
| 検証環境 | [既存ネットワークや結線表からの Containerlab 環境の作成](containerlab/README.md) |
| トポロジー | [結線情報の整理と構成図の生成](topology/README.md) |
