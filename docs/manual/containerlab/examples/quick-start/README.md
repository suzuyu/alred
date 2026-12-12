# Containerlab Quick Start Sample

この directory は、Quick Start で生成する主要成果物の対応例である。すべての hostname、address、設定値は
documentation 用に作成した架空値であり、実機から取得した credential や secret は含まない。

Spine 2 台と Leaf 2 台の接続を [構成図](../../../topology/examples/quick-start/README.md)で確認できます。設定の変換だけを試す場合は、[ソース環境](../../../INSTALLATION.md#4-開発検証環境)のリポジトリ直下で次を実行します。Containerlab の起動は不要です。

```bash
example=docs/manual/containerlab/examples/quick-start
work=$(mktemp -d)
printf '{}\n' > "$work/clab-env.yaml"
uv run --frozen python alred.py clab-transform-config \
  --hosts "$example/hosts.source.example.yaml" --input "$example/source-config" \
  --file-suffix _run.example.txt --lab-parameters "$example/lab-transform-parameters.example.yaml" \
  --clab-env "$work/clab-env.yaml" --output-hosts "$work/hosts.lab.yaml" \
  --output-dir "$work/labconfig" --manifest-output "$work/manifest.yaml" \
  --log-file "$work/transform.log"
diff -ru "$example/labconfig" "$work/labconfig"
```

差分がなければ変換結果が見本と一致しています。次は [Leaf を 4 台に増やして Overlay 変更を確認する](../single-site-fabric/README.md)手順に進めます。

## 変換前後の対応

| 内容 | Sample |
|---|---|
| 変換元 inventory | [hosts.source.example.yaml](hosts.source.example.yaml) |
| 変換 parameter | [lab-transform-parameters.example.yaml](lab-transform-parameters.example.yaml) |
| 変換前 NX-OS config | [Leaf 01 の変換前](source-config/site1-leaf01_run.example.txt) |
| 変換後 lab config | [Leaf 01 の変換後](labconfig/site1-leaf01_run.example.txt) |
| 代表差分 | [transformation.example.diff](transformation.example.diff) |
| 変換 Manifest | [lab-transform-manifest.example.yaml](lab-transform-manifest.example.yaml) |
| lab inventory | [hosts.lab.example.yaml](hosts.lab.example.yaml) |
| Containerlab Topology | [topology.clab.example.yaml](topology.clab.example.yaml) |
| role rule | [roles.example.yaml](roles.example.yaml) |

`source-config/` と `labconfig/` は hostname ごとに対応する。変換例では production の NTP server、remote logging、
DNS、AAA、管理 access-list、local user を除去または lab-local 値へ置換し、interface、description、Underlay address を
維持している。`transformation.example.diff` は `site1-leaf01` の代表差分である。

`topology.clab.example.yaml` の image 名は説明用であり、そのまま deploy するための実在 image ではない。
`startup-config` は出力せず、NX-OS 9000v の起動確認後に `clab-apply-config` で `labconfig/` を投入する前提である。
`roles.example.yaml` は現在の推奨形式である `schema_version: 2` を使用する。

この sample は secret scan と schema validation に加え、変換処理の golden test で変換後 config と Manifest hash の
一致を確認する。実際の Evidence Package では、Package の disclosure policy と secret scan 結果も必ず確認する。
