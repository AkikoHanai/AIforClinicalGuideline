"""AI の一次スクリーニング(タイトルと抄録)。規則は title_filter.json(統括委員長の指示 2026-11-30、決定 2026-12-10)の語と論理式だけを使う。
タイトル: 検索式の介入語(D 群)も CIPN の語もない文献は、除外(CIPN の語がある文献は、AI が判定する)。採用候補: (A OR (B AND C)) AND D。結果は下書きであり、判定の記録は委員が行う。"""
import json, os, re

RULES = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "title_filter.json"), encoding="utf-8"))


def _norm(s): return re.sub(r"\s+", " ", re.sub(r"[-‐‑‒–—]", " ", str(s or "").lower())).strip()


def _pat(term, inside=False):
    t = _norm(term); pre = t.endswith("*"); t = t.rstrip("*")
    return re.compile(("" if inside else r"(?<![a-z0-9])") + re.escape(t) + ("" if pre else r"(?![a-z0-9])"))


def hits(terms, text, inside=False):
    """text に当たった語の一覧(規則の語のまま)。inside: 語の途中から始まる場合も、当たりにする(D 群の介入語に使う)。"""
    t = _norm(text); return [w for w in terms if _pat(w, inside).search(t)]


def hits_d(terms, text):
    """D 群(検索式の介入語)の照合。語の途中から始まる場合も当たり(複合語。例: acupunctur* は electroacupuncture に、compress* は cryocompression に当たる)。
    統括委員長の決定(2026-12-20): 本番の一覧で、電気鍼と cryocompression の RCT が、タイトルの介入語の規則で除外になっていたため。語の末尾の規則(* の有無)は、変えない。"""
    return hits(terms, text, inside=True)


def screen(cqid, title, abstract, rules=RULES):
    """抄録の段階の印。戻り値: {"decision": 採用候補 / 判定なし, "reason": "", "matched": 当たった語}。
    論理式 (A OR (B AND C)) AND D に当たる文献を「採用候補」とする。当たらない文献は「判定なし」(抄録の段階では、除外しない。タイトルに D 群がない文献の除外は、lacks_intervention)。"""
    d_terms = (rules.get("D") or {}).get(cqid) or []
    text = f"{title} {abstract}"; m = {g: hits(rules[g], text) for g in ("A", "B", "C")}; m["D"] = hits_d(d_terms, text)
    ok = bool((m["A"] or (m["B"] and m["C"])) and m["D"])
    return {"decision": "採用候補" if ok else "判定なし", "reason": "", "matched": m}


TITLE = RULES["タイトルスクリーニング"]
D_REASON = "本CQの介入を評価していない"   # タイトルに、検索式の介入語(D 群)も CIPN の語もない文献の除外理由(スクリーニングの除外理由の選択肢にある文)


def lacks_intervention(cqid, title, rules=RULES):
    """タイトルに、その CQ・FRQ の検索式の介入語(D 群)がない文献は、タイトルスクリーニングで除外する(統括委員長の決定 2026-12-10)。
    ただし、タイトルに CIPN の語(規則の「採用する語」)がある文献は、介入語がなくても、除外しない(AI が、タイトルスクリーニングで判定する)。介入が、検索式の語と別の語で書かれたタイトル
    (例: 運動の項目の resistance training)を、プログラムの語の照合だけで除外しないため(統括委員長の指摘 2026-12-20:「人が決定するプロセスのすべてをAIが下書きしておくように指示したはず」)。
    戻り値: 除外の結果(介入語も CIPN の語もないとき)、または None(介入語がある、CIPN の語がある、または、その項目に D 群の指定がない)。"""
    d = (rules.get("D") or {}).get(cqid) or []
    if not d or not str(title or "").strip() or hits_d(d, title): return None
    if hits((rules.get("タイトルスクリーニング") or {}).get("採用する語") or [], title): return None
    shown = (rules.get("D_表示") or {}).get(cqid) or "、".join(w.rstrip("*") for w in d[:4])
    return {"decision": "除外", "criterion": 0, "reason": D_REASON, "basis": f"タイトルにある検索式の介入語({shown}): 0件", "by": "介入語の規則"}


def title_terms(title, rule=TITLE):
    """タイトルにある、採用する語と除外する語(委員への表示と、AI への入力に使う。語だけでは、採否を決めない)。"""
    return {"採用する語": hits(rule["採用する語"], title), "除外する語": hits(rule["除外する語"], title)}


def check_title_result(title, r, rule=TITLE):
    """AI のタイトルスクリーニングの結果 1件を検める。除外は、除外基準の番号(1〜)と、タイトルにその文字のままある根拠の語句がある場合に限る。それ以外は、抄録スクリーニングの対象。"""
    try: n = int(r.get("criterion") or 0)
    except (TypeError, ValueError): n = 0
    basis = str(r.get("basis") or "").strip()
    if r.get("decision") == "除外" and 1 <= n <= len(rule["除外基準"]) and len(basis) >= 3 and _norm(basis) in _norm(title):
        return {"decision": "除外", "criterion": n, "reason": rule["除外基準"][n - 1], "basis": basis[:200]}
    return {"decision": "抄録へ", "criterion": 0, "reason": "", "basis": ""}
