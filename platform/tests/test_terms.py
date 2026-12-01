"""用語(統括委員長の指摘 2026-12-01): 論文の Title は「タイトル」と書き、「題名」と書かない。「題名スクリーニング」は「タイトルスクリーニング」と書く。
画面、手順書、用語の定義、依頼書、出力、プログラムに、「題名」が残っていないこと。決定の記録(approved_plan.json)は、記録のため、書き替えない。"""
import glob, os, re, subprocess, zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OLD = "題" + "名"   # この検査のファイル自身に、検査する語を続けて書かない
SKIP = ("platform/_企画書外_保留/", "platform/governance/approved_plan.json", "platform/tests/test_terms.py")


def test_title_is_written_as_taitoru():
    files = [f for f in subprocess.check_output(["git", "-C", ROOT, "ls-files", "-z"], text=True).split("\0") if f and not f.startswith(SKIP)]
    bad = [f for f in files if OLD in f]
    for f in files:
        p = os.path.join(ROOT, f)
        if f.endswith((".docx", ".xlsx")):
            try: text = "".join(re.sub(r"<[^>]+>", "", zipfile.ZipFile(p).read(n).decode("utf-8", "ignore")) for n in zipfile.ZipFile(p).namelist() if n.endswith(".xml"))
            except zipfile.BadZipFile: continue
        else:
            try: text = open(p, encoding="utf-8").read()
            except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError): continue
        if OLD in text: bad.append(f)
    assert not bad, bad
    import json
    tf = json.load(open(os.path.join(ROOT, "platform", "portal", "api", "title_filter.json"), encoding="utf-8"))
    assert "タイトルスクリーニング" in tf and tf["タイトルスクリーニング"]["選別規則"] == "採用語の欠如または除外語の出現のみを根拠とした除外は行わない。タイトルから適格基準外であることが明確に判断できる文献を除外し、適格性が不明な文献は抄録スクリーニングの対象とする。"
    plan = json.load(open(os.path.join(ROOT, "platform", "governance", "approved_plan.json"), encoding="utf-8"))
    assert any("論文の Title は「タイトル」と書き" in d for d in plan["統括委員長の決定(2026-10-07以降。企画書に記載がない事項の決定)"])


def test_reference_notes_do_not_name_the_secretariat():
    """画面に出る検索の参考の注記に、「事務局」を書かない(事務局は、人の役割ではない。統括委員長の指示)。"""
    import json
    ref = json.load(open(os.path.join(ROOT, "platform", "data", "search_reference.json"), encoding="utf-8"))["cq"]
    assert not [n for v in ref.values() for n in (v.get("notes") or []) if "事務局" in n]

