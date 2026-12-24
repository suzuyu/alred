# Network Diagram Generation

## 1. 目的

`generate-network-diagram` は 1 つの固定 source から link 正規化と診断、Physical／Underlay／EVPN／Overlay Service の生成、
canonical model／CSV／draw.io／Manifest の公開までを一括実行する。Evidence Package、external running config import、Operation、
confirmed CSV／Containerlab YAML を source にできる。隔離環境では Evidence Package を標準経路とする。

Evidence Package を使用する最短手順は [Quick Start](01_QUICK_START.md)、個別の Mermaid／Graphviz／draw.io renderer は
[Diagram Rendering](03_DIAGRAM_RENDERING.md) を参照する。

## 2. Evidence Package の標準 command

主要 4 view、TD／LR の multi-page draw.io、全 Overlay Service Detail を生成する。

`evidence-package import` 済みの最新 package を使用する最小 command は次のとおりである。

```bash
alred generate-network-diagram
```

source を省略すると `imported-evidence/latest` を検証して使用する。過去世代または別 directory を使用する場合は
`--evidence-package <imported-package-directory>` を明示する。

```bash
alred generate-network-diagram \
  --evidence-package imported-evidence/<package-id> \
  --all-graph \
  --all-overlay-details \
  --overlay-detail-format markdown,drawio
```

`generate-network-diagram` と内部の `normalize-links` は device access を行わない。Package Manifest から inventory、running config、
任意 LLDP、mappings、description rules、roles、sites を解決する。隔離環境の local `raw/` を暗黙に混在させない。

## 3. 一括処理

1. archive import 時に検証済みの Package Manifest と artifact hash を確認する。
2. 共通 `normalize-links` を 1 回実行し、canonical links と LinkDiagnostics を生成する。
3. 再生成した canonical links と Package 同梱結果の semantic hash を照合する。
4. LinkDiagnostics を Physical／Underlay edge へ関連付け、`mismatch-links.md` を生成する。
5. 固定 running config と任意 operational output から Underlay、EVPN、Overlay Service model を生成する。
6. staging directory で schema、Manifest、artifact hash を検証する。
7. 全成果物がそろった場合だけ output directory へ atomic publish する。

canonical links が一致しない場合は diagram を公開しない。収集されていない address、session、route state を role や hostname から
推測して補完しない。

VNI の表形式一覧は Network Operations の [VNI Map Guide](../network-ops/09_VNI_MAP_GUIDE.md)を参照する。
Overlay Service diagram と model は service 間関係と placement の可視化を担当し、VNI 一覧の正本にはしない。

## 4. View ごとの evidence

| View | 主な evidence | evidence 不足時 |
|---|---|---|
| Physical | LLDP、interface description、inventory | 片方向 link は candidate とする |
| Underlay | running config の Loopback、接続 interface、Underlay BGP | address や RR を推測しない |
| EVPN | BGP L2VPN EVPN neighbor、peer template、RR client、Router ID、NVE source、任意 summary | config だけなら `configured`、operational state は推測しない |
| Overlay Service | VRF、L2VNI／L3VNI、RD／RT、VTEP／NVE、任意 Type-5／VRF route | policy は `configured`、運用状態は `unknown` とする |

Overlay Service の route 到達性は、対応する Type-5 と destination VRF route が同じ固定 source にある場合だけ `verified` または
`degraded` と判定する。

## 5. 主な option

| Option | 動作 |
|---|---|
| `--all-graph` | Physical／Underlay／EVPN／Overlay Service の TD／LR、Topology Confirmed Links、Topology Defined Roles を 10 page draw.io にまとめる |
| `--directions TD,LR,BT,RL` | `--all-graph` と併用し、反転方向を含む 18 page を生成する |
| `--all-overlay-details` | Detail 上限を解除して全 service を選択する |
| `--overlay-detail-format markdown,drawio` | service Detail を Markdown と draw.io の両形式で生成する |
| `--overlay-detail-limit <count>` | selector 未指定時に生成する Detail 件数を制限する。既定は 20 件 |
| `--site`／`--vrf`／`--l2vni`／`--l3vni`／`--service` | Detail 対象を union で選択する |
| `--output-dir <directory>` | 固定成果物の公開先を変更する |
| `--input <file>` | `imported-evidence/latest` の既定選択を使わず、confirmed CSV または Containerlab YAML を直接入力する |
| `--link-diagnostics <file>` | 直接 CSV／Containerlab 入力で既存の `link-diagnostics.yaml` を使用する |
| `--no-overlay-service` | Overlay Service を除外した 8 page を生成する |
| `--no-group-by-role`／`--no-group-by-site` | role grouping または自動 site grouping を無効化する |
| `--include-dci-boundaries` | Project の保存済みカタログ、または境界情報を含む検証済み Evidence Package から、登録済みの管理外 PE・閉域参照を物理構成図へ追加する |

`--all-overlay-details --overlay-detail-format markdown,drawio` は全 VRF の両形式を生成する。大規模環境で review 対象が限定される場合は、
`--service <site>/<vrf>` または他の selector と別の `--output-dir` を使用する。

```bash
alred generate-network-diagram \
  --evidence-package imported-evidence/<package-id> \
  --service site-1/tenant1-vpc1 \
  --overlay-detail-format markdown,drawio \
  --output-dir output/overlay-tenant1
```

`--vrf tenant1-vpc1` は複数 site の同名 VRF を union で選択する。1 service に限定する場合は canonical service ID の
`--service <site>/<vrf>` を使用する。

## 6. Grouping と draw.io layout

role grouping は既定で有効である。Package 内の inventory または `sites.resolved.yaml` から 1 台以上の site を解決できる場合は、
site grouping も自動的に有効になる。service ID の site は hostname prefix ではなく `site_detection` の key である。

Mermaid の既定方向は `TD` である。draw.io の EVPN LR は Spine 右側から Leaf 左側へ session edge を接続する。
Overlay Service Summary は route leak adjacency の最大次数 service を hub とし、TD は hub 上段／spoke 下段、LR は
hub 左列／spoke 右列へ配置する。逆方向 route leak は 2 lane に分離する。この layout は自動動作であり option は不要である。

## 7. 全生成物一覧

`generate-network-diagram` が生成する成果物は次のとおりである。Evidence Package 使用時の再生成検証用 file も含む。

| 生成物 | 生成条件 | 内容 |
|---|---|---|
| `links_confirmed.csv` | 常時 | 複数 evidence で確認できた canonical link |
| `links_candidates.csv` | 常時 | 片方向または未確定の review 対象 link |
| `link-diagnostics.yaml` | 常時 | coverage、不整合、警告、未評価 claim、影響 device、未解決 peer reference、非相互 description の逆方向比較 evidence を含む schema 付き結果 |
| `mismatch-links.md` | 常時 | Summary、Affected Devices、mismatch、warning、unknown、未解決 peer reference、および診断ごとの期待値／実測値／差分理由。未評価 claim は Summary の件数だけを表示 |
| `normalized-links.regenerated.csv` | Evidence Package 使用時 | Package の固定 source から再生成した confirmed link |
| `link-verification.json` | Evidence Package 使用時 | Package 同梱 link と再生成 link の semantic hash 検証結果 |
| `normalization-manifest.yaml` | Evidence Package 使用時 | normalizer version と検証済み semantic hash |
| `topology-graph.md` | 常時 | Physical topology の Mermaid |
| `topology_underlay.md` | 常時 | Underlay address／session の Mermaid |
| `topology_evpn.md` | 常時 | EVPN RR／VTEP／session の Mermaid |
| `evpn-control-plane-model.yaml` | 常時 | EVPN node、session、diagnostic の canonical model |
| `evpn-session-links.csv` | 常時 | EVPN session の review 用一覧 |
| `topology_overlay_service.md` | Overlay Service 有効時 | VRF／VNI／route leak の Mermaid Summary |
| `overlay-service-model.yaml` | Overlay Service 有効時 | service、placement、route leak の canonical model |
| `overlay-service-links.csv` | Overlay Service 有効時 | 有向 route leak の review 用一覧 |
| `overlay-services/*.md` | Overlay Service Detail で `markdown` を選択時 | VRF 単位の設定・RT・placement Detail |
| `overlay-services/*.drawio` | Overlay Service Detail で `drawio` を選択時 | VRF 単位の編集可能な Detail |
| `topology-graph.drawio` | `--all-graph` 未指定時 | `--direction` で選択した単一 view の draw.io |
| `topology-graph-all.drawio` | `--all-graph` 指定時 | 4 view × TD／LR、Topology Confirmed Links、role 定義済み node だけの Topology Defined Roles を収容する 10 page draw.io。confirmed-only page は非表示診断がある場合に分類別件数と `mismatch-links.md` への参照を警告表示 |
| `network-diagram-manifest.yaml` | 常時 | source、実効 option、入力・成果物 hash、Detail 選択結果 |

`--no-overlay-service` 指定時は Overlay Service Summary、model、CSV、Detail を生成しない。Detail の生成件数と形式は
selector、`--overlay-detail-limit`、`--all-overlay-details`、`--overlay-detail-format` によって変わる。

## 8. 生成後の確認

最低限、次を確認する。

```bash
test -f output/links_confirmed.csv
test -f output/links_candidates.csv
test -f output/link-diagnostics.yaml
test -f output/mismatch-links.md
test -f output/link-verification.json
test -f output/topology-graph.md
test -f output/topology_underlay.md
test -f output/topology_evpn.md
test -f output/evpn-control-plane-model.yaml
test -f output/topology_overlay_service.md
test -f output/overlay-service-model.yaml
test -f output/topology-graph-all.drawio
test -f output/network-diagram-manifest.yaml
test -d output/overlay-services
```

`mismatch-links.md` で evaluation status、影響 device、対象 link、期待値／実測値／差分理由、片方向だが未評価の claim を確認する。`network-diagram-manifest.yaml` で source、
実効 option、LinkDiagnostics の result／件数、input／artifact hash、Detail の generated／omitted service ID を確認する。
成果物の意味と troubleshooting は [Output and Troubleshooting](04_OUTPUT_AND_TROUBLESHOOTING.md) を参照する。

## 9. Graphviz を追加生成

一括処理後の検証済み CSV と Package 内の解決済み metadata を個別 renderer へ渡せる。

```bash
alred generate-graphviz \
  --input output/links_confirmed.csv \
  --input-candidates output/links_candidates.csv \
  --hosts imported-evidence/<package-id>/inventory/hosts.resolved.yaml \
  --roles imported-evidence/<package-id>/policy/roles.resolved.yaml \
  --sites imported-evidence/<package-id>/policy/sites.resolved.yaml
```


### バックアップから復元した後の再生成

「トポロジー」→「接続情報・構成図」では、選択範囲を含む、利用可能な最新の成功結果を表示します。
バックアップに構成図が含まれなかった場合も実行履歴は残ります。再収集だけでは構成図は更新されません。

1. 「一括更新」で入力元に「最新の保存済みデータから更新」を選びます。
2. 対象機器と選択台数を確認し、「入力と対象を確認」を押します。
3. 入力と対象を確認して「構成図を生成」を押し、新しい図を確認します。生成時に機器への接続は行いません。

保存済み構成図の取得に失敗しても、機器を選択できれば再生成できます。
機器一覧の取得に失敗した場合は、少し待って「入力と履歴を再読み込み」を押してください。
失敗が続く場合は、表示されたエラーコードと `request_id` を控えてください。

### 機器 ID が未確定で生成できない場合

収集が成功しても、公開台帳で機器 ID が決まっていないと、収集結果をその機器に対応付けられません（`COLLECTION_INDEX_IDENTITY`）。「一括更新」の「対象機器」でホスト名と理由を確認します。「描画対象 Fabric（複数選択）」には Fabric 未所属の機器も表示されます。

- 一部の機器だけでよければ「未確定の機器を対象から外す」を押し、残った対象と入力を確認して生成します。Fabric 条件を変更したときは対象を再確認してください。対象外の機器や接続の有無はこの図から判断できません。
- 全台が未確定の場合や全体図が必要な場合は、[機器台帳を訂正](../common/PROJECT_WORKSPACE.md#機器台帳の登録間違いを訂正する)して公開します。収集結果が登録されなかった対象を再収集し、「最新の保存済みデータから更新」で生成してください。

### 物理構成図のみの生成

`--physical-only` を指定すると物理 Mermaid／draw.io と接続診断だけを生成し、
Underlay／EVPN／Overlay の解析は行いません。Web の「接続情報・構成図」も、論理図を選択しない既定の生成ではこの指定を使います。
BGP／EVPN コマンドが未対応の機器を含んでいても、そのログの解析失敗で物理図生成を止めません。
不整合な物理接続は従来どおり診断・赤線表示の対象です。

```bash
alred generate-network-diagram --latest-per-device --project-dir . --physical-only --output-dir output/physical
```

`--all-graph` や Overlay の選択・詳細指定とは併用できません。
生成対象は `network-diagram-manifest.yaml` の views／artifacts で確認してください。
既存出力先の今回対象外の file は削除しません。新しい出力ディレクトリの使用を推奨します。
指定しない CLI の一括生成は従来どおり論理図も含み、EVPN 解析失敗を成功として扱いません。

### 受領済み Package から設置・ケーブル帳票も作成する

```bash
alred generate-network-diagram --evidence-package imported-evidence/EXAMPLE-PACKAGE --include-cables --physical-only --output-dir output/package-physical
```

`EXAMPLE-PACKAGE` を実際の受領済み Package ID に置き換えてください。Project 登録は不要です。
物理図だけでよい場合は上記の `--physical-only` を指定します。従来の全 view 生成も可能です。
Package 内の inventory・Config・Collection Manifest を使い、未収集情報は UNKNOWN とします。
管理外対向はホスト名・ポート名以外を推測しません。台帳内だけなら `--physical-inventory-only` を追加します。
原文 Config を含む Package は `--acknowledge-sensitive-config` が必要です。
DeviceID の `package:` 接頭辞は Package 内の識別子であり、Project の機器 ID とは異なります。

接続一覧とケーブル帳票の実速度は保存済み `show interface status` の connected ポートに限ります。
SFP 公称上限とは別の値です。停止・未収集・未知形式・重複ポートは未取得とします。
新しい補足情報を見るには構成図を明示更新してください。古い生成結果は変更しません。

### Web の結線を確認する

構成図の結線をクリックすると、図の下に両端のホスト・ポート・SFP・速度と診断理由を表示します。
CONFLICT の場合は code・観測した対向・description の対向・推奨確認を確認してください。
既存の保存済み世代に対応する診断があれば再生成は不要です。理由が未保存の場合や
参照権限の範囲で非公開の場合は、その旨を表示します。線色だけから原因を補いません。
表示は保存済み世代の情報であり、現在のリンク稼働状態を照会する操作ではありません。

### ケーブル工事計画の追加

`--include-cables --cable-plan cable-plan.csv` で観測値を残したまま計画列を追加できます。
CSV の列順は次のとおりです。CableID と両端の DeviceID・Port は同じ生成元の帳票から転記してください。

```csv
CableID,FromDeviceID,FromPort,ToDeviceID,ToPort,PlannedFromSFP,PlannedToSFP,PlannedSpecification,PlannedCategory,PlannedPatch,PlannedLengthM
```

SFP の計画が空欄なら観測した SFP を計画の評価に使用します。規格が未指定なら互換性は UNKNOWN です。
計画の接続先が現在の帳票と異なる場合は生成を中止します。UNVERIFIED は工事可能の保証ではありません。
Web は一括更新の「ケーブル工事計画 CSV」から入力し、同じ画面の帳票とダウンロードで確認できます。

### 設置 Config の生成元を直接投入へ渡す

Web は単一 Fabric を選び、設置計画の生成結果から「生成元を引き継いで直接 Config 投入へ」を押します。
遷移だけでは投入しません。機器アクセスの変更許可・予約・接続認証・投入確認を行ってください。
計画時と投入直前の location が違うと停止します。入力方式を変更すると生成元の引継ぎは解除されます。

CLI の場合は生成ディレクトリ内の `config/` と `location-plan.json` を一組で指定します。

```bash
alred push-config-dir --hosts hosts.yaml --input-dir ./location-plan/config --file-suffix .cfg --location-plan ./location-plan/location-plan.json --username DEVICE_USER --ask-pass --workers 1 --fail-fast
```

生成先が世代管理される場合は `current.json` が指す generation 内の両パスを指定してください。
設定保存は必要なときだけ `--write-memory` を追加します。逆変更案は自動では投入しません。

### Web の Underlay／EVPN と工事計画の編集

「一括更新」で Underlay／EVPN の追加生成を選ぶと、同じ保存済み入力を使用して生成します。
結果の「表示ビュー」で Physical／Underlay／EVPN を切り替えます。保存済みの旧世代に
論理 view がない場合は追加生成が必要です。EVPN の線は物理ケーブルではありません。
表示範囲はヘッダーの機器範囲と閲覧権限に従います。追加生成した世代のダウンロードタブで
`topology_underlay.md`／`topology_evpn.md` と対応する `.drawio` を取得できます。
世代全体の取得権限が必要です。部分範囲の閲覧だけでは元の全体ファイルを取得できません。

ケーブルタブでは接続行を選び、計画 SFP・規格・用途・パッチ・長さを編集できます。
一括更新へ反映した後、入力確認・実行を行ってください。変更だけでは再生成されません。
下書きは同画面内のタブ・分類・ページ切替で維持し、選択した行だけを引き継ぎます。
再読込、Project・機器範囲・生成世代の変更で下書きは破棄されます。

### Project の DCI 管理外 PE・閉域参照

公開する `dci.yaml` の domain に次の例を参考にして
`transport` を追加します。例の YAML は既存 domain に追加する fragment です。
参加 Fabric・BGW・共有 RS を既存の group と endpoint 定義で指定し、plan／publish 後に生成します。
PE の管理 IP・認証情報は登録しません。PE は description／LLDP の対向名を照合する管理外参照です。

公開済み Project のルートで、各機器の最新保存済みデータから生成する例です。

```bash
alred generate-network-diagram \
  --project-dir . \
  --latest-per-device \
  --include-dci-boundaries \
  --output-dir output/topology-dci
```

Web の「接続情報・構成図 → 一括更新」では、同じ catalog 入力から境界を追加します。
ヘッダーで DCI を選択する場合は、参加 Fabric と共有 RS の全所有範囲の参照権限が必要です。
図内で参加 Fabric を除外すると、その domain の PE・閉域も非表示になります。
Fabric 未所属の共有 RS はヘッダーの機器範囲に従って表示されます。

PE・閉域のクリックは管理外参照の詳細を開きます。結線のクリックで登録値・観測との不一致理由を確認できます。
一致した片方向観測も接続確定ではありません。未観測は UNKNOWN、不一致は赤線の CONFLICT として表示します。
PE→閉域は所属の参照で、物理ケーブルや内部の P router を表しません。
この登録参照は接続一覧・工事ケーブル CSV・機器操作の対象に追加しません。
通常の LinkDiagnostics は収集データの接続診断であり、登録回線との比較理由は境界の線の詳細で確認します。
元の Project を参照できない環境では、[DCI の PE・閉域参照を持ち出す](#dci-の-pe閉域参照を持ち出す)の手順で境界を含めてください。


### DCI の PE・閉域参照を持ち出す

Project の公開台帳に登録済みの境界は、Package 作成時に明示して含めます。
CLI 単独で実施でき、Web login は必要ありません。

```bash
alred evidence-package create --project-dir ./projects/lab-a --latest-saved --profile digital-twin --include-dci-boundaries --output-dir ./evidence-packages
alred evidence-package import --bundle ./evidence-packages/<package-id>.tar.gz --output-dir ./imported-evidence
alred generate-network-diagram --evidence-package ./imported-evidence/<package-id> --include-dci-boundaries --physical-only --output-dir ./network-diagram
```

`<package-id>` は作成結果の ID に置き換えます。元の全 BGW・RS を含む domain だけが収録されます。
登録済みの境界と収集日時は別の情報で、所属参照は物理接続の証明ではありません。
元 Project がなくても描画できます。resource がない旧 Package では描画の option を外してください。
Web の「データ管理 → ダウンロード → Evidence Package」では「DCI の PE・閉域参照を含める」を選びます。
確認時点の登録版を固定し、構成図の生成も同じ Package と共通 renderer を使用します。

### Web の Overlay Service 概要を確認する

「接続情報・構成図 → 一括更新」で「Overlay Service 概要も生成する」を選び、入力・対象を確認して生成します。
生成後、同じ画面の「構成図 → 表示ビュー」で「Overlay Service（サービス概要）」を選べます。
Underlay／EVPN の追加生成は別のチェックで選択できます。いずれも既定は OFF です。

概要のサービスは機器ではなく、RT／AF に基づく論理関係です。Config の設定と現在の通信到達性は区別します。
サービスをクリックするか「サービス詳細」から選択すると、同じタブで VRF／VNI／Gateway／配置を確認できます。機器への収集・設定操作を開始することはありません。線を選ぶと論理関係のラベルを確認できます。
生成対象の全機器を含む閲覧範囲・図の Fabric フィルターの場合に表示し、部分権限ではサービス名や隠れた機器名を返しません。
表示されない場合は閲覧可能な範囲で明示的に再生成してください。既存の物理図は範囲別に閲覧できます。

「ダウンロード」から `topology_overlay_service.drawio`／`.md` と、CLI と同じ
`topology-graph-all.drawio` を取得できます。同等 CLI は `--all-graph --directions` と
`--overlay-detail-limit 20 --overlay-detail-format markdown,drawio` を明示し、既存の固定入力を再利用します。個別サービスの `.md`／`.drawio` は `overlay-services/` 配下から取得できます。詳細は最大 20 件で、省略があれば案内を確認して対象を絞るか CLI の詳細生成を使用してください。

### 生成物のサンプル

- [確定した結線 4 本](examples/quick-start/links_confirmed.example.csv)
- [未確定の候補](examples/quick-start/links_candidates.example.csv)。この例では 0 件のため、ヘッダーだけが出力されます。
- [物理・Underlay・EVPN・Overlay の各図と draw.io](examples/single-site-fabric/README.md)
- [VRF ごとの詳細で VLAN と Gateway を確認する例](examples/single-site-fabric/offline/tenant-blue.md)

<!-- end-public-manual -->
