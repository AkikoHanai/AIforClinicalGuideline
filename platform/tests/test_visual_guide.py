"""図解の手順書と動画(platform/manuals/visual)の文の検査。
統括委員長の依頼(2026-12-28)「インフォグラフィックな手順書または手順動画作れる？？」で作った。委員に渡す文書であるため、手順の文は、根拠の検査を通った手順書の文と同じにする。
1. 手順の文(text.js の steps)は、手順書「4_手順書_時期1_一次スクリーニング」「5_総論の執筆者の手順書」の文と同じ。
2. 図解と動画に載せる全ての文は、肯定文(否定の表現なし)で、書名の誤った表記がない。"""
import json, os, re, subprocess, sys, zipfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."); VIS = os.path.join(ROOT, "manuals", "visual")
sys.path.insert(0, os.path.join(ROOT, "governance"))
import claim_audit as CA   # noqa: E402
import edition_check as EC  # noqa: E402


def docx_text(name):
    x = zipfile.ZipFile(os.path.join(ROOT, "manuals", "out", name)).read("word/document.xml").decode("utf-8")
    return "\n".join("".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", p)) for p in re.findall(r"<w:p[ >].*?</w:p>", x, flags=re.S))


def texts():
    js = "const T = require('./text'); console.log(JSON.stringify({ steps: T.steps, minds: T.minds, noneNote: T.noneNote, login: T.login, facts: T.facts, note: T.note, samples: [T.sampleReview, T.sampleWhy, T.sampleOpinion], video: T.video({ kind: 'FRQ', cqTitle: '併用療法による治療', key: 'E', soronTitle: 'リスク因子' }) }))"
    return json.loads(subprocess.run(["node", "-e", js], cwd=VIS, capture_output=True, text=True, check=True).stdout)


def test_steps_are_the_sentences_of_the_manuals():
    T = texts(); m1 = docx_text("4_手順書_時期1_一次スクリーニング.docx"); wr = docx_text("5_総論の執筆者の手順書.docx")
    strip = lambda s: re.sub(r"^\d+\.\s*", "", s)
    lines1 = {strip(l) for l in m1.split("\n")}; lines5 = {strip(l) for l in wr.split("\n")}
    for k, s in T["steps"].items():
        src = lines1 if k[0] in "fc" else None if k == "ai" else lines5
        if k == "ai": assert s in m1, k            # 段落の中の 2文
        else: assert s in src, (k, s[:30])         # 手順の 1行と、同じ文
    for s in T["minds"]["same"] + T["minds"]["added"]: assert s in m1, s[:30]   # Minds との対応の文も、時期①の手順書の文
    dec = json.load(open(os.path.join(ROOT, "governance", "approved_plan.json"), encoding="utf-8"))["統括委員長の決定(2026-10-07以降。企画書に記載がない事項の決定)"]
    assert dec[122].startswith("図解の手順書と手順の動画(platform/manuals/visual)に、「" + T["minds"]["title"] + "」の枠を載せて、委員に渡す(統括委員長の選択 2026-12-28:「この文で渡す」。")   # 枠の文は、統括委員長が選んだ文
    assert "文献選択の流れ図(Minds SR-2 文献検索フローチャート)" in open(os.path.join(ROOT, "portal", "web", "app.js"), encoding="utf-8").read()   # 画面の見出し
    assert T["login"]["code"] in open(os.path.join(ROOT, "portal", "web", "index.html"), encoding="utf-8").read()   # ログインの画面の文


def test_all_sentences_are_affirmative_and_use_the_right_title():
    T = texts(); flat = []
    def walk(v):
        if isinstance(v, str): flat.append(v)
        elif isinstance(v, dict): [walk(x) for x in v.values()]
        elif isinstance(v, list): [walk(x) for x in v]
    walk(T)
    pdf = open(os.path.join(VIS, "build_pdf.js"), encoding="utf-8").read()
    flat += [re.sub(r"\$\{[^}]*\}", "", c) for c in re.findall(r'<p class="cap">([^<]*)</p>', pdf)] + re.findall(r"chip\(\d+, '([^']*)'\)", pdf)   # 図の説明と、全体の流れの文
    assert len(flat) > 60
    for s in flat:
        for u in [x for x in re.split(r"(?<=。)", s) if x.strip()]:
            assert not CA.negative(u), (CA.negative(u), u)
        assert not EC.PAT.search(s), s
    assert "2028年版" in T["video"]["title"][2] and "ガイドライン" in T["video"]["title"][2]
