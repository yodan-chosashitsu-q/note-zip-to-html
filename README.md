# note ZIP to HTML 1.0.3 ｜ 余談調査室Q

noteのエクスポートZIPから、記事・画像・添付をまとめた閲覧用HTMLを作る非公式ツールです。どちらか一方をお使いください。

**配布ZIPは展開し、noteから取得したZIPは展開せずに選びます。**

| 使い方 | 開くファイル |
| --- | --- |
| スマートフォンや、PythonをインストールしていないPCで使う | [ブラウザ版 1.0.3](Browser/note_zip_to_html.html) |
| Windows・Linuxで大きなZIPを処理する、またはコマンドラインで使う | [Python版 1.0.3](Python/note_zip_to_html.py) |

## ブラウザ版

Browser フォルダーの note_zip_to_html.html をブラウザで開き、ZIPを選んで「HTMLに変換」→「HTMLを保存」の順に操作します。[ブラウザ版の使い方](Browser/README.md)

## Python版

Python 3が必要です。Python フォルダーで Windows は `python note_zip_to_html.py`、Linux は `python3 note_zip_to_html.py` を実行してください。ファイル選択画面にはTkinterが必要です。[Python版の使い方](Python/README.md)

## 保存時の注意

- **生成HTMLには下書きと添付も含まれます。** 元のZIPと生成HTMLは個人用に保管してください。
- 両版とも端末内で変換します。閲覧時はJavaScriptを有効にしてください。外部リンクを開くと通信が発生します。

## 動作確認

- Python版では、WindowsとUbuntuのそれぞれで、ファイル選択画面、コマンドラインでの出力名自動設定、-o での出力指定を試し、同じ入力から生成したHTMLのSHA-256は全6通りで一致しました。
- ブラウザ版では、Windows、UbuntuのFirefox、Androidの3環境で同じZIPから生成したHTMLのSHA-256が一致しました。
- 両版のサンプル比較では本文テキスト、リンク先、埋め込みデータが一致しました。HTMLの書式には差があります。

MIT License ／ [ライセンス](LICENSE)

## v1.0.3

1.03から版番号の表記を変更し、ブラウザ版とPython版のソースにMITライセンス全文を追加。変換処理の変更はありません。
