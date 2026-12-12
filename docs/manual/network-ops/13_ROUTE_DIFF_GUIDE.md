# Route Diff 利用ガイド

同じ機器の同じ VRF について、比較したい 2 時点で `show ip route vrf all`（IPv4）または `show ipv6 route vrf all`（IPv6）を取得します。機器名の入ったプロンプト、コマンド、全出力、末尾のプロンプトまでを保存してください。手元で試すための合成ログも用意しています。[CLI の実行例](../common/GETTING_STARTED.md#cli)

IPv6 でも手元で試せます。空のディレクトリで、同じ prefix の next-hop だけを変更したログを作成します。

```bash
cat > before.txt <<'EOF'
leaf01# show ipv6 route vrf all
IPv6 Routing Table for VRF "default"
2001:db8:100::/64, ubest/mbest: 1/0
    *via fe80::1, Ethernet1/1, [110/20], 00:12:34, ospf-UNDERLAY, intra
leaf01#
EOF
sed 's/fe80::1,/fe80::2,/' before.txt > after.txt
```

次のコマンドを実行し、`nexthop-include` に `MODIFIED=1` が出ることを確認します。手元の IPv6 ログを使う場合はファイル名を読み替え、再実行時は新しい出力先を指定してください。

```bash
alred route-diff-nxos --before before.txt --after after.txt \
  --input-format nxos-transcript --af ipv6 --output-dir report-ipv6
```

ブラウザーの「ファイルを開く」で `report-ipv6/index.html` を選び、「左右比較（正規化）」の「比較方式」を調べたい項目に合わせます。

| 調べたい変化 | 比較方式 |
|---|---|
| prefix の追加・削除 | Prefix |
| 管理距離（AD）の変化 | Prefix + AD |
| 経路コストの変化 | Prefix + AD + Cost |
| next-hop の変更や ECMP の増減 | Prefix + AD + NextHop |
| コストと next-hop の両方の変化 | Prefix + AD + Cost + NextHop |

差分の「before 元ログ」「after 元ログ」から根拠となる行を確認できます。`UNKNOWN` がある場合は「全体サマリー・判定根拠」で対象のホスト・VRF・AF と取得状況を確認してください。片側のログ欠落でも `UNKNOWN` になるため、この結果から経路の削除は判定できません。

## 正常性確認で経路を比較する

対象機器に接続します。[機器台帳](../common/TARGET_HOSTS.md)を用意し、例の `CHG-ROUTE` は未使用の変更 ID に置き換えてください。Before の結果を確認し、変更作業の後に After を実行します。

詳細比較は追加 profile `route-diff-nxos` を指定して有効にする。既定の baseline も確認する場合は
両方の `--profile` を指定する。追加 profile だけを指定すると baseline の代わりになる。
既存 collector で IPv4 / IPv6 の全 VRF 経路を取得し、Overlay profile と同じ command は重複取得しない。

```bash
alred health-check before --collect --hosts hosts.yaml \
  --change-id CHG-ROUTE --ask-pass \
  --profile network-baseline-nxos --profile route-diff-nxos

alred health-check after --collect --change-id CHG-ROUTE --ask-pass
```

after は before の inventory・profile・比較範囲・policy を継承し、自動比較する。
端末の `Route Diff:` が示す `health/report/route_diff/index.html` をブラウザで開く。
画面冒頭の「Health Route 判定」を
開くと、scope の取得品質、必須経路、予定変更、rollback 復元判定の根拠を確認できる。
これは詳細 Route check の判定であり、Health 全体は `health-result.json` / `summary.md` で確認する。

比較だけを再構成する入口は既存の `health-check compare --before <snapshot.json> --after <snapshot.json>`。
同一 operation の固定 Snapshot を使用し、完了済み compare は上書きしない。
作業途中の任意ログ比較には standalone `route-diff-nxos` を使い、Health の before を保持する。

<!-- end-public-manual -->
