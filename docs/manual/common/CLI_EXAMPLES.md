# 目的別 CLI コマンド例

必要な作業を一つ選びます。上から順にすべて実行する手順ではありません。機器に接続する例では、準備済みの `hosts.yaml` と対象ホスト名を自分の環境に合わせ、認証情報はプロンプトから入力します。

| 目的 | コマンド | 機器への影響 |
|---|---|---|
| 今の状態を一度だけ点検する | `health-check before --purpose inspection` | 読み取り |
| 設定だけを取得する | `collect-run-config` | 読み取り |
| 設定と隣接情報を取得する | `collect` | 読み取り |
| 取得済みログを判定する | `health-check snapshot` | 接続なし |
| 変更前と変更後を比較する | `health-check before` と `after` | 読み取り |
| 一つのファイルを投入する | `push-config` | 設定変更 |
| 機器ごとのファイルを投入する | `push-config-dir` | 設定変更 |
| 確認済みの設定を保存する | `write-memory` | 起動設定の更新 |

[対象ホストの指定](./TARGET_HOSTS.md)・[正常性確認の詳細](../network-ops/02_HEALTH_CHECK_OPERATIONS.md)・[設定投入の詳細](../network-ops/12_DIRECT_CONFIG_PUSH_QUICK_START.md)

## 情報収集と単発点検を行う（health-check before）

設定を変えずに稼働状態を確認したいときは、`--collect` で直接収集し、`--purpose inspection` で点検として記録します。進行中の変更には登録されず、`after` を実行せずに終了できます。

NX-OS の 1 台を点検する例です。

```bash
alred health-check before --purpose inspection --collect \
  --hosts ./hosts.yaml --target-hosts leaf01 \
  --profile network-baseline-nxos --ask-pass
```

NX-OS の基本項目と Overlay を一度に点検する例です。対象を絞っていないため、実行前に `hosts.yaml` の全対象と負荷を確認してください。

```bash
alred health-check before --purpose inspection --collect \
  --hosts hosts.yaml --profile network-baseline-nxos \
  --profile nxos-overlay --logging-days 1 \
  --ask-pass --transport ssh --workers 10 --username admin
```

- `--profile` を 2 回指定し、基本の正常性確認と Overlay の判定を同じ点検に含めます。
- `--logging-days 1` は Snapshot 実施日時の 1 日前以降をログ判定の対象にします。ほかの測定値を 1 日平均にする指定ではありません。
- `--transport ssh --username admin --ask-pass` で SSH を使い、パスワードは対話入力します。`admin` は例です。必要な読み取り権限のあるアカウントに置き換えてください。
- `--workers 10` で並列数を 10 にします。踏み台や認証サーバーの同時接続制限に応じて減らしてください。対象を限定する場合は `--target-hosts leaf01` などを追加します。

EOS の 1 台を点検する例です。台帳の OS とプロファイルを合わせてください。

```bash
alred health-check before --purpose inspection --collect \
  --hosts ./hosts.yaml --target-hosts eos01 \
  --profile network-baseline-eos --ask-pass
```

端末に表示される `Change ID` と `Checklist` の保存先を控えます。対象機器、未収集、FAIL・UNKNOWN・WARN の詳細を確認します。EOS の標準点検では CPU・メモリを確認できます。帯域使用率や実測 Mbps は含みません。

## running-config だけを収集する（collect-run-config）

設定を退避したいときの例です。機器名は台帳のホスト名と完全一致させ、出力先には既存の退避先と異なるディレクトリを指定します。

```bash
alred collect-run-config --hosts ./hosts.yaml --target-hosts leaf01 \
  --output ./running-before --ask-pass
```

出力先の config ファイルを確認します。認証情報などを含む可能性があるため、保存先の閲覧権限を制限してください。

## 設定と LLDP 隣接情報を収集する（collect）

隣接関係と設定を同じタイミングで取得したいときの例です。対象を複数指定するときはカンマで区切ります。

```bash
alred collect --hosts ./hosts.yaml --target-hosts leaf01,leaf02 \
  --output ./inventory-before --ask-pass
```

出力先の `config` と `lldp` を確認します。正常性の判定も必要なら、単発点検を選びます。

## 取得済みログだけで判定する（health-check snapshot）

機器へ再接続せず、対象プロファイルに必要な show 出力が揃った既存の収集ディレクトリを読みます。running-config だけでは必要な判定ができません。

```bash
alred health-check snapshot --purpose inspection --phase before \
  --input ./raw-before --input-format alred-collect \
  --profile network-baseline-nxos
```

Checklist で必要な入力の不足と判定結果を確認します。

## 変更前後を比較する（health-check before と after）

作業前に変更用の基準を取得します。例の変更 ID は新しい作業ごとに未使用の値へ置き換えます。

```bash
alred health-check before --purpose change --collect \
  --change-id CHG-EXAMPLE-001 --hosts ./hosts.yaml --target-hosts leaf01 \
  --profile network-baseline-nxos --ask-pass
```

対象と判定を確認し、承認済みの変更作業が終わってから次を実行します。変更 ID は作業前と同じものを指定します。

```bash
alred health-check after --change-id CHG-EXAMPLE-001 --ask-pass
```

作業前から引き継いだ対象と条件で、判定の悪化や意図しない設定差分がないか確認します。これらのコマンド自体は設定を投入しません。

## 単一ファイルで設定を投入する（push-config）

注意　実際に機器の設定を変更します。対象・投入内容の承認、事前退避、接続を失った場合の復旧方法を確認してください。この例は 1 台に対する単独投入で、事前の Health Check の変更 ID は不要です。

```bash
alred push-config --hosts ./hosts.yaml --target-hosts leaf01 \
  --config-file ./push_commands.txt --workers 1 --fail-fast --ask-pass
```

ファイルの内容は実行前に自分で確認します。`PUSH TARGETS` には到達可能な対象が表示されます。予定した全対象と一致する場合だけ `yes` と入力します。複数台を選ぶと同一内容が全対象に適用されます。保存は別操作です。失敗時は途中まで反映された可能性があるため、再送前にログと現在の設定を確認します。

## 機器別ファイルで設定を投入する（push-config-dir）

注意　実際に機器の設定を変更します。承認と復旧手段を確認し、投入用ディレクトリにレビュー済みの `leaf01_run.txt` と `leaf02_run.txt` を用意します。

```bash
alred push-config-dir --hosts ./hosts.yaml --target-hosts leaf01,leaf02 \
  --input-dir ./reviewed --file-suffix _run.txt \
  --workers 1 --fail-fast --ask-pass
```

対象とファイルの対応、接続保護で除外される行を確認します。失敗時には後続の投入を止めます。すでに反映した変更は自動で戻りません。

## 確認後に設定を保存する（write-memory）

注意　起動設定を更新します。再接続、通信、変更差分を確認し、他の作業の未保存設定も含めて保存してよい機器だけを指定します。

```bash
alred write-memory --hosts ./hosts.yaml --target-hosts leaf01 --ask-pass
```

機器別の結果を確認します。タイムアウトや切断時は保存済みの可能性があるため、再実行前に起動設定を確認してください。
