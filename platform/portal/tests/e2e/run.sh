#!/bin/sh
# 画面の通し確認を実行する。台本ごとに、手元のポータル(server.py)を新しく起動して、終わったら止める(台本どうしが、記録を共有しない)。
#   sh platform/portal/tests/e2e/run.sh            全ての台本(walk_*.js)
#   sh platform/portal/tests/e2e/run.sh walk_screening   指定した台本だけ
# 必要なもの: Python(moto、boto3、pytest、openpyxl、pypdf)、Node と Playwright(Chromium)。本番(AWS)には、接続しない。
cd "$(dirname "$0")"
PORT=${E2E_PORT:-8001}; OUT=${E2E_OUT:-/tmp/e2e_out}; mkdir -p "$OUT"; bad=0; n=0
[ $# -gt 0 ] && LIST="$*" || LIST=$(ls walk_*.js | sed 's/\.js$//')
for t in $LIST; do
  t=${t%.js}
  python3 server.py "$PORT" > "$OUT/server_$t.log" 2>&1 &
  pid=$!
  i=0; until grep -q "^READY" "$OUT/server_$t.log" 2>/dev/null || [ $i -ge 90 ]; do sleep 1; i=$((i+1)); done
  if ! grep -q "^READY" "$OUT/server_$t.log"; then echo "$t: 手元のポータルが起動しませんでした($OUT/server_$t.log)"; kill $pid 2>/dev/null; bad=$((bad+1)); continue; fi
  E2E_BASE="http://localhost:$PORT" timeout 600 node "$t.js" > "$OUT/$t.out" 2>&1; rc=$?
  kill $pid 2>/dev/null; wait $pid 2>/dev/null
  n=$((n+1)); echo "$t: $(tail -n 1 "$OUT/$t.out")"; [ $rc -ne 0 ] && { bad=$((bad+1)); grep "^NG" "$OUT/$t.out" | head -20; }
done
echo "通し確認: $n本のうち、失敗 $bad本(出力: $OUT)"
[ $bad -eq 0 ]
