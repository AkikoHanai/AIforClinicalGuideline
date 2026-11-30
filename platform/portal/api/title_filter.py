"""AI の一次スクリーニング(題名と抄録)。規則は title_filter.json(統括委員長の指示 2026-11-30)の語と論理式だけを使う。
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
    """戻り値: {"decision": 採用候補 / 保留 / 除外 / "", "reason": 除外理由, "matched": 当たった語}。D がない CQ は、判定しない(decision が空)。"""
    d_terms = (rules.get("D") or {}).get(cqid)
    if not d_terms: return {"decision": "", "reason": "", "matched": {}}
    def ev(text):
        m = {g: hits(rules[g], text) for g in ("A", "B", "C")}; m["D"] = hits(d_terms, text)
        return m, bool(m["A"] or (m["B"] and m["C"])), bool(m["D"])
    m, cipn, itv = ev(f"{title} {abstract}")
    if cipn and itv: return {"decision": "採用候補", "reason": "", "matched": m}
    if not str(abstract or "").strip(): return {"decision": "保留", "reason": "", "matched": m}
    return {"decision": "除外", "reason": "CIPNに関する研究でない" if not cipn else "本CQの介入を評価していない", "matched": m}
