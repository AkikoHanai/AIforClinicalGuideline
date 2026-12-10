"""委員に渡す文書の全ての文の、根拠の照合(governance/claim_audit.py)。検査が、根拠のない文と、出典と違う引用文を、NG にすることも確かめる。"""
import copy, json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); GOV = os.path.join(HERE, "..", "governance"); sys.path.insert(0, GOV)
import claim_audit as CA  # noqa: E402

RULES = json.load(open(os.path.join(GOV, "claim_sources.json"), encoding="utf-8"))["文"]


def test_every_sentence_has_a_basis_that_matches_its_source():
    rows, errs = CA.audit(); assert not errs, errs[:5]
    assert len(rows) > 500 and len({name for name, _, _ in rows}) == 30   # 手順書 10件(時期ごとの 6件を含む。2026-12-10 に「統括委員会の検討事項」を除いた)、用語の定義、総論の依頼書 19件
    for name, u, res in rows: assert res, (name, u)   # 根拠が 0件の文はない


def test_a_sentence_without_a_basis_is_rejected():
    docs = CA.documents() + [("試験.docx", ["会議は、2027年5月に開きます。"])]
    _, errs = CA.audit(docs=docs); assert any("根拠の記載がない文" in e and "2027年5月" in e for e in errs)


def test_a_quote_that_is_not_in_the_source_is_rejected():
    for kind, old, new in (("決定", "成立: 参加75%以上かつ最多80%以上、最大3回", "成立: 参加70%以上かつ最多80%以上、最大3回"), ("前回Scope", "18歳以上を対象とする", "20歳以上を対象とする"),
                           ("企画書", "文献複写が必要なものに関しては、監修者に相談後華井が取り寄せる", "文献複写は、各委員が自分で取り寄せる"), ("規則", "文献の引用は PMID を付ける", "文献の引用は DOI を付ける")):
        rules = copy.deepcopy(RULES); n = 0
        for r in rules:
            for b in r["根拠"]:
                if b["k"] == kind and b.get("q") == old: b["q"] = new; n += 1
        assert n, (kind, old)
        _, errs = CA.audit(rules=rules); assert any("根拠と一致しない" in e for e in errs), kind


def test_a_button_name_that_is_not_on_the_screen_is_rejected():
    docs = CA.documents() + [("試験.docx", ["「検索を実行する」を押します。"])]
    rules = copy.deepcopy(RULES) + [{"文": "「検索を実行する」を押します。", "根拠": [{"k": "画面", "q": []}]}]
    _, errs = CA.audit(docs=docs, rules=rules); assert any("「検索を実行する」が、画面にも文書にもない" in e for e in errs)


def test_a_program_fact_that_changed_is_rejected():
    rules = copy.deepcopy(RULES); n = 0
    for r in rules:
        for b in r["根拠"]:
            if b["k"] == "プログラム" and b.get("q") == "VOTE_MAX_ROUNDS = 3": b["q"] = "VOTE_MAX_ROUNDS = 5"; n += 1
    assert n; _, errs = CA.audit(rules=rules); assert any("根拠と一致しない" in e for e in errs)


def test_a_negative_sentence_is_rejected_unless_it_is_a_quoted_source():
    """文は肯定文で書く(統括委員長の指示 2026-12-07)。否定の表現がある文は、NG。出典の文をそのまま載せる文は、claim_sources.json の「否定文」に理由があるものだけ、載せられる。"""
    for t in ("会議は開きません。", "ポータルは計算しない。", "相手の判定を見ずに行います。", "一覧に氏名がなく、登録を進められないときは、連絡してください。"):
        docs = CA.documents() + [("試験.docx", [t])]; rules = copy.deepcopy(RULES) + [{"文": t, "根拠": [{"k": "見出し"}], "記入欄": True}]
        _, errs = CA.audit(docs=docs, rules=rules); assert any("否定の表現" in e for e in errs), t
    for t in ("投票は、全ての CQ の EtD の下書きが集まった後に、実施します。", "「作成できず」の行があるときは、「AI下書きを作る」を押してください。", "3 推奨なし、4 行わないことを弱く推奨", "必ず 1 件ずつ、まず確認します。件数が少ない項目は、いずれも対象です。"):
        assert not CA.negative(t), t
    rules = copy.deepcopy(RULES); n = 0
    for r in rules:
        if r.get("否定文") and not r.get("型"): del r["否定文"]; n += 1
    assert n >= 3
    _, errs = CA.audit(rules=rules); assert sum("否定の表現" in e for e in errs) >= 3   # 「否定文」の理由を外すと、出典の文も NG になる
