# alred

alred は、ネットワーク機器の設定収集、日常の正常性確認、構成の可視化、Cisco NX-OS Fabric の変更管理に使える CLI・WebUI ツールです。

**alred**（オールレッド）は **A**utomated **L**aboratory **R**esource & **E**nvironment **D**eployment の略です。

## 主な用途

- **Config・ログの収集** — 機器から実行中の設定と `show` コマンドの出力を取得し、機器ごとに保存できます。収集だけで作業を終えることもできます。
- **日常の正常性確認** — 定期点検や障害調査では、新しく収集したデータや保存済みログを使い、インターフェースや BGP ピアの状態と判定根拠を確認できます。
- **経路差分の確認** — 2 時点の経路表を比較し、追加・削除された経路や next-hop の変化を確認できます。
- **接続関係の可視化** — 収集した隣接情報から、どの機器のどのポート同士がつながっているかを構成図で確認できます。
- **Fabric Overlay の変更管理** — Cisco NX-OS の L2VNI・L3VNI・VRF・ルートリークについて、計画と承認、設定投入、作業前後の検証、切り戻しを行えます。
- **検証環境の作成** — 収集した構成をもとに、Containerlab 用のトポロジーを生成できます。

正常性確認には Cisco NX-OS と Arista EOS 向けのプロファイルがあります。Fabric Overlay の変更管理は Cisco NX-OS が対象です。

## 利用を始める

Linux x86_64（glibc 2.17 以降）では、空の作業ディレクトリで次を実行してください。GitHub の「Latest」版を `curl` で取得し、SHA-256 の照合後に `~/.local/bin/alred` へインストールします。

```bash
base=https://github.com/suzuyu/alred/releases/latest/download
asset=alred-linux-x86_64-glibc217
curl -fLO "$base/$asset" &&
  curl -fLO "$base/$asset.sha256" &&
  sha256sum -c "$asset.sha256" &&
  install -Dm755 "$asset" "$HOME/.local/bin/alred" &&
  export PATH="$HOME/.local/bin:$PATH" &&
  alred --version &&
  alred --help
```

インストール後は、機器に接続せずに、サンプルログを使った CLI の経路比較やローカル WebUI へのログインを試せます。

| やりたいこと | 読む手順 |
|---|---|
| 実行環境を確認する・手元の配布ファイルを使う | [必要な環境とインストール手順](./docs/manual/common/GETTING_STARTED.md#実行環境を確認する) |
| CLI で手元のログを比較する | [合成ログから経路差分を表示](./docs/manual/common/GETTING_STARTED.md#cli) |
| WebUI を試す・継続利用する | [保存場所の選択と初回ログイン](./docs/manual/common/GETTING_STARTED.md#webui) |
| 最初の 1 台から読み取り収集する | [CLI で収集する](./docs/manual/common/TARGET_HOSTS.md#最初の-1-台を読み取り収集する) ／ [WebUI で機器を登録して収集する](./docs/manual/common/WEBUI_GUIDE.md#project-と機器を登録する) |
| WebUI・CLI の操作を用途から探す | [alred 利用者ガイド](./docs/manual/README.md) |
| WebUI で機器を登録し、収集結果や変更計画を確認する | [WebUI 利用ガイド](./docs/manual/common/WEBUI_GUIDE.md) |
| 既存環境を更新する | [更新前の確認とバックアップ](./docs/manual/common/WEBUI_BACKUP.md#更新前の確認) |
| 利用する版の検証範囲と制限を確認する | [リリースノート一覧](./docs/releases/README.md) |

## 収集したデータでできること

```mermaid
flowchart TD
    source["機器から収集 ／ 保存済み Config・ログを取り込み"]
    source --> inspect["稼働状態を調べる"]
    source --> overlay["Overlay の設定を調べる"]
    source --> reproduce["検証環境で再現する"]
    inspect --> health["正常性確認・経路差分"]
    inspect --> topology["接続情報・構成図"]
    overlay --> plan["希望状態と照合し、変更を計画"]
    plan --> work["承認・投入・検証・切り戻し"]
    reproduce --> package["Evidence Package を搬送"]
    package --> lab["Containerlab の構成を生成"]
```

例えば、経路を調査するときは、2 時点のログから prefix、next-hop、経路コストの変化をたどれます。Overlay を変更するときは、機器別の投入・切り戻し Config を確認し、作業前に取得した状態を基準に作業結果を検証します。[ルートリークの編集手順](./docs/manual/common/WEBUI_GUIDE.md#ルートリークの-prefix-を編集する)

## WebUI で見る Spine／Leaf 構成

Containerlab の単一サイト構成例です。上段の Spine 2 台と下段の Leaf 4 台を結ぶ 8 本の線をたどると、各 Leaf が両方の Spine に接続していることが分かります。

[![Spine 2 台と Leaf 4 台の接続図。選択した結線の両端は Spine-01 の Ethernet1/1 と Leaf-01 の Ethernet1/8。クリックで全体図を表示](./docs/manual/common/images/webui-spine-leaf.png)](./docs/manual/common/images/webui-single-site-full.png)

WebUI で結線を選ぶと、図の下に両端のポートが表示されます。この例では `Spine-01 Ethernet1/1` と `Leaf-01 Ethernet1/8` が接続しています。[サーバー・ルーターを含む全体図を見る（22 ノード・40 リンク）](./docs/manual/common/images/webui-single-site-full.png)

## WebUI で見る VNI・VLAN 配置

「トポロジー」→「VNI-MAP・構成資料」では、L2VNI ごとに所属 VRF、IPv4／IPv6 サブネット、機器ごとの VLAN 配置を一覧できます。下の例は、合成 Config を取り込んだ Fabric で、管理対象の 3 セグメントと観測結果を照合した画面です。

![VNI-MAP の L2 セグメント一覧。demo-app の WEB、APP、DB のサブネットと VLAN 配置を表示](./docs/manual/common/images/webui-vni-map.png)

## ビルド・セキュリティ・ライセンス

- [配布バイナリのビルド手順と SHA-256・CycloneDX SBOM の検証](./BUILD.md)
- [セキュリティポリシー](./SECURITY.md)
- [ライセンス（Apache License 2.0）](./LICENSE)
