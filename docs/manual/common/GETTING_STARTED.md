# はじめての alred

初めて使う方は、次の手順で実行環境を確認し、配布バイナリをダウンロードしてインストールしてください。インストール済みなら、[CLI で経路ログを比較する](#cli)か、[WebUI にログインする](#webui)へ進めます。どちらもネットワーク機器に接続せずに試せます。

## 実行環境を確認する

標準の配布バイナリは Linux x86_64、glibc 2.17 以降で動作します。実行する Linux マシンで次を確認してください。

```bash
uname -m
getconf GNU_LIBC_VERSION
```

1 行目が `x86_64`、2 行目が `glibc 2.17` 以上なら対象です。オンラインでの導入には `curl`、照合と配置には `sha256sum` と `install` を使います。標準バイナリには Python の実行環境が含まれています。WebUI はブラウザーで開けます。Linux サーバーにブラウザーがない場合は、手元の PC から SSH 転送で利用できます。

## 配布ファイルをダウンロードする

空の作業ディレクトリで次を実行し、GitHub Releases の Latest 版からバイナリと照合用の `.sha256` ファイルを取得します。すでに同じリリースの 2 ファイルが手元にある場合は、[照合とインストール](#手元の配布ファイルからインストールする)へ進んでください。

```bash
base=https://github.com/suzuyu/alred/releases/latest/download
asset=alred-linux-x86_64-glibc217
curl -fLO "$base/$asset" &&
  curl -fLO "$base/$asset.sha256"
```

インターネットに接続できない Linux マシンに導入する場合は、上の 2 ファイルを同じディレクトリにコピーし、導入先で次の照合を行います。

## 手元の配布ファイルからインストールする

2 ファイルを置いたディレクトリで次を実行します。SHA-256 が一致すると、バイナリを `~/.local/bin/alred` に配置し、バージョンを表示します。

```bash
sha256sum -c alred-linux-x86_64-glibc217.sha256 &&
  install -Dm755 alred-linux-x86_64-glibc217 "$HOME/.local/bin/alred" &&
  export PATH="$HOME/.local/bin:$PATH" &&
  alred --version
```

`alred-linux-x86_64-glibc217: OK` と、インストールした版のバージョンが表示されます。新しい端末でも `alred` と入力して起動するには、利用するシェルの起動ファイル（対話型 Bash なら通常は `~/.bashrc`）に次の行を追加してください。

```bash
export PATH="$HOME/.local/bin:$PATH"
```

## CLI

WebUI の起動や機器への接続は不要です。コマンド一覧は `alred --help`、個別の使い方は `alred route-diff-nxos --help` で確認できます。

次の例は、同じ IPv4 経路について next-hop が変わる前後のログを作成します。

```bash
cd "$(mktemp -d)" || exit
cat > before.txt <<'LOG'
leaf01# show ip route vrf all
IP Route Table for VRF "default"
198.51.100.0/24, ubest/mbest: 1/0
    *via 192.0.2.1, Ethernet1/1, [110/20], 00:12:34, ospf-UNDERLAY, intra
leaf01#
LOG
sed 's/192\.0\.2\.1,/192.0.2.2,/' before.txt > after.txt
alred route-diff-nxos --before before.txt --after after.txt \
  --input-format nxos-transcript --af ipv4 --output-dir report
```

端末の `nexthop-include` 行に `MODIFIED=1` と表示されたら、次の手順でその 1 件を確認できます。

### ブラウザーで経路差分を見る

ブラウザーの「ファイルを開く」で `report/index.html` を選んでください。`report` ディレクトリの場所は、比較コマンドを実行した端末の `Output:` 行で確認できます。

1. 「左右比較（正規化）」を開き、「比較方式」で `Prefix + AD + NextHop` を選びます。
2. `198.51.100.0/24` の差分には `MODIFIED` と表示されます。左の `before` で変更前の next-hop（`192.0.2.1`）を、右の `after` で変更後の next-hop（`192.0.2.2`）を確認できます。
3. 元の `show ip route` 出力も見たいときは、その経路の「before 元ログ」または「after 元ログ」で始まる行番号付きボタンを選びます。「ログ全文比較」で該当行を左右に表示できます。

スクリプトで結果を利用する場合は `report/route-diff.json` を参照してください。

### CLI の操作マニュアル

- [目的別 CLI コマンド例](./CLI_EXAMPLES.md) — 単発点検、設定収集、ログの判定、設定投入と保存の例を確認できます。
- [Route Diff 利用ガイド](../network-ops/13_ROUTE_DIFF_GUIDE.md) — IPv4／IPv6 の入力ログの準備、比較方式の選び方、差分と元ログの読み方を説明しています。
- [CLI マニュアル一覧](../README.md#cli-を用途から探す) — 収集対象の指定、正常性確認、構成図、Containerlab など、他の CLI 操作を用途別に探せます。

## WebUI

WebUI を起動する Linux マシンで作業します。最初にデータの保存場所を選んでください。このディレクトリが workspace になり、`project/` に Project のデータ、`.alred/webui/` にアカウントなどの管理データが保存されます。

**一度試す場合**は、一時ディレクトリを使います。表示されたパスを控えると、ディレクトリが残っている間は再開できます。

```bash
alred_workspace=$(mktemp -d)
printf '%s\n' "$alred_workspace"
```

**継続利用する場合**は、バックアップできる固定のディレクトリを選びます。個人利用の例です。

```bash
alred_workspace="$HOME/alred-workspace"
mkdir -p -m 700 "$alred_workspace"
```

### 初回起動とログイン

選んだ保存場所で初めて起動するときに、空の Project を作成します。

```bash
cd "$alred_workspace" &&
  alred project init --directory project --name first-steps --environment lab &&
  alred webui --host 127.0.0.1 --port 11080 --tls-mode self-signed --open-browser=false
```

1. 起動した端末で `admin` のパスワードを 2 回入力します。英大文字・英小文字・数字・記号を含む 15〜128 文字を使います。
2. 同じマシンのブラウザーで `https://127.0.0.1:11080/` を開きます。別の PC を使う場合は、次節の SSH 転送を先に開始してください。ブラウザーが示す自己署名証明書の SHA-256 指紋を、起動端末の `TLS SHA-256` と照合します。
3. `admin` でログインし、「概要」が表示されれば起動確認は完了です。初回の Project 一覧は空です。機器なしで試すなら[サンプルログの経路比較](./WEBUI_GUIDE.md#機器に接続せずに経路比較を試す)へ、実機を使うなら[Project と機器の登録](./WEBUI_GUIDE.md#project-と機器を登録する)へ進みます。

### 別の PC から開く

サーバーで WebUI を起動したまま、ブラウザーを使う PC で次を実行します。`user@server` はサーバーに SSH ログインできるユーザー名と接続先に置き換えます。

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:11080:127.0.0.1:11080 user@server
```

転送中はこの端末を開いたまま、PC のブラウザーで `https://127.0.0.1:11080/` を開き、上の手順で証明書を照合してログインします。ポートが使用中なら、WebUI の `--port`、SSH 転送の両ポート、ブラウザーの URL を同じ空き番号にそろえます。SSH 転送は PC 側で Ctrl+C を押すと終了します。

### 終了と再起動

WebUI はサーバーの起動端末で Ctrl+C を押すと終了します。翌日も同じ Project とアカウントを使うには、同じ保存場所で WebUI だけを起動します。固定ディレクトリの例です。試用を再開する場合は、`cd` の行に控えたパスを指定してください。

```bash
cd "$HOME/alred-workspace" &&
  alred webui --host 127.0.0.1 --port 11080 --tls-mode self-signed --open-browser=false
```

既存環境を更新する場合は、事前に管理データと Project の保存範囲を確認してください。[更新前の確認とバックアップ](./WEBUI_BACKUP.md#更新前の確認)

### 管理者がログインできないとき

管理者パスワードの紛失時は WebUI を停止し、管理ディレクトリの OS 所有者として、WebUI を起動した元の作業ディレクトリで次を実行します。管理データの保存先や管理者名を変更した環境では、それぞれ実際の値を指定してください。

```bash
alred webui recover-admin --state-dir .alred/webui --username admin --reason '管理者ログインの復旧'
```

画面の指示に従って対象名を確認し、新しい仮パスワードを設定します。復旧した管理者の既存のセッションはすべて失効します。元の作業ディレクトリで WebUI を再起動し、仮パスワードでログインして変更してください。

### WebUI の操作マニュアル

ログイン後の画面の使い方は、[WebUI 利用ガイド](WEBUI_GUIDE.md)から目的別に探せます。
