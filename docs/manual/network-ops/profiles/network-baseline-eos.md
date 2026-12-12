# network-baseline-eos

EOS 用の基本正常性確認 profile。検証目標は cEOS 4.35.4M、互換対象は EOS 4.22.3M 以降です。
現在は合成ログで検証した初期 adapter であり、各 release の実機受入は未実施です。

```bash
alred health-check before --collect --hosts hosts.yaml --profile network-baseline-eos --purpose inspection --ask-pass
```

台帳の `device_type` は `eos` を指定します。NX-OS と混在するときは、両 profile を指定します。

```bash
alred health-check before --collect --hosts hosts.yaml --profile network-baseline-nxos --profile network-baseline-eos --purpose inspection --ask-pass
```

Web は「収集・正常性確認」→「機器から収集」→「EOS の基本正常性確認」で選択します。
OS ごとに収集コマンドと判定が分かれ、対象外 profile は適用外として記録されます。
外部ログの `nxos-transcript` は EOS に流用できません。既存の `alred-collect` 出力を使う場合も
`--hosts` で OS 情報を渡してください。

確認対象：機器識別・hostname・CPU・memory・interface・LLDP/description・OSPF・IPv4 BGP・
MLAG・NTP・温度・running/startup 差分。CPU は瞬時値であり、NX-OS の 1 分平均と異なります。
MLAG が disabled の場合のみ明示的に N/A とし、コマンド失敗・形式不明は UNKNOWN とします。
OSPF の 2-Way は WARN とし、broadcast network の DR/BDR 関係を確認してください。

NX-OS baseline の全判定項目との同等化は未完了です。EOS の counter 差分、利用率、
Port-channel member、route count、時刻付き logging、冷却・電源詳細は今後の追加対象です。
仮想環境で温度コマンドが未対応の場合も、実機と同じ値を捏造せず UNKNOWN と表示します。

取得コマンドは [組み込みの EOS プロファイル](../../../../alred/health/profiles/network-baseline-eos.yaml)で確認できます。
