#!/usr/bin/env bash
# 統括委員長用: 委員のメールアドレスを、その委員の記録に登録する。登録の後に、ポータルに保存された記録を表示する(決定の記録 103番)。
#   cd ~/AIforClinicalGuideline && ./member.sh 吉田陽一郎 <メールアドレス>   登録する(アカウントの作成の前でもよい)
#   ./member.sh 吉田陽一郎        その委員の記録(役割、登録されたアカウント、あらかじめ登録したメールアドレス)を表示する(何も変えない)
#   ./member.sh                   アカウントの一覧と、状態(確認コードの入力の前 / 氏名の登録の前 / ログインできる)、委員の記録への登録の有無を表示する
# アカウントが作成済みのメールアドレスは、その場で登録する。作成の前のメールアドレスは、あらかじめ登録する(本人が Sign up を済ませると、初回のログインで、その場で使える)。
set -euo pipefail
cd "$(dirname "$0")"
source platform/portal/scripts/venv.sh "$PWD" boto3   # リポジトリの .venv を使う(行頭に (.venv) が付いていなくてもよい)
aws sts get-caller-identity >/dev/null 2>&1 || { echo "AWS にログインします…"; aws sso login; }
if [ $# -eq 0 ]; then exec python3 platform/portal/scripts/admin_user.py --users; fi
exec python3 platform/portal/scripts/admin_user.py --pre "$@"
