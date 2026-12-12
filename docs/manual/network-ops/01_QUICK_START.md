# Quick Start

この章では、NX-OS機器の作業前後health checkを最短手順で実行します。最初はラボ環境または
取得済みログで試し、生成される成果物と判定を確認してください。

## 1. 共通事前準備

最初に[Common Preparation](./00_COMMON_PREPARATION.md)を完了してください。このQuick Startでは、
生成済みの`./hosts.lab.yaml`を使用し、直接収集する想定です。

health checkの直接収集はshowコマンドを実行し、設定投入は行いません。

## 2. beforeを直接収集

次の例は、loggingを実施日時から1日前まで確認します。change IDを省略すると自動採番されます。

```bash
alred health-check before \
  --collect \
  --hosts ./hosts.lab.yaml \
  --profile network-baseline-nxos \
  --logging-days 1 \
  --ask-pass
```

端末には、次の形式で結果と保存先が表示されます。

```text
=== HEALTH SNAPSHOT SUMMARY ===
Change ID : HC-20260802T091500-p1234-a1b2c3
Phase     : before
Input     : alred-collect
Hosts     : 2
Warnings  : 0
Result    : WARN
Checks    : PASS=28 WARN=2 FAIL=0 UNKNOWN=0 N/A=2
Manifest  : operations/live/2026/08/02/HC-20260802T091500-p1234-a1b2c3/health/before/collection-manifest.yaml
Snapshot  : operations/live/2026/08/02/HC-20260802T091500-p1234-a1b2c3/health/before/snapshot.json
Checklist : operations/live/2026/08/02/HC-20260802T091500-p1234-a1b2c3/health/before/checklist.md
Devices   : operations/live/2026/08/02/HC-20260802T091500-p1234-a1b2c3/health/before/device-summary.md
Device CSV: operations/live/2026/08/02/HC-20260802T091500-p1234-a1b2c3/health/before/device-summary.csv
```

成功した最新 Operation は `operations/live/latest` からも参照できる。これは確認用の symbolic link であり、
script では端末表示の change ID、phase の `current.json`、Manifest を使用する。

この例では処理は完了していますが、2件のWARNがあります。まずChecklistを確認します。

```bash
less operations/live/2026/08/02/HC-20260802T091500-p1234-a1b2c3/health/before/checklist.md
```

## 3. Checklistを確認

```text
# Health Check Checklist

- Started at: 2026-08-02T09:15:00+09:00
- Completed at: 2026-08-02T09:15:31+09:00
- Change ID: HC-20260802T091500-p1234-a1b2c3
- Phase: before
- Result: WARN

## Result by Profile

| Profile | PASS | WARN | FAIL | UNKNOWN | N/A |
|---|---:|---:|---:|---:|---:|
| network-baseline-nxos | 28 | 2 | 0 | 0 | 2 |

### WARN / FAIL / UNKNOWN Items

| Profile | Result | Check | Hosts |
|---|---|---|---|
| network-baseline-nxos | WARN | logging_health | leaf01, leaf02 |

## Checks

### Device: `leaf01` (192.0.2.11)

#### Profile: `network-baseline-nxos`

- [x] `collection_complete`: PASS - All required command outputs were parsed
- [x] `cpu_utilization`: PASS - CPU one_minute_percent is 34.0% (warning threshold: 80%)
- [x] `reload_pending`: PASS - No reload-pending configuration exists
- [x] `running_config_diff`: PASS - Running-config matches startup-config
- [ ] `logging_health`: WARN - 12 abnormal log record(s) were observed in the selected time range
- [x] `ospf_neighbor_health`: PASS - All observed OSPF neighbors are FULL
- [x] `vpc_health`: PASS - vPC peer and consistency are healthy
```

最初に次を確認します。

1. 実施日時、change ID、phaseが意図どおりか。
2. 全対象機器が表示されているか。
3. FAILまたはUNKNOWNがないか。
4. WARNが作業継続可能な既存事象か。
5. evidenceのrawファイルを追跡できるか。

判定の詳細は[Output Guide](./04_OUTPUT_GUIDE.md)を参照してください。

## 4. 設定変更を実施

beforeの確認後、承認済みの手順で設定変更を実施します。設定投入をalred外で実施しても、
同じchange IDを使ってafterを取得できます。

## 5. afterを実行

直接収集で作成したbeforeでは、収集方式とhostsをoperationから継承します。認証情報は必要に
応じて再入力します。

```bash
alred health-check after \
  --change-id HC-20260802T091500-p1234-a1b2c3 \
  --ask-pass
```

afterの端末出力例:

```text
=== HEALTH SNAPSHOT SUMMARY ===
Change ID : HC-20260802T091500-p1234-a1b2c3
Phase     : after
Input     : alred-collect
Hosts     : 2
Warnings  : 0
Result    : PASS
Checks    : PASS=20 WARN=0 FAIL=0 UNKNOWN=0 N/A=2
Manifest  : operations/live/2026/08/02/HC-20260802T091500-p1234-a1b2c3/health/after/collection-manifest.yaml
Snapshot  : operations/live/2026/08/02/HC-20260802T091500-p1234-a1b2c3/health/after/snapshot.json
Checklist : operations/live/2026/08/02/HC-20260802T091500-p1234-a1b2c3/health/after/checklist.md
Devices   : operations/live/2026/08/02/HC-20260802T091500-p1234-a1b2c3/health/after/device-summary.md
Device CSV: operations/live/2026/08/02/HC-20260802T091500-p1234-a1b2c3/health/after/device-summary.csv
```

after単体だけでなく、before / after比較結果も確認してください。生成されている場合は
operation配下のhealth reportを参照します。

## 6. 取得済みログから試す

機器へ接続せず試す場合:

```bash
alred health-check snapshot \
  --input ./raw-before \
  --input-format alred-collect \
  --phase before \
  --profile network-baseline-nxos \
  --logging-days 1
```

外部CLIログの場合は、入力形式を明示します。

```bash
alred health-check snapshot \
  --input ./transcripts/before \
  --input-format nxos-transcript \
  --phase before \
  --hosts ./hosts.lab.yaml \
  --profile network-baseline-nxos
```

## 次に読む

- 実行方式と時間範囲: [Health Check Operations](./02_HEALTH_CHECK_OPERATIONS.md)
- profileの作成: [Profile Guide](./03_PROFILE_GUIDE.md)
- 出力と判定: [Output Guide](./04_OUTPUT_GUIDE.md)
- EVPN/VXLAN作業: [NX-OS Overlay Health Check](./06_NXOS_OVERLAY_HEALTH_CHECK.md)
- VNI 設定の変更は [WebUI での計画・承認・投入](../common/WEBUI_GUIDE.md#overlay-の変更を申請して実施する)を参照してください。
- 既存 config の直接投入:
  [Direct Config Push Quick Start](./12_DIRECT_CONFIG_PUSH_QUICK_START.md)

## 外部ログに端末のタイムスタンプが付いている場合

Tera Term の標準形式 `[2026-09-24 12:00:00.123] ` を除去して解析する例:

```bash
alred health-check before \
  --purpose inspection \
  --input ./transcripts/before \
  --input-format nxos-transcript \
  --transcript-timestamp-prefix teraterm-default \
  --operations-root ./operations
```

`health-check snapshot` でも同じ option を使用できる。`before` で選択した方式は
同じ change ID の `after`／`rollback` に継承される。異なる方式の明示指定は拒否する。
省略時は `none` で、既存ログの本文を変更しない。

独自書式の行頭角括弧は `leading-bracket` を明示する。各非空行の先頭 1 組と直後の半角スペース
1 個だけを除去するため、機器本文の `[INFO]` 等も削除され得る。入力を確認して選択する。
不正な UTF-8、方式の混在、除去対象がないファイルは停止する。別方式へ自動変更しない。

attempt の `transcripts/original/` に原本、`transcripts/preprocessed/` に解析元、
`transcripts/transformation-manifest.json` に対応を保持する。前処理に成功しても Health の正常判定を
保証しない。解析に必要なコマンドが不足していれば既存の `UNKNOWN` 等を確認する。
これらは機密情報を除去したログではない。Web のアップロード画面への接続は未実装。

## Lab の qualification と SSH 踏み台

`overlay-change qualify／qualify-rollback／qualify-save-baseline` は、before で保存した
SSH 踏み台の定義・route・Project・実行元を継承します。踏み台を使った場合は
`qualify-approve` で context を含めて承認し、各操作で機器と踏み台の認証を別々に入力します。
例えば今回だけ入力の踏み台には `--bastion-username operator --ask-bastion-pass` を追加します。
定義やホスト鍵、承認 context の変更時は接続を停止します。経路を変更したり、直接接続へ
切り替えて継続することはできません。

各操作の通知は `qualification/<mode>/attempts/<attempt-id>/events.json` に保存します。
中断しても受信済みの結果を保持し、送信確認がない場合は UNKNOWN として手動復旧を行います。
最大 2 台・serial=1・自動 retry なし・自動 rollback なし、検証後だけの baseline 保存を維持します。
これは保守向け CLI です。自動試験の成功だけで実機の Capability を昇格しません。
