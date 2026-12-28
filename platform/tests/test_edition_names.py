"""書名の表記の試験(統括委員長の指示 2026-12-23:「手引きでなくガイドライン。絶対に間違えてはいけない。」)。  python3 -m pytest platform/tests/test_edition_names.py -q
「手引き」は 2017年版の書名の語。2023年版と 2028年版は「診療ガイドライン」。誤った表記は、この試験の中でも、語をつないで作る(ファイルに書かない)。"""
import glob, importlib.util, json, os, re, zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("edition_check", os.path.join(ROOT, "governance", "edition_check.py"))
EC = importlib.util.module_from_spec(spec); spec.loader.exec_module(EC)
T = "手引き"; NEW = "ガイドライン2023年版の効果検証"


def test_pattern_finds_the_wrong_names_only():
    for bad in (T + "2023年版の効果検証", T + " 2023年版", T + "　2028年版", T + "(2023年版)", T + "「2028", "2023年版の" + T, "2028年の" + T):
        assert EC.PAT.search(bad), bad
    for ok in ("がん薬物療法に伴う末梢神経障害マネジメントの" + T + "2017年版", T + "2017 の式", "2023年版は" + T + "2017 の式で", "2017年" + T + "時点(~2016.5, 40件)の記録。2023年版の検索", NEW,
               "がん薬物療法に伴う末梢神経障害診療ガイドライン2028年版", "『Minds 診療ガイドライン作成マニュアル 2020 ver.3.0』"):
        assert not EC.PAT.search(ok), ok


def test_section_l_is_named_guideline_everywhere():
    plan = json.load(open(os.path.join(ROOT, "governance", "approved_plan.json"), encoding="utf-8"))
    assert plan["総論"]["L"] == NEW + ":山本" and plan["タイトル"] == "がん薬物療法に伴う末梢神経障害診療ガイドライン2028年版"
    dec = plan["統括委員長の決定(2026-10-07以降。企画書に記載がない事項の決定)"]
    assert len(dec) >= 116 and dec[115].startswith("総論 L の表記を、「" + NEW + "」とする(統括委員長の指示 2026-12-23:「手引きでなくガイドライン。絶対に間違えてはいけない。」)。")
    u = next(x for x in json.load(open(os.path.join(ROOT, "data", "gl2023", "units.json"), encoding="utf-8")) if x["key"] == "L")
    assert u["title"] == "L. " + NEW and u["chapter_title"] == "L．「がん薬物療法に伴う末梢神経障害マネジメントの" + T + "2017年版」公表の効果の検証"   # 2023年版の章の題は、原文のまま
    files = [os.path.basename(f) for f in glob.glob(os.path.join(ROOT, "soron", "out", "総論L_*.docx"))]; assert files == ["総論L_" + NEW + ".docx"]
    t = re.sub(r"<[^>]+>", "", zipfile.ZipFile(os.path.join(ROOT, "soron", "out", files[0])).read("word/document.xml").decode("utf-8"))
    assert "総論 L. " + NEW in t and "総論「" + NEW + "」の改訂原稿のご執筆を、お願い申し上げます。" in t and "マネジメントの" + T + "2017年版」公表の効果の検証" in t
    m = re.sub(r"<[^>]+>", "", zipfile.ZipFile(os.path.join(ROOT, "manuals", "out", "5_総論の執筆者の手順書.docx")).read("word/document.xml").decode("utf-8"))
    assert "L" + NEW + "山本瀬奈" in m and "2026年12月28日 改訂" in m   # 総論の執筆者の手順書の改訂日(総論 K の担当の追加。2026-12-28)
    assert f'["L", "{NEW}", "山本"]' in open(os.path.join(ROOT, "soron_gas", "Code.gs"), encoding="utf-8").read()


def test_repository_has_no_wrong_name(tmp_path):
    assert EC.scan() == []                                           # リポジトリのファイルの名前と中身
    # 検査が、ファイルの名前、文字のファイル、Word の中で 2つの区切りに分かれた語を、見つける
    (tmp_path / "a").mkdir(); (tmp_path / "a" / "note.gs").write_text('["L", "' + T + '2023年版の効果検証"]', encoding="utf-8")
    (tmp_path / ("総論L_" + T + "2023年版の効果検証.txt")).write_text("本文", encoding="utf-8")
    with zipfile.ZipFile(tmp_path / "b.docx", "w") as z: z.writestr("word/document.xml", "<w:p><w:r><w:t>" + T + "</w:t></w:r><w:r><w:t>2028年版</w:t></w:r></w:p>")
    (tmp_path / "ok.md").write_text("がん薬物療法に伴う末梢神経障害マネジメントの" + T + "2017年版", encoding="utf-8")
    (tmp_path / ("d_" + T + "２０２８年版")).mkdir()                                                    # フォルダの名前(全角の数字)
    (tmp_path / "_企画書外_保留").mkdir(); (tmp_path / "_企画書外_保留" / "x.md").write_text(T + "2023年版", encoding="utf-8")
    (tmp_path / "approved_plan.json").write_text(T + "2023年版", encoding="utf-8")   # 企画書の表記を記録する決定の記録は、対象の外
    got = sorted(rel for rel, _ in EC.scan(str(tmp_path)))
    assert got == sorted([os.path.join("a", "note.gs"), "b.docx", "d_" + T + "２０２８年版", "総論L_" + T + "2023年版の効果検証.txt"]) and ("d_" + T + "２０２８年版", "フォルダの名前") in EC.scan(str(tmp_path)) and ("総論L_" + T + "2023年版の効果検証.txt", "ファイルの名前") in EC.scan(str(tmp_path))
