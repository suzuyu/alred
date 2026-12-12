# IP・VNI・VLAN のプール設定と予約

この機能は保存済み Config と予約台帳から候補を選びます。Ping による空き判定や機器設定の自動投入ではありません。
Project の公開台帳と共通 Config 保存元を準備し、管理外の手動利用がない専用範囲を設定してください。
観測が不足すると自動予約を停止します。画面の取得元と不足理由を確認して収集・解析を見直してください。

## WebUI

1. admin で `IAM と管理 → IP・VNI・VLAN 管理` を開き、対象 Fabric の VNI 範囲・除外と VRF の IP プールを設定します。VLAN は別タブの「VLAN 割当方針」に集約しています。
   複数範囲、IPv4／IPv6 別の CIDR・許可 Prefix を指定できます。変更内容・理由を確認し、再認証して保存します。
2. `トポロジー → VNI-MAP・構成資料 → IP アドレス管理` で VRF → CIDR → セグメントを確認します。
   一覧への切替、AF・状態・検索、CSV／Markdown 取得、取得日時(JST)と根拠の参照ができます。
3. 対象 Fabric の編集者以上で `L2VNI/L3VNI 変更管理 → 作成` を開き、対象機器と自動アサイン条件を指定します。
   候補を確認し、理由を入力して予約すると VLAN・VNI・Gateway が入力へ反映されます。
   vPC ペアは両機を選んでください。予約した値と対象は固定し、変更したい場合は先に解除します。
   画面を開き直した場合も、保存済みの未投入予約を選んで対象と入力値を復元できます。
4. `予約・割当一覧` で状態を確認します。未投入予約は admin または現在も編集権限を持つ予約本人が解除できます。
   計画使用中では、計画取消の明示確認後に解除します。設定投入後の解放には作業ごとの復元・撤去証跡が必要です。

### 新規 L2 の切り戻し後に希望配置と割当を取り消す

1. 元の作業で「切り戻し対応」を開き、全配置の切り戻し後の正常性確認を実施します。Before との Config 一致を確認します。
2. 「IAM と管理 → IP・VNI・VLAN 管理 → 予約・割当一覧」で、作業で使用した割当 ID の行を開き、「切り戻した L2 の管理を取り消す」を選びます。
3. 対象と理由を確認し、「全対象の切り戻しを確認し、この希望配置と割当を取り消します」にチェックを入れ、「希望配置の取消と割当解放を確定」を押します。

単独で新規作成した VRF／L3VNI は、同じ一覧の「切り戻した VRF／L3VNI の管理を取り消す」から操作します。表示された VRF 名・L3VNI・transit VLAN・対象機器を確認します。VRF の IP 割当プールは独立して管理します。確定時に元作業の原本、全配置の復元、他の配置・予約からの参照を再照合します。
成功すると希望状態に取消の revision が追加され、対象の割当が `released` になります。別の利用や不完全な復元が見つかれば、確認理由を表示して割当を保持します。

先行作業の設定を保存せずに次の作業を始めた場合も、同じ画面から後続作業の割当を取り消せます。
後続作業の Before と切り戻し後の両方で `show running-config`、`show startup-config`、Running／Startup の比較結果を取得してください。
ツールは Running 同士・Startup 同士を照合し、両方から返却対象が消えたことを確認します。残る未保存差分は、L2 または VRF／L3VNI を単独で新規作成し、割当を保持している先行作業の承認済み Config、投入後の原本、「保存せず終了」の記録と照合します。
原本が不足する場合や手作業の設定変更が混じる場合は、割当が保持されます。

VRF／L3VNI の作成では IP プールは任意です。admin は作成画面から同じプール編集フォームを開けます。
「VRF／L3VNI を単独で新規作成する」では「希望 L3VNI」に番号を入力できます。空欄の場合は許可範囲の空き若番を選びます。指定番号が使用中の場合は候補の確認時に理由を表示します。
編集者は登録済みプールを使います。プール未設定でも手動の VRF／L3VNI 作成は可能です。
プール保存だけでは SVI・Gateway・機器上の VRF は作りません。
after／最新 Config からの準備計画では予約を保持し、before からの実行用計画で正式に結び付けます。

### 従来型 L3VNI を別の Leaf に配置する

「IAM と管理 → IP・VNI・VLAN 管理 → VLAN プール・割当方針」で「従来型 L3VNI の配置追加」の
「既存 VLAN の再利用を許可する」を選び、専用の VLAN 範囲と利用ロールを保存します。
例えば L2 用が 100～299、既存 VRF の L3 VLAN が 300 なら、Fabric 許可範囲に 300 を含め、
従来型 L3VNI 用に 300 を指定します。希望状態の追加配置候補では既存と同じ VLAN を指定します。
予約時に元の配置と Config、追加先の空き、vPC の両系、他の配置・予約を確認します。
VLAN を使用しない L3VNI の配置追加にはこの設定は不要です。

新規 VRF にも従来型を使う場合は、同じ方針で「この範囲を新規 VRF の transit VLAN にも使う」を有効にします。
利用を許可された担当者は「VRF／L3VNI を単独で新規作成する」で「従来型 L3VNI の transit VLAN」に番号を入力します。
VRF 名、L3VNI、transit VLAN、対象機器を候補で確認して予約してください。VLAN は Fabric 全体で保護します。

初めて従来型 L3VNI の transit VLAN を予約すると、Project の割当台帳が schema 5 に更新されます。既存の台帳を共有している場合は、次の順に移行してください。

1. 共有 Project を開くすべての WebUI、worker、定期実行の CLI を特定し、処理中の予約・投入を確認します。新規の書き込みを止め、該当するプロセスを schema 5 対応版に更新します。
2. 公開台帳と割当台帳を含むバックアップを取得します。別ディレクトリに復元し、Project ID、公開世代、割当 revision、予約・監査履歴が移行前と一致することを確認します。[バックアップと隔離復元](../common/WEBUI_BACKUP.md)
3. 割当候補を表示し、対象機器と番号を確認して予約します。移行を行うのは予約確定時です。台帳を再度開き、新しい予約と既存の使用中予約を確認します。試験用の未使用予約は通常の返却操作で返却します。

移行後に旧版での利用を再開すると台帳を開けません。番号を返却した後も schema 5 と監査履歴は保持されます。移行後の更新がある場合、移行前のバックアップを共有元に戻すと、その期間の割当・監査記録を失います。

CLI の同等操作は `project allocations preview`／`reserve` の要求ファイルに `transit_vlan` を指定します。

### L2 の VLAN 方針と申請時予約

VLAN の新規自動割当には、管理者が Fabric の `VLAN 割当方針` を保存する必要があります。
未設定なら割当を停止し、旧 VLAN 範囲へフォールバックしません。VNI・IP は「割当プール」で設定します。
旧 VLAN 項目を含むプール YAML は保存できません。旧設定を新方針へ自動変換せず、範囲・除外・権限を確認して保存してください。
既存予約・履歴は保持します。VLAN 方針の保存や VNI・IP プールの更新だけで予約は解放されません。

1. `IAM と管理 → IP・VNI・VLAN 管理 → VLAN プール・割当方針` でフォームまたは YAML を編集します。
   公開台帳の機器からなる Device Group 定義を参照し、Fabric 範囲、グループ範囲、既定方式と許可ロールを設定します。
   既存方針の変更では「既存割当への影響を確認」を実施し、理由・本人確認で保存します。
2. Overlay の自動アサインで対象機器・方式を選びます。グループ方針は複数選択可能です。
   機器別 VLAN・保護範囲・空きを確認し、「未予約のまま計画へ反映」で計画を作ります。
   この時点では他の申請によって空きが変わる可能性があります。
3. 計画から「承認を申請」を実行すると、固定した候補のまま一括予約します。
   競合時は自動で別番号にせず停止します。候補を再取得して計画内容を確認してください。
   事前確保が必要な場合だけ「先に予約する（任意）」を使用します。
4. 番号一覧は折りたたみを開いて絞り込めます。基本統計は方式ごとの集合計算です。
   「予約・希望のみ」は実機での使用確認を意味しません。不明の場合は Config を確認します。
5. Config 取込済み L2 は `VNI-MAP → Overlay 資源・希望状態` の詳細で「VLAN の継続割当方針」を開きます。
   影響を確認して関連付けた後、配置追加候補で既存番号の維持・新しい単位の採番を確認します。
   YAML 候補と解決された番号が異なる場合は、表示内容に合わせて候補を修正して再確認します。

未予約で画面を破棄した場合の解除操作は不要です。先行予約と申請済み予約は別扱いです。
申請済み計画は未投入の取り下げ手順で取消します。使用中・結果不明の保護は自動解放しません。
取り下げ時に「割当予約も解放」を選ばなかった場合は、番号・アドレスを保持します。
`L2VNI/L3VNI 変更管理 → 計画・承認 → すべての計画` の取り下げ済み行で次を選べます。

- **予約を解放**：対象予約を確認し、理由と自分のログインパスワードを入力して解放します。
- **予約を引き継いで再計画**：元の入力・設定対象・未使用予約を計画作成画面へ渡します。
  参照データを選び直し、入力確認・計画作成・承認申請を実施します。元の承認と変更排他は引き継ぎません。
  この画面を開くだけでは予約を変更しません。予約が他の計画で使用中、または解放済みなら停止します。
  希望状態の候補から作った計画は希望状態の編集画面で作成し直してください。


追加配置では、その申請の増分だけを解放し、以前からの統一保護範囲を残します。

CLI の未予約候補と統計は、例えば次の入力を使用します（機器名・Fabric は置き換えてください）。

```yaml
request:
  fabric_id: example-fabric
  targets: [leaf-a1, leaf-a2]
  count: 1
selection:
  mode: vpc_pair
```

```bash
python alred.py project allocations vlan-preview --project-dir ./projects/example --request ./vlan-request.yaml
python alred.py project allocations vlan-statistics --project-dir ./projects/example --request ./vlan-request.yaml
python alred.py project allocations vlan-submit --help
```

`vlan-submit` は同じ Project の固定 Operation と候補ファイルを照合して申請します。
CLI は Web を必要とせず、機器への接続・設定投入・保存はこの操作では行いません。
新規 L3VNI を同時に追加する場合は、従来の L3 作成と新方式の L2 割当を分けてください。

### 複数 Fabric で IP プールを共用する

1. 各 Fabric の設定にローカル VRF を登録し、保存済み Config を用意します。
2. admin で Project の全体範囲を選び、`IP・VNI・VLAN 管理 → 共有アドレス空間` を開きます。
3. 共有名・ID、参加 Fabric／VRF、共通 IPv4／IPv6 の範囲・除外・許可 Prefix を指定します。
   ローカルの管理 CIDR・除外を共通側へ保持してください。確認後、理由と再認証で保存します。
4. Overlay では従来どおり作業対象の Fabric・VRF を選んで予約します。別の参加 Fabric の
   使用済み・予約済み subnet も空き判定へ含まれます。対象機器は自動追加しません。

L3VNI が同じでも自動共有しません。異なる L3VNI や VRF 名でも明示関連付けできます。
例えば ADC の `tenant-a / 50001` と BDC の `customer-a / 60001` を一つの共通 IP プールで管理できます。
これは DSVNI の設定投入・疎通確認を行う操作ではありません。

共有後は中央の IP 設定を使用し、Fabric 側では IP 範囲を編集できません。
初期版は所属の変更・共有空間の削除に対応していません。有効な予約がある VRF の初回統合も拒否します。
未投入で解除可能な予約は先に解除し、使用中・投入中・結果不明を強制解除しないでください。
同じ CIDR の既存観測は占有として扱いますが、正当な L2 延伸か誤重複かは自動判断しません。
共有登録後の台帳は新しい schema を使用するため、CLI／Web とも今回の対応版を使用してください。
旧 binary は台帳を開かずエラーで停止します。台帳を手編集して version だけ戻さないでください。

## CLI

WebUI の起動は不要です。同じ Project directory を指定すると同じ台帳を使用します。
設定値は対象 Fabric の `settings` で確認し、予約前に `preview` で候補を確認してください。
画面の「同等の CLI」は入力ファイルを含むコピー可能なコマンドです。

```bash
alred project allocations status --project-dir .
alred project allocations status --project-dir . --include-observed
alred project allocations settings --project-dir . --fabric-id site-a-service
alred project allocations preview --project-dir . --request allocation-request.yaml
```

以下の `preview`／`reserve` は L3VNI 単独作成用です。L2 は `vlan-preview` を使用します。
L2 のオプションは `alred project allocations vlan-preview --help` で確認できます。
`allocation-request.yaml` の Fabric ID、作成する VRF ID、公開台帳の機器名へ置き換えてください。

```yaml
fabric_id: site-a-service
vrf_id: tenant-a
targets: [leaf01, leaf02]
count: 0
new_l3vni: true
```

候補に返された revision と hash を確認して予約します。途中で別の変更があれば再確認してください。

```bash
read -r -p '候補の revision: ' ALRED_ALLOCATION_REVISION
read -r -p 'candidate_hash: ' ALRED_ALLOCATION_HASH
alred project allocations reserve --project-dir . --request allocation-request.yaml \
  --expected-revision "$ALRED_ALLOCATION_REVISION" --candidate-hash "$ALRED_ALLOCATION_HASH" \
  --reason 'L3VNI 作成の予約'
```

計画に紐づかない予約の解除は `release`、未投入計画の取消は `cancel-plan` を使用します。
両方とも `--reservation-id`、`--expected-revision`、`--reason` が必要です。
取消は解除を兼ねません。取消結果の revision を使って解除してください。

共有アドレス空間は同じ CLI で設定します。次の YAML の Fabric／VRF ID は登録済みの ID に
置き換え、既存の管理範囲・除外を保持する内容にしてください。

```yaml
name: Tenant A 共通 IP
members:
  - fabric_id: site-a-service
    vrf_id: tenant-a
  - fabric_id: site-b-service
    vrf_id: customer-a
ipv4_ranges: [10.10.0.0/16]
ipv4_exclusions: [10.10.0.0/24]
ipv4_prefixes: [24, 25, 26, 27, 28]
ipv6_ranges: ["2001:db8:10::/48"]
ipv6_exclusions: []
ipv6_prefixes: [64]
```

`shared-address-space.yaml` へ保存し、現在の revision を確認して適用します。

```bash
alred project allocations status --project-dir . --include-observed
read -r -p '確認した revision: ' ALRED_ALLOCATION_REVISION
alred project allocations address-space --project-dir . --space-id tenant-a \
  --file shared-address-space.yaml --expected-revision "$ALRED_ALLOCATION_REVISION" \
  --reason 'ADC と BDC の IP プールを共通管理'
alred project allocations address-space --project-dir . --space-id tenant-a
```

## VLAN 割当方針と YAML 編集

「IAM と管理 → IP・VNI・VLAN 管理 → VLAN プール・割当方針」で、Fabric の許可範囲・既定方式、
プールと許可ロール、Device Group ごとの範囲・方式、複数グループの共通ルールをフォーム入力できます。
Device Group は公開台帳の機器からなる保存済み定義を選択します。
作成・編集は「IAM と管理 → 機器台帳 → Device Group 設定（フォーム・YAML 編集）」を開きます（admin）。
「編集する定義・保存先」で Fabric を選び、グループ名・対象機器・子グループを入力してください。
YAML は「YAML を直接編集」から検証してフォームへ反映できます。
「検証・差分を確認」後に理由・本人確認を入力し、「確認した定義を保存」を実行します。
VLAN 割当方針を開き直すと候補へ反映されます。グループ保存だけで機器台帳の再公開は不要です。

Fabric の保存先は `fabrics/<Fabric ID>/device-groups.yaml`、共用は `settings/device-groups.yaml` です。
同名グループでも保存元が異なれば別の候補です。既存の割当方針が参照するグループを変更した場合は、
割当方針で影響を確認して保存するまで新規割当を保留します。既存の予約は解放しません。
グループの個別範囲を指定しなければ Fabric の既定範囲を使います。
方式のプールを「この方式を許可しない」にすると、その方式での割当はできません。

「VNI・IP 割当プール」タブで「この Fabric のプールを編集」を開くと、既存フォームに加えて
「割当プール（YAML 表示・直接編集）」を利用できます。VLAN 割当方針にも同じ編集機能があります。

1. フォーム入力を YAML で確認するか、YAML を直接編集します。ダウンロードもできます。
2. 直接編集した場合は「検証してフォームへ反映」を押します。この時点では保存しません。
3. 変更内容を確認し、理由・本人確認を入力して保存します。既存 VLAN 方針の更新では影響確認も必要です。

未反映の YAML がある間は古いフォームの内容を保存できません。「YAML の編集を破棄」で元の入力へ戻せます。
YAML のコメント・書式は再表示時に整形されます。共有 IP プールの変更は「共有アドレス空間」で行います。
VRF 作成中に開いた IP プール画面では、YAML もその VRF の IP 設定だけが対象です。

「Overlay 自動アサイン」は、Overlay 変更計画画面の「IP・VNI・VLAN を自動アサイン」です。
ここで管理した割当方針・プールを使い、候補を作成します。候補取得だけでは予約しません。

## 制約と確認範囲

- VNI は Project 全体、IP は Fabric 内 VRF または明示した共有アドレス空間を管理単位とします。
  VLAN は Fabric 内の割当方針に従い、vPC ペア・Device Group・共通ルール・Fabric の単位で保護します。
  別 Fabric へ既存 subnet／VNI を展開する DCI 操作は後続です。
- 使用済みの割当は、撤去を確認した作業または上記の新規 L2 の切り戻しに基づき、明示的に解放します。個別端末 IP の貸出は未対応です。
- 自動管理プール内の Overlay 値は予約から反映します。直接 Config 投入・外部ツールでの利用を
  全て捕捉する機能ではないため、専用プールの手動利用を避け、外部変更後は Config を再収集してください。
- `.alred/resource-allocation.sqlite3` に設定・予約・履歴を保存します。削除すると二重割当の危険があるため、
  手動で消さず [バックアップ](../common/WEBUI_BACKUP.md)に含めてください。
- 1000 台規模の性能・実機投入での受入は別途確認が必要です。自動試験は合成 Config と仮想接続で行います。

## 初回の VLAN 方針保存で影響確認を求められた場合

旧方式の予約・使用済み割当が残る場合は、初回設定でも影響確認が必要です。
「VLAN プール・割当方針」で変更理由を入力し、「既存割当への影響を確認」を押してください。
「保持する既存割当」に表示される予約 ID・状態・VLAN・保護対象を確認し、
本人確認パスワードを入力して「確認した方針を保存」を実行します。
既存予約を取り下げたり、使用済み割当を解放したりする必要はありません。

番号・保護範囲・計画との紐付けはそのまま残り、新規採番でも重複を防止します。
既存番号が新方針の範囲外でも、その番号を解放する操作にはなりません。
確認後に予約や観測が変わった場合は影響を再確認します。機器 ID の未解決や観測不足は、
台帳・収集結果を修正してから再確認してください。


## Overlay 用 VLAN とその他の VLAN の区別

「VLAN プール・割当方針」の各プールに「用途：Overlay L2VNI 用」を表示します。
新規プールの YAML は `purpose: overlay_l2` です。省略された既存方針も同じ用途として扱い、
保存済み予約・固定版を自動変更しません。非 VNI 用の割当機能は未対応です。

例えば Overlay 用を `100-199`、`300-399` とし、その他の用途を `200-299` で運用する場合は、
Overlay 用プールに `200-299` を含めないでください。すべての Overlay プールから禁止したい
番号は「Fabric 除外 VLAN 範囲」へ指定します。プール個別の除外はそのプールにだけ適用します。
範囲・除外は対応する親範囲内に指定します。

用途は割当単位とは別なので、vPC ペアや Device Group の選択方法は変わりません。
既に同じ機器で使用・予約されている VLAN は、VNI に紐付かないものも重複確認に含めます。
VNI 番号と VRF の IP レンジは隣の「VNI・IP 割当プール」で設定してください。
