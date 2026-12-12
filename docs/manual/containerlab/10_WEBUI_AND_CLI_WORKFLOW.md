# Evidence Package から Containerlab 環境を作る

収集済みの `digital-twin` Evidence Package を使い、商用機器に接続せずに検証用の設定と結線を生成します。
まだ Package がない場合は [収集結果をパッケージ化する](02_EXISTING_NETWORK_TO_LAB.md)手順を参照してください。
機器も Package も使わずに試す場合は [6 台のオフライン例](examples/single-site-fabric/README.md)を使用できます。

## 1. 操作方法を選ぶ

| 目的 | 開始位置 | 生成結果の管理 |
|---|---|---|
| WebUI で機器と差分を見ながら進める | [WebUI の操作手順](#webui-の操作手順) | Project の計画 ID と生成世代で管理 |
| 実行サーバー上で CLI だけで試す | [2 節の作業場所](#2-入力と作業場所)から 7 節まで | 作業ディレクトリに出力。Project 登録は不要 |
| CLI で Project を管理する | [3 節でインポート](#3-検証インポート)してから [9 節で Project を作成](#9-project-作成固定生成台帳公開localdirect) | WebUI と共通の Project 形式。WebUI への登録と権限設定は別途必要 |

**台帳を公開しても Lab は起動しません。** Project を使用する場合は、生成世代を確認して台帳を公開し、実行サーバーへ転送します。
起動は実行サーバーの端末で行います。起動後、稼働先を照合して公開すると、その Project から機器操作を開始できます。

### WebUI の操作手順

1. **空の Project を準備する。** 「IAM と管理」→「Project 管理」で環境が `lab` の Project を用意し、ヘッダーで選択します。Project 全体のオーナーが「Containerlab」→「入力・生成」を開き、初期化欄が出た場合は「Containerlab Project として初期化」を実行します。通常の台帳を持つ Project は変換できません。
2. **Package を確認する。** 「Evidence Package をアップロード・インポート」からファイルを選び、「アップロード」後に受領内容を確認し「検証してインポート」を実行します。成功後に「入力・生成」に戻り、「import 済み Evidence Package」で対象のジョブを選びます。取込済みの場合はここから開始できます。「Package の機器を確認」で Package ID・台数・機器名を照合します。機密原文を含む場合は、取込時と生成時にそれぞれ内容と利用権限を確認してください。
3. **生成条件を指定する。** Lab ID、管理 IPv4 subnet、NX-OS Image、Kubernetes / kind Image を確認します。簡易入力では Lab 基盤 ID と Lab Fabric ID を指定します。「利用可能な変換テンプレートを取得」→「テンプレートを下書きへ適用」で設定をコピーできます。テンプレートがない場合は簡易入力または変換 YAML を使います。YAML を指定すると管理 subnet もその値を使います。Image は別に指定します。複数の Fabric がある場合は「複数 Fabric・詳細定義」で全機器の所属を指定してください。
4. **計画を確認する。** 「Lab の生成計画を作成」を押し、「生成結果・変更差分」で計画 ID、生成世代、機器名と管理 IP、Config や結線の変更を確認します。「topology・startup Config 一式を取得（tar.gz）」で生成物を確認できます。取得だけで台帳や実行先は変わりません。
5. **台帳を公開する。** 自分の「現在のパスワード」と「変更理由」を入力し、「確認した Lab 台帳を公開」を押します。既存 Lab を更新する場合は、公開前に [稼働中の構成への影響](#10-更新-package-の比較と台帳公開)を確認してください。
6. **転送する。** [実行サーバーへ転送・配置](#11-生成世代の転送と完了照合)で登録先を選びます。管理者は「alred 設定」→「Containerlab 実行サーバー」で、登録先と Project の利用許可を確認できます。
7. **手動で起動する。** [起動前確認](#転送済み-lab-の手動起動前確認)で環境・Image・競合を確認してから、転送結果に表示された外部 CLI を実行サーバーの端末で実行します。Image が不足する場合は [Image の導入前確認](#登録済み-image-の導入前確認)を参照してください。
8. **稼働先を公開する。** [12 節](#12-localssh-稼働先の明示公開と通常の機器操作)で転送した世代と実際に起動した機器を照合します。稼働先が一致しても、機器の認証や Config の一致は別途確認します。

### サーバーやクラスタを追加する場合

台帳公開後に「Containerlab」→「サーバー・クラスタ」を開きます。公開した世代の結線を基に、Leaf のポートと VLAN 候補を確認してください。
CSV の検証と下書きの保存だけでは台帳に反映されません。「新しい追加世代を生成」で差分を確認し、「この生成世代を台帳へ公開」を選びます。
**既存の追加定義を全置換すると、CSV から省いたサーバーやクラスタは新世代に含まれません。**
転送前に生成世代を確認してください。kind 内部のノードは稼働先照合や機器操作の対象外です。

### CLI で同じ工程を確認する

| 工程 | 主なコマンド |
|---|---|
| Package の検証と取込 | `evidence-package verify`、`evidence-package import` |
| Project の初期化と変更確認 | `project init`、`project plan`、`project diff` |
| 台帳公開と確認 | `project publish --plan-id`、`project inspect` |
| 転送・起動前確認 | `clab-server transfer --prepare-execution`、同じ転送 ID で `--inspect-start` |
| 手動起動と照合 | 外部の `containerlab deploy`、`containerlab inspect`、alred の `clab-server transfer --inspect-runtime` |
| 稼働先の公開 | `clab-server transfer --bind-runtime` |

## 2. 入力と作業場所

例の作業場所は `/srv/alred-lab-work/service1` とする。実行する OS ユーザーに必要な権限がある場所を使用する。
Containerlab／Docker／必要 Image／alred を準備した実行サーバーにログインし、次を実施する。

```bash
mkdir -p /srv/alred-lab-work/service1
cd /srv/alred-lab-work/service1 || exit 1
```

承認された搬送方法で、次の入力をこの directory に置く。

```text
input/digital-twin.tar.gz
input/digital-twin.sha256
lab-transform-parameters.yaml
clab_lab_profile.yaml
```

archive と対応 checksum は固定した同じ Package のものを使用する。
ここで作る directory は CLI 作業場所であり、WebUI の Project 登録ではない。
以下は sanitized の `digital-twin` を前提とする。原文を含む場合は専用権限・確認と
`--acknowledge-sensitive-config` が必要であり、暗黙に原文を選ばない。

変換設定は既存の `LabTransformParameters` を使用する。lab テンプレートの Image／起動設定は
別の `clab_lab_profile.yaml` へ保存し、以下の option で併用する。
後者には `mgmt.ipv4-subnet` と `topology.kinds.cisco_n9kv.image` を設定し、変換設定の subnet と一致させる。
Image の repository:TAG、利用可能な platform、必要な lab credential 参照は実環境の値を使用する。

## 3. 検証・インポート

```bash
alred evidence-package verify \
  --bundle input/digital-twin.tar.gz \
  --checksum-file input/digital-twin.sha256

alred evidence-package import \
  --bundle input/digital-twin.tar.gz \
  --checksum-file input/digital-twin.sha256 \
  --output-dir imported-evidence
```

失敗したら以降へ進まない。表示された Package ID／import directory、profile、開示区分、必要な Config を確認する。
商用機器へ再収集する処理ではない。インポート先の `latest` を盲目的に選択して別世代を混ぜない。

## 4. 変換・生成

3 節と同じ archive を指定する例です。
`clab-set-cmds` が verify／import を行ってから offline pipeline を実行するため、前段の import と一部処理が重複する。

```bash
alred clab-set-cmds \
  --evidence-package input/digital-twin.tar.gz \
  --checksum-file input/digital-twin.sha256 \
  --evidence-import-dir imported-evidence \
  --lab-parameters lab-transform-parameters.yaml \
  --clab-lab-profile clab_lab_profile.yaml
```

取込済み directory を固定する場合は、上記の archive 関連 option を外し、
`--evidence-import` に 3 節で確認した directory を指定する。直接機器収集用の `--output`／`--hosts` を
この入力方式へ不用意に追加しない。Package 内の台帳・定義を使用する。

主な出力は `hosts.lab.yaml`、`raw/labconfig/`、`raw/lab-transform-manifest.yaml`、`output/topology.clab.yaml` である。
Pipeline Manifest の成功状態・hash、変換差分、risk、lab 管理 IP と実行先 Image を確認してから起動する。

起動時 Config を選ぶ場合、現行 CLI の topology は `output/` にあるため、node の指定例は
`startup-config: ../raw/labconfig/<hostname>_run.txt` となる。実際の生成 file 名と照合する。
既定の起動後投入では N9Kv の実効 `startup-config` が存在しないことを確認する。
既存の設定をマージする場合、profile で項目を省略しても起動時の設定が残る場合があります。最終 topology を確認する。

## 5. 起動と runtime 確認

以下は実行サーバーで Lab を起動する外部コマンドです。既存 Lab との名前・管理ネットワーク・IP・ポートの競合がないことを先に確認してください。

```bash
containerlab deploy -t output/topology.clab.yaml
containerlab inspect -t output/topology.clab.yaml
```

起動した lab の名前、node、管理 endpoint が生成物と一致することを確認する。

## 6. N9Kv の初期 Config 投入

起動後投入を選択した場合の例。`admin` は bootstrap ユーザーの例で、使用 Image と lab の実際の認証に合わせる。

```bash
alred clab-apply-config \
  --topology output/topology.clab.yaml \
  --hosts hosts.lab.yaml \
  --lab-transform-manifest raw/lab-transform-manifest.yaml \
  --username admin \
  --ask-pass \
  --workers 1 \
  --fail-fast
```

必要な lab user の password 参照などは、既存 credential 解決方式で準備する。
投入対象・WARN を確認し、再接続と検証の結果を確認する。保存は既定では行わず、必要時だけ `--write-memory` を指定する。
起動時読み込みを選択した場合、上記を自動で続けず、まず runtime と期待 Config の反映状態を確認する。

## 7. 独立した Config 確認

```bash
alred check-clab-startup-config \
  --hosts hosts.lab.yaml \
  --startup-dir raw/labconfig \
  --username admin \
  --ask-pass \
  --workers 1
```

起動時読み込み・初期投入でユーザー名や認証情報を変更した場合は、接続できる lab 用の認証へ変更する。
接続できたことと期待 Config の一致は別であり、差分・失敗・未確認を個別に確認する。

## 8. 単独実行の結果を確認する

[生成物の一覧](07_OUTPUT_GUIDE.md)で変換結果と実際の出力先を確認します。生成された Config、起動済みの機器、機器から読み取った設定はそれぞれ別の確認対象です。
認証や設定の反映に失敗した場合は、再投入の前に [初期投入の確認手順](05_NXOS_BOOT_AND_CONFIG_PUSH.md)と [トラブルシューティング](09_TROUBLESHOOTING.md)を確認してください。
単独で実行する場合はここで終了です。

## 9. Project 作成・固定生成・台帳公開（local／direct）

新規 Project を作成する CLI 例です。既存 Project は [10 節](#10-更新-package-の比較と台帳公開)に進みます。
WebUI と共用する場合のローカルは WebUI のバックエンドが動くホストです。
以下のパスと Lab ID は例です。`--evidence-import` には 3 節で検証した取込先を指定してください。
変換 YAML、起動 profile、全機器をそれぞれ 1 つの Fabric に割り当てる `fabrics.yaml` を用意します。
原文 Config を含む場合は `--acknowledge-sensitive-config` も必要です。

```bash
cd /srv/alred-demo/projects || exit 1
alred project init --directory ./p-demo-lab-service1 \
  --name 'Service 検証 lab' --environment lab --backend containerlab || exit 1
cd ./p-demo-lab-service1 || exit 1
alred project plan --project-dir . --lab-id quick-start-sample \
  --evidence-import /srv/alred-demo/imported-evidence/digital-twin \
  --lab-parameters /srv/alred-demo/review-inputs/lab/lab-transform-parameters.yaml \
  --clab-lab-profile /srv/alred-demo/review-inputs/lab/clab_lab_profile.yaml \
  --fabrics /srv/alred-demo/review-inputs/lab/fabrics.yaml \
  --containerlab-server local --ssh-bastion-route direct || exit 1
read -r -p "確認する plan ID: " ALRED_LAB_PLAN_ID || exit 1
alred project diff --project-dir . --plan-id "$ALRED_LAB_PLAN_ID"
```

差分と対象を確認してから、同じ端末で次を実行します。

```bash
alred project publish --project-dir . --plan-id "$ALRED_LAB_PLAN_ID" || exit 1
alred project inspect --project-dir .
```

生成世代は `labs/<lab-id>/generations/<generation-id>/generated/` に保存されます。
計画の生成と台帳公開では実行先に `local`、機器経路に `direct` を指定します。転送時に登録済みの local または SSH サーバーを選択できます。
WebUI でも利用する場合は、管理者が Project の登録とアクセス範囲を確認してください。

新規作成後は [11 節の転送](#11-生成世代の転送と完了照合)へ進みます。Project で生成した場合は、5～7 節の単独実行用パスを流用せず、転送した実行用フォルダーと対応する台帳を使用してください。

## 10. 更新 Package の比較と台帳公開

既存 Project の更新では `init` を繰り返さず、同じ `plan` を使います。
以下は 9 節で作成済みの Project を更新する例です。
更新 source は同じ対象範囲で必須成果物が揃っていることを前提とします。
更新する Lab ID・取込済み入力・変換設定・profile・Fabric 定義・local／direct を明示します。

```bash
cd /srv/alred-demo/projects/p-demo-lab-service1 || exit 1
alred project plan --project-dir . \
  --lab-id quick-start-sample \
  --evidence-import /srv/alred-demo/imported-evidence/digital-twin-v2 \
  --lab-parameters /srv/alred-demo/review-inputs/lab/lab-transform-parameters.yaml \
  --clab-lab-profile /srv/alred-demo/review-inputs/lab/clab_lab_profile.yaml \
  --fabrics /srv/alred-demo/review-inputs/lab/fabrics.yaml \
  --containerlab-server local --ssh-bastion-route direct || exit 1
read -r -p "表示された更新 plan ID: " ALRED_LAB_UPDATE_PLAN_ID || exit 1
alred project diff --project-dir . --plan-id "$ALRED_LAB_UPDATE_PLAN_ID"
```

商用 source の差分、変換後 lab Config／結線、Image・管理 IP・台帳、稼働世代からの累積変更を確認します。
Config の行差分は投入用 command ではありません。未収集の lab 内の手動変更は「未確認」です。
公開を決めたら同じ plan ID で実施します。

```bash
alred project publish --project-dir . --plan-id "$ALRED_LAB_UPDATE_PLAN_ID" || exit 1
alred project inspect --project-dir .
```

CLI／Web ともに公開だけでは稼働中の Containerlab を更新しません。
新しい公開版と現在の稼働版を別表示し、初期 binding は公開版と稼働版の一致を必要とし、不一致なら機器操作を停止します。旧 binding の自動置換は行いません。
機器の不足や想定外の削除があれば公開せず、Package の対象範囲と前回の生成世代を確認してください。稼働中の Lab を再作成する前に、手動で加えた変更を退避し、停止の影響を確認します。

## 11. 生成世代の転送と完了照合

Web では生成結果の「実行サーバーへ転送・配置」から登録先を選びます。SSH サーバーでは同じ画面で
server 用途の経路と今回の認証を指定します。「実行用フォルダーも準備する」を選ぶと、
固定した生成物とは別に起動用のコピーを用意できます。手動起動と稼働先の照合まで進める場合はこの項目を選択してください。転送先と生成世代の確認欄にチェックを入れ、「生成物を転送・配置」を押してください。
完了後は転送 ID と実行用フォルダーを控え、[起動前確認](#転送済み-lab-の手動起動前確認)に進みます。起動用の外部 CLI はこの時点では未実行です。

CLI は固定した Project・生成世代・登録 revision を使います。以下の値は手元の表示値に置き換えてください。

```bash
read -r -p 'Lab Project directory: ' ALRED_LAB_PROJECT
read -r -p '登録 store の絶対 path: ' ALRED_LAB_STORE
read -r -p 'server ID: ' ALRED_LAB_SERVER
read -r -p 'server revision: ' ALRED_LAB_SERVER_REVISION
read -r -p 'Lab ID: ' ALRED_LAB_ID
read -r -p 'generation ID: ' ALRED_LAB_GENERATION
alred clab-server transfer --directory "$ALRED_LAB_PROJECT" --store "$ALRED_LAB_STORE" \
  --server-id "$ALRED_LAB_SERVER" --server-revision "$ALRED_LAB_SERVER_REVISION" \
  --lab-id "$ALRED_LAB_ID" --generation-id "$ALRED_LAB_GENERATION" --prepare-execution
```

外部サーバーの場合は、上の command に `--ssh-bastion-profiles FILE --ssh-bastion-route ROUTE`
と `--bastion-auth runtime-password --bastion-username USER --ask-bastion-pass` を追加します。保存鍵も共通 SSH option を利用できます。
登録 root は実行ユーザー専用の既存 directory が必要です。ホスト鍵・Project・server 用途・実行元許可を確認し、
CLI 用に許可されない Web 専用経路をコピー用 command に読み替えることはしません。

転送の完了直後に通信が切れた場合は、Web の停止済み job から「転送の完了記録を照合（再送しない）」を
選び、元と同じ設定・今回の SSH 認証で確認します。CLI は同じ条件と元の `--transfer-id` に
`--reconcile-completed` を追加します。成功記録・全ファイル・所有 lock が一致する場合だけ残留 lock を解除します。
別転送・変更済み file・完了記録のない試行は拒否します。未完了転送は「残留転送を確認」から管理者が再認証・送信停止確認・理由を入力して明示解錠できます。残留データを保持し、送信プロセスの停止自体は代行しません。
自動で再送したり、稼働中の Lab を置換したりする操作ではありません。

### 転送済み Lab の手動起動前確認

転送結果で「起動前の環境・Image を確認（起動しない）」を選択し、元の実行サーバー・生成世代・実行コピーを確認します。SSH の場合は同じ経路の認証を再入力します。確認欄にチェックを入れ「起動前確認を実行」を押します。結果には新規環境確認、各 node の Image reference／完全 ID／platform と、対象 Lab の既存 container を表示します。既存 container がある場合は再 deploy 前に停止・更新範囲を調査してください。現在の container と今回の起動候補の完全 Image ID が異なる場合は、ホスト別の比較表を表示します。

CLI は 11 節の値と転送 ID を使い、`--inspect-start` を追加します。以下はローカルの例です。SSH では転送時と同じ経路と認証のオプションも指定してください。

```bash
read -r -p '元の transfer ID: ' ALRED_LAB_TRANSFER_ID
alred clab-server transfer --directory "$ALRED_LAB_PROJECT" --store "$ALRED_LAB_STORE" \
  --server-id "$ALRED_LAB_SERVER" --server-revision "$ALRED_LAB_SERVER_REVISION" \
  --lab-id "$ALRED_LAB_ID" --generation-id "$ALRED_LAB_GENERATION" \
  --transfer-id "$ALRED_LAB_TRANSFER_ID" --prepare-execution --inspect-start
```

確認は読み取り専用です。起動、Image の導入や pull、稼働先の公開は行いません。kind の起動前 Image 固定には対応しておらず、該当する場合はここで停止します。CSV・生成・転送は利用できます。

環境・Image・管理ネットワーク・他の Lab との競合に問題がなければ、転送結果の「実行サーバー上で使用する外部 CLI（未実行）」を確認し、対象の実行サーバー上で起動します。
起動後は [稼働先の照合と公開](#12-localssh-稼働先の明示公開と通常の機器操作)に進み、同じ転送 ID を指定してください。

## 12. local／SSH 稼働先の明示公開と通常の機器操作

台帳公開・実行コピーの転送だけでは機器操作先を採用しません。外部端末で起動後、
同じ生成世代・実行 instance の稼働状態を照合します。Web では転送結果の「稼働状態を確認（起動しない）」から対象の世代と実行コピーを確認し、「稼働状態の照会を実行」を押します。

機器名・管理 IP・Container と生成世代を確認してチェックを入れ、「確認した稼働先を公開」を選びます。
CLI は 11 節で指定した値と元の transfer ID を使います。以下はローカルの場合です。SSH では本節後半の例を使用します。

```bash
read -r -p '元の transfer ID: ' ALRED_LAB_TRANSFER_ID
read -r -p 'workspace ID（省略時 main）: ' ALRED_LAB_WORKSPACE
read -r -p 'instance ID（省略時 default）: ' ALRED_LAB_INSTANCE
alred clab-server transfer --directory "$ALRED_LAB_PROJECT" --store "$ALRED_LAB_STORE" \
  --server-id "$ALRED_LAB_SERVER" --server-revision "$ALRED_LAB_SERVER_REVISION" \
  --lab-id "$ALRED_LAB_ID" --generation-id "$ALRED_LAB_GENERATION" \
  --workspace-id "${ALRED_LAB_WORKSPACE:-main}" --instance-id "${ALRED_LAB_INSTANCE:-default}" \
  --transfer-id "$ALRED_LAB_TRANSFER_ID" --prepare-execution --inspect-runtime
```

表示された機器・IP・実行先がすべて一致した場合だけ、同じ端末で公開します。

```bash
read -r -p '照合結果の identity_sha256: ' ALRED_LAB_RUNTIME_SHA256
alred clab-server transfer --directory "$ALRED_LAB_PROJECT" --store "$ALRED_LAB_STORE" \
  --server-id "$ALRED_LAB_SERVER" --server-revision "$ALRED_LAB_SERVER_REVISION" \
  --lab-id "$ALRED_LAB_ID" --generation-id "$ALRED_LAB_GENERATION" \
  --workspace-id "${ALRED_LAB_WORKSPACE:-main}" --instance-id "${ALRED_LAB_INSTANCE:-default}" \
  --transfer-id "$ALRED_LAB_TRANSFER_ID" --prepare-execution --bind-runtime \
  --runtime-identity-sha256 "$ALRED_LAB_RUNTIME_SHA256" --confirm-runtime-binding
```

確認 hash が再照会の identity と一致する場合だけ公開します。初期は local／direct と単一 hop SSH、NX-OS・SSH port 22 を対象とします。
SSH は上記の照会・公開の両コマンドに、11 節の転送で使った同じ `--ssh-bastion-profiles`、
`--ssh-bastion-route`、`--bastion-auth` と今回の認証入力 option を追加してください。
共通 profile には server／bastion の両用途と、対象 Project・実行元・全機器管理 IP の宛先許可が必要です。
Web の公開欄では元の経路・方式・username を表示し、password／passphrase を今回の操作用に再入力します。
通常の機器操作でも同じ踏み台経路を選び、機器の認証とは別に入力します。
`runtime_ready: false` は NX-OS への接続・正常性がまだ保証されないことを示します。
通常の収集・直接投入・保存では、既存の IAM・機器アクセスモード・ホスト鍵・今回の認証・変更予約を必要とします。
before／after は同じ binding を固定し、変更時は停止します。進捗・ZIP 作成のたびに Docker を照会しません。
CLI と Web の機器 lock は登録 store の親の `runtime-locks` を共用します。
Web の既定と異なる lock root を使う構成は、両者の設定を一致させてください。
既存 binding の置換、自動起動・再作成は未対応です。
復元時は active pointer を持ち越さず、再照合・明示公開を必要とします。

SSH の実行時 password を使う場合の照会・公開例です。11 節の固定値と元の transfer ID を使い、
SSH 定義・経路・username は元転送と同じものを入力してください。password はコマンドへ記載しません。

```bash
read -r -p '元の transfer ID: ' ALRED_LAB_TRANSFER_ID
read -r -p 'workspace ID（省略時 main）: ' ALRED_LAB_WORKSPACE
read -r -p 'instance ID（省略時 default）: ' ALRED_LAB_INSTANCE
read -r -p '元転送の SSH 定義 file（絶対 path）: ' ALRED_LAB_SSH_PROFILES
read -r -p '元転送の SSH route ID: ' ALRED_LAB_SSH_ROUTE
read -r -p '元転送の SSH username: ' ALRED_LAB_SSH_USERNAME
alred clab-server transfer --directory "$ALRED_LAB_PROJECT" --store "$ALRED_LAB_STORE" \
  --server-id "$ALRED_LAB_SERVER" --server-revision "$ALRED_LAB_SERVER_REVISION" \
  --lab-id "$ALRED_LAB_ID" --generation-id "$ALRED_LAB_GENERATION" \
  --workspace-id "${ALRED_LAB_WORKSPACE:-main}" --instance-id "${ALRED_LAB_INSTANCE:-default}" \
  --transfer-id "$ALRED_LAB_TRANSFER_ID" --prepare-execution --inspect-runtime \
  --ssh-bastion-profiles "$ALRED_LAB_SSH_PROFILES" --ssh-bastion-route "$ALRED_LAB_SSH_ROUTE" \
  --bastion-auth runtime-password --bastion-username "$ALRED_LAB_SSH_USERNAME" --ask-bastion-pass
```

SSH の場合も照合結果を確認してから、同じ端末で公開してください。

```bash
read -r -p '再照合結果の identity_sha256: ' ALRED_LAB_RUNTIME_SHA256
alred clab-server transfer --directory "$ALRED_LAB_PROJECT" --store "$ALRED_LAB_STORE" \
  --server-id "$ALRED_LAB_SERVER" --server-revision "$ALRED_LAB_SERVER_REVISION" \
  --lab-id "$ALRED_LAB_ID" --generation-id "$ALRED_LAB_GENERATION" \
  --workspace-id "${ALRED_LAB_WORKSPACE:-main}" --instance-id "${ALRED_LAB_INSTANCE:-default}" \
  --transfer-id "$ALRED_LAB_TRANSFER_ID" --prepare-execution --bind-runtime \
  --runtime-identity-sha256 "$ALRED_LAB_RUNTIME_SHA256" --confirm-runtime-binding \
  --ssh-bastion-profiles "$ALRED_LAB_SSH_PROFILES" --ssh-bastion-route "$ALRED_LAB_SSH_ROUTE" \
  --bastion-auth runtime-password --bastion-username "$ALRED_LAB_SSH_USERNAME" --ask-bastion-pass
```


## 登録済み Image の導入前確認

管理者は「alred 設定」→「Container image 管理」の「登録済み Image の導入前確認」で
Project・Image／TAG・実行サーバーを選択する。SSH の場合は、その直下で登録済み server 用途の
経路と今回だけの認証を入力する。管理者の再認証パスワードと理由を入力して確認を実行すると、
同じ画面に進捗、判定、固定 Image ID、取得日時、配置先／Docker root の容量と同等 CLI が表示される。
Image のアップロード・登録とは独立した操作であり、確認だけでは転送・load・起動を実施しない。

CLI でも同じ Project・server store・Image store／object を使う。登録一覧の revision と artifact ID
を確認したうえで、画面の同等 CLI をコピーして実行する。Web に login する必要はない。
既定の独立 CLI store と Web store は異なるため、共用時は画面に出る絶対 path の `--store` と
`--image-store` を指定する。Image の保管元 root は `--image-root` で指定する。

判定が「同じ Image が導入済み」であれば load は不要。同一 TAG の別 Image は上書きせず、
別 TAG の archive を登録する。容量・inode・Docker root・readonly を確認できなければ処理を保留する。
remote の `findmnt` 未導入・参照権限不足も未確認となる。自動インストールや sudo は行わない。
「導入前の条件を確認済み」はその取得時点の条件を意味し、起動可能性や導入の成功を保証しない。

必要な Image が未導入の場合に限り、次の導入手順を確認してください。

### 実行サーバーへ Image を明示導入する

導入前確認の READY／ALREADY_PRESENT 結果から、対象 daemon・TAG・Image ID・容量を確認し、
チェック、現在のパスワード、理由を入力して「確認した Image を導入」を押します。
確認は 5 分で失効し、実行直前の TAG・登録・容量が変わった場合は確認をやり直します。
ALREADY_PRESENT は load を送信せず内容を照合します。local／単一 hop SSH server に対応します。
SSH は元の確認と同じ経路のユーザー名・今回だけの認証を、導入・照会時にも再入力してください。

CLI は `clab-server image-load-preview` の JSON 全体を所有者限定 file（0600）へ保存し、
`clab-server image-load --directory <Project> --preview-file <JSON> --confirmation <plan.confirmation>
--attempt <32桁hex> --reason <理由> --acknowledge-image-load` を使用します。
保存先や store を明示した場合は導入前確認と同じ指定を使用してください。
私有 JSON の保存前に `umask 077` を設定できます。local の同等 CLI は実際の store・確認 file を明示します。
SSH の CLI は preview・導入・照会で同じ `--ssh-bastion-profiles`、`--ssh-bastion-route`、
`--bastion-username`、`--ask-bastion-pass` を使います。Web の SSH attempt は Web の origin に固定されるため、
その attempt を CLI で再実行するコマンドは表示しません。CLI で行う場合は CLI の新しい preview・別 attempt を作成してください。
既に実行した attempt のコマンドは導入を再送しません。

応答が不明な場合は新しい load を実行せず、停止した元 job の「導入済み Image を再照会（再送なし）」、
または `clab-server image-load-observe --directory <Project> --attempt <元の32桁hex>` で確認します。
標準以外の store／Image root／journal root／lock root は元と同じものを指定します。
Image の現在の一致と、load の exit code は別々に表示されます。
照会は lock／hold を解除しないため、実行・ロック管理で owner の停止と実 daemon の状態を確認して復旧します。
Image の導入は既存 container の再起動や Lab の deploy を行いません。

SSH では、登録した私有 runtime root に archive と不変の request／intent／reply／観測を保管します。
GNU coreutils の `sync`、`findmnt`、`stat`、Docker の固定 Unix socket にアクセスできることが必要です。
両側の送信前記録を永続化できない場合は load を送信しません。途中の archive や journal は自動で削除しません。
同じ daemon を別 store／server alias で扱う CLI と Web は、同じ `--lock-root` を使用してください。
別管理サーバーからの操作との分散排他は保証しません。SSH ユーザーの Docker 操作権限は運用側で設定します。

一つの archive を SFTP 保管後、検証済み fd を load の STDIN として送信します。転送帯域と保管容量を確保してください。
SSH／fsync／応答に問題が生じた attempt は再送せず、現在の Image 照会と明示的な lock 診断に進みます。
