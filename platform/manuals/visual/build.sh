#!/bin/sh
# 図解の手順書(PDF)と、手順の動画(mp4)を作る。
#   sh platform/manuals/visual/build.sh [委員の氏名]        既定は 宇和川匡。出力は platform/manuals/visual/out/
# 手元のポータル(platform/portal/tests/e2e/server.py。見本のデータ。本番には接続しない)を起動し、その委員の操作を行って、画面の図と動画を保存する。
# 必要なもの: Python(moto など。tests/e2e/README.md)、Node と Playwright(Chromium)、ffmpeg、日本語の字体(Noto Sans CJK JP)。
cd "$(dirname "$0")"; NAME=${1:-宇和川匡}; PORT=${GUIDE_PORT:-8003}; LOG=${TMPDIR:-/tmp}/guide_server.log; E2E=../../portal/tests/e2e
serve() { python3 $E2E/server.py "$PORT" > "$LOG" 2>&1 & PID=$!; i=0; until grep -q "^READY" "$LOG" 2>/dev/null || [ $i -ge 120 ]; do sleep 1; i=$((i+1)); done; grep -q "^READY" "$LOG" || { echo "手元のポータルが起動しませんでした($LOG)"; kill $PID 2>/dev/null; exit 1; }; }
rm -rf out/shots out/video.webm
serve; ONLY=shots E2E_BASE="http://localhost:$PORT" node capture.js "$NAME" || { kill $PID; exit 1; }; kill $PID; wait $PID 2>/dev/null
node build_pdf.js || exit 1
serve; ONLY=video E2E_BASE="http://localhost:$PORT" node capture.js "$NAME" || { kill $PID; exit 1; }; kill $PID; wait $PID 2>/dev/null   # 動画は、新しく起動したポータルで録る(図の操作の記録を持ち越さない)
ffmpeg -y -loglevel error -i out/video.webm -c:v libx264 -pix_fmt yuv420p -crf 24 -movflags +faststart -an "out/動画_ポータルの手順_$NAME.mp4" && rm -f out/video.webm
ls -la out | awk '/pdf|mp4/ {print $5, $9}'
