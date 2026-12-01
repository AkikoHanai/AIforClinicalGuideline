"""AI の一次スクリーニング(タイトルと抄録)。規則は title_filter.json(統括委員長の指示 2026-11-30)の語と論理式だけを使う。
採用候補: (A OR (B AND C)) AND D。結果は下書きであり、判定の記録は委員が行う。"""
import json, os, re

RULES = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "title_filter.json"), encoding="utf-8"))


def _norm(s): return re.sub(r"\s+", " ", re.sub(r"[-‐‑‒–—]", " ", str(s or "").lower())).strip()


def _pat(term):
    t = _norm(term); pre = t.endswith("*"); t = t.rstrip("*")
    return re.compile(r"(?<![a-z0-9])" + re.escape(t) + ("" if pre else r"(?![a-z0-9])"))


def hits(terms, text):
    """text に当たった語の一覧(規則の語のまま)。"""
    t = _norm(text); return [w for w in terms if _pat(w).search(t)]


def screen(cqid, title, abstract, rules=RULES):
    """抄録の段階の印。戻り値: {"decision": 採用候補 / 判定なし, "reason": "", "matched": 当たった語}。
    論理式 (A OR (B AND C)) AND D に当たる文献を「採用候補」とする。当たらない文献を、除外しない(語がないことだけを根拠に除外しない。統括委員長の指示 2026-11-30)。"""
    d_terms = (rules.get("D") or {}).get(cqid) or []
    text = f"{title} {abstract}"; m = {g: hits(rules[g], text) for g in ("A", "B", "C")}; m["D"] = hits(d_terms, text)
    ok = bool((m["A"] or (m["B"] and m["C"])) and m["D"])
    return {"decision": "採用候補" if ok else "判定なし", "reason": "", "matched": m}


TITLE = RULES["タイトルスクリーニング"]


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
