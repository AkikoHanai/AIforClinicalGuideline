# 統括委員長用のスクリプト(deploy_portal.sh、setup_portal.sh、fetch.sh)が読み込む。単独では実行しない。
# リポジトリの .venv(Python の部品 boto3・aws-cdk-lib を入れた環境)を使う。ターミナルを開き直して、行頭に (.venv) が付いていなくても、そのまま実行できるようにする。
#   source platform/portal/scripts/venv.sh <リポジトリのフォルダ> <必要な部品の名前>...
# 必要な部品がないときは、入れるためのコマンドを表示して、終了する(このスクリプトは、部品を入れない)。
_root="$1"; shift
for _v in "$_root/.venv" "$_root/venv" "$_root/platform/portal/.venv"; do
  if [ -x "$_v/bin/python3" ]; then export VIRTUAL_ENV="$_v"; export PATH="$_v/bin:$PATH"; break; fi
done
for _m in "$@"; do
  if ! python3 -c "import $_m" >/dev/null 2>&1; then
    echo "Python の部品 $_m が、この Python($(command -v python3 || echo '見つかりません'))にありません。"
    echo "次の 2行を実行してから、もう一度実行してください(リポジトリの .venv に、部品を入れます):"
    echo "  cd $_root"
    echo "  python3 -m venv .venv && .venv/bin/pip install -r platform/portal/infra/requirements.txt boto3"
    exit 1
  fi
done
unset _root _v _m
