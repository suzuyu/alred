# WebUI の起動・認証と管理

配布版の初回起動とログインは [はじめての alred](GETTING_STARTED.md#webui)、ログイン後の操作は [WebUI 利用ガイド](WEBUI_GUIDE.md)を参照してください。以下ではソース環境からの起動と認証設定を説明します。

## 起動

配布バイナリには画面が含まれます。ソースから起動する場合は、Python 3.11 以上、uv、Node.js 22 と npm を用意し、リポジトリ直下で次を実行してください。画面のソースや依存関係を更新したときは再ビルドします。

```bash
uv sync --frozen
npm ci --prefix frontend --ignore-scripts
npm run build --prefix frontend
uv run --frozen alred webui --open-browser=false
```

配布バイナリを使用する場合は次のコマンドだけで起動できます。

```bash
alred webui --open-browser=false
```

`alred webui` は `PATH` 上の実行ファイルを起動します。source／画面 asset の更新だけでは、
インストール済みの単独 binary や起動中のプロセスは更新されません。`command -v alred` で起動先を確認してください。
更新する場合は起動中の WebUI を Ctrl+C で終了し、**同じ作業 directory・設定 option** で更新版の実行ファイルを指定します。
既存の `.alred/webui` や Project を削除したり、初期化し直したりする必要はありません。
「alred 情報」で WebUI 実装識別子と実行形態を確認できます。現在の画面契約識別子は `p3-readable-collection-log-47` です。
旧画面にこれらの項目がない場合は、実行ファイルと起動中のプロセスが更新されているか確認します。

初回は端末で admin のパスワードと確認値を入力する。共通の初期値はない。
15〜128 文字、英大文字・英小文字・数字・記号をそれぞれ含める。初期 admin の初回変更は不要。
非対話実行では、実行ユーザーだけが読める UTF-8 の 1 行 file を用意して、初回だけ指定する。
password の値を argv／環境変数へ指定する option は設けない。

```bash
chmod 600 /secure/initial-admin-password.txt
alred webui --open-browser=false --initial-admin-password-file /secure/initial-admin-password.txt
```

起動後は `http://127.0.0.1:11080` を開く。別 port は `--port 12000` 等で指定する。
終了は起動端末で Ctrl+C。再起動時は初期 password option を外す。既存の password と session DB を継続する。
初期化済み DB の欠損・破損や schema 不一致は再初期化せず起動を拒否する。
管理者パスワードを紛失した場合は、[管理者をローカル CLI で復旧する](#管理者をローカル-cli-で復旧する)を参照してください。

## HTTPS と SSH 転送

loopback でも HTTPS にする場合は次を使う。

```bash
alred webui --tls-mode self-signed --open-browser=false
```

サーバーの具体的な IP へ bind する場合は、その IP を指定する。以下は説明用アドレスなので配置先に置き換える。
shared 公開は HTTPS になり、自己署名証明書を自動生成する。

```bash
alred webui --host 192.0.2.10 --open-browser=false
```

wildcard bind では公開 URL が必須。SAN の追加は繰り返し指定できる。

```bash
alred webui --host 0.0.0.0 --public-url https://alred.example.net:11080 \
  --tls-dns-name alred.example.net --tls-ip-address 192.0.2.10 --open-browser=false
```

証明書の SAN は localhost／127.0.0.1／::1、具体的な bind IP、公開 URL、追加 DNS／IP。
自動管理証明書は SAN 不足または残存期間 30 日以下で起動時に更新し、既存秘密鍵を再利用する。
自己署名はブラウザーで信頼されない。起動ログの fingerprint と接続先を確認した上で、組織の方針に沿って信頼を設定する。
ブラウザーの方針によっては警告の続行を選択できない。手動証明書は `--tls-cert` と `--tls-key` を対で指定し、自動上書きしない。

SSH のみで到達できるサーバーでは、サーバーで loopback 起動し、利用者 PC では通常の SSH を使う。
利用者 PC への alred 導入は不要。転送元・転送先が同じ port の例:

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:11080:127.0.0.1:11080 user@server
```

ブラウザーで `http://127.0.0.1:11080` に接続する。Web ログインは必要。
利用者 PC 側を `12080`、サーバー側を `11080` にする場合は、**サーバー側の起動時**に公開 URL を明示する。
既存の WebUI を終了し、同じ作業 directory で起動する。初期 password の再指定や DB の削除は不要。

```bash
alred webui --port 11080 --public-url http://127.0.0.1:12080 --open-browser=false
```

利用者 PC 側の SSH 転送:

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:12080:127.0.0.1:11080 user@server
```

ブラウザーは `http://127.0.0.1:12080/` を開く。Host とログイン時の Origin はこの明示 URL を許可する。
`--public-url` を省略したまま別 port へ転送すると `WEBUI_HOST_DENIED` になる。
転送先 port は変えず、実際にブラウザーで使う URL を指定する。HTTPS では server と公開 URL の両方を HTTPS にする。
許可を任意の localhost port へ広げたり、転送 header から自動判定したりはしない。

proxy／SSO、live TLS reload は未対応。

## 保存先と設定

既定は起動 cwd の `.alred/webui/`。`--workspace` はこの保存先を変えない。
SQLite `accounts.sqlite3` に account・password hash／履歴・session hash・監査・範囲 grant を保存する。
`initialized.json` は DB 識別子、`server.lock` は Web サーバー起動排他、`tls/` は証明書・秘密鍵・更新 journal。
秘密を含むため管理 directory は POSIX で 0700、DB／秘密 file は 0600。自動で他ユーザーへ公開しない。

`--config /path/webui.yaml` の例:

```yaml
host: 127.0.0.1
port: 11080
open_browser: false
state_dir: ./state
workspace: ./workspace
```

workspace は事前に存在する directory を指定する。CLI の相対 path は cwd、YAML の明示相対 path は YAML のある directory が基準。
優先順は明示 CLI → YAML → 既定値です。未知のキーは拒否されます。起動オプションは `alred webui --help` で確認できます。
`--roles`／`--sites`／`--fabrics`／`--mappings`／`--description-rules` には参照先を指定します。

admin のシステム管理権限から Project のオーナー権限を暗黙付与しない。
初期状態の概要は「利用可能な Project がありません」。[Project の作成と機器登録](WEBUI_GUIDE.md#project-と機器を登録する)から始めます。


## ヘッダーと外観

ログイン後、画面最上部のヘッダーで Project／基盤／機器範囲を選択し、「自分の権限」を確認する。
選択肢にはアクセス可能な範囲だけを表示する。親の選択を変えると下位の選択を解除する。
狭い画面ではヘッダー内で折り返す。左上のハンバーガーボタンでメニューを開閉できる。

右上のユーザー名の左にある太陽／月アイコンから次を変更できる。ログイン前でも利用できる。
Theme は Default 固定で、選択欄は表示しない。

- Color scheme: System／Light／Dark。
- Contrast mode: System／Default／High contrast／Glass。

OS の高コントラスト・強制配色を優先する。これらが有効、または透明度を下げる OS 設定の場合、Glass は選択できない。
Escape またはパネル外のクリックで閉じる。Escape ではアイコンへキーボードフォーカスを戻す。
次のログインや再読み込みでも同じ配色を使うには、ログイン後に「自分の外観設定を保存」を押します。


右上のユーザー名ボタンを押すと、アカウントメニューが開く。
本人の username・システム管理者区分を確認でき、「パスワード変更」から本人用フォームへ移動し、
「ログアウト」でセッションを終了する。左メニューにはアカウント操作を表示しない。
仮パスワードの変更が必要な場合も、このメニューの両操作は利用できる。


## 利用者の一覧・追加（システム管理者）

1. 左メニューの「IAM と管理」から「全アカウント」タブを開く。「IAM — 全アカウント」はヘッダーで選択した Project に関係なく全利用者を表示する。
2. ユーザー名の部分一致で検索できる。状態は無効・休眠／認証失敗ロックアウト・仮パスワード変更待ちを併記し、最終通常ログインと制限期限も確認できる。日時はブラウザーの timezone と UTC offset で表示する。
3. 「利用者を追加」で新しいユーザー名、仮パスワードと確認入力、作成理由を指定する。仮パスワードにも通常と同じ 15〜128 文字・4 文字種の規則を適用する。
4. 「アカウントのみ作成（Project 権限なし）」に同意し、「確認へ」で対象・理由・作成後の状態を確認する。
5. 管理者自身の現在のパスワードを入力して「再認証して作成」を押す。完了すると一覧へ戻り、作成した利用者を表示する。
6. 新しい利用者は仮パスワードでログインし、本人のパスワードへ変更する。この変更が終わるまで業務画面は利用できない。

仮パスワードは製品からメール等へ自動送信しない。運用の安全な方法で本人へ伝達する。
作成してもシステム管理者・Project のロールは付与されない。ロール割当は「メンバーとロール」タブで別途行う。
無効化・ロック解除・パスワード再設定・接続元 IP 制限の管理は次節の手順で利用できる。
再認証を誤った場合は通常 login と同じ失敗制限が適用される。既存 session 自体は失効しない。
loopback／SSH トンネル／NAT では複数人が同じ接続元 IP として集計される。
通信断で作成結果が不明な場合は、一覧を再取得して対象 username を確認する。自動再送は行わない。
この更新には backend の再起動が必要。同じ作業 directory で起動し、DB の削除・初期化は行わない。


## 利用者の状態変更・復旧

「IAM と管理」の利用者行で「管理」を押し、操作を選択する。対象・全 Project への影響を確認し、
理由と管理者の現在のパスワードを入力して「対象と影響を確認しました」にチェックし、実行する。

| 操作 | 結果 |
|---|---|
| 無効化 | 対象の全 session を終了し、ログイン・API 利用を停止。ロール割当は保持 |
| 再有効化 | 無効化だけ解除。他の lock は維持 |
| 認証失敗ロックを解除 | 対象 account の制限・失敗集計だけ解除。IP 制限は維持 |
| 90 日休眠ロックを解除 | 最終 login 日時は変更せず、通常 login 完了まで 24 時間の猶予。仮 password の場合は本人の変更まで必要 |
| 仮パスワードを再設定 | 本人の次回変更を必須とし、全 session を失効。現在・直前 5 世代の再利用は禁止。他の lock は維持 |

自身の無効化・仮 password 再設定、最後の利用可能な管理者を失う操作、最後の Project オーナーの無効化は拒否する。
自分のパスワード変更は右上のユーザー名メニューを利用する。
確認中に対象の状態が変わった場合は `WEBUI_CONFLICT` を表示する。一覧を更新し、再度確認する。
通信断・結果不明でも自動再送しない。状態を再取得してから判断する。

同じページ下部の「接続元 IP 制限」は、アカウントとは別の一覧である。
「解除」で対象 IP、影響、理由を確認して再認証する。IP の集計だけ解除し、account の lock は保持する。
制限中の IP からの再認証はできない。SSH／NAT 等で管理者も同じ IP の場合は制限満了を待つか、
別の許可された接続元を使用する。管理者の復旧時に特定の IP 制限も解除する場合は、[ローカル CLI の手順](#管理者をローカル-cli-で復旧する)を参照してください。

## 既存 DB の更新

元の作業ディレクトリで更新後の WebUI を起動すると、対応する旧版の SQLite schema を順に移行します。
移行前の SQLite backup を `.alred/webui/schema-backups/schema-<version>-<random>.sqlite3` に 0600 で保存する。
`state_dir` を変更している場合は、その directory 配下となる。password hash・監査を含むので公開しない。
移行失敗は元の schema を維持して起動を中止し、不一致や未知 schema を初期化で上書きしない。
旧版へ戻す場合はサーバー停止後の管理データ復元が必要で、schema の自動 downgrade は行わない。
Project や保存済み Config も復元できるようにするには、更新前に保存範囲を選んでバックアップを作成してください。[バックアップと復元](./WEBUI_BACKUP.md)

「alred 情報」は左メニューからフッターへ移動した。ログイン後、フッターの同名ボタンから version と提供機能を確認できる。


## 更新後に新機能がエラーになる場合

ソースの更新だけでは起動中の Python process に新しい API は読み込まれない。
静的画面だけが新しくなり、追加した接続元 IP 制限やアカウント管理の API が 404 になる場合がある。
更新時は起動端末で Ctrl+C により停止し、更新後、同じ directory・option で再起動してブラウザーを再読み込みする。
DB の削除・初期 password の再設定は不要。配布 binary は更新した版への入替えが必要である。

SSH 転送を継続し、PC 側が `12080`／server 側が `11080` の source 起動例:

```bash
uv run --frozen alred webui --port 11080 --public-url http://127.0.0.1:12080 --open-browser=false
```

`WEBUI_UI_VERSION_MISMATCH` は画面とサーバーの更新状態を確認できない状態を表す。
同じ場所・option で server を再起動した後、「画面を再読み込み」を押す。
結果不明の無効化・password reset 等を繰り返す前に一覧で状態を確認する。
`WEBUI_ASSETS_INCOMPATIBLE` で起動できない場合は、backend に対応する build 済み frontend を配置する。
エラーに表示される HTTP 状態・code・request ID は原因確認に使用できる。パスワードの共有は不要。


## Project 登録と範囲別 IAM

1. システム管理者で「IAM と管理」→「Project 管理」を開き、表示されたサーバーの workspace と新規作成先を確認する。
2. 新規の場合は「新規 Project 領域を作成」を選び、`lab-a` のような名前を入力する。`workspace/projects/lab-a` を作成するため、事前の `mkdir` は不要。
   既存の場合は「既存ディレクトリを登録」を選び、`projects/lab-a` のような workspace 相対 path を入力する。利用者 PC の path や絶対 path は使わない。
3. 表示名、環境、最初のオーナーの既存 username を入力し、「登録内容を確認」を押す。サーバーが path の存在・重複等を検証する。この時点では directory を作成しない。
4. 確認画面の絶対 path と付与範囲を確認し、理由・自分の password を入力して作成・登録する。自分をオーナーにする場合も username を明示する。
5. オーナーはヘッダーで Project を選び、「メンバーとロール」から「基盤を追加」する。基盤選択後は「Fabric を追加」できる。
6. Project／基盤／Fabric を選び、「アクセスを許可」でユーザー名の一部を入力し、下に表示される候補から選ぶ。完全な username の直接入力も可能。ロールの既定は参照者。
7. 変更確認で直接付与・継承・変更後の実効ロール・配下への影響を確認し、理由と password による再認証で保存する。
8. メンバー行の「編集」で直接付与を変更できる。すべて外すと選択範囲の直接付与を解除する。継承・別範囲の割当・アカウント自体は維持する。

`--workspace` 省略時は `alred webui` の起動 directory が基準となる。例えば workspace が `/srv/alred` なら新規 `lab-a` は `/srv/alred/projects/lab-a`。
既に workspace 自体を `/srv/alred/projects` としている場合は、その下の `projects/lab-a` に新規作成する。直下の既存 `lab-a` を使う場合は既存登録を選ぶ。
新規名は英数字で始まる英数字・`-`・`_` の 1〜64 文字。既存領域を空であっても上書きしない。
新規 directory は 0700 で作成し、既存親の権限は変更しない。登録は Web の認可と保存先の準備だけで、directory 内の file は自動採用しない。
symlink、workspace 自体・外、管理データ領域との重複、登録済み Project の親子重複は拒否する。

作成中の通信断・監査／DB 障害では、空 directory だけ残る場合がある。自動再送せず、まず Project 一覧を更新する。
登録がなければ、サーバー上の残存 directory を確認して「既存ディレクトリを登録」から復旧する。ファイルの自動削除は行わない。
「メンバーとロール」での基盤・Fabric 追加は管理 scope の追加だけです。hosts／Fabric directory の生成・公開は「機器台帳」または CLI の `project init/plan/publish` を使います。
[Project 台帳の利用手順](PROJECT_WORKSPACE.md)を参照してください。
登録した Project は「管理範囲登録済み・台帳未公開」と表示する。既存 CLI を directory 内で実行すること自体は従来どおり可能。

初期 admin は自動では Project オーナーにならない。システム管理者だけでは「メンバーとロール」を編集できない。
Project オーナーは下位のオーナーを委任可能。基盤／Fabric オーナーは編集者・閲覧者・参照者だけを委任できる。
自分自身への付与変更は禁止し、他のオーナーへ依頼する。権限がない範囲は候補に出さず、直接 API ID でも拒否する。
一般利用者は IAM で自分の割当のみ確認でき、全利用者名簿・Project 管理の一覧は表示しない。
別ブラウザーで変更された割当は、画面に focus が戻ったときや再読み込み時に候補へ反映し、API でも毎回検査する。
`WEBUI_CONFLICT` の場合は「権限を再取得」で確認し直す。通信断・結果不明では自動再送しない。

アカウントの削除は未実装。退役させる場合は「全アカウント」の無効化を使い、必要に応じて IAM の直接割当も解除する。
無効化済み account の付与解除は可能だが、新たな付与には再有効化が必要。

認証 DB の移行後も元の Project registry・grant は維持します。Web 登録後に CLI 初期化した場合は「機器台帳」の「CLI Project を関連付ける」で両 ID を対応付けます。[手順](PROJECT_WORKSPACE.md#web-登録後に-cli-で初期化した場合)を参照してください。

候補検索は対象範囲のオーナーだけが利用できます。英数字・`.`・`_`・`-` を 1 文字以上入力すると、
有効な既存ユーザー名を最大 20 件表示します。現在の Project に未登録の利用者も招待できるよう検索対象に含めます。
自分自身や、その範囲で編集できない直接オーナーは候補に出しません。↑／↓ で移動、Enter で選択、Escape で閉じられます。
候補を選択しただけでは権限は変わりません。変更内容の確認・再認証・保存時に対象ユーザーの状態と権限を再検査します。

初回の台帳読み込みが失敗した場合も「台帳の状態を更新」で再取得できます。
旧エラー「CLI Project の名前・環境が Web 登録と一致しません」が出続ける場合は、上記の実装識別子を確認し、
更新版を起動してください。復旧画面では Web／CLI の比較表を表示し、差がある場合はシステム管理者かつ Project オーナーが
「同じ Project であることを確認し、Web 登録を CLI の名前・環境に合わせる」を選び、再認証して関連付けます。

## 左メニューの操作

- 「概要」「機器一覧」は直接開けます。
- 「IAM と管理」をクリックすると、「メンバーとロール」「機器台帳」などの子メニューが展開します。親をもう一度クリックすると閉じます。
- 「Project 管理」「全アカウント」はシステム管理者だけに表示します。以前の画面上部のタブは左メニューへ移動しました。
- 左上のハンバーガーボタンでメニュー全体を隠すと、本文を広く使えます。開き直しても選択ページは維持します。
- 狭い画面ではメニューを開いて項目を選ぶと、メニューが閉じて本文へ移ります。

デスクトップではヘッダーの Project 選択をサイドバーの右端より右に揃え、本文と同じ開始位置に配置しています。

## データ管理のダウンロード

公開済みの機器台帳を TXT／YAML／Terraform／ZIP で取得できます。
機器一覧からも同じ範囲を引き継げます。[台帳取得の手順](PROJECT_WORKSPACE.md#公開済み機器台帳を取得する)を参照してください。

## 監査ログを確認する

システム管理者は「IAM と管理 → 監査ログ」で、全 WebUI の操作記録を検索できます。
ヘッダーの Project 選択とは独立しています。日時入力は画面に表示された端末の timezone、記録列は UTC です。
開始以上・終了未満、実行者／操作の部分一致、結果で絞り込みます。新しい記録は「検索・更新」で取得します。
「監査ログをダウンロード」は現在のページに限らず同じ検索条件の保存中の記録を取得します。
10,000 件・8 MiB を超えると期間や条件を狭めるよう表示します。切り捨てた file は返しません。
CSV は表計算ソフト用に数式として解釈される値の先頭を無害化し、JSONL は元の文字列を保持します。

管理サーバー上では、管理データ所有者として同じ検索・取得を実行できます。
WebUI の起動は不要です。起動中にも SQLite の排他に従って参照できます。

```bash
alred webui audit list --state-dir .alred/webui --action login
alred webui audit export --state-dir .alred/webui --format csv --output audit.csv
alred webui audit export --state-dir .alred/webui --format jsonl --output audit.jsonl
```

管理 directory を設定で変えた場合は `--state-dir` にその場所を指定します。
`--start`／`--end` は timezone 付き ISO 8601（例: `2026-09-24T00:00:00+09:00`）です。
`--actor`／`--action` は部分一致、`--outcome` は完全一致、一覧の `--limit` は 1〜200（既定 50）です。
一覧の続きを取得するには応答の `snapshot_id`／`snapshot_hash` をそれぞれ `--snapshot-id`／`--snapshot-hash` に、
`next_before_id` を `--before-id` に指定します。画面の「同等の CLI」は検索条件と上限 ID を設定済みです。
検索時点の上限記録が削除・変更された場合は再検索してください。

既存の出力 file は上書きしません。新しい出力名を指定します。CLI の出力は所有者だけが読める file として作成します。
管理 directory や DB を新規作成・移行するコマンドではありません。Web の login を代用する一般利用者向け CLI でもありません。
閲覧と取得準備自体も監査へ記録します。取得準備の成功は、ブラウザーへの配送完了を保証する記録ではありません。
保持期間の既定は 365 日です。保存期間の編集と syslog 転送は実装済みで、以下の管理メニューから設定できます。
監査の保存期間は「alred 設定 → 監査ログの保存設定」で確認できます。期間による整理は SQLite の event を削除し、DB ファイルを即時縮小するものではありません。

## IAM・外観・監査の追加操作

- 「IAM と管理 → 複数範囲のロール割当」で管理可能な範囲を選び、既存利用者へのロールを一括変更する。
  システム管理者は通常利用者の作成と初期割当も同時に保存できる。各範囲の owner 権限も必要。
  「すべて選択」は現在の候補。親への付与は将来の子にも継承する。
- 「IAM と管理 → 基本ロール」は Project オーナーが操作上限を変更する。保存後は確認済み revision が変わる。
  「保存済み情報の閲覧」は全ロールでチェック済みの「許可（固定）」。IAM 割当範囲内の通常閲覧を示し、機密原文の許可は別設定。
  参照者に機器接続、閲覧者以下に設定変更を許すことはできない。機密閲覧と一括取得は別設定。
- 右上の外観メニューで配色・コントラストを選び「自分の外観設定を保存」を押す。
  次のログインや再読込でも利用者ごとに復元する。Theme は Default 固定。
- 「alred 設定 → 監査ログの保存設定」で日数を入力し、整理対象・syslog 未送信件数を確認して再認証する。
  既定 365 日、1〜3650 日。設定保存時には削除せず、起動時・毎時の保守で最大 1000 件ずつ整理する。
  期限整理は SQLite 内の削除であり、即時のファイル縮小や download 済みファイルの削除ではない。
- 「alred 設定 → syslog 送信先」で最大 20 宛先を登録する。既定は TLS、登録時は無効。
  明示的な有効化またはテスト送信で接続する。テストは無効宛先にも送信する。
  送信待ち・送信済み・欠落・期限切れ・最終エラーを確認し、受信側でも event ID を照合する。
  編集時に接続先や TLS 検証先を変える場合は新規宛先として登録し、旧キューを別の受信先へ移さない。
  削除時に待ちがあれば、送信完了を待つか破棄を明示する。既に開始した送信は取り消せない。

TLS の CA／client 証明書／鍵は WebUI の管理 directory の `syslog-certificates` に
OS 管理者が配置し、設定ではファイル名だけを指定する。group／other のアクセスを許さず、symlink は使用しない。
CA が空欄なら OS trust store。server の証明書・名前検証を省略する設定はない。
TCP／UDP の平文送信は明示同意が必要。UDP は到達確認できず、TLS／TCP も受信側保存の保証ではない。

## 管理者をローカル CLI で復旧する

WebUI を停止し、管理 directory の OS 所有者で実行する。対象 username と新しい仮パスワードを対話確認する。

```bash
alred webui recover-admin --state-dir .alred/webui --username admin --reason '管理者ログインの復旧'
```

非対話運用では private file と対象名の再指定を使う。以下の password file は実行 user のみ読取可能にする。

```bash
alred webui recover-admin --state-dir .alred/webui --username admin --reason '管理者ログインの復旧' --password-file /secure/recovery-password.txt --confirm-username admin
```

必要な場合だけ `--unlock-ip 127.0.0.1` のように IP 制限の解除対象も明示する。
他の IP 制限・Project・ロール割当は維持する。起動中は拒否し、DB の再初期化や一般利用者の昇格は行わない。
既存・直前 5 世代の password は再利用できない。復旧した管理者の全セッションが失効し、次回ログインで仮パスワードの変更を求められます。
秘密値を表示せず、OS actor・理由・対象を監査へ保存する。使用後の password file は運用規則に従って管理する。


「alred 情報」の API リファレンスでは、稼働中サーバーの OpenAPI を検索し JSON／YAML で取得できます。ダウンロードはサーバーの応答をそのまま保存し、大きな整数の上限値も保持します。
参照に外部ネットワークは不要です。操作を実行する画面ではなく、Cookie 認証・CSRF・revision 条件を確認するための画面です。
監査の期限整理は最大 1,000 件ずつ行い、残件があれば短い間隔で継続します。

<!-- end-public-manual -->
