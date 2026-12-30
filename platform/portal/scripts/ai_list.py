"""統括委員長用: 項目の文献を、AI の一次スクリーニング(下書き)の結果ごとに表示する。表示だけで、記録は変えない。
  ./ai_list.sh 併用療法による治療            AI 採用候補の文献(PMID、タイトル、著者、雑誌、発行年、PubMed のアドレス)
  ./ai_list.sh 併用療法による治療 除外        AI 除外の文献と、除外理由、判定の方法
  ./ai_list.sh 併用療法による治療 判定なし    AI 判定なしの文献
  ./ai_list.sh 併用療法による治療 全て        全ての文献
項目は、名称(一部でもよい。1つに決まる語)、または番号(F4 など)で指定する。
統括委員長の質問(2026-12-30)「どの2件か華井はわかる？ローカルで回す候補を出して。」で作った。"""
import os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
KINDS = {"採用候補": "採用候補", "除外": "除外", "判定なし": "判定なし", "全て": ""}


def pick(cqs, word):
    """項目を 1つ選ぶ。番号の一致、名称の一致、名称に語を含む項目(1つに決まるとき)の順。戻り値: (項目, 候補の名称の一覧)"""
    hit = [c for c in cqs if c["id"] == word] or [c for c in cqs if c["title"] == word] or [c for c in cqs if word in c["title"]]
    return (hit[0] if len(hit) == 1 else None), [c["title"] for c in (hit or cqs)]


def main(args, tok=None, out=print):
    if not args:
        out(__doc__); return 1
    kind = args[1] if len(args) > 1 else "採用候補"
    if kind not in KINDS:
        out("2つ目の語は、採用候補・除外・判定なし・全て のどれかにしてください"); return 1
    if tok is None:
        import admin_user; tok = admin_user.token()
    c, names = pick(tok.call("GET", "/cq"), args[0])
    if not c:
        out(f"「{args[0]}」に当たる項目が、1つに決まりません。次の名称、または番号で指定してください: " + "、".join(names)); return 1
    rows = tok.call("GET", "/screening/" + c["id"])["candidates"]; n = lambda k: sum(1 for r in rows if (r.get("ai") or {}).get("decision") == k)
    out(f"{c['id']} {c['title']}: 文献 {len(rows)}件(AI 採用候補 {n('採用候補')}件、AI 判定なし {n('判定なし')}件、AI 除外 {n('除外')}件)")
    show = [r for r in rows if not KINDS[kind] or (r.get("ai") or {}).get("decision") == KINDS[kind]]
    out(f"--- {'全ての文献' if kind == '全て' else 'AI ' + kind} {len(show)}件 ---")
    for i, r in enumerate(show, 1):
        a = r.get("ai") or {}; how = "、".join(x for x in (a.get("stage", ""), a.get("by", "")) if x)
        out(f"{i}. PMID {r['pmid']}  {r.get('title') or '(タイトルの記録が 0件)'}")
        out(f"   {'. '.join(str(x) for x in (r.get('authors'), r.get('journal'), r.get('year')) if x)}  https://pubmed.ncbi.nlm.nih.gov/{r['pmid']}/")
        if kind != "採用候補": out(f"   AI: {a.get('decision') or '記録が 0件'}" + (f"({a.get('reason')})" if a.get("reason") else "") + (f"  判定の方法: {how}" if how else "") + (f"  根拠の語句: {a.get('basis')}" if a.get("basis") else ""))
    out("AI の結果は下書きです。採否は、担当の委員が、ポータルの「スクリーニング・流れ図」で付けます。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
