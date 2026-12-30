#!/usr/bin/env bash
# 統括委員長用: 項目の文献を、AI の一次スクリーニング(下書き)の結果ごとに表示する。表示だけで、記録は変えない。
#   cd ~/AIforClinicalGuideline && ./ai_list.sh 併用療法による治療          AI 採用候補の文献
#   ./ai_list.sh 併用療法による治療 除外       AI 除外の文献と、除外理由
#   ./ai_list.sh 併用療法による治療 全て       全ての文献(採用候補・判定なし・除外)
# 項目は、名称(一部でもよい)、または番号(F4 など)で指定する。
set -euo pipefail
cd "$(dirname "$0")"
source platform/portal/scripts/venv.sh "$PWD" boto3   # リポジトリの .venv を使う(行頭に (.venv) が付いていなくてもよい)
aws sts get-caller-identity >/dev/null 2>&1 || { echo "AWS にログインします…"; aws sso login; }
exec python3 platform/portal/scripts/ai_list.py "$@"
