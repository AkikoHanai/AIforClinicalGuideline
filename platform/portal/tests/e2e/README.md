# 画面の通し確認(tests/e2e)

委員と統括委員会が行う操作を、ブラウザ(Chromium)で自動で行い、画面の表示と、保存された記録を確かめる台本です。
本番(AWS)には接続しません。手元のポータル(`server.py`)が、API(`api/handler.py`)と画面(`web/`)を、1つのサーバーで動かします。
データベースとファイルの保管場所は模擬(moto)で、止めると消えます。AI(Bedrock)と PubMed は呼ばず、決まった応答を返します。メールは送りません。

## 実行

```
sh platform/portal/tests/e2e/run.sh                  # 全ての台本
sh platform/portal/tests/e2e/run.sh walk_screening   # 1本だけ
```

台本ごとに、手元のポータルを新しく起動します(台本どうしが、記録を共有しません)。最後の行に、「通し確認: N本のうち、失敗 M本」と出ます。
必要なもの: Python(moto、boto3、pytest、openpyxl、pypdf、joserfc)、Node と Playwright(Chromium)。

## 台本

| 台本 | 確かめる操作 |
|---|---|
| `walk_first_login.js` | 初回のログイン(委員の一覧から氏名を選ぶ登録)、あらかじめ登録したメールアドレス、登録を除いたアカウント |
| `walk_screening.js` | 時期① 一次スクリーニング(2名の判定、AI の除外の確認、不一致、協議の結論、流れ図) |
| `walk_sr_flow.js` | 時期② 二次スクリーニング、時期③ 論文の登録・研究特性・SR-5(2名の承認、照合、確定)、時期④ SR-8 |
| `walk_etd_vote.js` | 時期⑤ EtD(下書き保存、提出、修正を保存)、時期⑥ 推奨の投票(COI の確認、開始、投票、集計) |
| `walk_soron.js` | 総論の執筆・査読(依頼書・2023年版、原稿の提出、査読コメント、完了)。総論 K の 2名の担当 |
| `walk_import.js` | Word・Excel の取り込み(スクリーニングの判定の Excel を、受け取り、記入し、記録する) |
| `walk_docs.js` | 手順書・Scope の一覧と表示(役割ごと)、検索の記録、お知らせの送信(メールソフトで送る文案) |
| `walk_admin.js` | 統括委員会の「利用者」。設定による、辞退・担当の交代・担当の追加・氏名の表記の反映と、その記録の閲覧の範囲 |

## 手元のポータルだけを動かす

```
python3 platform/portal/tests/e2e/server.py 8001
```

ブラウザで `http://localhost:8001/__as/sr1` を開くと、その利用者(元雄良治)として入ります。利用者の名前は、`server.py` の `ACCOUNTS` にあります。
`node probe.js sr1 "screening?cq=P1"` は、その利用者の画面の文字と、ボタンの一覧を表示します(台本を書くときの下調べ)。

図解の手順書と動画(`platform/manuals/visual/`)も、この手元のポータルで画面を撮ります(`/__setup/guide_samples` が、見本の文献を置きます)。

## この確認の範囲の外

- 本番(AWS)の設定(Cognito のログイン画面、確認コードのメール、CloudFront、権限の設定)。本番は、`setup_portal.sh` の確認の出力で確かめます。
- AI(Bedrock)の応答の内容と、PubMed の応答の内容(決まった応答に置き換えています)。
- 共有ドライブへの転送(`fetch.sh`)。`tests/test_api.py` が確かめます。
- SR-5・SR-8 の Excel と、Update版(Word)の、記入した後の取り込み(受け取るファイルが届くことまで。記入した後の取り込みは、`tests/test_api.py` が確かめます)。
