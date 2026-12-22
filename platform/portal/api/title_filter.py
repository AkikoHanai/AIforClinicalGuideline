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
ABSTRACT = RULES["抄録の判定"]   # AI が抄録を読んで付ける下書き(統括委員長の選択 2026-12-21「下書きを付ける」)。除外基準、適格基準、AI への指示は、TITLE の文を使う
D_REASON = "本CQの介入を評価していない"   # タイトルに、検索式の介入語(D 群)も CIPN の語もない文献の除外理由(スクリーニングの除外理由の選択肢にある文)

PUBTYPE = RULES["出版の種類の規則"]   # PubMed の出版の種類による除外の下書き(統括委員長の選択 2026-12-22「Editorial・Comment・News」)


def pubtype_excluded(pubtypes, rule=PUBTYPE):
    """PubMed の出版の種類(PublicationType の一覧)が、除外する種類(Editorial、Comment、News)に当たる文献か。
    戻り値: 当たるときは {"reason": 除外基準 5 の文, "basis": "PubMed の出版の種類: Comment", "types": 当たった種類}。当たらないときは None。
    試験、メタアナリシス、観察研究、症例報告などの種類(対象の外とする種類)も付いた文献は、当たらない(これまでの順で扱う)。"""
    types = [str(t).strip() for t in (pubtypes or []) if str(t).strip()]
    hit = [t for t in types if t.lower() in {x.lower() for x in rule["除外する種類"]}]
    if not hit or any(k.lower() in t.lower() for t in types for k in rule["対象の外とする種類"]): return None
    return {"reason": TITLE["除外基準"][4], "basis": "PubMed の出版の種類: " + "、".join(hit), "types": hit}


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


def abs_key(abstract):
    """抄録の内容の印(AI が読んだ抄録と、いまの抄録が同じかを、照合する)。"""
    import hashlib
    return hashlib.sha1(_norm(abstract).encode("utf-8")).hexdigest()[:12]


def _quote(s):
    """AI が返した根拠の語句から、前後の引用符と、前後の省略の印を除く。"""
    s = str(s or "").strip()
    for _ in range(3): s = re.sub(r"^(\.\.\.|…)+|(\.\.\.|…)+$", "", s).strip().strip("\"'“”‘’「」『』").strip()
    return s


def check_abstract_result(title, abstract, r, rule=TITLE):
    """AI の抄録の判定の結果 1件を検める。除外は、除外基準の番号(1〜)と、タイトルまたは抄録にその文字のままある根拠の語句がある場合に限る。
    採用候補は、AI の結果のまま受け取る(根拠の語句は、タイトルまたは抄録にあるものだけを残す)。それ以外(結果なし、検めを通らない除外)は「判定なし」とし、理由(note)を付ける。
    AI が返した語を、プログラムが別の結果に置き換えることは、しない(除外の検めを通らない結果を、採用候補にしない)。"""
    if r.get("unreadable"): return {"decision": "判定なし", "criterion": 0, "reason": "", "basis": "", "note": f"AI の応答を、読み取れなかった({r['unreadable']})"}
    try: n = int(r.get("criterion") or 0)
    except (TypeError, ValueError): n = 0
    basis = _quote(r.get("basis")); found = len(basis) >= 3 and _norm(basis) in _norm(f"{title} \n {abstract}")
    if r.get("decision") == "除外":
        if 1 <= n <= len(rule["除外基準"]) and found: return {"decision": "除外", "criterion": n, "reason": rule["除外基準"][n - 1], "basis": basis[:200]}
        return {"decision": "判定なし", "criterion": 0, "reason": "", "basis": "", "note": "AI の除外の結果に、除外基準の番号、または、タイトルか抄録にある根拠の語句がない"}
    if r.get("decision") == "採用候補": return {"decision": "採用候補", "criterion": 0, "reason": "", "basis": basis[:200] if found else ""}
    return {"decision": "判定なし", "criterion": 0, "reason": "", "basis": "", "note": "AI の結果なし"}
