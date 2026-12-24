# Project の作成・機器台帳・Fabric 公開

CLI と WebUI は同じ Project service、台帳、公開 revision を使用する。
この機能は保存済みの台帳を扱い、機器には接続しない。現在の新規機能は POSIX の local filesystem を対象とする。
通常の既存 CLI の利用条件は変更しない。

## CLI で空の Project を作る

配置先の親 directory から実行する。既存 file がある場所の adopt は未対応で、上書きせず拒否する。

```bash
mkdir -p projects
alred project init --directory ./projects/lab-a --name '検証環境' --environment lab
cd projects/lab-a
alred project inspect --project-dir .
```

`project.yaml`、`.alred/project.sqlite3`、空の管理 directory、README、`.gitignore`、説明用 `examples/` を生成する。
examples は台帳として自動採用しない。機器 credential、`.env`、Git repository は生成しない。
Project ID は名前と別に保持し、基盤・Fabric の directory ID も表示名とは分ける。

## 入力を確認して公開する

初期 sample を試す場合は、次で構成案のみ作成できる。sample の対象は合成 IP の 1 台であり、実機には使用しない。

```bash
alred project plan --project-dir . \
  --hosts examples/hosts.example.txt --input-format hosts-txt --inventory-mode replace \
  --roles examples/roles.example.yaml --sites examples/sites.example.yaml \
  --fabrics examples/fabrics.example.yaml
```

実際の台帳・定義は、用意した file の path へ置き換える。`hosts.txt` は次の 2 列形式とする。

```text
192.0.2.10 x1net-abc-svleaf01 # nxos
192.0.2.11 x1net-abc-svspine01 # nxos
```

`hosts-yaml` は `all.hosts` 形式。重複 hostname／IP、重複 YAML key、alias、未対応属性、認証情報は拒否する。
各入力は UTF-8 で最大 2 MiB。最大 10,000 台、7,500 台以上で注意する。想定規模 1,000 台の合成取込を試験しており、
全操作の 10,000 台性能を保証する値ではない。

- `merge`: 指定機器を追加／更新し、未指定機器・属性を維持する。metadata は key 単位で更新する。TXT で OS comment を省略した既存機器も既存 OS を維持する。
- `replace`: Project 全体を置換する。入力にない機器は台帳から除外する。Fabric の部分 hosts を全 Project の置換へ指定しない。
- 初回の定義省略は cwd の `roles.yaml`／`sites.yaml`／`fabrics.yaml` を優先し、なければ roles は組込み、その他は空。
- 更新時の定義省略は公開済みの定義を維持する。変更する定義は明示 option で指定する。

入力から確認して公開するには次を使う。差分表示後の `y` が必要で、EOF・その他の回答では公開しない。

```bash
alred project publish --project-dir . \
  --hosts examples/hosts.example.txt --input-format hosts-txt --inventory-mode replace \
  --sites examples/sites.example.yaml --fabrics examples/fabrics.example.yaml
```

自動化では `--yes` で、新しく計画した内容の公開を明示できる。入力検査・競合検査は省略しない。
保存した案をそのまま公開／再開する場合は、出力された ID を明示する。

```bash
alred project publish --project-dir . --plan-id <表示された-plan-id>
alred project inspect --project-dir .
```

`--plan-id` と入力 option は併用できない。同じ入力 option で再実行する場合は新しい案を作る。
成功済み plan ID の再公開は同じ revision を返す。未知・改変・別 Project の plan は拒否する。

## 分類定義と生成物

role／site は既存の `role_detection`／`site_detection` を使用する。
基盤と Fabric 種別は `fabrics.yaml` に定義し、名前付き `fabric_instances` の selector または固定 `members` で対象を決める。
matcher は `position_matches`（0 始まり）、`startswith`、`endswith`、`contains`。基盤・Fabric 種別の競合は拒否する。

```yaml
schema_version: 1
infrastructure_detection:
  x1:
    display_name: X1 基盤
    startswith: [x1]
fabric_detection:
  service:
    position_matches: [{pos: 10, value: sv}]
fabric_instances:
  x1-abc-service:
    display_name: ABC Service
    fabric_type: service
    selector:
      infrastructures: [x1]
      sites: [abc]
      fabric_types: [service]
```

固定対象では `selector` の代わりに `members: [host1, host2]` と `infrastructure: x1` を使用できる。
空集合・未知 host・複数 Fabric の重複所属を拒否する。Fabric 未所属の機器は警告し、Project 台帳に残す。
DCI の共有 BGW／RS 集合の生成は今回の範囲外で、Fabric 重複を DCI として自動解釈しない。

公開後の主な配置:

```text
project.yaml
.alred/project.sqlite3
.alred/project.lock
inventory/hosts.yaml
inventories/<revision>/hosts.yaml
inventories/<revision>/source.txt または source.yaml
inventories/<revision>/manifest.json
definitions/<revision>/{roles,sites,fabrics}.yaml
settings/{roles,sites,fabrics}.yaml
fabrics/<fabric-id>/hosts.yaml
fabrics/<fabric-id>/context.yaml
fabrics/<fabric-id>/revisions/<revision>/
fabrics/<fabric-id>/{operations,raw,output,logs,exports}/
collections/
```

Fabric の `hosts.yaml` は既存 CLI の入力に使える。既存 CLI の全コマンドに Project 設定探索はまだ導入していないため、
独自 role／site を使うコマンドには対応する `--roles ../../settings/roles.yaml`／`--sites ../../settings/sites.yaml` を明示する。
公開中の legacy CLI 操作は避け、publish 完了後に Fabric directory で実行する。

## WebUI での操作

1. システム管理者が「IAM と管理 → Project 管理」で新規空領域を作成、または既存 directory を登録する。
2. ヘッダーで Project を選択し、「機器台帳」を開く。以降の変更には Project オーナーが必要。
3. 空領域なら「Project の台帳領域を初期化」を実行する。既存 CLI Project は初期化済みとして表示する。
4. TXT を貼付け、または hosts TXT／YAML file を upload し、追加更新／全件置換を明示する。
5. roles／sites／fabrics の定義 file を選ぶ。簡易入力では「選択機器から Fabric 定義を作成」を選び、基盤 ID・Fabric ID・表示名と機器を指定する。
   複数 Fabric を追加できる。簡易入力は Service 種別・固定メンバーで、fabrics.yaml upload より優先する。詳細分類は定義 file を使う。
6. 「構成案を作成」で理由と自分の password を入力する。追加・変更・除外・分類変更、分類結果と根拠、Fabric ごとの対象を確認する。
7. 「この構成案を公開」で再認証して公開する。IAM の基盤／Fabric scope を同期し、同名の既存 scope があれば既存ロールを維持する。
8. 「機器一覧」または台帳一覧で結果を確認する。ヘッダーの基盤／Fabric と IAM 権限で絞り込まれ、検索・50 件ごとの表示ができる。

「同等の CLI」は Web で保存した plan ID の公開 command を表示し、`cd` も含む。
「表示ソースデータ」は公開済み不変台帳を示す。Project オーナーだけに server path を表示する。
CLI で作った Project を登録する場合は名前・環境を metadata と揃える。初期化後に登録した場合は Project ID を引き継ぐ。
CLI 公開で追加した Fabric は「IAM 管理範囲を同期」で確認してから下位ユーザーへ表示する。
システム管理者であっても、Project オーナーを持たなければ台帳の全体変更はできない。

## 機器台帳の登録間違いを訂正する

同じ機器の入力間違いは「IAM と管理」→「機器台帳」で訂正できます。Project オーナーと台帳変更権限が必要です。「機器一覧」は閲覧用です。

1. 対象の Project と公開済みの行を確認して「編集」を押します。ホスト名、管理 IP、接続方式のうち訂正する項目を変更します。
2. 「機器 ID」が未確定の場合は理由を確認します。所属の誤りは通常の台帳取込で Fabric 定義を修正します。所属が正しく、新規の機器として登録する場合は「新しい機器 ID」に Project 内で未使用の値を入力します。英数字で始まる英数字、`.`、`_`、`-` の 253 文字以内で、連続する `.` と末尾の `.` は使えません。既存の履歴との対応が不明なら公開を保留してください。
3. 同じ機器の訂正であることを確認し、変更理由と自分の現在のパスワードを入力して「再認証して実行」を押します。この段階では台帳は切り替わりません。
4. 「機器の訂正内容」で変更前後と公開後の ID、分類、所属、他の行に意図しない変更がないことを確認し、「この構成案を公開」で再認証します。確定済みの ID は改名後も維持されます。機器交換には使わないでください。
5. 公開後に SSH 接続先、ホスト鍵と関連定義を確認してください。過去の収集結果は書き換わりません。訂正した機器と収集結果の登録が保留された機器を再収集し、必要な構成図を再生成します。

公開途中、参照コピーに変更がある場合、Containerlab 専用台帳では行編集は使えません。所属変更や旧名を参照する Device Group の変更、個別の接続属性の変更は通常の台帳取込で関連定義も確認します。機器 ID 対応表がない旧版の台帳は先に通常の構成案を作成し、確認して公開してください。

## Web 登録後に CLI で初期化した場合

Web 登録は管理範囲の ID を作成する。一方、CLI の `project init` は Web DB を参照せず独立した Project ID を作成する。
先に空領域を Web 登録し、後から CLI 初期化した場合は次の手順で同じ Project として関連付ける。

1. Project オーナーで「IAM と管理 → 機器台帳」を開く。
2. 登録先、名前・環境、Web 登録 ID、CLI Project ID、CLI 公開版を確認する。
3. 「CLI Project を関連付ける」を選ぶ。名前・環境に差がある場合は比較表で Web 登録値と CLI 側の値を確認し、同じ Project であることを確認して「Web 登録を CLI の名前・環境に合わせる」にチェックする。訂正にはシステム管理者かつ Project オーナーの権限が必要。
4. 理由と自分の現在のパスワードを入力して実行する。
5. hosts の取込を続ける。CLI で既に公開済みの Fabric があれば「IAM 管理範囲を同期」を実行する。

既存の IAM 権限と CLI 側の ID・台帳・成果物を保持する。Project の削除・再作成や `project.yaml`／SQLite の手編集は不要。
確認前の台帳は非表示とし、関連付け後は既存の Project 権限で閲覧できる。
名前・環境の不一致は比較表示し、明示確認がなければ拒否する。訂正を選ぶと Web 登録の名前・環境だけを CLI に合わせる。CLI の metadata や既存 IAM grant は変更しない。
別登録との重複、公開途中、関連付け済み Project の ID 変更は拒否する。
確認後の変更では状態を更新して再確認する。監査保存に失敗した場合は関連付けも保存せず、状態確認後に再実行できる。
旧版で ID 不一致になった場合は、更新後に同じ起動場所・option で WebUI を再起動してから、この手順を実施する。

## 変更検知・障害・復旧

参照コピーの手編集は一覧に警告し、表示には公開済みの不変台帳を使う。自動取込・強制上書きはしない。
明示再取込で生成結果が編集内容と一致する場合は採用できる。確認後の再編集は拒否する。
不変台帳の改変は破損として扱い、backup 等から復旧する。

`PROJECT_PENDING` では同じ plan ID の公開を再開する。参照コピーの再生成中は機器一覧を空にして利用保留を示す。
`PROJECT_FILE_CONFLICT` は手編集・衝突を確認し、再 plan、または確認した旧コピーへ戻して同じ plan を再開する。
他の操作による `PROJECT_LOCKED` は、処理終了後に再実行する。OS lock は process 終了時に解放されるため、lock file を削除しない。

Web と Project の DB は別 transaction。Project 公開済み・Web の最終監査／IAM 同期失敗の場合は、一覧と CLI inspect を確認し、
同じ plan の公開再開または IAM 同期で復旧する。新しい権限付与を部分成功扱いで公開しない。
空きは最低 1 GiB または 2%、inode は 1% を保護し、見積り・各書込前に検査する。容量回復だけで自動再実行しない。
共通容量設定画面・予約調停、Project archive／復元、機器実行 job との協調は後続機能である。

## 公開済み機器台帳を取得する

Web はヘッダーで Project／基盤／機器範囲を選び、「データ管理 → ダウンロード」を開きます。
機器一覧の「機器台帳をダウンロード」からも同じ範囲を引き継げます。

1. 「取得形式」で ZIP／hosts.txt／hosts.yaml／hosts.tf を選びます。既定は ZIP です。
2. 「取得内容を作成」で機器一覧・台数・公開版・容量を確認します。
3. Terraform 対象外の機器がある場合は、その名前と理由を確認します。
4. ダウンロードボタンで取得します。作成後に台帳・権限が変わった場合は再作成が必要です。

参照者も自分の閲覧範囲だけを取得できます。全範囲を選んでも他の基盤・Fabric の無権限データは含みません。
DCI の取得はまだ未対応です。手編集した参照コピーは使わず、警告とともに公開済み不変台帳を使います。
この ZIP は hosts 3 形式と `manifest.json`／`README.txt` を含みます。保存済みの Config や収集ログをまとめて取得する場合は、[機器一覧から一括ダウンロード](./WEBUI_GUIDE.md#config-と収集ログをダウンロードする)を使います。
TXT／YAML は接続先と承認済み分類情報の派生データで、任意 metadata や認証情報は含みません。
Terraform のユーザー名・パスワードは実行側で変数に指定します。Terraform の実行は行いません。

CLI でも同じ生成処理を使います。Project の directory で実行する例:

```bash
alred project export --project-dir . --format zip --output hosts.zip
alred project export --project-dir . --infrastructure x1 --format yaml --output x1-hosts.yaml
alred project export --project-dir . --fabric x1-abc-service --format tf --output x1-abc-service-hosts.tf
```

`x1`／`x1-abc-service` は公開済み定義の ID に置き換えてください。
`--target-hosts HOST ...` は選択範囲内の完全一致指定、`--expected-revision ID` は確認した公開版への固定です。
出力先が存在する場合は上書きせず停止します。別のファイル名を指定してください。
出力先の空き容量が書込後に 1 GiB または 2% 以下となる場合、または inode 1% 以下の場合は停止します。
Web はディスクに ZIP を作らずメモリーで生成し、生成物の合計は 32 MiB までです。
Project オーナーには「同等の CLI」と「表示ソースデータ」も表示します。

## CLI で編集した hosts.yaml を取り込む

公開済み Project の `inventory/hosts.yaml` または `fabrics/<Fabric ID>/hosts.yaml` を編集した場合、
Web の表示は公開済み台帳のままです。Project オーナーには「概要」に変更通知が表示されます。
「ローカル変更の差分を確認」または「IAM と管理 → 機器台帳」から次の順に操作します。

1. 「ローカル変更を再確認」で変更されたファイルを取得し、「差分を確認」を選びます。
2. 追加機器の管理 IP・分類先、既存機器の属性の前後差分、所属変更を確認します。省略した機器は削除せず維持します。
3. 取込理由と自分の現在のパスワードを入力し、「再認証して取込案を作成」を選びます。
4. 「公開前の構成案」を確認して「この構成案を公開」を選び、理由とパスワードを再入力します。

確認後にファイルや公開版が変わった場合は停止します。再確認して新しい取込案を作ってください。
新規機器も変更ファイルから直接取り込めます。再アップロードは不要です。
追加機器は公開済みの分類定義で判定します。基盤・Fabric が未分類、または編集元の Fabric と分類先が
一致しない場合は、候補を表示して取込を保留します。固定 members の Fabric 側で追加する場合は、
その Fabric の members にも新規機器を追加する案を表示し、確認後に台帳と一緒に公開します。
Project 全体のファイルでは固定 members の所属先を推測しないため、Fabric 側のファイルまたは通常の台帳・定義取込を使用します。
既存機器の所属変更・削除も通常の台帳取込で別途確認します。
コメント・整形だけの変更も表示します。公開すると参照コピーは標準書式へ正規化され、入力原本は
`inventories/<revision>/source.yaml` に残ります。不変台帳の `inventories/` 配下は直接編集しないでください。
他の参照ファイルにも未反映変更がある場合は、この入口では取込案を作成できません。
変更内容を別途保存し、通常の取込に必要な入力へ整理してから再確認してください。

CLI では同じ Project directory で次を実行します。`CONFIRMATION` は changes の出力の `confirmation`、
`PLAN_ID` は plan の出力の `id` に置き換えます。画面の「同等の CLI」では実際の値を表示します。

```bash
alred project changes --project-dir .
alred project changes --project-dir . --source fabric:x1-abc-service
alred project plan --project-dir . --from-reference fabric:x1-abc-service --confirmation CONFIRMATION
alred project publish --project-dir . --plan-id PLAN_ID
```

Project 全体の参照台帳を対象にする場合は `fabric:x1-abc-service` を `project` に置き換えます。
変更確認は読み取りのみで、plan もまだ公開しません。機器への接続は発生しません。
`--from-reference`／`--confirmation` は、通常の `--hosts`／`--input-format`／`--inventory-mode`／定義 option と併用しません。
公開途中で停止した場合は `project inspect --project-dir .` で `pending` を確認し、同じ plan ID で publish を再開します。

## Containerlab で使う Project

通常の機器台帳がある Project はそのまま利用し、検証環境用には空の Lab Project を作成してください。
[WebUI と CLI で Lab を作る](../containerlab/10_WEBUI_AND_CLI_WORKFLOW.md)では、生成した台帳の公開と、起動した機器を操作先として公開する手順を説明しています。

<!-- end-public-manual -->
