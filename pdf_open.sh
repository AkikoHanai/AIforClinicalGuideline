#!/usr/bin/env bash
# 統括委員長用: 「PDFを入手する論文の一覧」の論文のページを、10件ずつ、ブラウザに開く(保存のクリックとログインは、統括委員長が行う)。
#   cd ~/AIforClinicalGuideline && ./pdf_open.sh       次の 10件
#   ./pdf_open.sh 20        次の 20件(1回に 30件まで)
#   ./pdf_open.sh --again   ページを開いた後、PDF の保存がまだの論文を、もう一度開く
#   ./pdf_open.sh --list    開く順番とアドレスの表示だけ(ブラウザは開かない)
#   ./pdf_open.sh --pmc     PubMed Central のページがある論文のページだけを開く(1回に 30件まで。ページを開いた記録がある論文も開く)
# 保存した PDF は、保存したときの名前のまま、共有ドライブのフォルダ「論文PDF」に置く。./fetch.sh が、PDF の中の DOI・タイトルで一覧と照合して、ポータルに付ける。
set -euo pipefail
cd "$(dirname "$0")"
source platform/portal/scripts/venv.sh "$PWD" boto3   # リポジトリの .venv を使う(行頭に (.venv) が付いていなくてもよい)
if ! aws sts get-caller-identity >/dev/null 2>&1; then
  echo "AWS にログインします…"; aws sso login
fi
exec python3 platform/portal/scripts/pdf_open.py "$@"
