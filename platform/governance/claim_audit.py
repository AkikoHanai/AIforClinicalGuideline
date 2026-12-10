#!/usr/bin/env python3
"""委員に渡す文書(手順書 6件、用語の定義、総論の依頼書)の全ての文について、根拠を照合する。
  python3 platform/governance/claim_audit.py            照合し、結果を表示する(根拠対応表 out/根拠対応表.html を作る)
規則:
 1. 文書の全ての段落・表の行が、claim_sources.json に載っている(載っていない文があれば NG)。
 2. 根拠の引用文は、その出典(企画書、提案書v2、前回Scope、統括委員長の決定の記録、プログラム)の本文に、その文字のまま存在する(存在しなければ NG)。
 3. 文中の「 」の語(画面のボタン名・欄名)は、画面のプログラムに、その文字のまま存在する(存在しなければ NG)。
 4. 担当表の氏名と項目名は、企画書の機械可読版(approved_plan.json)に存在する(存在しなければ NG)。
 5. AI の一次スクリーニングの規則の表の語は、規則のファイル(title_filter.json)にあり、A〜C 群は統括委員長の指示の文に、D 群は検索式(現在の式と、以前の式)にある。
 6. 文は、肯定文で書く(否定の表現「〜ません」「〜ない」「〜ず」を使わない。統括委員長の指示 2026-12-07)。出典の文をそのまま載せる文(前回Scope、統括委員長の指示・決定の文)だけ、
    claim_sources.json の「否定文」に、その理由を書いて載せる。「 」の中の語(画面のボタン名・欄名)と、定義した用語(推奨の強さの「行わないことを…」)は、検査の対象に入れない。
このリポジトリの中で照合できない根拠(Minds のマニュアル、ログイン画面の表記など)は、「照合できない」として一覧に出す。"""
import glob, html, json, os, re, sys, unicodedata, zipfile
import xml.etree.ElementTree as ET
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def docx_units(path, stop=None):
    """段落と表の行(セルを「 | 」でつなぐ)の一覧。stop で始まる段落から後は読まない。"""
    body = ET.fromstring(zipfile.ZipFile(path).read("word/document.xml")).find(W + "body"); out = []
    def ptext(p):
        return "".join((el.text or "") if el.tag == W + "t" else "\n" if el.tag in (W + "br", W + "cr") else "" for el in p.iter())
    for el in body:
        if el.tag == W + "p":
            t = ptext(el).strip()
            if stop and t.startswith(stop): break
            if t: out.append(t)
        elif el.tag == W + "tbl":
            for tr in el.iter(W + "tr"):
                out.append(" | ".join(" / ".join(ptext(p) for p in tc.findall(W + "p")).strip() for tc in tr.findall(W + "tc")))
    return out


def norm(s): return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


NEG = re.compile(r"ません|(?<![少危])ない|(?<![少])なく|(?<![必まいは])ず(?![つれ])")   # 否定の表現。「少ない」「必ず」「まず」「いずれ」「はず」「ずつ」は、否定ではない
NEG_TERMS = ("行わないことを弱く推奨", "行わないことを強く推奨")   # 定義した用語(推奨の強さ)


def negative(u):
    """文の中の、否定の表現の一覧。「 」の中の語(画面のボタン名・欄名)と、定義した用語は、除いて調べる。"""
    t = re.sub(r"「[^「」]*」", "", u)
    for w in NEG_TERMS: t = t.replace(w, "")
    return NEG.findall(t)


def documents():
    docs = [(os.path.basename(f), docx_units(f)) for f in sorted(glob.glob(os.path.join(ROOT, "manuals", "out", "*.docx")))]
    docs.append(("6_用語の定義.docx", docx_units(os.path.join(ROOT, "procedures", "out", "6_用語の定義.docx"))))
    for f in sorted(glob.glob(os.path.join(ROOT, "soron", "out", "*.docx"))):   # 依頼書は、2023年版の全文(引用)の前まで
        docs.append((os.path.basename(f), docx_units(f, stop="2. 2023年版の全文")))
    return docs



def load():
    P = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8"))
    dkey = next(k for k in P if k.startswith("統括委員長の決定")); ukey = "企画書に記載がない事項"
    rd = lambda *a: open(os.path.join(ROOT, *a), encoding="utf-8").read()
    dx = lambda name: "\n".join(docx_units(os.path.join(HERE, name)))
    TAG = r"</?(?:br|span|b|th|td|tr|p|a|div|label|button|h\d|li|ul|summary|details|table|nav|small)\b[^<>]*>"   # 画面の表記の途中にある、体裁の HTML のタグを除く(入力欄の placeholder は、画面の表記として残す)
    ui = re.sub(TAG, " ", rd("portal", "web", "app.js") + "\n" + rd("portal", "web", "index.html"))
    return {"plan": P, "企画書": dx(P["ファイル"].split("/")[-1]), "提案書v2": dx("提案書v2_学会への提案書(案).docx"),
            "前回Scope": dx(next(os.path.basename(f) for f in glob.glob(os.path.join(HERE, "前回Scope*.docx")))),
            "決定": "\n".join(P[dkey]), "記載がない事項": "\n".join(P[ukey]), "規則": rd("..", "CLAUDE.md"),
            "計画": json.dumps({k: P[k] for k in ("タイトル", "体制", "SR項目", "FRQ項目", "総論")}, ensure_ascii=False),
            "画面": ui, "handler": rd("portal", "api", "handler.py"), "units2023": json.load(open(os.path.join(ROOT, "data", "gl2023", "units.json"), encoding="utf-8")),
            "検索計画": json.load(open(os.path.join(ROOT, "data", "search_plan.json"), encoding="utf-8"))["searches"], "rd": rd,
            "検索式の全文": (lambda sp: " ".join([x["query"] for x in sp["searches"]] + [x["query"] for x in sp.get("replaced", [])] + [sp["scope_formula"]["formula"]]).lower())(json.load(open(os.path.join(ROOT, "data", "search_plan.json"), encoding="utf-8")))}


KIND_LABEL = {"企画書": "企画書 Ver1.2", "提案書v2": "提案書v2", "前回Scope": "前回Scope(2021年)", "決定": "統括委員長の決定の記録", "記載がない事項": "企画書に記載がない事項の記録", "規則": "CLAUDE.md(統括委員長の規則)",
              "計画": "企画書の機械可読版(名簿・担当表・項目名)", "画面": "画面のプログラム", "プログラム": "プログラム", "検索計画": "検索計画(search_plan.json)", "2023年版": "2023年版の本文のデータ", "決定なし": "決定の記録に記載がないこと", "規則の語": "AI の一次スクリーニングの規則(title_filter.json)", "タイトルの規則": "タイトルスクリーニングの規則(title_filter.json と、統括委員長の指示)",
              "文書内": "同じ文書一式の中の記載", "見出し": "見出し・宛名・記入欄(事実の記載なし)", "照合できない": "照合できない"}


def check_basis(b, text, C, others):
    """根拠 1件の照合。戻り値: (結果, 表示する文)。結果は OK / NG / 照合できない / 対象外"""
    k = b["k"]; q = b.get("q", "")
    if k in ("企画書", "提案書v2", "前回Scope", "決定", "記載がない事項", "規則"):
        return ("OK" if q and norm(q) in norm(C[k]) else "NG", q)
    if k == "計画":
        if b.get("抽出"): m = re.search(b["抽出"], text); q = m.group(1) if m else "(抽出できない)"
        if q: return ("OK" if norm(q) in norm(C["計画"]) else "NG", q)
        toks = [t for t in re.split(r"[|、・/／]|先生へ|先生|\(ご依頼先\)|委員長|WG長|[()]|ご担当:|SR委員長", re.sub(r"　.*$", "", text)) if t.strip() and t.strip() not in ("—", "総論", "へ")]
        toks = [re.sub(r"^総論 ?", "", re.sub(r"^([A-Z])-(\d)$", r"\1_\2", re.sub(r"^総論 ([A-Z](-\d)?)\. ", "", t.strip()))) for t in toks]
        bad = [t for t in toks if t and norm(t) not in norm(C["計画"]) and not re.fullmatch(r"[A-Z](_\d)?", t)]
        return ("NG" if bad else "OK", "名簿・担当表・項目名と一致" if not bad else "一致しない語: " + "、".join(bad))
    if k == "画面":
        qs = [q] if isinstance(q, str) and q else list(q or [])
        bad = [x for x in qs if norm(x) not in norm(C["画面"]) and norm(x) not in norm(C["handler"])]
        return ("NG" if bad else "OK", ("画面の表記: " + "、".join(qs)) if qs else "文中の「 」の語が、画面にある")
    if k == "プログラム":
        src = C["rd"](*b["f"].split("/"))
        if "absent" in b: return ("OK" if norm(b["absent"]) not in norm(src) else "NG", f"{b['f']} に「{b['absent']}」がない")
        return ("OK" if norm(q) in norm(src) else "NG", f"{b['f']}: {q}")
    if k == "検索計画":
        S = C["検索計画"]; un = sum(1 for s_ in S if not s_.get("confirmed") and not s_.get("proposal")); pr = sum(1 for s_ in S if s_.get("proposal"))
        ok = b.get("unconfirmed", un) == un and b.get("proposals", pr) == pr and all(any(s_["id"] == i for s_ in S) for i in b.get("ids", []))
        return ("OK" if ok else "NG", f"式が未確認の検索 {un}件、式の案 {pr}件" + (f"、検索 {'・'.join(b['ids'])} がある" if b.get("ids") else ""))
    if k == "2023年版":
        u = next((u for u in C["units2023"] if norm(u["chapter_title"]) in norm(text) and norm(u.get("section_title", "")) in norm(text) and norm(u["author2023"]) in norm(text)), None)
        return ("OK" if u and norm(u["chapter_pages"]) in norm(text) else "NG", "章のタイトル・ページ・執筆者が、2023年版のデータ(data/gl2023/units.json)と一致")
    if k == "規則の語":   # 規則の表の語が、規則のファイルにあり、A〜C 群は統括委員長の指示の文に、D 群は検索式(現在の式と、以前の式)にある
        TF = json.loads(C["rd"]("portal", "api", "title_filter.json")); g = text[0]; terms = text.split(" | ", 1)[1].split("、")
        pool = TF[g] if g in "ABC" else [t for v in TF["D"].values() for t in v]; qs = C["検索式の全文"]
        alt = TF.get("D_表記の違い") or {}; stem = lambda t: alt.get(t, t).rstrip("*").lower()   # D 群: 語の先頭の一致(*)と、表記の違いは、検索式にある語(語幹)で照合する
        bad = [t for t in terms if t not in pool or (norm(t) not in norm(C["決定"]) if g in "ABC" else stem(t) not in qs)]
        return ("NG" if bad else "OK", ("規則のファイルと、" + ("統括委員長の指示の文" if g in "ABC" else "検索式(現在の式と、以前の式)") + "に、全ての語がある") if not bad else "ない語: " + "、".join(bad))
    if k == "タイトルの規則":   # タイトルスクリーニングの規則の表(項目 | 規則)が、規則のファイルにあり、統括委員長の指示の文にある
        TT = json.loads(C["rd"]("portal", "api", "title_filter.json"))["タイトルスクリーニング"]; key, val = text.split(" | ", 1)
        if key in ("採用する語", "除外する語"): bad = [t for t in val.split("、") if t not in TT[key] or norm(t) not in norm(C["決定"])] + ([] if len(val.split("、")) == len(TT[key]) else ["語の数が違う"])
        else: bad = [] if (val in (TT["除外基準"] if key.startswith("除外基準") else [TT[key]]) and norm(val) in norm(C["決定"])) else [val[:30]]
        return ("NG" if bad else "OK", "規則のファイルと、統括委員長の指示の文に、その文字のままある" if not bad else "ない語・文: " + "、".join(bad))
    if k == "決定なし": return ("OK" if norm(b["absent"]) not in norm(C["決定"]) else "NG", f"決定の記録に「{b['absent']}」がない")
    if k == "文書内": return ("OK" if any(norm(q) in norm(o) for o in others) else "NG", q)
    if k == "見出し": return ("対象外", "")
    if k == "照合できない": return ("照合できない", b.get("what", ""))
    return ("NG", "根拠の種類が不正: " + k)


def audit(docs=None, rules=None):
    """全ての文を照合する。docs・rules は、検査そのものの試験(根拠のない文、出典と違う引用文を、NG にすること)のために差し替える。"""
    C = load(); rules = rules or json.load(open(os.path.join(HERE, "claim_sources.json"), encoding="utf-8"))["文"]
    by_text = {}; errs = []
    for r in rules:
        if r["文"] in by_text: errs.append("claim_sources.json に、同じ文が 2回あります: " + r["文"][:40])
        by_text[r["文"]] = r
    pats = [(re.compile(r["型"]), r) for r in rules if r.get("型")]
    docs = docs or documents(); all_units = [u for _, us in docs for u in us]; rows = []; used = set()
    for name, units in docs:
        for u in units:
            r = by_text.get(u) or next((r for p, r in pats if p.fullmatch(u)), None)
            if not r: errs.append(f"根拠の記載がない文({name}): {u[:60]}"); rows.append((name, u, [("NG", "根拠の記載がない", "")])); continue
            used.add(r["文"]); res = []; others = [o for o in all_units if o != u]
            for b in r["根拠"]:
                st, shown = check_basis(b, u, C, others); res.append((st, KIND_LABEL.get(b["k"], b["k"]), shown))
                if st == "NG": errs.append(f"根拠と一致しない({name}): {u[:40]} … {KIND_LABEL.get(b['k'], b['k'])}: {shown[:60]}")
            ext = set(r.get("外", []))
            for lab in ([] if r.get("「」は根拠で照合") else re.findall(r"「([^「」]+)」", u)):   # 文中の「 」の語は、画面・プログラム・ほかの文のどれかに、その文字のまま存在する
                if lab in ext: continue
                if not (norm(lab) in norm(C["画面"]) or norm(lab) in norm(C["handler"]) or any(norm(lab) in norm(o) for o in others)):
                    errs.append(f"「{lab}」が、画面にも文書にもない({name}): {u[:40]}"); res.append(("NG", "「 」の語", lab))
            if all(st == "対象外" for st, _, _ in res) and re.search(r"[。]", u) and not r.get("記入欄"): errs.append(f"文(句点がある)に、根拠が「見出し」だけ({name}): {u[:40]}")
            if negative(u) and not r.get("否定文"): errs.append(f"否定の表現「{'」「'.join(sorted(set(negative(u))))}」がある({name}): {u[:50]}"); res.append(("NG", "否定の表現", "、".join(sorted(set(negative(u))))))
            if r.get("否定文") and not r.get("型") and not negative(u): errs.append(f"claim_sources.json の「否定文」の理由が、否定の表現のない文に付いている({name}): {u[:40]}")
            rows.append((name, u, res))
    for r in rules:
        if r["文"] not in used and not r.get("型"): errs.append("claim_sources.json に、文書にない文があります: " + r["文"][:50])
    return rows, errs


def report(rows, errs, path):
    e = html.escape; n = len(rows); cnt = {}
    for _, _, res in rows:
        for st, kind, _ in res: cnt[(st, kind)] = cnt.get((st, kind), 0) + 1
    nv = [(name, u, shown) for name, u, res in rows for st, kind, shown in res if st == "照合できない"]
    css = "body{font-family:sans-serif;margin:16px;background:#fff;color:#111}table{border-collapse:collapse;width:100%;margin:8px 0 24px}td,th{border:1px solid #999;padding:4px 6px;vertical-align:top;font-size:13px;text-align:left}th{background:#eee}.NG{color:#b00020;font-weight:bold}.nv{color:#8a5a00}h2{font-size:16px;margin-top:28px}"
    h = [f"<!doctype html><html lang='ja'><head><meta charset='utf-8'><title>根拠対応表</title><style>{css}</style></head><body><h1 style='font-size:18px'>根拠対応表(委員に渡す文書の全ての文と、その根拠)</h1>",
         f"<p>対象: 手順書 6件、用語の定義、総論の依頼書 19件。文の数(段落と表の行): {n}。作成: platform/governance/claim_audit.py</p>",
         f"<p>結果: <b class='{'NG' if errs else ''}'>{'NG ' + str(len(errs)) + '件' if errs else 'OK(根拠の記載がない文、根拠と一致しない文は、ありません)'}</b></p>",
         "<p>「OK」は、根拠の引用文が、出典の本文に、その文字のまま存在することを、プログラムが確認したものです。「照合できない」は、このリポジトリの中に出典がないため、プログラムが確認していないものです。</p>",
         "<table><tr><th>照合の結果</th><th>根拠の種類</th><th>件数</th></tr>" + "".join(f"<tr><td class='{st}'>{e(st)}</td><td>{e(kind)}</td><td>{c}</td></tr>" for (st, kind), c in sorted(cnt.items())) + "</table>"]
    if errs: h.append("<h2>NG の一覧</h2><ul>" + "".join(f"<li class='NG'>{e(x)}</li>" for x in errs) + "</ul>")
    h.append(f"<h2>照合できない根拠の一覧({len(nv)}件)</h2><table><tr><th>文書</th><th>文</th><th>照合できない理由</th></tr>" + "".join(f"<tr><td>{e(a)}</td><td>{e(b_)}</td><td class='nv'>{e(c)}</td></tr>" for a, b_, c in nv) + "</table>")
    cur = None
    for name, u, res in rows:
        if name != cur:
            if cur: h.append("</table>")
            cur = name; h.append(f"<h2>{e(name)}</h2><table><tr><th style='width:40%'>文</th><th>根拠(種類: 引用)と照合の結果</th></tr>")
        h.append(f"<tr><td>{e(u)}</td><td>" + "<br>".join(f"<span class='{'NG' if st == 'NG' else 'nv' if st == '照合できない' else ''}'>[{e(st)}] {e(kind)}{': ' + e(shown) if shown else ''}</span>" for st, kind, shown in res) + "</td></tr>")
    h.append("</table></body></html>"); os.makedirs(os.path.dirname(path), exist_ok=True); open(path, "w", encoding="utf-8").write("\n".join(h))


if __name__ == "__main__" and "--units" not in sys.argv:
    rows, errs = audit(); out = os.path.join(HERE, "out", "根拠対応表.html"); report(rows, errs, out)
    nv = sum(1 for _, _, res in rows for st, _, _ in res if st == "照合できない")
    for x in errs: print("NG:", x)
    print(f"文 {len(rows)}件、照合できない根拠 {nv}件、NG {len(errs)}件。根拠対応表: {os.path.relpath(out, os.path.dirname(ROOT))}")
    print("OK: 全ての文に根拠の記載があり、引用文は出典と一致します" if not errs else "NG"); sys.exit(1 if errs else 0)

if __name__ == "__main__" and "--units" in sys.argv:
    seen = {}
    for name, units in documents():
        for u in units: seen.setdefault(u, []).append(name)
    for u, names in seen.items(): print(f"{len(names):2d} {names[0][:14]:14s} {u}")
    print(len(seen), file=sys.stderr)
