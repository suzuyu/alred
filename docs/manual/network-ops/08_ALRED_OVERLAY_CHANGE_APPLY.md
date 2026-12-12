# alredによるVNI設定投入

> 本章には実機の設定を変更・保存する操作が含まれます。例の値は架空です。機器に接続せずに試す場合は [単一サイトのオフライン手順](../containerlab/examples/single-site-fabric/README.md)を使用してください。

この章では、宣言済み`OverlayChangeSet`からalredがNX-OS設定とrollback設定を生成し、
承認済みplanを機器へ投入するシナリオを説明します。

手動または別システムで設定を投入する場合は
[NX-OS Overlay Health Check](./06_NXOS_OVERLAY_HEALTH_CHECK.md)を使用してください。本章では、
設定投入、device応答ログ、after検証、設定保存、手動rollbackまでを同じoperationで管理します。

## 1. workflow

### 保存先検査で停止した設定投入

設定投入で `WEBUI_PROJECT_PATH` が出た場合は、サーバーと worker の workspace が同じか確認します。
旧版でこのエラーが「結果不明」になった場合、作業ページの「3. 設定投入」または実行履歴の該当 Job で
「接続前の失敗を確認」を開きます。管理者のパスワードと理由を入力し、「接続前の失敗を検証して確定」を実行します。
worker の停止と投入未開始を検証できた場合だけ、Job を失敗に訂正して元のエラーを保持します。
その後、作業状態を更新し、承認・変更排他と投入内容を再確認して新しい Job として実行してください。
この確認操作は機器への接続、設定投入、ロック解除を行いません。確認に失敗する場合は保留を継続します。

### 正常性確認の再実行

Web の Overlay 作業ページでは Before／After のタブから再収集できます。
準備計画から開始した作業の Before は、結果より上の「Before を再実行する」を開きます。
実行計画の作成前は、対象・接続設定を確認して再収集します。実行計画がある場合は理由・本人確認を入力し、
旧実行計画を無効化してから再収集します。作業排他と割当予約は保持します。
ボタンが無効な場合は、その下に表示する範囲・排他・実行状態の案内を確認してください。
その後、重複確認・再計画と承認検証が必要です。投入後の Before は変更できません。

After は同じタブの正常性確認を再度実行します。設定は再投入しません。前回結果は「過去の After 収集結果」から確認できます。
収集中・中断処理中・結果不明では再実行せず、停止と状態を確認してください。
投入自体の失敗・成否不明、保存・rollback 開始後にはこの再収集を使用できません。

同等の CLI は次のとおりです。固定した Before の接続条件を引き継ぎ、再収集・比較・Overlay 判定を実行します。

```bash
alred health-check after --operations-root operations --change-id CHG-2026-00123 --collect --retry --username admin --ask-pass
```

`--retry` を付けない従来動作は維持します。再実行の開始後は旧 PASS を使った設定保存を許可せず、新しい判定を確認します。
過去の原本・失敗試行は削除しません。読み取り収集の中断時は接続を閉じた後に読み取りロックを返却します。

```text
共通事前準備
    ↓
change ID決定
    ↓
ChangeSet作成・事前レビュー
    ↓
prepare-plan（任意、過去の正常状態、機器アクセスなし）
    ↓
before収集・正常性確認
    ↓
forward / rollback plan生成
    ↓
config・対象・hashのレビュー
    ↓
対話承認
    ↓
apply（saveしない）
    ↓
after収集・共通health比較
    ↓
Overlay評価
    ↓
save
```

apply、after、Overlay評価、saveは独立したstageです。途中で失敗した場合に、成功済みstageを
推測で繰り返さないためです。

## 2. 前提条件

[Common Preparation](./00_COMMON_PREPARATION.md)を完了したうえで、次を確認します。

- beforeで`network-baseline-nxos`と`nxos-overlay`を使用する
- 対象機器の model、NX-OS release、role に対する Capability と、その判定根拠を確認する
- inventoryとbefore Snapshotの対象hostが一致する
- 対話TTYでplan承認とapply確認を実施できる
- rollback policyは初期実装の`manual`
- `interface nve1`に`global ingress-replication protocol bgp`が設定済み
- ChangeSetで参照するIPv4/IPv6 route-mapが機器に存在する
- apply前にforward configとrollback configの両方をレビューする
- setting saveはafterとOverlay評価が成功するまで実行しない

`APPLY_VERIFIED` は対象の組み合わせで投入検証済みであることを示します。`PLAN_ONLY` でも、固定した台帳・Capability の評価が計画と一致し、全対象の機種・OS が判明している場合は、投入 Config と切り戻し手順をレビューし、未検証であることを明示確認して承認できます。非対応の判定、固定資料の欠落・変更、対象の不一致があると承認は停止します。正常性・競合・投入前の確認は引き続き必要です。

## 3. シナリオと入力例

本章を開始する前に[Overlay ChangeSet作成ガイド](./07_OVERLAY_CHANGESET_GUIDE.md)に従い、
`./changes/CHG-2026-00123/desired-changes.yaml`を作成・レビュー済みとします。

この例では、2組（4台）のvPC Leafペアへ次を追加します。vPCペア内の2台には同一設定を
生成し、ペア間で異なるVLANはdevice groupのoverrideで表現します。

| 項目 | site1-leaf01 / site1-leaf02 | site1-leaf03 / site1-leaf04 |
|---|---:|---:|
| logical group | site1-vpc-pair-01 | site1-vpc-pair-02 |
| vPC group | site1-vpc-pair-01 | site1-vpc-pair-02 |
| VRF | tenant-blue | tenant-blue |
| L3VNI | 19001 | 19001 |
| L2VNI | 10100 | 10100 |
| VLAN | 100 | 10 |
| Gateway IPv4 | 203.0.113.254/24 | 203.0.113.254/24 |
| Gateway IPv6 | 2001:db8:100::1/64 | 2001:db8:100::1/64 |
| MTU | 9216 | 9216 |

使用するChangeSet（定義方法は[Overlay ChangeSet作成ガイド](./07_OVERLAY_CHANGESET_GUIDE.md)を参照）:

- [desired-changes.yaml](./examples/overlay-changeset/offline/desired-changes.yaml)
- [device-groups.fabric.yaml](./examples/overlay-changeset/offline/device-groups.fabric.yaml)

外部ファイルを使わず一ファイルで表現する場合は
[desired-changes.inline.yaml](./examples/overlay-changeset/offline/desired-changes.inline.yaml)を使用できます。

`metadata.source`は利用者が内容を確認し、期待状態として宣言した入力のため`declared`です。
`metadata.change_id`はbeforeで使用するchange IDと一致させます。

## 4. 機器アクセスなしで準備用planを生成（任意）

過去の正常な最終状態を使い、作業前にconfigと競合候補を確認できます。

```bash
alred overlay-change prepare-plan \
  --change-set ./changes/CHG-2026-00123/desired-changes.yaml \
  --reference-state latest-known-good
```

この段階では機器へ接続しません。結果は`preparation/attempts/<attempt-id>/`へ保存され、
最新の成功 attempt は `preparation/current.json` で確認します。準備計画は `approve-preparation` で事前承認できます。投入には、新しく収集した Before による実行計画と承認内容の照合が必要です。
`--allow-reference-state-warn` は、正常完了した Overlay terminal Operation の `WARN` を参照元として
明示的に許可する必要がある場合だけ追加します。既定は `PASS` 限定です。
standalone Health Check の `WARN` は、`--reference-operation-id` で対象を明示した場合だけ同 option で
許可できます。`latest-known-good` から standalone `WARN` を自動選択しません。
参照元を明示する方法、選択条件、競合検査の詳細は
[ChangeSet作成ガイド](./07_OVERLAY_CHANGESET_GUIDE.md#11-過去の正常状態で準備用planを作成)を
参照してください。

## 5. beforeを取得

```bash
alred health-check before \
  --collect \
  --hosts ./hosts.lab.yaml \
  --change-id CHG-2026-00123 \
  --profile network-baseline-nxos \
  --profile nxos-overlay \
  --logging-days 1 \
  --ask-pass
```

出力例:

```text
=== HEALTH SNAPSHOT SUMMARY ===
Change ID : CHG-2026-00123
Phase     : before
Input     : alred-collect
Hosts     : 4
Warnings  : 0
Result    : PASS
Checks    : PASS=44 WARN=0 FAIL=0 UNKNOWN=0 N/A=8
Manifest  : operations/live/2026/08/01/CHG-2026-00123/health/before/collection-manifest.yaml
Snapshot  : operations/live/2026/08/01/CHG-2026-00123/health/before/snapshot.json
Checklist : operations/live/2026/08/01/CHG-2026-00123/health/before/checklist.md
Overlay   : operations/live/2026/08/01/CHG-2026-00123/health/before/overlay-state.yaml
VNI Map   : operations/live/2026/08/01/CHG-2026-00123/health/before/vni-map.md
VNI CSV   : operations/live/2026/08/01/CHG-2026-00123/health/before/vni-map.csv
```

beforeが`FAIL`または`UNKNOWN`の場合はplanへ進まず、収集不足または既存異常を解消します。
`WARN`の場合は警告内容を確認し、operation gateが必要ならbefore実行時に`continue`を記録した場合だけ
planへ進めます。

beforeがplanの条件を満たしたら、レビュー済みChangeSetとgroupファイルを同じoperation directoryへ
保存します。

```bash
cp ./changes/CHG-2026-00123/desired-changes.yaml \
  operations/live/2026/08/01/CHG-2026-00123/desired-changes.yaml
cp ./changes/CHG-2026-00123/device-groups.fabric.yaml \
  operations/live/2026/08/01/CHG-2026-00123/device-groups.fabric.yaml
```

## 6. planを生成

```bash
alred overlay-change plan \
  --change-set operations/live/2026/08/01/CHG-2026-00123/desired-changes.yaml \
  --hosts ./hosts.lab.yaml
```

ChangeSetの`metadata.change_id`から同じoperationの最新成功beforeが自動選択されます。監査上pathを
明示したい場合だけ`--before operations/live/2026/08/01/CHG-2026-00123/health/before/snapshot.json`を追加します。
明示指定でも最新性、hash、HealthResult、operation gateの検査は省略されません。

planは機器へ接続せず、設定を投入しません。出力例:

```text
=== OVERLAY CHANGE PLAN ===
Change ID       : CHG-2026-00123
Before source   : inferred from ChangeSet change_id
Before attempt  : before-20260802T091500-p1234-a1b2c3
Before snapshot : operations/live/2026/08/01/CHG-2026-00123/health/before/snapshot.json
Before result   : PASS
Capability      : APPLY_VERIFIED
Devices         : 4
- site1-leaf01: PLANNED config: operations/live/2026/08/01/CHG-2026-00123/generated-config/site1-leaf01.cfg
- site1-leaf02: PLANNED config: operations/live/2026/08/01/CHG-2026-00123/generated-config/site1-leaf02.cfg
- site1-leaf03: PLANNED config: operations/live/2026/08/01/CHG-2026-00123/generated-config/site1-leaf03.cfg
- site1-leaf04: PLANNED config: operations/live/2026/08/01/CHG-2026-00123/generated-config/site1-leaf04.cfg
Execution plan  : operations/live/2026/08/01/CHG-2026-00123/plan/execution-plan.json
Rollback plan   : operations/live/2026/08/01/CHG-2026-00123/plan/rollback-plan.json
Render manifest : operations/live/2026/08/01/CHG-2026-00123/plan/render-manifest.json
Input manifest  : operations/live/2026/08/01/CHG-2026-00123/plan/input-manifest.json
Resolved targets: operations/live/2026/08/01/CHG-2026-00123/plan/resolved-targets.yaml
Conflict report : operations/live/2026/08/01/CHG-2026-00123/plan/conflict-report.json
Capability proof : operations/live/2026/08/01/CHG-2026-00123/plan/capability-evaluation.json
Apply            : ELIGIBLE FOR APPROVAL
```

生成される主なファイル:

```text
operations/live/2026/08/01/CHG-2026-00123/
├── desired-changes.yaml
├── device-groups.fabric.yaml
├── inputs/
│   ├── change-set.yaml
│   └── device-groups.yaml
├── generated-config/
│   ├── site1-leaf01.cfg
│   ├── site1-leaf02.cfg
│   ├── site1-leaf03.cfg
│   └── site1-leaf04.cfg
├── rollback-config/
│   ├── site1-leaf01.cfg
│   ├── site1-leaf02.cfg
│   ├── site1-leaf03.cfg
│   └── site1-leaf04.cfg
└── plan/
    ├── capability-evaluation.json
    ├── conflict-report.json
    ├── conflict-report.md
    ├── execution-plan.json
    ├── input-manifest.json
    ├── inventory.yaml
    ├── render-manifest.json
    ├── resolved-targets.yaml
    └── rollback-plan.json
```

生成config例:

- [site1-leaf01.cfg](./examples/overlay-changeset/offline/site1-leaf01.cfg)
- [site1-leaf01-rollback.cfg](./examples/overlay-changeset/offline/site1-leaf01-rollback.cfg)
- [site1-leaf03.cfg](./examples/overlay-changeset/offline/site1-leaf03.cfg)
- [site1-leaf03-rollback.cfg](./examples/overlay-changeset/offline/site1-leaf03-rollback.cfg)

`site1-leaf02` は `site1-leaf01` と、`site1-leaf04` は `site1-leaf03` と host comment 以外は
同じ config になります。

通常planはprepare-planの結果を信用して省略せず、fresh beforeに対してVLAN、VNI、VRF、SVI IP /
prefixなどの競合検査を再実行します。

## 7. planをレビュー

少なくとも次を確認します。

1. 対象 device が `site1-leaf01`、`site1-leaf02`、`site1-leaf03`、`site1-leaf04` だけである。
2. `plan/conflict-report.md`が`PASS`で、VLAN、VNI、VRF、IPの競合がない。
3. `NO_CHANGE`、`PLANNED`の判定が意図どおりである。
4. forward configのVNI、VRF、VLAN、Gateway、MTU、BGP ASが正しい。
5. `site1-vpc-pair-01` と `site1-vpc-pair-02` が各 2 台へ展開されている。
6. pair 1 が VLAN 100、pair 2 が VLAN 10 へ解決されている。
7. vPCペア内でVLAN、VNI、VRF、SVI、BGP設定が一致している。
8. 既存設定と競合するresourceがない。
9. rollback configがoperation所有resourceだけを削除・復元する。
10. 既存 VRF／L3VNI が rollback の削除対象に含まれていない。
11. ChangeSet、group、resolved target、config、rollback configのSHA-256を追跡できる。
12. Capability警告がない。

生成configやplanを編集すると承認対象hashが変わります。修正が必要な場合は既存planを承認せず、
ChangeSetを修正して新しいoperationでplanを再生成します。

## 8. planを承認

この例ではafter成功後のsaveも承認します。

```bash
alred overlay-change approve \
  --change-id CHG-2026-00123
```

`--change-id`だけの場合、`operations/live/2026/08/01/CHG-2026-00123/plan/execution-plan.json`と
`operations/live/2026/08/01/CHG-2026-00123/plan/rollback-plan.json`を使用します。`--save-on-success`の既定値は
有効、`--rollback-policy`の既定値は`manual`です。
標準path以外を明示的に承認する必要がある場合だけ`--plan`と`--rollback-plan`を指定します。

対話出力例:

```text
=== OVERLAY CHANGE APPROVAL ===
Change ID: CHG-2026-00123
Artifacts:
  - change_set: operations/live/2026/08/01/CHG-2026-00123/inputs/change-set.yaml
    sha256:0000000000000000...
  - device_groups: operations/live/2026/08/01/CHG-2026-00123/inputs/device-groups.yaml
    sha256:0000000000000000...
  - execution_plan: operations/live/2026/08/01/CHG-2026-00123/plan/execution-plan.json
    sha256:1111111111111111...
  - input_manifest: operations/live/2026/08/01/CHG-2026-00123/plan/input-manifest.json
    sha256:1111111111111111...
  - resolved_targets: operations/live/2026/08/01/CHG-2026-00123/plan/resolved-targets.yaml
    sha256:2222222222222222...
  - rollback_plan: operations/live/2026/08/01/CHG-2026-00123/plan/rollback-plan.json
    sha256:2222222222222222...
Constraints:
  - max_devices: 50
  - rollback_policy: manual
  - save_on_success: true
Type 'yes' to approve: yes
Approval: operations/live/2026/08/01/CHG-2026-00123/approval/approval-record.json
```

通常の計画承認は既定 7 日、最大 30 日有効です。`--approval-expires-at <将来の日時とタイムゾーン>` で期限を指定できます。`--approval-hours` との同時指定はできません。切り戻し専用承認は最大 24 時間のままです。ただしChangeSet、device group、resolved target、plan、rollback plan、
inventory、configなどの承認対象が変化した場合は、有効期限内でもapplyを拒否します。
pipe、非対話実行、`--yes`による承認迂回は
できません。

## 9. applyを実行

```bash
alred overlay-change apply \
  --change-id CHG-2026-00123 \
  --ask-pass
```

apply前にexact phraseを入力します。

```text
=== APPROVED OVERLAY APPLY ===
Change ID : CHG-2026-00123
Devices   : site1-leaf01, site1-leaf02, site1-leaf03, site1-leaf04
Serial    : 1
Save      : after health only
Type the exact apply phrase:
APPLY CHG-2026-00123
> APPLY CHG-2026-00123
Execution : operations/live/2026/08/01/CHG-2026-00123/apply/execution.json
- site1-leaf01: SUCCESS
- site1-leaf02: SUCCESS
- site1-leaf03: SUCCESS
- site1-leaf04: SUCCESS
Result    : APPLIED_PENDING_HEALTH
```

投入したconfigと機器応答はdeviceごとに保存されます。

```text
operations/live/2026/08/01/CHG-2026-00123/apply/
├── apply.log
├── execution.json
└── devices/
    ├── site1-leaf01/
    │   ├── command-results.json
    │   └── commands.log
    ├── site1-leaf02/
    │   ├── command-results.json
    │   └── commands.log
    ├── site1-leaf03/
    │   ├── command-results.json
    │   └── commands.log
    └── site1-leaf04/
        ├── command-results.json
        └── commands.log
```

`commands.log`には送信コマンドとNX-OS応答、`command-results.json`にはcommand単位の成否が
記録されます。applyはserial 1、retryなし、最初のerrorで停止し、この時点ではsaveしません。

## 10. afterとOverlay評価

```bash
alred health-check after \
  --change-id CHG-2026-00123 \
  --ask-pass
```

出力例:

```text
=== HEALTH SNAPSHOT SUMMARY ===
Change ID : CHG-2026-00123
Phase     : after
Input     : alred-collect
Hosts     : 4
Warnings  : 0
Result    : PASS
Checks    : PASS=44 WARN=0 FAIL=0 UNKNOWN=0 N/A=8
Manifest  : operations/live/2026/08/01/CHG-2026-00123/health/after/collection-manifest.yaml
Snapshot  : operations/live/2026/08/01/CHG-2026-00123/health/after/snapshot.json
Checklist : operations/live/2026/08/01/CHG-2026-00123/health/after/checklist.md
Overlay   : operations/live/2026/08/01/CHG-2026-00123/health/after/overlay-state.yaml
VNI Map   : operations/live/2026/08/01/CHG-2026-00123/health/after/vni-map.md
VNI CSV   : operations/live/2026/08/01/CHG-2026-00123/health/after/vni-map.csv
```

共通healthがPASSした後、宣言済みChangeSetと観測結果を評価します。

```bash
alred overlay-check evaluate \
  --change-id CHG-2026-00123
```

`--change-id`だけを指定すると、同じoperationの
`health/before/snapshot.json`、`health/after/snapshot.json`、
`inputs/change-set.yaml`を使用します。この処理は保存済みファイルを読むオフライン評価であり、
機器へ接続しません。外部または再評価用の成果物を使う場合だけ`--before`、`--after`、
`--change-set`を明示します。

出力例:

```text
=== OVERLAY HEALTH SUMMARY ===
Change ID     : CHG-2026-00123
Result        : VERIFIED
Configuration : PASS
Operational   : PASS
Impact        : PASS
Before        : operations/live/2026/08/01/CHG-2026-00123/health/before/snapshot.json
After         : operations/live/2026/08/01/CHG-2026-00123/health/after/snapshot.json
ChangeSet     : operations/live/2026/08/01/CHG-2026-00123/inputs/change-set.yaml
JSON          : operations/live/2026/08/01/CHG-2026-00123/overlay/health-result.json
Summary       : operations/live/2026/08/01/CHG-2026-00123/overlay/overlay-summary.md
```

共通 Health が `PASS`／`WARN` で、Overlay 評価が `VERIFIED`／`OBSERVED_HEALTHY` の場合は save へ進めます。
共通 Health の `WARN` は Checklist で内容を確認し、保存後も未解消事象として扱います。共通 Health が
`FAIL`／`UNKNOWN`／`NOT_APPLICABLE`／`PLAN_ERROR`、または Overlay 評価が非成功の場合、workflow は
rollback 判断が必要な状態となり、save を実行できません。

旧 version で共通 Health の `WARN` だけを理由に `rollback_required` となり、Overlay がすでに
`VERIFIED`／`OBSERVED_HEALTHY` の場合は、更新後に次を実行して不変 Snapshot を明示的に再評価します。

```bash
alred overlay-check evaluate \
  --change-id CHG-2026-00123 \
  --recheck
```

成功すると `overlay/recheck/` へ証跡を追加して `after_completed` へ調停します。元の評価成果物は上書きしません。

## 11. configurationを保存

Approval Record が `save_on_success: true` で、上記 after gate と Overlay 評価が成功した場合だけ実行します。

```bash
alred overlay-change save \
  --change-id CHG-2026-00123 \
  --ask-pass
```

出力例:

```text
=== APPROVED OVERLAY SAVE ===
Change ID : CHG-2026-00123
Devices   : site1-leaf01, site1-leaf02, site1-leaf03, site1-leaf04
Snapshot  : operations/live/2026/08/01/CHG-2026-00123/health/after/snapshot.json
Approval  : save_on_success=true
Serial    : 1
Retry     : disabled
Execution : operations/live/2026/08/01/CHG-2026-00123/apply/save-execution.json
- site1-leaf01: SUCCESS
  log=operations/live/2026/08/01/CHG-2026-00123/apply/devices/site1-leaf01/save.log
- site1-leaf02: SUCCESS
  log=operations/live/2026/08/01/CHG-2026-00123/apply/devices/site1-leaf02/save.log
- site1-leaf03: SUCCESS
  log=operations/live/2026/08/01/CHG-2026-00123/apply/devices/site1-leaf03/save.log
- site1-leaf04: SUCCESS
  log=operations/live/2026/08/01/CHG-2026-00123/apply/devices/site1-leaf04/save.log
Result    : APPLIED_AND_VERIFIED
```

save 前に live running-config と after Snapshot を再検証します。save 応答は apply の command log と混在
させず、device 別 `save.log` と `save-result.json` へ保存します。

全機器が plan 時点で `NO_CHANGE` の場合は、承認、成果物、after gate を検証したうえで no-op save として
完了します。機器への接続と保存 command は実行せず、次のように表示します。

```text
Devices   : (none; all plan devices are NO_CHANGE)
Result    : APPLIED_AND_VERIFIED
```

この場合は認証情報を使用しないため、`--ask-pass` は不要です。

## 12. apply失敗時

最初の設定投入errorで停止します。

```text
Execution : operations/live/2026/08/01/CHG-2026-00123/apply/execution.json
- site1-leaf01: SUCCESS
- site1-leaf02: SUCCESS
- site1-leaf03: FAILED
Result    : APPLY_FAILED
```

この場合:

- 未着手deviceへ投入しない
- 自動retryしない
- configurationをsaveしない
- 自動rollbackしない
- `apply/execution.json`とdevice logで成功範囲を確認する
- 現在状態を収集してから承認済みrollbackを判断する

接続断などでdevice状態が不明な場合、同じapplyを推測で再実行しません。

## 13. 手動rollback

apply後の現在状態をafter Snapshotとして保存したうえで実行します。rollbackは承認済みplanの
逆device順、operation所有resourceだけを対象とします。

```bash
alred overlay-change rollback \
  --change-id CHG-2026-00123 \
  --ask-pass
```

対話出力例:

```text
=== APPROVED OVERLAY ROLLBACK ===
Change ID : CHG-2026-00123
Snapshot  : operations/live/2026/08/01/CHG-2026-00123/health/after/snapshot.json
Serial    : 1 (reverse order)
Save      : disabled
Type the exact rollback phrase:
ROLLBACK CHG-2026-00123
> ROLLBACK CHG-2026-00123
Execution : operations/live/2026/08/01/CHG-2026-00123/rollback/execution.json
- site1-leaf04: SUCCESS
- site1-leaf03: SUCCESS
- site1-leaf02: SUCCESS
- site1-leaf01: SUCCESS
Result    : ROLLED_BACK_PENDING_HEALTH
Next      : run health-check rollback
```

rollback後の状態を収集します。

```bash
alred health-check rollback \
  --change-id CHG-2026-00123 \
  --ask-pass
```

同じchange IDのbeforeが直接収集なら、`--collect`と`--hosts`を含む収集条件は固定済みexecution
contextから継承されます。inventoryまたはpolicyの内容が変わっている場合は収集前に停止します。

正常終了時はhealth summaryに続いて復元検証が表示されます。

```text
=== ROLLBACK VERIFICATION ===
Result    : ROLLED_BACK_AND_VERIFIED
Raw config: true
Semantic  : true
Evidence  : operations/live/2026/08/01/CHG-2026-00123/rollback/verification-attempts/rollback-.../verification.json
Checklist : operations/live/2026/08/01/CHG-2026-00123/rollback/verification-attempts/rollback-.../verification-checklist.md
```

before と rollback 後の normalized raw running-config、および Canonical Overlay resource の
一致は `ROLLED_BACK_AND_VERIFIED` の必須条件です。Health Check は `PASS`、または後述する
明示許可済みの既存 WARN である必要があります。Checklist には統合 gate、機器別 raw／semantic
比較、Health Check の非 PASS 理由、証跡 path を表示します。raw config 不一致時は秘密情報を含む設定行を
出力せず、追加・削除行数だけを表示します。semantic不一致時は値を出力せず差分pathを表示します。

Healthまたはverificationが非PASSの場合は、同じchange IDで再実行できます。

```bash
alred health-check rollback \
  --change-id CHG-2026-00123 \
  --ask-pass
```

再実行は設定rollbackを再送せず、収集・解析・復元検証だけを新しいattemptとして実行します。
過去attemptは`health/rollback/attempts/`、`health/rollback-report/attempts/`、
`rollback/verification-attempts/`へ保持され、`current.json`と互換正本は判定完了後だけ更新されます。

rollback 前から存在する警告だけが残り、raw／semantic config が before と一致している場合でも、
`health-check rollback` は `ROLLBACK_HEALTH_FAILED` として終了します。Checklist と HealthResult の
classification を確認した後、別の承認コマンドを実行します。

```bash
alred overlay-change accept-rollback-state-warn \
  --change-id CHG-2026-00123
```

画面に WARN check、classification、verification／HealthResult の path と hash が表示されます。
内容を確認し、次の phrase を完全一致で入力します。

```text
ACCEPT ROLLBACK STATE WARN CHG-2026-00123
```

承認対象は、比較 HealthResult が `WARN`、WARN check がすべて `pre_existing`、WARN 件数が
完全に追跡でき、`FAIL`／`UNKNOWN` がない場合だけです。`regression`、`collection_error`、
`target_not_ready`、未分類 WARN は許可しません。Snapshot freshness、raw running-config 一致、
semantic config 一致は引き続き必須です。承認成立時は `ROLLED_BACK_AND_VERIFIED` へ進みますが、
元の HealthResult、verification、attempt は変更しません。承認証跡は
`rollback/state-warn-acceptance.json` へ保存されます。

`save-rollback` の state 条件を満たさない場合は、次のように現在の workflow state、verification
result、HealthResult がエラー末尾に表示されます。

```text
VALIDATION_ERROR: approved rollback save requires rolled_back_and_verified workflow state (current workflow state: rollback_health_failed; verification result: ROLLBACK_HEALTH_FAILED; next action: overlay-change accept-rollback-state-warn; health result: WARN)
```

WARN が既存状態だけで config 復元 gate が成功している場合は
`accept-rollback-state-warn`、それ以外は `health-check rollback` を新しい attempt として再実行します。

変更をすでにstartup-configへ保存した後でrollbackした場合は、検証成功後に次を実行します。

```bash
alred overlay-change save-rollback \
  --change-id CHG-2026-00123 \
  --ask-pass
```

applyをsaveする前にrollbackした場合、startup-configは変更前のままなので
`save-rollback`は通常不要です。

## 14. 完了時に保存する成果物

```text
operations/live/2026/08/01/CHG-2026-00123/
├── metadata.yaml
├── execution.json
├── desired-changes.yaml
├── device-groups.fabric.yaml
├── preparation/                 # prepare-planを実行した場合
│   ├── current.json
│   └── attempts/<attempt-id>/
│       ├── result.json
│       ├── reference-state.json
│       ├── conflict-report.json
│       ├── conflict-report.md
│       ├── execution-plan.json
│       ├── generated-config/
│       └── rollback-config/
├── inputs/
│   ├── change-set.yaml
│   └── device-groups.yaml
├── approval/approval-record.json
├── plan/
│   ├── input-manifest.json
│   ├── resolved-targets.yaml
│   ├── conflict-report.json
│   └── conflict-report.md
├── generated-config/
├── rollback-config/
├── apply/
│   ├── execution.json
│   └── devices/<hostname>/
├── health/
│   ├── before/
│   ├── after/
│   └── report/
├── overlay/
│   ├── health-result.json
│   └── overlay-summary.md
└── rollback/
    ├── execution.json
    ├── verification.json
    └── devices/<hostname>/
```

作業記録には、change ID、Approval ID、ChangeSet／device group／resolved target hash、plan hash、
forward / rollback config、device応答ログ、before / after / rollback Snapshot、health結果、save結果を
関連付けて保管します。

## 保存済み inspection から事前計画を作り、作業時に再計画する

Web の「Overlay 変更計画」で「保存済み inspection／after／rollback」または「機器別の最新収集データ」
を選び、対象・変更内容を確認して準備計画を作成します。事前承認はできますが、直接投入はできません。
inspection の FAIL／UNKNOWN は準備用途では参照できますが、Config の不足や競合は解消が必要です。

事前承認後は変更予約を取得し、「作業を開始して排他を保持」を押すと **Overlay 作業** ページへ移動します。
このページのタブで、Before 収集 → 重複確認・投入内容確認 → 設定投入 → After → 差分確認・設定保存・完了の順に進みます。
タブの切替だけでは実行せず、各工程で対象・内容を確認して明示実行します。
「重複確認・投入内容確認」で新しい before から再計画し、「準備計画との差分」で投入・復旧 Config を確認します。
一致する場合は「作業前チェック・事前承認を引き継ぐ」、差分がある場合は再承認を実施します。
Before の FAIL を利用する場合は、この工程で根拠を確認したチェックと理由を入力します。UNKNOWN は投入許可の代わりにできません。

再読込時は URL の `overlay_work` とサーバーの記録から作業を復元します。実行中の処理は再送しません。
再ログイン後の機器アクセスは既定で収集済みデータのみです。作業担当者が「保持中の作業を再開」を明示実行します。
別の Project・Fabric を選択した場合は操作を保留し、作業の対象を変更しません。
失敗・応答不明時は「切り戻し対応」で状態とログを確認し、許可された rollback・復旧確認・保存を個別に実行してください。
保存が完了したら「完了確認・変更排他を返却」で再認証して排他を返却します。保存成功と排他返却は別の状態です。

CLI では `prepare-plan --reference-input` の成果物 `plan/preparation-baseline.json` を比較元にします。
次はファイル名を揃えた例です。`desired.yaml` の change ID は新規取得した before のものに合わせます。

```bash
alred overlay-change plan --change-set desired.yaml --operations-root operations --preparation-baseline preparation-baseline.json
```

比較元の hash と形式を検証し、入力および生成 Config の差分を承認対象へ保存します。
古い before では実行用計画を作成できません。元の準備計画を上書きしません。
`approve-preparation` で事前承認し、任意の `start-work --work-lease` で共通機器排他を保持できます。
新しい before から上記の再計画後、`verify-preparation --advance-approval` で承認の一致・期限を検証します。
排他を使った場合は収集・検証・投入・保存にも同じ `--work-lease` を指定し、最後に `finish-work` で返却します。
差分を再承認する際は通常の `approve` にも同じ `--work-lease` を付け、排他を保持したまま新しい計画へ引き継ぎます。
Web の事前承認は Web の IAM 検証を必要とするため、CLI で直接承認を引き継ぐことはできません。
各操作の引数は `alred overlay-change --help` から確認してください。

### WebUI の工程 5：判定・差分・FAIL の受入

「差分確認・設定保存・完了」では、機器の正常性と Overlay の設定一致・稼働・影響を別々に表示します。
詳細を開くと確認項目、判定、既存異常／新規悪化、理由・コマンドを確認できます。
show 原本の根拠は同じ画面下の Checklist から確認してください。
「VNI 前後差分の詳細」「Config 前後差分（機器別）」も確認してください。
Config 差分はコメント・空行と秘密値を除去した比較で、全行を計画と自動照合した判定ではありません。

全 PASS（および従来の WARN）は追加承認不要です。機器状態の FAIL を許容する場合は、
確認チェック、理由、自分の Web ログインパスワードを入力し「再認証して FAIL を受け入れる」を実行します。
機器用 SSH パスワードとは別です。対象範囲の Overlay 承認権限・承認 policy が適用されます。
受入だけでは設定保存しません。下の設定保存操作を明示的に実行してください。

UNKNOWN、収集・解析不完全、設定不一致・競合、識別不一致等の FAIL は受入できません。
対象外の理由を表示するので、根拠を確認し、問題を解消して After を再収集してください。
After を再収集した場合は以前の受入は失効します。元の FAIL と受入理由は履歴として保持します。

### 切り戻し後の終了方法

作業ページの「切り戻し対応」で切り戻し後の正常性確認を実行し、
「切り戻し結果・Before 比較・終了」を開きます。機器別の Config 復元一致、
Before との Config 差分、正常性の全項目、機器・コマンドを選んだ事前ログとの比較を確認できます。

- **保存して終了**：終了方法で選択し、表示される既存の保存操作を実行します。
  機器認証と保存前の確認を通し、全台の保存成功を確認してから「作業を終了・排他返却」を実行します。
  保存操作と作業終了は別々の明示操作です。
- **保存せず終了**：保存を送信せず、結果の確認チェック・理由・Web パスワード再認証で終了します。
  投入後に保存していた場合は、startup Config に投入内容が残る可能性を確認してください。
- 正常性に WARN／FAIL／UNKNOWN が残る場合は、**未解決事項を残して終了・排他返却**となります。
  全設定対象の Config 復元が確認できることが前提です。正常性が PASS になったことを意味せず、
  元の判定・ログ・理由を保持します。この終了によって保存制限が解除されることはありません。

設定不一致、原本不明、再収集途中、実行中・結果不明 Job、機器 lock／hold がある場合は終了できません。
終了記録後に排他返却が失敗した場合は「終了確認・排他返却を再試行」で再認証してください。
設定投入や保存は再送しません。終了後は同じ作業への機器操作を再開せず、新しい作業として計画します。

### 作業後のログ・実績を確認する

WebUI の「設定変更・保存 → 承認・投入・rollback → 作業実績」を開きます。
「作業・比較結果を開く」から作業ページへ戻り、各工程の比較・判定を確認できます。
「各工程の結果・ログ」では retry も含む工程を選び、従来と同じ結果表示・成果物取得を使います。
単独の収集 Job はこの一覧に含めず、「実行履歴」から確認します。

管理者は「alred 設定 → 作業実績の保持」で最低保持日数を設定できます。
既定 365 日、0 は無期限です。現時点では期間経過を表示するだけで、作業原本は自動削除しません。
収集 Operation の圧縮・削除設定は「データ管理 → 保存データ管理」で別に管理します。

切り戻しは未投入なら不要です。投入後は機器ごとに固定 Before、最新 After、直前の
running-config を比較し、既に一致する機器は `NO_CHANGE` として逆 Config の送信を省略します。
機器状態が不明な場合や After から変化している場合は停止します。送信省略後も
切り戻し後の収集・比較を実施してから作業を終了してください。


## 保存せず作業を終了する

After と設定差分を確認して保存せず終了する場合は、共通の終了処理を使用する。
未解決の機器状態 FAIL は受入証跡が必要で、UNKNOWN・設定不一致を免除する操作ではない。

```bash
alred overlay-change complete-without-save \
  --operations-root operations \
  --change-id CHG-2026-00123 \
  --confirm-change-id CHG-2026-00123 \
  --reason 'After と設定差分を確認し、保存せず終了する'
```

この操作は設定を保存しない。running Config は残るため、機器の再起動で失われ得る。
終了後は元承認の開始済み特例を再利用できない。Web で切り戻す場合は、切り戻し専用の再承認と
新しい変更予約を取得して「切り戻し対応」を開く。固定逆設定と現在 Config の照合は維持する。
完了前に対象 Operation の実行状態と保存状況を確認してください。
