# WebUI のバックアップ作成と隔離復元確認

## 更新前の確認

更新元で `alred --help` を実行し、`webui` コマンドの有無を確認してください。CLI のみの版から更新する場合は、台帳・設定・収集ログ・レポートを利用者の保存先から退避します。新しい WebUI を使い始める手順は[初回ログイン](./GETTING_STARTED.md#webui)を参照してください。

すでに WebUI を使用している場合は、次の順序で更新します。

1. 更新先の版の変更点と台帳の互換性を確認します。[リリースノート一覧](../../releases/README.md)
2. 稼働中のジョブと変更予約を確認し、管理データと対象の Project をバックアップします。更新前の版で隔離先に復元できることを確かめてください。
3. 同じ管理データを使う CLI・WebUI・worker を同じ版に更新します。台帳の形式が変わると、旧版では読み取れない場合があります。

## WebUI での作成

システム管理者は「alred 設定 → バックアップ」で対象と容量を見積り、専用 passphrase、本人確認、
表示された確認事項を入力して作成します。整合コピー中は更新を保留しますが、進捗確認と中断は利用できます。
出力は一つの暗号化ファイル `alred-backup-<日時>-<profile>-<ID>.tar.gz.zip` です。

| 選択 | 内容 |
|---|---|
| `management` | アカウント・IAM・台帳・設定・必要な鍵などの管理情報 |
| `management-config`（既定） | 管理情報と保存済み Config。世代・Git 履歴は選択可能 |
| `management-latest` | 管理情報と機器別の最新保存済みデータ |
| `full` | 管理情報・選択対象の全体。operations を含む |

Image archive は別選択です。kind の内部データや外部実行サーバー全体のバックアップではありません。
自動保持削除は現在行いません。作成前の見積りと実行中の容量保護を行い、変更された plan は作り直します。

IP・VNI・VLAN の設定・予約・監査台帳 `.alred/resource-allocation.sqlite3` は
`management` を含む全 profile に収録します。コピー中は予約変更も保留します。
復元後も投入中・計画使用中・結果不明の予約を維持し、自動解放しません。
operations を含めなかった場合や復元先が変わった場合、元の計画を再実行・取消できるとは限りません。
機器状態と元の計画を確認するまで、その割当を新しい候補として再利用しないでください。

## CLI での作成

WebUI を停止してから、同じ起動設定・管理ディレクトリを指定します。以下は WebUI を起動したディレクトリで実行する例です。
バックアップ専用の passphrase は 24〜128 文字で、制御文字は使用できません。対話入力、または `--passphrase-file` の所有者のみ読み書きできる file で渡します。

```bash
mkdir -p ./backups
alred webui backup plan --state-dir .alred/webui --output-directory ./backups \
  --profile management-config
read -r -p '確認した plan ID: ' ALRED_BACKUP_PLAN
alred webui backup create --state-dir .alred/webui --plan "$ALRED_BACKUP_PLAN"
```

`plan` の出力の `id` を入力してください。`create` が完了すると `phase` が `COMPLETED` になり、`output` に暗号化ファイルのパスが表示されます。
`./backups` は対象の Web 管理 root・Project root の外にしてください。
起動時に設定 file を使う場合は `alred webui --config FILE backup ...` とし、定義・TLS・runtime の
明示 option も同じものを指定します。作成用 plan に passphrase は保存しません。

## 検証と隔離復元

```bash
mkdir -p ./recovery-review
read -r -p '暗号化 backup の path: ' ALRED_BACKUP_ARCHIVE
alred webui backup verify --archive "$ALRED_BACKUP_ARCHIVE"
alred webui backup restore-check --archive "$ALRED_BACKUP_ARCHIVE" \
  --output-directory ./recovery-review
```

`./recovery-review` は既存 directory、その配下の `restored/` は未作成にしてください。
アカウント・IAM・登録 Project、選択した catalog、設定・鍵の参照を隔離先へ復元し、旧 session を失効させます。
実行途中の job を再送せず、状態不明として記録します。出力する report で未収録データと参照照合を確認してください。

- `restore-management.json`: Project 対応、session 失効、未完了 job。
- `recovery/webui.yaml`: loopback／11080 に戻した起動設定。有効化前は起動できません。
- `recovery/settings-report.json`: 定義・TLS・共通 runtime／`.lock` の対応。
- `restore-artifacts.json`: 収録済み・一部不足・対象外などの成果物照合。
- `restore-job-references.json`: job の保存先・成果物参照の隔離先への対応。
- `recovery/job-reference-originals/`: 書換え前の job 記録・成果物一覧。元の証跡を確認できます。
- `restore-manifest.json`: 元 backup の検証済み収録一覧。
- `restore-seal.json`: 準備後の全 path・hash と有効化の確認対象。

未収録成果物は未収録として保持し、元サーバーを探索して補いません。復元した job は実行対象に戻しません。
過去の CLI 表示は元サーバーの絶対 path を含む場合があるため、復元した成果物一覧では抑止します。

syslog 宛先、Containerlab 実行サーバー、SSH profile／route は復元準備で無効化します。
接続テストを含む syslog 送信待ちと対応する監査 event は隔離 DB の証跡テーブルへ退避し、自動再送しません。
`restore-management.json` の `external_connections.evidence_tables` で退避先を確認できます。
元の SSH 定義は `recovery/ssh-bastion-profiles.original.yaml` に保存します（SSH 定義がある場合）。
最終有効化後も、宛先・鍵・実行 root を管理者が再確認してから個別に有効化する方針です。

## 停止中の有効化と起動

`restore-check` が `ready_for_activation=true` を返したら、report の収録・未収録範囲を確認します。
復元先を移動・編集せずに、停止中のまま有効化します。元サーバーを置き換える処理ではありません。

```bash
alred webui backup restore-activate --directory ./recovery-review/restored
cd ./recovery-review/restored/recovery
alred webui --config ./webui.yaml
```

有効化時は全 path・hash、DB／Project の整合、失効した session、実行待ちなし、外部接続の無効化を
再検証します。Web 起動は別操作です。旧アカウントで再ログインし、IAM・Config・収録成果物を確認してください。
未収録・未確認の一括 ZIP は取得できません。個別の収録済み成果物は現在の IAM で取得できます。
起動後に公開先や外部接続を変更する場合は、対応する設定を管理者が個別に確認してください。

`web/restore-required.json` がある間は `WEBUI_RESTORE_PENDING` で起動を拒否します。
この file を手動削除して検証の代わりにしないでください。途中失敗時は元サーバーを変更せず、
原因を確認して新しい空の隔離先へ復元し直します。
許可記録 `restore-activation.json` の保存直後に中断して marker が残った場合は、同じ `restore-activate` で
再検証できます。記録だけで有効化済みと判断しないでください。有効化後の再適用は拒否します。
