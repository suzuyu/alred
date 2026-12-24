# Security Policy

## Supported versions

開発中のalpha projectのため、原則として最新Releaseと`main`だけを修正対象とする。過去Releaseへ
security fixをbackportする場合は、各GitHub Releaseで明示する。

公開バイナリの定期診断では GitHub の Latest と、公開日時が最も新しい評価版（存在する場合）を確認します。Draft は対象外です。

## 不具合・脆弱性の報告方針

現在、不具合・脆弱性の報告窓口は設けていません。
脆弱性の詳細、認証情報、実機の設定やログは公開の場に投稿しないでください。

## GitHub and release safety

- Pull RequestのCIは実機へ接続しない。
- GitHub Actionsへ実機credentialを登録しない。
- Release assetは検証済み binary、対応する SHA-256 と CycloneDX JSON に限定する。
- Draft Release作成と公開を分離し、公開には明示的な人の承認を必要とする。
