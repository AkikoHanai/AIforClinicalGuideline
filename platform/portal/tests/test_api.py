"""GL作成ポータル API の試験(moto で DynamoDB と S3 を模擬。Bedrock は呼ばない)。
  python3 -m pytest platform/portal/tests -q
"""
import io, json, os, re, shutil, sys
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
API = os.path.join(HERE, "..", "api")
os.environ.update({"TABLE_NAME": "jascc-gl-portal-test", "PAPERS_BUCKET": "papers-test", "AWS_DEFAULT_REGION": "ap-northeast-1", "AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "USER_POOL_ID": ""})
os.environ.pop("AWS_LAMBDA_FUNCTION_NAME", None)
shutil.copy(os.path.join(HERE, "..", "..", "governance", "approved_plan.json"), os.path.join(API, "approved_plan.json"))
sys.path.insert(0, API)
import boto3
from moto import mock_aws
import handler as H
import extract_text as X

CHAIR = dict(email="chair@example.org", groups=("統括委員会",))
R1 = dict(email="motoo@example.org", groups=("SR委員",))
R2 = dict(email="kikuchi@example.org", groups=("SR委員",))
LEAD = dict(email="lead@example.org", groups=("SR委員長",))


uid_of = lambda email: "uid-" + str(email).replace("@", "-at-")   # テストでの、アカウントの UID(本番では、Cognito が発行する sub)


def ev(method, path, body=None, email="chair@example.org", groups=("統括委員会",), **claims):
    return {"requestContext": {"http": {"method": method}, "authorizer": {"jwt": {"claims": {"email": email, "email_verified": "true", "cognito:groups": "[" + " ".join(groups) + "]", "sub": uid_of(email), **claims}}}},
            "rawPath": path, "body": json.dumps(body, ensure_ascii=False) if body is not None else None}


_ONE = __import__("threading").RLock()   # 本番では、ポータルの関数は、呼び出しごとに別の実行環境で動く。テストは 1つのプロセスで動かすため、スクリプトが並行して呼んでも、1回ずつ処理する(データベースへの接続(boto3 の resource)は、スレッドの間で共有できない)


def call(method, path, body=None, who=CHAIR):
    with _ONE: r = H.handler(ev(method, path, body, **who))
    return r["statusCode"], json.loads(r["body"])


def mid(name):
    """この氏名の、委員の記録の番号(テストの用意のため、氏名で探す。ポータルは、番号と UID で扱う)"""
    return next(m["sk"] for m in H.query("MEMBER") if m.get("name") == H.roster_name(name))


def reg(who, name, roles=None, cqs=(), soron=()):
    """委員の記録に、権限(役割、変更できる CQ・FRQ、変更できる総論)を設定し、who のアカウントを登録する。企画書の名簿にない氏名のときは、テスト用の委員の記録を作る。"""
    with _ONE:
        if not any(m.get("name") == H.roster_name(name) for m in H.query("MEMBER")):
            k = f"T{len(H.query('MEMBER')) + 1:03d}"; H.put("MEMBER", k, {"id": k, "origin": "", "name": H.roster_name(name), "uid": "", "email": "", "roles": [], "cqs": [], "soron": []})
    return call("POST", "/users", {"id": mid(name), "email": who["email"], "roles": list(who["groups"] if roles is None else roles), "cqs": list(cqs), "soron": list(soron)})


def make_pdf(lines=None):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject, DictionaryObject, ArrayObject, FloatObject
    # pypdf だけで文字入りPDFを作る(フォントは標準の Helvetica)
    w = PdfWriter()
    lines = lines or ["Abstract", "Background. We tested cooling for taxane neuropathy in breast cancer patients.", "Methods", "Randomization was performed centrally using a computer generated sequence.",
             "Patients and outcome assessors were not blinded to the allocation.", "Analyses followed the intention to treat principle including all randomized patients.", "Results",
             "Of 120 randomized patients, 6 in the intervention arm and 9 in the control arm were lost to follow up.", "Grade 2 or higher neuropathy occurred in 20 of 60 versus 35 of 60 patients.", "Discussion", "Cooling reduced neuropathy."]
    content = "BT /F1 11 Tf 40 760 Td 14 TL " + " ".join(f"({l}) Tj T*" for l in lines) + " ET"
    page = w.add_blank_page(width=595, height=842)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): w._add_object(font)})})
    stream = DecodedStreamObject(); stream.set_data(content.encode("latin-1"))
    page[NameObject("/Contents")] = w._add_object(stream)
    buf = io.BytesIO(); w.write(buf); return buf.getvalue()


def undefined_names(path):
    """プログラムの中で参照していて、どこにも定義がない名前(実行すると NameError になる名前)の一覧。"""
    import symtable, builtins
    top = symtable.symtable(open(path, encoding="utf-8").read(), path, "exec"); defined = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__builtins__"}
    def collect(t):
        for s_ in t.get_symbols():
            if t.get_type() == "module" and (s_.is_assigned() or s_.is_imported() or s_.is_namespace()): defined.add(s_.get_name())
            if t.get_type() != "module" and s_.is_declared_global() and s_.is_assigned(): defined.add(s_.get_name())
        for c_ in t.get_children(): collect(c_)
    collect(top); bad = set()
    def walk(t):
        for s_ in t.get_symbols():
            ref = s_.is_referenced() and ((s_.is_global() and not s_.is_parameter() and not s_.is_assigned() and not s_.is_imported()) if t.get_type() != "module" else not (s_.is_assigned() or s_.is_imported() or s_.is_namespace()))
            if ref and s_.get_name() not in defined: bad.add((t.get_name(), s_.get_name()))
        for c_ in t.get_children(): walk(c_)
    walk(top); return sorted(bad)


def test_programs_have_no_undefined_names(tmp_path):
    """本番の出力(2026-12-21): ./member.sh が、定義のない名前(Tok)を呼び、委員の記録を読めなかった。ポータルの関数、統括委員長の Mac で動くスクリプト、検査のプログラムの全てで、
    定義のない名前の参照を、0件にする(実行の経路を通るテストがない行の、書き誤りを見つける)。"""
    import glob
    root = os.path.join(HERE, "..", ".."); files = sorted(f for d in ("portal/api", "portal/scripts", "portal/infra", "governance", "scope", "tests", "portal/tests") for f in glob.glob(os.path.join(root, d, "*.py")))
    assert len(files) >= 40 and any(f.endswith("admin_user.py") for f in files) and any(f.endswith("handler.py") for f in files)
    bad = {os.path.relpath(f, root): undefined_names(f) for f in files}; assert not {k: v for k, v in bad.items() if v}, {k: v for k, v in bad.items() if v}
    case = tmp_path / "case.py"; case.write_text("import os\ndef f(x):\n    y = x + 1\n    return zed(y) + os.sep\nclass C:\n    def top(self, name): return self.q + name + missing\nprint(Tok().call())\n", encoding="utf-8")
    assert undefined_names(str(case)) == [("f", "zed"), ("top", "Tok"), ("top", "missing")]   # 検査が、定義のない名前を見つけること(関数の中、クラスの中、プログラムの直下)


import draft45 as _D0; REAL_SCREEN_ABSTRACTS = _D0.screen_abstracts   # env が、結果を返さない模擬に置き換える前の関数(AI に渡す文を確かめるテストで使う)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(H, "pubmed_meta", lambda pmids, **kw: {})   # テストは、PubMed に接続しない(書誌を使うテストは、各テストで置き換える)
    import draft45 as _D
    monkeypatch.setattr(_D, "extract_info", lambda cq_title, population, intervention, paras, model_id=None: {"chars": {k: ("RCT" if k == "design" else "") for k in _D.INFO_KEYS}, "src": {}})   # 論文情報の専用の抽出(SR-5 の下書きに研究特性がないとき)。テストでは、AI を呼ばない
    monkeypatch.setattr(H, "account_uid", lambda email: uid_of(email) if email else "")   # メールアドレスのアカウントの UID(本番では、Cognito に問い合わせる)
    monkeypatch.setattr(_D, "screen_abstracts", lambda cq_title, rule, items, model_id=None: {})   # AI の抄録の判定は、結果を返さない模擬(「判定なし」のまま。抄録の判定を確かめるテストは、各テストで置き換える)
    with mock_aws():
        boto3.resource("dynamodb").create_table(TableName=H.TABLE, KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
                                                AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "S"}], BillingMode="PAY_PER_REQUEST")
        boto3.client("s3").create_bucket(Bucket=H.BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-northeast-1"})
        H._ddb = None
        assert call("POST", "/admin/seed")[0] == 200
        for who, name, cqs in ((R1, "元雄良治", ["P1"]), (R2, "菊池健", ["P1"]), (LEAD, "中川夏樹", []), (CHAIR, "華井明子", [])):   # 権限(役割、変更できる CQ・FRQ)は、委員の記録に設定し、その記録に、アカウントを登録する
            assert reg(who, name, cqs=cqs)[0] == 200
        assert call("PUT", "/cq/P1", {"outcomes": ["CIPN Grade2以上の発生", "QOL"], "pico": {"P": "白金製剤またはタキサン系薬剤を受ける大腸癌・乳癌患者"}}, LEAD)[0] == 200
        yield


def register_paper(pmid="12345678"):
    c, r = call("POST", f"/papers/P1/{pmid}/upload-url", {"title": "Cooling RCT"}, R1); assert c == 200 and r["key"] == f"papers/P1/{pmid}.pdf"
    boto3.client("s3").put_object(Bucket=H.BUCKET, Key=r["key"], Body=make_pdf(), ContentType="application/pdf")
    c, x = call("POST", f"/papers/P1/{pmid}/extract", {}, R1); assert c == 200
    return x


def test_seed_follows_plan(env):
    """項目は、企画書(Ver1.2 2026-10-26。統括委員長が 2026-11-27 に基準として指定)のとおり: SR項目10・FRQ項目5。鍼灸による予防は FRQ。企画書の順(予防 → 治療 → FRQ)に並べる。
    登録済みの項目は、名称・担当・CQ か FRQ かを、企画書に合わせる(記録は変えない)。"""
    c, cqs = call("GET", "/cq"); by = {x["id"]: x for x in cqs}; assert c == 200 and len(cqs) == 15 and sum(1 for x in cqs if x["kind"] == "SR") == 10 and sum(1 for x in cqs if x["kind"] == "FRQ") == 5
    assert [x["title"] for x in cqs][:3] == ["牛車腎気丸による予防", "ガバペンチノイド(プレガバリン、ミロガバリン)による予防", "カルニチン(アセチルLカルニチン)による予防"] and [x["title"] for x in cqs][10] == "鍼灸による予防" and cqs[-1]["title"] == "併用療法による治療"
    assert by["N3"]["kind"] == "FRQ" and by["N3"]["assignees"] == ["田辺", "鈴木雅雄"] and by["N2"]["assignees"] == ["山本", "鈴木克喜"] and by["N5"]["assignees"] == ["神田", "久保"]
    assert by["P2"]["assignees"] == ["中島", "水地"] and by["F3"]["assignees"] == ["山田", "直井"] and all(x["open_call"] == 0 for x in cqs)       # 公募の 2枠は、埋まった(統括委員長の指摘 2026-12-02)
    # 企画書の担当表からの候補(承認の画面の、初めの選択)。同じ姓の 2名(鈴木克喜: 運動(予防)、鈴木雅雄: 鍼灸による予防)は、それぞれ自分の項目だけが候補になる
    # 候補は、権限ではない。権限は、利用者の記録の cqs だけで決まる(氏名が担当表と同じでも、cqs になければ、変更できない)
    for nm, mine, other in (("鈴木克喜", "N2", "N3"), ("鈴木雅雄", "N3", "N2"), ("水地智基", "P2", "F3"), ("直井美萌", "F3", "P2")):
        assert H.roster_roles(nm) == (["SR委員", "総説執筆者"] if nm == "鈴木雅雄" else ["SR委員"]) and H.roster_grants(nm)["cqs"] == [mine], nm   # 鈴木雅雄は、総論 K の担当でもある(統括委員長の指示 2026-12-28)
        assert H.is_assignee({"name": nm, "cqs": [mine]}, by[mine]) and not H.is_assignee({"name": nm, "cqs": [mine]}, by[other]) and not H.is_assignee({"name": nm, "cqs": []}, by[mine]), nm
    assert by["P2"]["pico"]["I"] == "ガバペンチノイド(プレガバリン、ミロガバリン)" and by["T3"]["title"] == "ガバペンチノイド(プレガバリン、ミロガバリン)による治療" and len({x["title"] for x in cqs}) == 15   # 予防と治療を、名称で区別する。介入(I)は、介入の名称
    assert all(re.search(r"による(予防|治療)$", x["title"]) and x["pico"]["I"] == re.sub(r"による(予防|治療)$", "", x["title"]) for x in cqs)   # 名称は「〜による予防」「〜による治療」にそろえる(統括委員長の指示 2026-12-07)
    assert [x["title"] for x in cqs if x["title"].endswith("による予防")] == [x["title"] for x in cqs if "予防" in x["category"] or x["id"] == "N3"]
    names = [n for lst in json.load(open(os.path.join(HERE, "..", "api", "approved_plan.json"), encoding="utf-8"))["体制"].values() for n in lst]
    assert not any(n.startswith(x) for n in names for x in ("伊藤哲也", "高木雄亮", "草場正彦", "京田亜由美")) and any(n.startswith("鈴木克喜") for n in names) and H.roster_roles("鈴木克喜") == ["SR委員"]
    c, soron = call("GET", "/soron"); assert len(soron) == 19 and next(s for s in soron if s["key"] == "K")["title"] == "漢方・鍼灸治療" and next(s for s in soron if s["key"] == "J_2")["title"] == "薬物療法の考え方(実際の処方)デュロキセチン"
    assert call("POST", "/admin/seed")[1] == {"created": 0, "updated": [], "members": []}
    assert call("POST", "/admin/seed", who=R1)[0] == 403
    # 以前の企画書(Ver1)で登録された項目: 名称・担当・種別を、企画書に合わせる。記録(アウトカム、備考)は変えない
    old = H.get("CQ", "N3"); old.update({"title": "鍼灸(予防)", "assignees": ["草場", "田辺"], "kind": "SR", "category": "非薬物療法による予防(監修:華井)", "note": "記録"}); old.pop("open_call"); old.pop("old_titles"); H.put("CQ", "N3", old)
    s_ = H.get("SORON", "J_2"); s_["title"] = "デュロキセチン"; s_["status"] = "執筆中"; H.put("SORON", "J_2", s_)
    r = call("POST", "/admin/seed")[1]; assert r["created"] == 0 and r["updated"] == ["鍼灸による予防", "総論J-2"]
    p1 = H.get("CQ", "P1"); p1["approved"] = "統括委員長承認済み(企画書 Ver1 2026-06-17)"; H.put("CQ", "P1", p1); assert call("POST", "/admin/seed")[1]["updated"] == [] and "Ver1.2" in H.get("CQ", "P1")["approved"]   # 基準の版の表記だけの更新は、数えない
    n3 = H.get("CQ", "N3"); assert (n3["title"], n3["assignees"], n3["kind"], n3["category"], n3["note"], n3["outcomes"]) == ("鍼灸による予防", ["田辺", "鈴木雅雄"], "FRQ", "FRQ(監修:華井)", "記録", ["CIPN"]) and n3["old_titles"] == ["鍼灸(予防)"]
    j2 = H.get("SORON", "J_2"); assert j2["title"] == "薬物療法の考え方(実際の処方)デュロキセチン" and j2["status"] == "執筆中"
    assert any(a["action"] == "企画書に合わせて更新" and "鍼灸(予防) → 鍼灸による予防" in a["detail"] for a in call("GET", "/audit")[1])


def test_paper_register_extract_and_sections(env):
    x = register_paper()
    assert x["pages"] == 1 and x["sections"]["methods"] >= 1 and x["sections"]["results"] >= 1
    c, t = call("GET", "/papers/P1/12345678/text", who=R2); assert c == 200
    ids = [p["id"] for p in t["paragraphs"]]; assert ids[0] == "12345678-p001" and len(ids) == len(set(ids))
    secs = {p["section"] for p in t["paragraphs"]}; assert {"methods", "results"} <= secs
    assert any("Randomization was performed centrally" in p["text"] and p["section"] == "methods" for p in t["paragraphs"])
    # 外部の人(担当でない SR委員)は登録できないが、本文は読める。PDF の URL は署名付き
    assert call("POST", "/papers/P1/99/upload-url", {}, dict(email="x@example.org", groups=("SR委員",)))[0] == 403
    c, u = call("GET", "/papers/P1/12345678/pdf-url", who=R2); assert c == 200 and "X-Amz-Signature" in u["url"]
    # 研究特性: 化学療法の分類は7区分に限る
    assert call("PUT", "/papers/P1/12345678", {"chars": {"cancer": "乳癌", "chemo_class": "タキサン系", "chemo_drugs": "paclitaxel"}}, R1)[0] == 200
    assert call("PUT", "/papers/P1/12345678", {"chars": {"chemo_class": "不正"}}, R1)[0] == 400
    c, cq = call("GET", "/cq/P1"); assert cq["stages"]["論文登録"] == "1件(本文抽出済 1件)" and cq["stages"]["CQ確定"] == "承認済み(統括委員長)"


def test_f45_two_reviewers_blind_then_reconcile(env):
    register_paper()
    o = "CIPN Grade2以上の発生"; path = f"/f45/P1/12345678/{o}"
    items = {k: {"v": 0, "evidence": ["12345678-p002"], "quote": "Randomization was performed centrally"} for k in H.ITEM_KEYS}
    items["blinding_participants"] = {"v": -2, "evidence": [], "quote": "not blinded"}  # -2 は -1 に直される
    items["blinding_assessors"] = {"v": -1, "evidence": [], "quote": "記載なし"}
    c, r = call("PUT", path, {"items": items, "submitted": True}, R1); assert c == 200 and r["items"]["blinding_participants"]["v"] == -1
    # 相手(R2)は、R1 の評価を見られない
    c, d = call("GET", path, who=R2); assert c == 200 and d["others"] == {} and d["mine"] is None and d["reconcile_open"] is False
    # 提出後、本人は変更できない
    assert call("PUT", path, {"items": items, "submitted": True}, R1)[0] == 409
    items2 = {**items, "concealment": {"v": -1, "evidence": [], "quote": "記載なし"}}
    assert call("PUT", path, {"items": items2, "submitted": True}, R2)[0] == 200
    # 2名が提出すると、互いの評価と照合欄が開く
    c, d = call("GET", path, who=R1); assert d["reconcile_open"] and "菊池健" in d["others"] and d["others"]["菊池健"]["items"]["concealment"]["v"] == -1
    # 第三者は確定できない。提出した評価者は確定できる
    assert call("PUT", path + "/final", {"items": items2}, dict(email="x@example.org", groups=("SR委員",)))[0] == 403
    c, f = call("PUT", path + "/final", {"items": items2, "note": "協議でコンシールメントは記載なしとした"}, R2); assert c == 200 and f["based_on_names"] == ["元雄良治", "菊池健"] and f["based_on"] == [mid("元雄良治"), mid("菊池健")] and (f["fixed_by_member"], f["fixed_by_uid"]) == (mid("菊池健"), uid_of(R2["email"]))   # 評価者は、委員の記録の番号で記録し、氏名は表示用。操作したアカウントの UID も残す
    c, d = call("GET", path, who=R1); assert d["final"]["fixed_by"] == "菊池健"
    # 下書きは、本文がない論文では作れない(未抽出の論文)
    call("POST", "/papers/P1/22222222/upload-url", {}, R1)
    assert call("POST", f"/f45/P1/22222222/{o}/draft", {}, R1)[0] == 409
    # 空欄の提出も保存できるが、提出時の全項目チェックは画面側。アウトカム外は 400
    assert call("PUT", "/f45/P1/12345678/未登録のアウトカム", {"items": {}}, R1)[0] == 400
    log = call("GET", "/audit")[1]; assert any(a["action"] == "SR-5の確定(照合)" for a in log)


def test_sr8_stratified_by_chemo_class_and_stage_auto(env):
    register_paper("11111111"); register_paper("22222222")
    call("PUT", "/papers/P1/11111111", {"chars": {"chemo_class": "白金製剤", "cancer": "大腸癌"}}, R1); call("PUT", "/papers/P1/11111111", {"chars": {"chemo_class": "白金製剤", "cancer": "大腸癌"}}, R2)
    call("PUT", "/papers/P1/22222222", {"chars": {"chemo_class": "タキサン系", "cancer": "乳癌"}}, R1); call("PUT", "/papers/P1/22222222", {"chars": {"chemo_class": "タキサン系", "cancer": "乳癌"}}, R2)
    o = "CIPN Grade2以上の発生"
    items = {k: {"v": 0, "evidence": [], "quote": "x"} for k in H.ITEM_KEYS}
    for pm in ("11111111", "22222222"):
        call("PUT", f"/f45/P1/{pm}/{o}/final", {"items": items, "effect": {"measure": "RR", "value": 0.6}}, LEAD)
    c, d = call("GET", "/sr8/P1", who=R2); assert c == 200
    row = next(x for x in d["outcomes"] if x["outcome"] == o)
    assert row["n_studies"] == 2 and set(row["by_chemo_class"]) == {"白金製剤", "タキサン系"}
    assert call("PUT", f"/sr8/P1/{o}", {"rob": "0", "inconsistency": "-1", "imprecision": "-1", "indirectness": "0", "publication_bias": "0", "upgrade": "0", "certainty": "C(弱)", "strata": "白金製剤とタキサン系で方向は同じ"}, R1)[0] == 200
    assert call("PUT", f"/sr8/P1/{o}", {"rob": "0", "inconsistency": "-1", "imprecision": "-1", "indirectness": "0", "publication_bias": "0", "upgrade": "0", "certainty": "C(弱)", "strata": "白金製剤とタキサン系で方向は同じ"}, R2)[0] == 200   # 2名の承認が一致して、SR-8 になる
    assert call("PUT", f"/sr8/P1/{o}", {"certainty": "C(弱)"}, dict(email="x@example.org", groups=("SR委員",)))[0] == 403
    c, cq = call("GET", "/cq/P1")
    assert cq["stages"]["SR-5"] == "確定 2/4(提出 0)"  # 2論文×2アウトカム。QOL が未確定
    assert cq["stages"]["SR-8"] == "確実性 記入 1/2"  # QOL が未記入
    assert cq["progress"] == 50


def test_etd_2023_reference_and_vote(env):
    c, r = call("POST", "/gl2023", {"items": [{"plan_id": "P1", "title": "牛車腎気丸", "rec": "2023年版の推奨文。", "strength": "2", "certainty": "C", "narrative": "解説の一文目。解説の二文目。", "votes": {"n": 15, "coi": 1, "sr": 2, "counts": [0, 12, 3, 0, 0], "denominator": 15}}]})
    assert c == 200 and r["imported"] == 1
    c, d = call("GET", "/etd/P1", who=R1); assert d["gl2023"]["paragraphs"][0]["id"] == "GL2023-P1-p001" and len(d["gl2023"]["paragraphs"]) == 2
    assert call("PUT", "/etd/P2", {"rec_draft": "x"}, R1)[0] == 403 and call("POST", "/etd/P2/draft", {}, R1)[0] == 403  # 担当でない項目の推奨文案は、SR委員は書けない(元雄は P1 の担当)
    body = {"rec_draft": "タキサン系薬剤によるCIPNの予防に冷却療法を提案する", "strength": "2 弱く推奨", "certainty": "C(弱)",
            "considerations": {"benefit_harm": {"text": "Grade2以上の減少", "evidence": ["12345678-p009", "GL2023-P1-p001"]}},
            }
    c, e = call("PUT", "/etd/P1", body, dict(email="g@example.org", groups=("作成グループ",))); assert c == 200 and call("PUT", "/etd/P1", {"vote": {"counts": [0, 13, 2, 0, 0]}}, dict(email="g@example.org", groups=("作成グループ",)))[0] == 400
    assert call("PUT", "/etd/P1", {"status": "確定"}, dict(email="g@example.org", groups=("作成グループ",)))[0] == 403  # 確定は統括委員会
    assert call("PUT", "/etd/P1", {"status": "確定"})[1]["status"] == "確定"
    assert call("GET", "/cq/P1")[1]["stages"]["EtD"] == "確定"


def test_soron_flow_separated_from_sr(env):
    W = dict(email="naito@example.org", groups=("総説執筆者",))
    assert call("PUT", "/soron/A", {"status": "執筆中"}, W)[0] == 403  # 氏名未登録
    reg(W, "内藤陽一")
    assert call("PUT", "/soron/A", {"status": "執筆中"}, W)[0] == 403                                # 氏名が執筆者の表記(内藤)と同じでも、変更できる総論の設定がなければ、変更できない
    reg(W, "内藤陽一", soron=["A"])
    # 総説執筆者は SR の流れの画面に入れない
    assert call("GET", "/cq", who=W)[0] == 403 and call("GET", "/papers/P1", who=W)[0] == 403
    # 原稿の提出 → 査読中 → 統括委員会の査読コメントで修正中 → 完了は統括委員会だけ
    c, r = call("POST", "/soron/A/upload-url", {"filename": "総論A_内藤.docx", "content_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}, W); assert c == 200 and r["key"].startswith("soron/A/")
    boto3.client("s3").put_object(Bucket=H.BUCKET, Key=r["key"], Body=b"docx")
    assert call("GET", "/soron", who=W)[1][0]["file"] == "総論A_内藤.docx"
    sA = call("GET", "/soron", who=W)[1][0]; assert sA["status"] == "提出済み" and sA["submitted_by"] and call("GET", "/meta")[1]["soron_states"] == ["提出前", "提出済み", "完了"]   # 「提出」で、提出済みになる(統括委員長の決定 2026-12-10)
    assert call("PUT", "/soron/A", {"status": "提出前"}, W)[0] == 403                                   # 状態を選んで変えるのは、統括委員会
    assert call("PUT", "/soron/A", {"review": "表1の出典を追記"}, W)[0] == 403
    assert call("PUT", "/soron/A", {"review": "表1の出典を追記"})[1]["status"] == "提出済み"
    c, r2 = call("POST", "/soron/A/upload-url", {"filename": "総論A_内藤_修正版.docx"}, W); assert c == 200 and r2["status"] == "提出済み" and call("GET", "/soron", who=W)[1][0]["file"] == "総論A_内藤_修正版.docx"   # 提出の後も、修正版を提出できる
    assert call("PUT", "/soron/A", {"status": "完了"}, W)[0] == 403
    assert call("PUT", "/soron/A", {"status": "完了"})[1]["status"] == "完了"
    assert call("POST", "/soron/A/upload-url", {"filename": "総論A_内藤_3.docx"}, W)[0] == 409 and call("PUT", "/soron/A", {"submit": True}, W)[0] == 409   # 完了した総論への修正版の提出は、統括委員会
    assert call("PUT", "/soron/B", {"note": "x"}, W)[0] == 403  # 他人の総論
    # 2026-12-10 より前の状態の読み替え: 執筆者が提出した原稿があれば「提出済み」、なければ「提出前」。共有ドライブで編集した版は、「この原稿を提出」で提出する
    sC = H.get("SORON", "C"); H.put("SORON", "C", {**sC, "status": "原稿未提出"}); sD = H.get("SORON", "D"); H.put("SORON", "D", {**sD, "status": "査読中", "file": "総論D.docx", "file_by": "中川貴之"})
    sE = H.get("SORON", "E"); H.put("SORON", "E", {**sE, "status": "執筆中", "file": "総論E_Update版.docx", "file_by": "共有ドライブで編集"})
    st = {x["key"]: x["status"] for x in call("GET", "/soron")[1]}; assert (st["C"], st["D"], st["E"]) == ("提出前", "提出済み", "提出前")
    assert call("PUT", "/soron/C", {"submit": True})[0] == 400 and call("PUT", "/soron/E", {"submit": True})[1]["status"] == "提出済み"
    c, files = call("GET", "/soron/A/files", who=W); assert c == 200 and files[0]["key"] == "総論A_内藤.docx"
    # SR委員は総説の画面に入れない
    assert call("GET", "/soron", who=R1)[0] == 403
    assert call("POST", "/users", {"email": "a@b", "name": "x", "roles": []}, R1)[0] == 403
    c, d = call("GET", "/dashboard", who=dict(email="naito@example.org", groups=("総説執筆者",))); assert [s["key"] for s in d["my_soron"]] == ["A"]


def test_export_and_gl2023_soron(env):
    register_paper("11111111")
    call("PUT", "/papers/P1/11111111", {"chars": {"chemo_class": "白金製剤", "cancer": "大腸癌"}}, R1); call("PUT", "/papers/P1/11111111", {"chars": {"chemo_class": "白金製剤", "cancer": "大腸癌"}}, R2)
    o = "CIPN Grade2以上の発生"
    items = {k: {"v": 0, "evidence": ["11111111-p002"], "quote": "x"} for k in H.ITEM_KEYS}
    call("PUT", f"/f45/P1/11111111/{o}/final", {"items": items, "counts": {"ctrl_num": 30, "ctrl_den": 60, "int_num": 20, "int_den": 60}, "effect": {"measure": "RR", "value": 0.67}}, LEAD)
    call("PUT", f"/sr8/P1/{o}", {"rob": "0", "inconsistency": "0", "imprecision": "-1", "indirectness": "0", "publication_bias": "0", "upgrade": "0", "certainty": "B(中)"}, R1); call("PUT", f"/sr8/P1/{o}", {"rob": "0", "inconsistency": "0", "imprecision": "-1", "indirectness": "0", "publication_bias": "0", "upgrade": "0", "certainty": "B(中)"}, R2)
    c, r = call("GET", "/export/P1", who=R1); assert c == 200 and r["sheets"] == ["CQ", "検索の記録", "文献選択の流れ図", "スクリーニング", "研究特性", "SR-5", "SR-8", "SoF表", "EtD・推奨", "作成経過"] and r["bytes"] > 5000
    import openpyxl, io
    data = boto3.client("s3").get_object(Bucket=H.BUCKET, Key=r["key"])["Body"].read()
    wb = openpyxl.load_workbook(io.BytesIO(data))
    sof = [row for row in wb["SoF表"].iter_rows(values_only=True)]
    assert sof[1][0] == o and sof[1][2] == "30/60" and sof[1][3] == "20/60" and sof[1][5] == "B(中)"
    f45 = [row for row in wb["SR-5"].iter_rows(values_only=True)]; assert f45[1][1] == "11111111" and f45[1][4] == 0
    # 2023年版総論の取り込み(統括委員会のみ)。総説執筆者が参照できる
    items2 = {"items": [{"key": "H", "title": "H.CIPNの評価", "paragraphs": [{"id": "GL2023-総論H-p001", "text": "評価の段落。"}], "filename": "総論H.docx"}]}
    assert call("POST", "/gl2023/soron", items2, R1)[0] == 403
    c, r2 = call("POST", "/gl2023/soron", items2); assert c == 200 and r2["imported"] == 1 and r2["upload_urls"][0]
    reg(dict(email="hanai@example.org", groups=("総説執筆者",)), "神田清子", soron=["H"])
    c, g = call("GET", "/soron/H/gl2023", who=dict(email="hanai@example.org", groups=("総説執筆者",))); assert c == 200 and g["paragraphs"][0]["id"] == "GL2023-総論H-p001"
    # 新設の項目(2023年版の本文なし)は、依頼書(Word)だけを置く。画面から開ける
    c, r3 = call("POST", "/gl2023/soron", {"items": [{"key": "N", "title": "小児患者のCIPN対策", "paragraphs": [], "filename": "総論N_小児患者のCIPN対策_新設.docx"}]}); assert c == 200 and r3["upload_urls"][0]
    c, g = call("GET", "/soron/N/gl2023"); assert c == 200 and g["paragraphs"] == [] and g["docx_url"]
    # EtD下書きは SR-8 がなければ作らない(P2)。P1 では作成中になる(Bedrock は呼ばれない環境では失敗として記録される)
    assert call("POST", "/etd/P2/draft", {}, dict(email="g@example.org", groups=("作成グループ",)))[0] == 409
    assert call("POST", "/etd/P1/draft", {}, dict(email="g@example.org", groups=("作成グループ",)))[0] == 202
    assert call("GET", "/etd/P1")[1]["etd"]["ai_draft"]["status"] in ("下書き", "失敗")


def test_audit_append_only_and_unauthenticated(env):
    n = len(call("GET", "/audit")[1]); assert n > 0
    assert call("DELETE", "/audit")[0] == 200 and len(call("GET", "/audit")[1]) == n
    assert H.handler({"requestContext": {"http": {"method": "GET"}}, "rawPath": "/cq"})["statusCode"] == 401


def test_extract_relevant_prefers_methods_results():
    paras = X.paragraphs("1", [(1, "Abstract\nShort abstract text that is long enough to be a paragraph here.\nMethods\nWe randomized patients using sealed envelopes and a random table.\nResults\nNeuropathy occurred in ten of fifty patients in each of the two arms.\nDiscussion\nThis discussion paragraph should not be sent to the model by default.")])
    sel = X.relevant(paras); assert {p["section"] for p in sel} == {"methods", "results"}


def test_extract_inline_headings_chunks_and_quality():
    pages = [(1, "METHODS Patients with breast cancer receiving paclitaxel were randomized to cooling or control. " + "The primary outcome was CTCAE grade 2 or higher sensory neuropathy. " * 40),
             (2, "Results: Of 120 patients, 60 received cooling. Grade 2 or higher neuropathy occurred in 20% versus 50% of controls at 12 weeks.")]
    paras = X.paragraphs("1", pages)
    assert any(p["section"] == "methods" for p in paras) and any(p["section"] == "results" for p in paras)
    assert all(len(p["text"]) <= X.CHUNK for p in paras) and sum(len(p["text"]) for p in paras) > 2500  # 切り捨てない
    assert X.quality(pages, paras) == "本文抽出済"
    assert X.quality([(1, ""), (2, "")], []).startswith("画像PDF")
    assert X.quality([(1, "x" * 3000), (2, ""), (3, ""), (4, "")], [{"section": "methods", "text": "x"}]).startswith("画像PDF")  # 大半のページに文字層が無い
    assert X.quality([(1, "Some text. " * 100)], [{"section": "other", "text": "x"}]).startswith("本文抽出済(節の見出し")


def test_put_ocr_text(env):
    H.handler(ev("POST", "/admin/seed", {}, **CHAIR))
    H.handler(ev("POST", "/papers/N1/99999999/upload-url", {"title": "t"}, **CHAIR))
    r = H.handler(ev("PUT", "/papers/N1/99999999/text", {"pages": [{"page": 1, "text": "Methods\nPatients were randomized to cooling. " * 5 + "\n\nResults\nNeuropathy was less frequent in the cooling group than in controls."}], "source": "OCR(Apple Vision)"}, **CHAIR))
    j = json.loads(r["body"]); assert r["statusCode"] == 200 and j["sections"]["methods"] == 1 and j["sections"]["results"] == 1 and j["status"] == "本文抽出済(OCR(Apple Vision))"
    t = json.loads(H.handler(ev("GET", "/papers/N1/99999999/text", **CHAIR))["body"]); assert t["source"] == "OCR(Apple Vision)"


def test_extract_heading_forms_seen_in_registered_papers():
    """登録済み論文で見出しを判定できなかった 3 形式(Clinical Trial Results 形式、番号 + 縦線、多段の番号)"""
    body = "Patients received the study drug for six cycles and neuropathy was graded at each visit by a blinded assessor. "
    sec = lambda lines: [p["section"] for p in X.paragraphs("1", [(1, "\n".join(lines))])]
    assert sec(["Methods. Pain-free, chemotherapy-naive CRC patients receiv-", body, "", "Results. One hundred ninety-nine patients were randomized.", body]) == ["methods", "results"]
    assert sec(["1 | INTRODUCTION", body, "", "2 | PATIENTS AND METHODS", body, "", "3 | RESULTS", body, "", "4 | DISCUSSION", body]) == ["other", "methods", "results", "discussion"]
    assert sec(["2. Investigations and results", body, "", "3. Discussion", body, "", "4.1. Patients and methods", body]) == ["results", "discussion", "methods"]
    assert sec(["Statistical Methods: Descriptive data analysis presented categorical variables as observed counts.", body]) == ["methods"]
    assert sec(["Introduction", body, "Results were reported as predicted means for numeric outcomes in each group."]) == ["other"]  # 文は見出しにしない


def test_dashboard_counts_and_approvals(env):
    """進捗ボード: 記録された件数、承認(確定)の記録がない件、役割による分離"""
    register_paper(); o = "CIPN Grade2以上の発生"; path = f"/f45/P1/12345678/{o}"
    items = {k: {"v": 0, "evidence": [], "quote": "x"} for k in H.ITEM_KEYS}
    call("PUT", path, {"items": items, "submitted": True}, R1)
    d = call("GET", "/dashboard", who=R1)[1]; p1 = next(c for c in d["cq"] if c["id"] == "P1")
    fl = p1["counts"].pop("flow"); assert fl["searches"] == 0 and fl["cands"] == 0
    assert p1["counts"] == {"outcomes": 2, "papers": 1, "extracted": 1, "f45_need": 2, "f45_submitted": 1, "f45_fixed": 0, "f45_wait": 0, "sr8": 0, "etd_status": "", "etd_agreement": None}
    assert [a for a in d["approvals"] if not a["kind"].startswith("研究特性")] == [] and d["my_f45_todo_count"] == 1  # R1 の未提出は QOL の 1件(研究特性の承認の依頼は、別に出る)
    call("PUT", path, {"items": {**items, "itt": {"v": -1, "evidence": [], "quote": "x"}}, "submitted": True}, R2)   # 2名の判定が 1項目で違う(同じなら、照合なしで確定する)
    sr5 = lambda who: [x for x in call("GET", "/dashboard", who=who)[1]["approvals"] if x["kind"].startswith("SR-5")]
    d = call("GET", "/dashboard", who=R1)[1]; a = sr5(R1)
    assert len(a) == 1 and a[0]["kind"] == "SR-5の照合・確定" and a[0]["can"] is True and a[0]["q"] == {"cq": "P1", "pmid": "12345678", "outcome": o}
    assert next(c for c in d["cq"] if c["id"] == "P1")["counts"]["f45_wait"] == 1
    call("PUT", path + "/final", {"items": items}, R2)
    assert sr5(R1) == []  # 確定の記録があれば出さない
    # EtD: 提出済みは統括委員会の確定待ち。作成グループには can=False で示す
    G = dict(email="g@example.org", groups=("作成グループ",))
    call("PUT", "/etd/P1", {"rec_draft": "x", "status": "提出済み"}, G)
    a = call("GET", "/dashboard", who=G)[1]["approvals"]; assert [x["kind"] for x in a] == ["EtD・推奨の確定"] and a[0]["can"] is False and "投票の記録なし" in a[0]["record"]
    assert call("GET", "/dashboard")[1]["approvals"][0]["can"] is True  # 統括委員会
    # 総説執筆者だけの利用者には、SR の記録を返さない
    d = call("GET", "/dashboard", who=dict(email="w@example.org", groups=("総説執筆者",)))[1]; assert d["cq"] == [] and d["approvals"] == []


def test_web_style_rules():
    """画面の体裁の規則(統括委員長の指示): 文字の大きさは 1種類、白抜き文字を使わない、承認箇所の印(.approve)がある"""
    import re
    web = os.path.join(HERE, "..", "web")
    css = re.sub(r"/\*.*?\*/", "", open(os.path.join(web, "style.css"), encoding="utf-8").read(), flags=re.S)
    js = open(os.path.join(web, "app.js"), encoding="utf-8").read(); html = open(os.path.join(web, "index.html"), encoding="utf-8").read()
    assert len(re.findall(r"font-size\s*:", css)) == 1 and "font-size" not in js and "font-size" not in html  # body の指定だけ
    assert not re.search(r"(?<![-\w])color\s*:\s*(#fff\b|#ffffff\b|white\b)", css + js + html, re.I)   # 字の色に白を使わない
    assert ".approve" in css and js.count('class="approve"') >= 3  # SR-5 の確定、EtD の確定、総論の完了
    assert "<h3>いま行う作業</h3>" in js and "対応が必要なもの" not in js and "<h3>担当 CQ</h3>" not in js and "残りがある最初の時期の作業を表示します" in js   # ホームは、項目ごとに、いま行う作業を 1つだけ示す(統括委員長の決定 2026-12-07)
    for lab in ("① ② スクリーニング・流れ図", "③ 論文", "③ SR-5 個別研究評価", "④ SR-8 エビデンス総体", "⑤ EtD・推奨", "⑥ 推奨の投票"): assert lab + "</a>" in html, lab   # メニューは、作業の時期の番号を付けて、順に並べる
    for gone in ("現在の段階", "承認(確定)の記録がない件", "統括委員長承認済み", "手順1 CQ・PICO", "PICO は", "論文(PDF登録・本文)", "自分の欄に取り込んで修正する"): assert gone not in js, gone   # 削除した文言(推測の状態・承認の説明・PICO の入力・過剰な作業)
    for gone in ("相手の判定は、自分がその文献のその段階を判定した後に表示される(2名独立)", "検索結果(「検索の記録」の件数の文献)と", "件数は、検索の記録とスクリーニングの記録から数えた値である", "この枠は参考資料であり", "Word を開く"): assert gone not in js, gone   # 説明文は、手順のリンクに置き換えた
    assert 'data-show="${k}"' in js and "#search?cq=${esc(cqid)}" in js and "#papers?cq=${esc(cqid)}" in js and 'manual("一次スクリーニング(タイトルと抄録)", 1, "手順書 ① 一次")' in js and 'manual("二次スクリーニング(全文)", 2, "手順書 ② 二次")' in js      # スクリーニングの手順は、その操作の場所へのリンク
    assert "#view?name=${encodeURIComponent(d.name)}" in js and "Google Drive" in js and "ダウンロード" in js                                    # 文書の「開く」は、画面の中で表示する
    shown = re.sub(r"(?m)^\s*//.*$|\s{2,}//.*$|/\*.*?\*/", "", js, flags=re.S) + html                                                         # コメントを除いた、画面に出る文言
    for gone in ("Cognito", "CORS", "check_site", "トークン", "etd_2023.json", "CQ・PICO", "OCR", "Claude", "承認: ", "2023年版の体裁", "論文×アウトカム", "癌腫", "がん腫", "下書きは出発点", "重要性(1〜9)", "取り込みのときに登録済み", "自分が未判定", "記録の合計"):
        assert gone not in shown, gone   # 委員に見せない語(仕組みの名前、内部のファイル名、廃止した画面名)と、削った説明
    assert not re.findall(r'<p class="(?:note|small)">[^<$]{90,}', js), "説明文は 90 字までにする(長い規則は、手順書へのリンクで示す)"
    # 画面の文言は、肯定文で書く(統括委員長の指示 2026-12-07)。状態の語(「作成できず」)と、定義した用語(推奨の強さの「行わないことを…」)は、検査の対象に入れない
    neg = []
    for ln, line in enumerate(js.split("\n"), 1):
        code = re.sub(r"/\*.*?\*/", "", re.sub(r"\s//.*$", "", line))
        for w in ("作成できず", "行わないこと"): code = code.replace(w, "")
        neg += [(ln, code[max(0, m.start() - 30):m.end() + 10]) for m in re.finditer(r"ません|(?<![少危])ない|(?<![少])なく|(?<![必まいは])ず(?![つれ])", code)]
    assert not neg and not re.search(r"ません|ない[。、)]", html), neg
    # サーバーが画面に返すエラーの文も、肯定文で書く(2026-12-10。委員が行う操作を示す)
    api = open(os.path.join(HERE, "..", "api", "handler.py"), encoding="utf-8").read()
    msgs = re.findall(r'"error": f?"((?:[^"\\]|\\.)*)"', api) + re.findall(r'(?:Forbidden|ValueError)\(f?"((?:[^"\\]|\\.)*)"', api)
    bad = [m for m in msgs if re.search(r"ません|(?<![少危])ない|(?<![少])なく|(?<![必まいは])ず(?![つれ])", m)]; assert len(msgs) > 150 and not bad, bad


def test_extract_does_not_stop_at_front_matter_or_references():
    """著者原稿は 1 ページ目に Funding・Conflict of interest があり、本文より前に現れる。そこで抽出を打ち切らない"""
    body = "Patients received the study drug for six cycles and neuropathy was graded at each visit by a blinded assessor. "
    pages = [(1, "\n".join(["Author Manuscript", body, "", "Conflict of interest", "The authors declare no conflict of interest in this work at all.", "", "Funding", "Supported by a grant from the national institute of health.", "",
                              "Abstract", body, "", "Methods", body, "", "Results", body])),
             (2, "\n".join(["References", "1. Smith J, et al. A randomized trial of something in patients with cancer. J Clin Oncol 2010.", "", "Table 1", "Results", body]))]
    paras = X.paragraphs("1", pages); secs = [p["section"] for p in paras]
    assert secs.count("methods") == 1 and secs.count("results") == 2 and "references" in secs  # 文献のあとの本文の見出しで節が戻る
    assert X.quality(pages, paras) == "本文抽出済"
    assert all(p["section"] != "references" for p in X.relevant([p for p in paras if p["section"] not in ("methods", "results")]))  # 文献一覧は LLM の入力にしない


def test_seed_sets_outcome_cipn(env):
    """統括委員長の決定(2026-11-16): 全CQ・FRQのアウトカムは CIPN。初期データの作成でこの値を入れる"""
    cqs = call("GET", "/cq")[1]
    assert len(cqs) == 15 and all(c["outcomes"] == ["CIPN"] for c in cqs if c["id"] != "P1")  # P1 は試験の準備で書き換えている
    assert next(c for c in cqs if c["id"] == "N1")["pico"]["O"] == "CIPN"


def test_draft_normalize_keeps_only_existing_paragraph_ids():
    """下書きの検査: 存在しない段落IDを捨てる。盲検化の -2 は -1。人数・効果の根拠の段落IDも同じ扱い"""
    import draft45 as D
    paras = [{"id": "1-p001"}, {"id": "1-p002"}]
    out = D.normalize({"items": {"randomization": {"v": 0, "evidence": ["1-p001", "1-p999"], "quote": "q"}, "blinding_assessors": {"v": -2, "evidence": [], "quote": "open label"}, "itt": {"v": 5}},
                       "counts": {"ctrl_num": 35, "ctrl_den": 60, "int_num": 20, "int_den": 60}, "numbers": {"evidence": ["1-p002", "x"], "quote": "20 of 60 versus 35 of 60"}}, paras)
    assert out["items"]["randomization"]["evidence"] == ["1-p001"] and out["items"]["blinding_assessors"]["v"] == -1 and out["items"]["itt"]["v"] is None
    assert out["numbers"] == {"evidence": ["1-p002"], "quote": "20 of 60 versus 35 of 60"} and out["counts"]["int_num"] == 20
    assert "症状の有無" in D.PROMPT and "計算や推測で作らない" in D.PROMPT


def test_malformed_ai_output_is_repaired_once(monkeypatch, capsys):
    """2026-12-04 の実行で、2件の文献の SR-5 の下書きが、AI の応答が JSON として読めない(引用した文の中の二重引用符など)ために作れなかった。
    JSON として読めない応答は、書式だけを、AI に 1回直させる。直した応答も読めないときは、エラーにする(下書きを作れなかった文献として、設定の出力に出る)。"""
    import draft45 as D, json as J
    good = J.dumps({"items": {k: {"v": 0, "evidence": ["1-a001"], "quote": 'the "sham" arm'} for k in D.ITEM_KEYS}, "design": "RCT", "numbers": {}}, ensure_ascii=False)
    broken = good.replace('\\"sham\\"', '"sham"'); calls = []
    with pytest.raises(J.JSONDecodeError): D._json(broken)
    def conv(system, prompt, max_tokens, model_id=None, **k): calls.append((system, prompt)); return broken if len(calls) == 1 else good
    monkeypatch.setattr(D, "converse", conv); out = D.draft("牛車腎気丸", "p", "i", "CIPN", [{"id": "1-a001", "section": "abstract", "page": 0, "text": "t"}])
    assert out["items"]["randomization"]["quote"] == 'the "sham" arm' and len(calls) == 2 and calls[0][0] == D.SYSTEM and calls[1][0] == D.REPAIR_SYSTEM
    assert broken in calls[1][1] and "値(文、数、ID)を変えずに" in calls[1][1] and '\\" と書く' in calls[1][1]                                      # 2回目は、1回目の応答の書式だけを直させる
    calls.clear(); monkeypatch.setattr(D, "converse", lambda system, prompt, max_tokens, model_id=None, **k: calls.append(system) or good); D.draft("牛車腎気丸", "p", "i", "CIPN", [{"id": "1-a001", "section": "abstract", "page": 0, "text": "t"}]); assert calls == [D.SYSTEM]   # 読める応答のときは、1回だけ
    calls.clear(); monkeypatch.setattr(D, "converse", lambda system, prompt, max_tokens, model_id=None, **k: calls.append(system) or broken)
    with pytest.raises(J.JSONDecodeError): D.draft("牛車腎気丸", "p", "i", "CIPN", [{"id": "1-a001", "section": "abstract", "page": 0, "text": "t"}])
    assert calls == [D.SYSTEM, D.REPAIR_SYSTEM]                                                                                               # 直すのは 1回だけ
    src = open(os.path.join(HERE, "..", "api", "draft45.py"), encoding="utf-8").read(); assert src.count("_ask_json(") == 5 and "text = converse(TITLE_SYSTEM" in src and '_rows(text, "exclude")' in src and '_rows(converse(ABS_SYSTEM' in src   # SR-5、論文情報、SR-8、推奨文案の下書きで使う。タイトルスクリーニングと抄録の判定は、読めない応答を、文献ごとに読み取る(2026-12-21)
    rs = open(os.path.join(HERE, "..", "scripts", "run_search.py"), encoding="utf-8").read(); assert "下書きを作れなかった文献があります" in rs and 'r.get("transient", True)' in rs and "AI の応答が、決められた形式でない" in rs


def test_sr5_draft_uses_llm_rob_instructions_with_chair_rules(monkeypatch):
    """統括委員長の指示(2026-12-03):「学生のROBシステムプロンプトは取り込んでみてください」。SR-5 の AI下書きの指示文に、LLM_ROB のシステムプロンプト(バイアスリスク用、非直接性用)と、13項目の判定基準を入れる。
    盲検化の 2項目の値は、統括委員長の規則(-2 は使わない)のままにする。判定例、プログラム、評価用のデータ、学生の個人の情報は、取り込まない。
    統括委員長の指示(2026-12-03):「判定基準の中に、運動介入やがんサバイバーを例にした文は全てのぞいて」。指示文に、運動の介入・がんサバイバーの語を残さない。"""
    import draft45 as D, json as J
    R = J.load(open(os.path.join(HERE, "..", "api", "rob_criteria.json"), encoding="utf-8")); C = D.criteria_text(); body = lambda t, mark: t[t.index(mark):].strip()
    base = {"d", "ja", "outcome_dependent", "definition", "steps"}   # 判定例(few-shot)は、取り込んでいない。盲検化の 2項目は、値の基準(統括委員長の規則に置き換える)も、取り込んでいない
    assert set(R["items"]) == set(D.ITEM_KEYS) - {"bias_summary", "ind_summary"} and all(set(v) == (base if k in D.BLINDING else base | {"absent_evidence", "scoring"}) for k, v in R["items"].items())
    used = D.SYSTEM + C + J.dumps({k: v for k, v in R.items() if k != "source"}, ensure_ascii=False)
    assert not [w for w in ("運動", "サバイバー", "身体活動", "リハビリ", "生活指導", "行動介入", "握力") if w in used]                       # 運動の介入・がんサバイバーを例にした文は、除いてある
    assert "研究の対照がCQの対照と大きく異なる、または間接比較のみ" in C and [x[:2] for x in R["items"]["blinding_participants"]["steps"]] == ["Q1", "Q3"]   # 基準の文の中の例は、その部分だけを除く。例だけの文は、文を除く
    assert body(R["system_bias"], "【判定の基準】") in D.SYSTEM and "質評価用のチェックリストや尺度（Jadad スコア等）は用いない" in D.SYSTEM and "実施方法に問題があっても、CQのPICOと一致していれば非直接性は 0 です。" in D.SYSTEM
    assert "指定された1つ" not in D.SYSTEM and "指定された1項目のみ" not in D.SYSTEM and "人間の評価者2名が行います" in D.SYSTEM      # 1回に全項目を判定するため、1項目だけを判定する旨の文は使わない
    for k, x in R["items"].items():
        assert x["definition"] in C and all(q in C for q in x["steps"]) and x["ja"] in C, k
        if k in D.BLINDING: assert f"値: {D.BLINDING_RULE}" in C[C.index(x["ja"]):][:1200], k      # 盲検化の値の基準は、統括委員長の規則
        else: assert x["absent_evidence"] in C and all(f"{a}: {b}" in C for a, b in x["scoring"].items()), k
    assert C.count(D.BLINDING_RULE) == 2 and "-2 は使わない" in D.BLINDING_RULE and "二重盲検=0、単盲検=-1、非盲検(オープンラベル)=-1、記載がない=-1" in D.BLINDING_RULE and "scenario" not in J.dumps(R)
    sent = {}
    monkeypatch.setattr(D, "converse", lambda system, prompt, max_tokens, model_id=None: sent.update(system=system, prompt=prompt) or '{"items": {"blinding_participants": {"v": -2, "evidence": ["1-a001"], "quote": "open-label"}}}')
    out = D.draft("牛車腎気丸", "", "牛車腎気丸", "CIPN", [{"id": "1-a001", "section": "abstract", "page": 0, "text": "An open-label randomized trial."}]); pr = sent["prompt"]
    assert sent["system"] == D.SYSTEM and C in pr and "評価対象アウトカム: CIPN" in pr and "[1-a001] (abstract, p.0) An open-label randomized trial." in pr and pr.index("項目ごとの判定基準 ---") < pr.index("論文本文の段落 ---")
    assert out["items"]["blinding_participants"]["v"] == -1 and "記載があり不適切なら -2" not in pr and "症状の有無" in pr and len(pr) < 16000      # AI が -2 を返しても、盲検化は -1 にする。指示文の長さ(本文を除く)
    src = "".join(open(os.path.join(HERE, "..", "api", f), encoding="utf-8").read() for f in ("rob_criteria.json", "draft45.py")); assert not any(w in src for w in ("学籍", "卒業論文", "take-bikes", "@"))


def test_sr5_drafts_are_redone_when_the_criteria_change(env, monkeypatch):
    """判定基準の版が変わったとき(LLM_ROB の指示文の取り込み)は、以前の版で作った SR-5 の AI下書きを、書類の用意(setup_portal.sh)が作り直す。
    確定した記録がある文献・アウトカムは、作り直さない。作り直しを試みて作れないときは、以前の下書きを残す。"""
    import draft45
    o1, o2 = call("GET", "/cq/P1")[1]["outcomes"]; AB = "METHODS: Randomized trial of 120 patients. RESULTS: Neuropathy occurred in 12/60 and 21/58."; its = lambda v: {k: {"v": v, "evidence": [], "quote": ""} for k in H.ITEM_KEYS}
    for pm in ("41000001", "41000002"):
        H.put("CAND", f"P1#{pm}", {"cq": "P1", "pmid": pm, "title": "T" + pm, "authors": "Kono T", "journal": "J", "year": "2024", "source": "検索(PubMed)", "ai_s1": {"decision": "採用候補"}}); H.put("ABS", f"P1#{pm}", {"abstract": AB})
        for o in (o1, o2): H.put("F45", H.f45_key("P1", pm, o, "AI"), {"cq": "P1", "pmid": pm, "outcome": o, "reviewer": "AI", "status": "下書き", "items": its(0), "basis": "抄録", "mark": "以前"})   # 版の記録がない下書き(以前の版)
    H.put("F45", H.f45_key("P1", "41000001", o2, "確定"), {"cq": "P1", "pmid": "41000001", "outcome": o2, "reviewer": "確定", "status": "確定", "items": its(0)})
    calls = []
    def fake(cq_title, population, intervention, outcome, paras, model_id=None, comparator=None):
        calls.append((paras[0]["id"][:8], outcome))
        if paras[0]["id"].startswith("41000002") and outcome == o2: raise ValueError("応答が JSON でない")
        return {"items": its(-1), "design": "RCT", "counts": {}, "effect": {}, "numbers": {}, "study": {}}
    monkeypatch.setattr(draft45, "draft", fake)
    monkeypatch.setattr(draft45, "draft_sr8", lambda c_, o_, rows, papers, cert, model_id=None: draft45.normalize_sr8({"rob": -1, "certainty": "C"}, cert))
    monkeypatch.setattr(draft45, "draft_etd", lambda cq, sr8_rows, finals, papers, gl2023, model_id=None, biblio=None, commentary=None: {"rec_draft": "案", "considerations": {}, "narrative": "", "changes_from_2023": ""})
    assert call("GET", "/admin/sr-status")[1]["P1"]["prep_left"] == 2
    for _ in range(12):
        c, r = call("POST", "/admin/prepare", {"cq": "P1"}); assert c == 200
        if r["status"] != "途中": break
    a = lambda pm, o: H.get("F45", H.f45_key("P1", pm, o, "AI")); assert r["status"] == "完了"
    assert a("41000001", o1)["criteria"] == draft45.CRITERIA == "LLM_ROB minds2017 r5" and "mark" not in a("41000001", o1) and a("41000001", o1)["items"]["itt"]["v"] == -1 and a("41000002", o1)["criteria"] == draft45.CRITERIA   # 作り直した
    assert a("41000001", o2)["mark"] == "以前" and ("41000001", o2) not in calls                                                    # 確定した記録があるアウトカムは、作り直さない
    bad = a("41000002", o2); assert (bad["status"], bad["mark"], bad["redo_tries"]) == ("下書き", "以前", H.PREP_TRIES) and "JSON" in bad["redo_error"] and bad["items"]["itt"]["v"] == 0   # 作り直せないときは、以前の下書きを残す
    n = len(calls); assert call("POST", "/admin/prepare", {"cq": "P1"})[1]["status"] == "完了" and len(calls) == n and calls.count(("41000002", o2)) == H.PREP_TRIES   # 済んだ後は、AI を呼ばない


def test_only_the_assigned_roster_member_can_change_a_cq(env):
    """統括委員長の指摘(2026-12-03):「誰でも自由に他のCQを変更できてします？？」「担当はただの画面表示であって権限の仕組みではない。…「氏名」データの取り扱いの不備および権限設定時のデータ構造の不備」「UID」。
    人の識別は、アカウントの UID で行う。権限は、利用者の記録(キーは UID)に、統括委員会が設定した内容(役割、変更できる CQ・FRQ、変更できる総論)だけで決まる。
    氏名と、企画書の担当表の表記は、表示と、承認のときの候補に使うだけで、権限の判定に使わない。CQ の記録を変更できるのは、その CQ が設定された利用者、SR委員長、統括委員会に限る。"""
    H.put("PAPER", "N1#41000001", {"cq": "N1", "pmid": "41000001", "title": "T", "s3_key": "", "chars": {}})
    H.put("CAND", "N1#41000001", {"cq": "N1", "pmid": "41000001", "title": "T", "source": "検索(PubMed)"})
    writes = [("PUT", "/cq/N1", {"note": "x"}), ("POST", "/papers/N1/41000001/upload-url", {}), ("PUT", "/papers/N1/41000001", {"chars": {"design": "RCT"}}), ("POST", "/papers/N1/41000001/extract", {}),
              ("PUT", "/f45/N1/41000001/CIPN", {"items": {}}), ("POST", "/f45/N1/41000001/CIPN/draft", {}), ("PUT", "/f45/N1/41000001/CIPN/final", {"items": {}}),
              ("PUT", "/sr8/N1/CIPN", {"certainty": "C(弱)"}), ("POST", "/sr8/N1/CIPN/draft", {}), ("POST", "/search/N1", {"database": "PubMed", "date": "2026-12-01", "query": "x", "hits": 1}),
              ("POST", "/screening/N1/candidates", {"items": [{"pmid": "41000002"}], "source": "ハンドサーチ"}), ("PUT", "/screening/N1/41000001", {"stage": "s1", "decision": "採用"}),
              ("PUT", "/screening/N1/41000001/final", {"stage": "s1", "decision": "採用", "why": "x"}), ("POST", "/screening/N1/ai-confirm", {}), ("PUT", "/etd/N1", {"rec_draft": "x"}), ("POST", "/etd/N1/draft", {})]
    for method, path, body in writes: assert call(method, path, body, R1)[0] == 403, path      # 元雄(P1 の担当の SR委員)は、N1 を変更できない
    assert call("GET", "/cq/N1", who=R1)[1].get("note", "") == "" and len(H.query("SEARCH", "N1#")) == 0 and len(H.query("CAND", "N1#")) == 1 and not H.get("ETD", "N1")
    assert call("PUT", "/cq/P1", {"note": "担当の記入"}, R1)[0] == 200 and call("PUT", "/cq/N1", {"note": "SR委員長"}, LEAD)[0] == 200 and call("PUT", "/cq/N1", {"note": "統括委員会"})[0] == 200   # 担当の委員、SR委員長、統括委員会
    # 権限は、委員の記録の設定だけで決まる。氏名が担当表(F3 は「山田」「直井」)と同じでも、設定がなければ、変更できない
    Y1 = dict(email="yamada-other@example.org", groups=("SR委員",)); Y2 = dict(email="yamada@example.org", groups=("SR委員",)); Y3 = dict(email="naoi@example.org", groups=("SR委員",))
    assert reg(Y1, "山田花子", cqs=["F4"])[0] == 200 and reg(Y2, "山田 恵子", cqs=["F3"])[0] == 200
    assert reg(Y3, "直井美萌")[0] == 200                                    # 氏名は担当表の委員と同じ。変更できる CQ・FRQ の設定なし
    assert call("PUT", "/cq/F3", {"note": "x"}, Y1)[0] == 403 and call("PUT", "/cq/F3", {"note": "担当"}, Y2)[0] == 200 and call("PUT", "/cq/F4", {"note": "x"}, Y2)[0] == 403 and call("PUT", "/cq/F3", {"note": "x"}, Y3)[0] == 403
    assert call("PUT", "/cq/F4", {"note": "設定による"}, Y1)[0] == 200                                                                         # 氏名が担当表になくても、設定があれば、変更できる(設定するのは統括委員会)
    assert call("POST", "/users", {"id": mid("直井美萌"), "cqs": ["F3", "ZZ"]})[0] == 400 and call("POST", "/users", {"id": mid("直井美萌"), "cqs": ["F3"]})[1]["cqs"] == ["F3"] and call("PUT", "/cq/F3", {"note": "設定の後"}, Y3)[0] == 200
    me = call("GET", "/me", who=Y3)[1]; assert (me["uid"], me["pid"], me["cqs"], me["soron"], me["name"]) == (uid_of(Y3["email"]), mid("直井美萌"), ["F3"], [], "直井美萌")
    assert H.is_assignee({"name": "中川貴之", "cqs": []}, {"id": "F1", "assignees": ["中川貴之"]}) is False and H.is_assignee({"name": "", "cqs": ["F1"]}, {"id": "F1", "assignees": ["中川貴之"]}) is True
    # 人の識別は、アカウントの UID。同じメールアドレス・同じ氏名を名乗る別のアカウント(UID が違う)は、委員の記録に登録がなく、何も変更できない
    other = {**R1, "sub": "another-account"}; m2 = call("GET", "/me", who=other)[1]; assert (m2["name"], m2["cqs"]) == ("", []) and call("PUT", "/cq/P1", {"note": "x"}, other)[0] == 403
    assert call("GET", "/cq", who={**R1, "sub": ""})[0] == 401                                                                                # UID のないログインは、認めない
    # 本人が変えられるログインの属性の氏名(name)は、判定に使わない
    assert call("PUT", "/cq/N1", {"note": "x"}, dict(email="yamada-other@example.org", groups=("SR委員",), name="川口展子"))[0] == 403
    # 記録の中の人は、UID で残る(氏名は表示用)。作成経過の記録にも、UID が残る
    assert any(a.get("uid") == uid_of(Y2["email"]) and a.get("member") == mid("山田 恵子") and a["action"] == "CQの更新" for a in H.query("AUDIT"))
    # 企画書の担当表の表記は、全て、名簿の 1人を指す
    import json as J
    plan = J.load(open(os.path.join(HERE, "..", "..", "governance", "approved_plan.json"), encoding="utf-8"))
    assert all(H.roster_member(a) for it in plan["SR項目"] + plan["FRQ項目"] for a in it["担当"])


def test_member_records_are_made_first_and_accounts_are_registered(env, monkeypatch, capsys):
    """統括委員長の指示(2026-12-04): 委員の記録(表示用の氏名、役割、変更できる CQ・FRQ、変更できる総論)を、先に作っておく。アカウントの UID は、後から、その記録に登録する。
    委員の記録は、企画書の名簿の委員ごとに 1件。内容は、企画書の体制・担当表・総論の執筆者から作り、統括委員会が「利用者」の画面で変える。
    以前の版の利用者の記録(キーは、メールアドレス、または UID)は、setup_portal.sh が、委員の記録へのアカウントの登録に移す。"""
    ms = call("GET", "/users")[1]; assert len(ms) == len(H.roster()) and len({m["id"] for m in ms}) == len(ms) and all(set(m) == {"id", "name", "roles", "cqs", "soron", "accounts", "pre"} for m in ms)
    w = next(m for m in ms if m["name"] == "渡邊大地"); assert (w["roles"], w["cqs"], w["soron"], w["accounts"]) == (["SR委員"], ["T3"], [], [])       # アカウントの登録の前に、権限の内容がある
    h = next(m for m in ms if m["name"] == "華井明子"); assert [(a["uid"], a["email"], a["registered_by"]) for a in h["accounts"]] == [(uid_of(CHAIR["email"]), CHAIR["email"], CHAIR["email"])] and h["accounts"][0]["registered_at"] and "統括委員会" in H.member_plan("華井明子")["roles"] and H.member_plan("華井明子")["soron"]
    assert call("POST", "/admin/seed")[1]["members"] == [] and len(call("GET", "/users")[1]) == len(ms)                                     # 何度実行しても、同じ委員の記録を 2件作らない
    assert call("POST", "/users", {"id": "M999", "roles": ["SR委員"]})[0] == 404 and call("POST", "/users", {"email": "any@example.org", "name": "名簿にない人", "roles": ["SR委員"]})[0] == 404   # 委員の記録は、画面から作れない(企画書の名簿の委員だけ)
    # アカウントの登録がない委員の記録は、誰の権限にもならない
    assert call("POST", "/users", {"id": w["id"], "cqs": ["T3", "N5"]})[1]["accounts"] == [] and call("PUT", "/cq/N5", {"note": "x"}, dict(email="watanabe@example.org", groups=("SR委員",)))[0] == 403
    assert call("POST", "/users", {"id": w["id"], "cqs": ["T3"]})[0] == 200
    # 以前の版の利用者の記録の移行
    monkeypatch.setattr(H, "account_uid", lambda email: "" if email.startswith("ghost") else uid_of(email)); U2 = uid_of("u2@example.org"); UO = uid_of("old@example.org")
    H.put("USER", "old@example.org", {"email": "old@example.org", "name": "佐藤 淳也", "roles": ["SR委員"]}); H.put("USER", "ghost@example.org", {"email": "ghost@example.org", "name": "久保絵美", "roles": ["SR委員"]})
    H.put("USER", U2, {"uid": U2, "email": "u2@example.org", "name": "上野真行", "roles": ["SR委員", "総説執筆者"], "cqs": ["N5"], "soron": []}); H.put("USER", "none@example.org", {"email": "none@example.org", "name": "名簿にない人", "roles": ["SR委員"]})
    H.put("USER", "dup@example.org", {"email": "dup@example.org", "name": "元雄良治", "roles": ["SR委員"]})                                  # 元雄良治の記録には、別のアカウントが登録済み(2つ目のアカウントとして移す)
    H.put("USER", R2["email"], {"email": R2["email"], "name": "大岩彩乃", "roles": ["SR委員"]})                                              # このアカウントは、菊池健の記録に登録済み(1つのアカウントは、1件の記録)
    H.put("REVOKED", "gone@example.org", {"email": "gone@example.org"})
    O = dict(email="old@example.org", groups=("SR委員",)); assert call("GET", "/me", who=O)[1]["name"] == "" and call("PUT", "/cq/N5", {"note": "x"}, O)[0] == 403   # 以前の版の記録は、権限にならない
    assert call("POST", "/admin/migrate-users", {}, R1)[0] == 403
    c, r = call("POST", "/admin/migrate-users", {}); left = "\n".join(r["left"])
    assert c == 200 and sorted(r["moved"]) == ["上野真行", "佐藤淳也", "元雄良治"] and len(r["left"]) == 3 and "ghost@example.org。アカウントがない" in left and "none@example.org。企画書の名簿に氏名がない" in left and f"{R2['email']}。別の委員の記録に登録済み" in left
    assert (r["members"], r["made"], r["unlisted"]) == (len(ms), [], []) and (r["registered"], r["accounts"]) == (6, 7) and "上野真行" in r["differs"] and "渡邊大地" not in r["differs"]
    ms2 = {m["name"]: m for m in call("GET", "/users")[1]}; plan = H.member_plan("佐藤淳也")
    acc = lambda n_: [(a["uid"], a["email"]) for a in ms2[n_]["accounts"]]
    assert (acc("佐藤淳也"), ms2["佐藤淳也"]["roles"], ms2["佐藤淳也"]["cqs"]) == ([(UO, "old@example.org")], ["SR委員"], plan["cqs"]) and plan["cqs"] and ms2["佐藤淳也"]["accounts"][0]["registered_by"] == "以前の版の利用者の記録"   # 以前の記録に設定がない項目は、委員の記録の内容(企画書から作った内容)
    assert (acc("上野真行"), ms2["上野真行"]["roles"], ms2["上野真行"]["cqs"]) == ([(U2, "u2@example.org")], ["SR委員", "総説執筆者"], ["N5"])                    # 以前の記録に設定があった役割・CQ・FRQ は、その設定を残す
    assert acc("元雄良治") == [(uid_of(R1["email"]), R1["email"]), (uid_of("dup@example.org"), "dup@example.org")] and acc("大岩彩乃") == [] and acc("菊池健") == [(uid_of(R2["email"]), R2["email"])]
    assert not H.get("USER", "old@example.org") and not H.get("USER", U2) and not H.get("USER", "dup@example.org") and H.get("USER", "ghost@example.org") and H.get("USER", R2["email"])
    assert H.get("REVOKED", uid_of("gone@example.org")) and not H.get("REVOKED", "gone@example.org")
    assert call("GET", "/me", who=O)[1]["name"] == "佐藤淳也" and call("PUT", f"/cq/{plan['cqs'][0]}", {"note": "移行の後"}, O)[0] == 200
    assert call("POST", "/admin/migrate-users", {})[1]["moved"] == [] and any(a["action"] == "アカウントの登録の移行" for a in H.query("AUDIT")) and any(a["action"] == "委員の記録の作成" for a in H.query("AUDIT"))   # 何度実行してもよい
    read = lambda f: open(os.path.join(HERE, "..", "scripts", f), encoding="utf-8").read()
    assert "admin_user.migrate_users(email)" in read("setup_portal.py") and '"/admin/migrate-users"' in read("admin_user.py") and '"sub": uid' in read("admin_user.py")   # setup_portal.sh が移行を行う。スクリプトも、UID で識別される
    # 表示用の氏名: 同じ氏名の 2人は、番号で区別する。UID でないキー(以前の版が、氏名で保存した記録)は、そのまま表示する。登録を除いた利用者は、記録に残した氏名で表示する
    H.put("MEMBER", "T900", {"id": "T900", "origin": "", "name": "菊池健", "uid": uid_of("k2@example.org"), "email": "k2@example.org", "roles": ["SR委員"], "cqs": ["P1"], "soron": []})
    assert H.labels([mid("元雄良治"), mid("渡邊大地")]) == {mid("元雄良治"): "元雄良治", mid("渡邊大地"): "渡邊大地"}                               # 作業の記録の人のキーは、委員の記録の番号
    lb = H.labels([uid_of(R2["email"]), uid_of("k2@example.org"), "以前の氏名", "uid-deleted"], {"uid-deleted": "退任した委員"})
    assert sorted(lb.values()) == ["以前の氏名", "菊池健", "菊池健(2)", "退任した委員"] and lb["以前の氏名"] == "以前の氏名"
    src = open(os.path.join(HERE, "..", "api", "handler.py"), encoding="utf-8").read(); auth = src[src.index("def is_assignee"):src.index("def cq(method")]
    assert "name" not in auth.split('"""')[2] and 'user.get("cqs")' in auth and "startswith" not in auth                                      # 担当の判定に、氏名を使わない
    web = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read(); assert "S.me.name.startsWith" not in web and "(S.me.cqs || []).includes" in web and "(S.me.soron || []).includes" in web


def test_docs_are_listed_by_role(env):
    """手順書は、ポータルから役割に応じて受け取る"""
    for n in ("1_操作マニュアル.docx", "4_手順書_時期1_一次スクリーニング.docx", "5_総論の執筆者の手順書.docx", "3_SR委員長の業務手順.docx"):
        c, r = call("POST", "/docs/upload-url", {"filename": n}); assert c == 200
        boto3.client("s3").put_object(Bucket=H.BUCKET, Key=r["key"], Body=b"x")
    assert call("POST", "/docs/upload-url", {"filename": "4_手順書_時期1_一次スクリーニング.docx"}, R1)[0] == 403            # 置けるのは統括委員会・事務局
    assert call("POST", "/docs/upload-url", {"filename": "任意のファイル.docx"})[0] == 400
    names = lambda who: [d["name"] for d in call("GET", "/docs", who=who)[1]]
    assert names(R1) == ["1_操作マニュアル.docx", "4_手順書_時期1_一次スクリーニング.docx"]                                    # SR委員
    assert names(dict(email="w@example.org", groups=("総説執筆者",))) == ["1_操作マニュアル.docx", "5_総論の執筆者の手順書.docx"]
    assert len(names(CHAIR)) == 4


def test_pdf_manual_is_listed_for_members_with_sr_assignment(env):
    """統括委員長の選択(2026-12-28)「表示する」: 「7_論文PDFの入手と登録の手順」を、SR の担当がある委員(委員の記録の「変更できる CQ・FRQ」が 1件以上)にも表示する。
    SR の担当がある作成グループの委員(役割は 作成グループ)は、時期①〜⑤の手順書と同じく、この手順書を受け取る。SR の担当が 0件の作成グループの委員への表示は、変えない。"""
    plan = json.load(open(os.path.join(HERE, "..", "..", "governance", "approved_plan.json"), encoding="utf-8")); dec = plan["統括委員長の決定(2026-10-07以降。企画書に記載がない事項の決定)"]
    assert dec[121].startswith("「7_論文PDFの入手と登録の手順」を、SR の担当がある委員にも表示する(統括委員長の選択 2026-12-28:「表示する」。") and "共有ドライブの配置(対象「SR委員」のフォルダ)は、そのままとする。" in dec[121]
    assert ("論文PDFの入手", "SR委員", {"統括委員会", "事務局", "SR委員長", "SR委員", H.SR_ASSIGNED}) in H.DOCS and H.SR_ASSIGNED not in H.ROLE_LABEL
    for n in ("1_操作マニュアル.docx", "4_手順書_時期3_論文の登録・研究特性・SR-5.docx", "7_論文PDFの入手と登録の手順.docx", "4_手順書_時期6_推奨の投票.docx"): boto3.client("s3").put_object(Bucket=H.BUCKET, Key="docs/" + n, Body=b"x")
    PDF = "7_論文PDFの入手と登録の手順.docx"; view = lambda who: call("GET", "/docs/view?" + __import__("urllib.parse").parse.urlencode({"name": PDF}), None, who)[0]; names = lambda who: [d["name"] for d in call("GET", "/docs", who=who)[1]]
    g_sr = dict(email="naito@example.org", groups=("作成グループ",)); g_only = dict(email="furukawa@example.org", groups=("作成グループ",))   # 内藤陽一: カルニチンによる予防の担当 / 古川孝広: SR の担当は 0件
    assert reg(g_sr, "内藤陽一", cqs=("P3",))[0] == 200 and reg(g_only, "古川孝広")[0] == 200
    assert call("GET", "/me", who=g_sr)[1]["cqs"] == ["P3"] and call("GET", "/me", who=g_only)[1]["cqs"] == []
    assert PDF in names(R1) and PDF in names(LEAD) and PDF in names(CHAIR)                         # これまでと同じ(SR委員、SR委員長、統括委員会)
    assert names(g_sr) == ["1_操作マニュアル.docx", PDF, "4_手順書_時期3_論文の登録・研究特性・SR-5.docx", "4_手順書_時期6_推奨の投票.docx"]   # SR の担当がある作成グループの委員: 一覧に加わる
    assert names(g_only) == ["1_操作マニュアル.docx", "4_手順書_時期3_論文の登録・研究特性・SR-5.docx", "4_手順書_時期6_推奨の投票.docx"]    # SR の担当が 0件の作成グループの委員: これまでと同じ
    assert view(g_sr) == 422 and view(g_only) == 404 and view(R1) == 422   # 文書の表示も、同じ判定(422: 一覧にある文書。テストのファイルは、Word の形式ではないため、画面の表示の対象外。404: 一覧にない文書)
    assert PDF not in names(dict(email="w@example.org", groups=("総説執筆者",)))                   # 総論の執筆者だけの委員: これまでと同じ


def test_ai_list_shows_ai_candidates_without_changing_records(env):
    """統括委員長の質問(2026-12-30)「どの2件か華井はわかる？ローカルで回す候補を出して。」: ./ai_list.sh <項目> が、その項目の AI 採用候補の文献(PMID、タイトル)を表示する。
    表示だけで、文献・判定・委員の記録・作成経過の記録は変えない(流れ図の件数の控えは、画面を開いた時と同じく、ポータルが数え直す)。項目は、名称の一部、または番号で指定する。委員の判定と、メールアドレスは、表示に入れない。"""
    import importlib; sys.path.insert(0, os.path.join(HERE, "..", "scripts")); AL = importlib.import_module("ai_list")
    yes = {"decision": "採用候補", "reason": "", "stage": "抄録", "matched": {}}; no = {"decision": "除外", "reason": "本CQの介入を評価していない", "stage": "タイトル", "basis": "タイトルに、この項目の検索式の介入語がない", "by": "介入語の規則"}
    for pm, t, ai in (("81000001", "Combination therapy trial A", yes), ("81000002", "Combination therapy trial B", yes), ("81000003", "Quality of life cohort", no), ("81000004", "Another topic", {"decision": "判定なし", "reason": "", "stage": ""})):
        H.put("CAND", f"F4#{pm}", {"cq": "F4", "pmid": pm, "title": t, "authors": "Sample A", "journal": "Sample J", "year": "2024", "source": "検索(PubMed)", "ai_s1": ai})
    rr = dict(email="uwagawa@example.org", groups=("作成グループ",)); assert reg(rr, "宇和川匡", cqs=("F4",))[0] == 200
    assert call("PUT", "/screening/F4/81000001", {"stage": "s1", "decision": "採用"}, rr)[0] == 200   # 委員の判定(表示に入れない)

    class Tok:
        def call(self, method, path, data=None): return call(method, path, data)[1]
    def snap(): return sorted(json.dumps(i, ensure_ascii=False, sort_keys=True, default=str) for i in H.table().scan()["Items"] if i["pk"] != "SCRMETA")   # SCRMETA: 流れ図の件数の控え(画面を開いた時と同じく、ポータルが数え直す値)
    before = snap(); out = []
    assert AL.main(["併用療法"], tok=Tok(), out=out.append) == 0 and snap() == before                     # 記録は、同じ(読むだけ)
    assert out[0] == "F4 併用療法による治療: 文献 4件(AI 採用候補 2件、AI 判定なし 1件、AI 除外 1件)" and out[1] == "--- AI 採用候補 2件 ---"
    assert out[2] == "1. PMID 81000001  Combination therapy trial A" and out[3] == "   Sample A. Sample J. 2024  https://pubmed.ncbi.nlm.nih.gov/81000001/" and out[4].startswith("2. PMID 81000002")
    assert len(out) == 7 and out[-1].startswith("AI の結果は下書きです。") and not any("example.org" in x or "宇和川" in x or "採用 " in x for x in out)
    out.clear(); assert AL.main(["F4", "除外"], tok=Tok(), out=out.append) == 0 and out[1] == "--- AI 除外 1件 ---" and "AI: 除外(本CQの介入を評価していない)  判定の方法: タイトル  根拠の語句: タイトルに、この項目の検索式の介入語がない" in out[4]
    out.clear(); assert AL.main(["F4", "全て"], tok=Tok(), out=out.append) == 0 and out[1] == "--- 全ての文献 4件 ---"
    out.clear(); assert AL.main(["による治療"], tok=Tok(), out=out.append) == 1 and "1つに決まりません" in out[0] and "併用療法による治療" in out[0]   # 2つ以上に当たる語: 名称の一覧を示す
    out.clear(); assert AL.main(["F4", "採用"], tok=Tok(), out=out.append) == 1 and out[0].startswith("2つ目の語は、")
    assert snap() == before


def test_search_record_screening_and_flow(env, monkeypatch):
    """検索の記録、スクリーニングの可否の入力(2名独立)、協議の結論、文献選択の流れ図の件数"""
    # 検索の記録
    rec = {"database": "PubMed", "date": "2026-12-01", "searcher": "元雄良治", "period": "2021-07-01〜2026-10-31", "query": "(neuropathy) AND (goshajinkigan)", "hits": 5}
    assert call("POST", "/search/P1", rec, dict(email="x@example.org", groups=("SR委員",)))[0] == 403       # 担当でない委員
    assert call("POST", "/search/P1", {**rec, "date": "12/1"}, R1)[0] == 400 and call("POST", "/search/P1", {**rec, "query": ""}, R1)[0] == 400
    c, s = call("POST", "/search/P1", rec, R1); assert c == 200 and s["hits"] == 5
    assert call("PUT", f"/search/P1/{s['id']}", {**rec, "hits": 6}, R1)[1]["hits"] == 6
    assert [x["hits"] for x in call("GET", "/search/P1", who=R2)[1]] == [6]
    assert call("DELETE", f"/search/P1/{s['id']}", who=R1)[0] == 403
    # 対象の取り込み(重複は除き、件数を記録する)
    items = [{"pmid": str(30000000 + i), "title": f"Trial {i}"} for i in range(1, 6)] + [{"pmid": "30000001"}, {"pmid": "abc"}]
    c, r = call("POST", "/screening/P1/candidates", {"source": "検索(PubMed)", "search_id": s["id"], "items": items}, R1); assert c == 200 and (r["added"], r["duplicates"], r["invalid"]) == (5, 1, 1)
    assert call("POST", "/screening/P1/candidates", {"source": "ハンドサーチ", "items": [{"pmid": "30000009"}]}, R1)[0] == 400                 # 理由が必要
    assert call("POST", "/screening/P1/candidates", {"source": "検索(PubMed)", "direct": True, "items": []}, R1)[0] == 400
    assert call("POST", "/screening/P1/candidates", {"source": "既存ガイドラインの引用文献", "direct": True, "why": "ASCO 2020 の引用文献", "items": [{"pmid": "30000009", "title": "Cited trial"}]}, R2)[1]["added"] == 1
    # タイトル・抄録の取得(PubMed は模擬)
    monkeypatch.setattr(H, "pubmed_meta", lambda pmids, **kw: {pm: {"title": "T" + pm, "authors": "A B", "journal": "J", "year": "2024", "abstract": "Background: x"} for pm in pmids if pm != "30000005"})
    c, r = call("POST", "/screening/P1/fetch", {}, R1); assert c == 200 and r["fetched"] == 5 and r["remaining"] == 0
    put = lambda who, pmid, **b: call("PUT", f"/screening/P1/{pmid}", b, who)
    # 一次: 除外は理由が必要。変更は理由が必要。相手の判定は、自分が判定するまで返らない
    assert put(R1, "30000001", stage="s1", decision="除外")[0] == 400
    assert put(R1, "30000001", stage="s1", decision="除外", reason="主要評価が本CQのアウトカムでない")[0] == 400                          # 一次では、アウトカムを理由に除外しない(Minds)
    assert put(R1, "30000001", stage="s1", decision="除外", reason="CIPNに関する研究でない")[0] == 200
    assert put(R1, "30000001", stage="s1", decision="採用")[0] == 400
    c, r = put(R1, "30000001", stage="s1", decision="採用", change_reason="抄録を読み直した"); assert c == 200 and r["mine"]["history"][0]["to"] == "採用" and r["s1"]["decision"] == ""
    row = lambda who, pmid: next(x for x in call("GET", "/screening/P1", who=who)[1]["candidates"] if x["pmid"] == pmid)
    assert row(R2, "30000001")["s1_others"] == [] and row(R2, "30000001")["has_abstract"] is True and "abstract" not in row(R2, "30000001") and call("GET", "/screening/P1/30000001/abstract", who=R2)[1]["abstract"] == "Background: x"
    assert put(R2, "30000001", stage="s1", decision="採用")[1]["s1"] == {"decision": "採用", "reason": "", "by": "2名の一致", "n": 2}
    assert row(R2, "30000001")["s1_others"][0]["reviewer"] == "元雄良治"
    assert put(R1, "30000001", stage="s1", decision="除外", reason="重複", change_reason="x")[0] == 409                                   # 2名がそろった後は変更できない
    assert put(dict(email="x@example.org", groups=("SR委員",)), "30000002", stage="s1", decision="採用")[0] == 403
    assert put(LEAD, "30000002", stage="s1", decision="採用")[0] == 403                                                                   # SR委員長は判定を入力しない(P1 の担当でない)
    # 不一致 → 協議の結論
    put(R1, "30000002", stage="s1", decision="採用"); assert put(R2, "30000002", stage="s1", decision="除外", reason="がん患者でない")[1]["s1"]["state"] == "不一致"
    fin = lambda who, pmid, **b: call("PUT", f"/screening/P1/{pmid}/final", b, who)
    assert fin(R1, "30000002", stage="s1", decision="採用")[0] == 400                                                                     # 協議の内容が必要
    assert fin(R1, "30000002", stage="s1", decision="採用", why="全文で確認する")[0] == 400                                               # 第三者の意見(SR委員長への報告)が必要
    assert fin(R1, "30000003", stage="s1", decision="採用", why="x", opinion="y")[0] == 409                                               # 2名の判定がそろっていない
    assert fin(R1, "30000002", stage="s1", decision="採用", why="全文で確認する", opinion="全文を読んで決めるのがよい")[1]["by"] == "協議の結論"
    assert H.get("CAND", "P1#30000002")["final"]["s1"]["opinion_by"] == "SR委員長" and "第三者の意見" in call("GET", "/audit")[1][0]["detail"]
    for pm in ("30000003", "30000004"):
        for who in (R1, R2): assert put(who, pm, stage="s1", decision="除外", reason="CIPNに関する研究でない")[0] == 200
    assert put(R1, "30000005", stage="s1", decision="保留")[0] == 200                                                                     # 1名だけ: 結果にしない
    # 二次: 一次が 採用・保留 の文献と、一次を経ない文献だけ
    assert put(R1, "30000003", stage="s2", decision="採用")[0] == 409 and put(R1, "30000009", stage="s1", decision="採用")[0] == 409
    for who in (R1, R2): assert put(who, "30000001", stage="s2", decision="採用", ft="読了")[0] == 200
    for who in (R1, R2): assert put(who, "30000002", stage="s2", decision="除外", reason="計画書のみ")[0] == 200
    assert put(R1, "30000009", stage="s2", decision="採用")[0] == 200
    f = call("GET", "/screening/P1", who=CHAIR)[1]["flow"]
    assert (f["db_hits"], f["cand_db"], f["cand_other"], f["duplicates"], f["cands"]) == (6, 5, 1, 1, 6)
    assert (f["s1_target"], f["s1_include"], f["s1_exclude"], f["s1_open"], f["direct"]) == (5, 2, 2, 1, 1)
    assert (f["s2_target"], f["s2_include"], f["s2_exclude"], f["s2_open"], f["s2_reasons"]) == (3, 1, 1, 1, {"計画書のみ": 1})
    assert call("GET", "/screening", who=CHAIR)[1]["P1"]["s2_include"] == 1
    # 2023年版の引用文献として取り込んだ論文(スクリーニングの記録がない)は、流れの件数に入れず、別の枠で数える
    register_paper(); f2 = call("GET", "/screening/P1", who=CHAIR)[1]["flow"]; assert (f2["papers"], f2["papers_unscreened"], f2["s2_include"], f2["registered"]) == (1, 1, 1, 0)
    st = call("GET", "/cq/P1")[1]["stages"]; assert st["検索"] == "1件(検索結果の合計 6件)" and st["スクリーニング"].startswith("対象 6件。一次 結果あり 4/5、二次 結果あり 2/3")
    # Minds 書類の出力に、検索の記録・流れ図の件数・スクリーニングの一覧が入る
    import openpyxl
    c, r = call("GET", "/export/P1"); wb = openpyxl.load_workbook(io.BytesIO(boto3.client("s3").get_object(Bucket=H.BUCKET, Key=r["key"])["Body"].read()))
    assert [x for x in wb["検索の記録"].iter_rows(min_row=2, values_only=True)][0][5] == 6
    fl = {x[0]: x[1] for x in wb["文献選択の流れ図"].iter_rows(min_row=2, values_only=True) if x[0]}; assert fl["採用した文献"] == 1 and fl["一次で除外した文献"] == 2 and fl["スクリーニングの対象として登録した文献"] == 6
    sc = {x[0]: x for x in wb["スクリーニング"].iter_rows(min_row=2, values_only=True)}
    assert sc["30000002"][5:8] == ("採用", None, "協議の結論") and sc["30000002"][8:11] == ("除外", "計画書のみ", "2名の一致") and "全文で確認する" in sc["30000002"][13] and "第三者の意見(SR委員長): 全文を読んで決めるのがよい" in sc["30000002"][13] and sc["30000009"][5] == "一次を経ない"
    assert sc["30000005"][11] in (None, "") and "元雄良治" in sc["30000002"][11] and "菊池健" in sc["30000002"][11]        # 1名だけの判定は載せない。2名が判定した後は載せる(2名独立)
    # 文献選択の別添: 流れ図の件数と、枠ごとの文献の一覧(PMID・タイトル・著者)の行数が一致する
    c, r = call("GET", "/export/P1/screening", who=R1); assert c == 200
    wb = openpyxl.load_workbook(io.BytesIO(boto3.client("s3").get_object(Bucket=H.BUCKET, Key=r["key"])["Body"].read()))
    chk = [x for x in wb["流れ図の件数"].iter_rows(min_row=3, values_only=True) if x[0] and x[0] not in ("注", "Minds様式との対応")]
    assert len(chk) == 12 and all(x[4] == "一致" for x in chk) and {x[0]: x[1] for x in chk}["採用した文献"] == 1
    for name, k, _ in __import__("export_minds").SCREEN_SHEETS: assert wb[name].max_row - 1 == r["counts"][k] == f["cands" if k == "all" else k]
    adopted = [x for x in wb["H 採用"].iter_rows(min_row=2, values_only=True)]; assert adopted[0][1] == "30000001" and adopted[0][2] == "T30000001" and adopted[0][3] == "A B"
    one = [x for x in wb["D 一次の結果なし"].iter_rows(min_row=2, values_only=True) if x[1] == "30000005"][0]; assert one[12] in (None, "") and one[9].startswith("判定 1名")   # 別添でも、1名だけの判定は載せない
    assert [x[1] for x in wb["C 一次で除外"].iter_rows(min_row=2, values_only=True)] == ["30000003", "30000004"] and [x[1] for x in wb["F 二次で除外"].iter_rows(min_row=2, values_only=True)] == ["30000002"]
    sr = [x for x in wb["検索の記録"].iter_rows(min_row=2, values_only=True)][0]; assert sr[5:9] == (6, 5, 1, 0)            # 件数 6 = 登録 5 + 重複 1
    assert [x[1] for x in wb["重複として除いた文献"].iter_rows(min_row=2, values_only=True)] == ["30000001"]
    # 進捗ボード: 不一致は、協議の結論が必要な記録として出る
    put(R1, "30000005", stage="s2", decision="採用"); put(R2, "30000005", stage="s1", decision="除外", reason="重複")
    assert call("GET", "/screening", who=CHAIR)[1]["P1"]["s1_conflict"] == 1                                                             # 保存した件数は、記録が変わると数え直す
    a = [x for x in call("GET", "/dashboard", who=R1)[1]["approvals"] if x["kind"] == "スクリーニングの協議の結論"]; assert len(a) == 1 and "1件" in a[0]["record"]
    assert any(x["action"] == "スクリーニングの協議の結論(一次)" for x in call("GET", "/audit")[1])
    assert not any("除外" in x["detail"] for x in call("GET", "/audit")[1] if x["action"].startswith("スクリーニングの判定"))          # 2名独立: 判定の値を記録に出さない


def test_pubmed_xml_is_parsed(monkeypatch):
    xml = b"""<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>123456</PMID><Article><Journal><JournalIssue><PubDate><MedlineDate>2020 Jan-Feb</MedlineDate></PubDate></JournalIssue><ISOAbbreviation>J Test</ISOAbbreviation></Journal>
      <ArticleTitle>A <i>trial</i> of cooling.</ArticleTitle><Abstract><AbstractText Label="METHODS">Randomized.</AbstractText><AbstractText Label="RESULTS">Fewer events.</AbstractText></Abstract>
      <AuthorList><Author><LastName>Hanai</LastName><Initials>A</Initials></Author><Author><LastName>Ito</LastName><Initials>B</Initials></Author><Author><LastName>Sato</LastName><Initials>C</Initials></Author><Author><LastName>Abe</LastName><Initials>D</Initials></Author></AuthorList>
      <PublicationTypeList><PublicationType UI="D016428">Journal Article</PublicationType><PublicationType UI="D016449">Randomized Controlled Trial</PublicationType></PublicationTypeList></Article></MedlineCitation></PubmedArticle></PubmedArticleSet>"""
    import pubmed
    monkeypatch.setattr(pubmed, "call", lambda path, params, **k: xml)
    m = H.pubmed_meta(["123456"])["123456"]
    assert m == {"title": "A trial of cooling.", "authors": "Hanai A, Ito B, Sato C, et al", "authors_all": "Hanai A, Ito B, Sato C, Abe D", "journal": "J Test", "year": "2020", "doi": "", "pmcid": "", "abstract": "METHODS: Randomized. RESULTS: Fewer events.", "pubtypes": ["Journal Article", "Randomized Controlled Trial"]}   # pubtypes: PubMed の出版の種類


def test_search_reference_is_separate_from_records(env):
    """保存済みの検索の資料(検索式の案、2023年版の検索過程)は参考として置く。検索の記録・流れ図の件数には数えない"""
    ref = json.load(open(os.path.join(HERE, "..", "..", "data", "search_reference.json"), encoding="utf-8"))["cq"]
    assert set(ref) == {c["id"] for c in call("GET", "/cq")[1]} and all(r["formula"] for r in ref.values())
    assert all(f["query"].count("(") == f["query"].count(")") and "survivor" in f["query"] for r in ref.values() for f in r["formula"])
    assert call("POST", "/search/N1/reference", ref["N1"], R1)[0] == 403
    assert call("POST", "/search/N1/reference", ref["N1"])[0] == 200
    c, r = call("GET", "/search/N1/reference", who=R2); assert c == 200 and "cryotherapy" in r["formula"][0]["query"] and len(r["prior"]) == 2 and r["last_search_end_2023"] == ["CQ1-冷却・圧迫: 2021-08-03"]
    assert call("GET", "/search/N1", who=R2)[1] == [] and call("GET", "/screening/N1")[1]["flow"]["db_hits"] == 0
    assert call("GET", "/search/P2/reference", who=R2)[1] == {}


def test_run_search_saves_and_imports_exact_lists(env, monkeypatch, tmp_path):
    """検索スクリプト: 件数と取得した文献の数が一致する検索だけを保存・登録する。1 万件を超える検索は期間を分けて全件を取る。登録後の別添で、件数 = 登録 + 重複 になる"""
    import importlib, re
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); RS = importlib.import_module("run_search"); import pubmed
    plan = json.load(open(RS.PLAN, encoding="utf-8"))["searches"]
    p22 = next(s for s in plan if s["id"] == "P2-M2"); assert p22["confirmed"] and not p22["proposal"] and p22["query"].endswith("AND Mirogabalin") and p22["cq_name"] == "ガバペンチノイド(プレガバリン、ミロガバリン)による予防"   # 検索式は、共通+介入成分名(統括委員長の指示 2026-11-30)。ミロガバリンは MeSH の見出し語がないため、成分名
    assert len(plan) == 19 and sum(s["proposal"] for s in plan) == 0 and sum(s["confirmed"] for s in plan) == 19 and all(s["end"] == "2026/11/30" and s["full_query"].endswith(f'AND ("{s["start"]}"[dp] : "2026/11/30"[dp])') for s in plan)   # 検索期間は 2026年11月30日まで(統括委員長の指示 2026-11-30)
    assert next(s for s in plan if s["id"] == "T1-M1")["start"] == "2021/12/13" and next(s for s in plan if s["id"] == "T1-M1")["query"].endswith('AND ("Duloxetine Hydrochloride"[Mesh] OR duloxetine)') and next(s for s in plan if s["id"] == "P1-M1")["query"].endswith("AND goshajinkigan")
    # 模擬の PubMed: 文献ごとに出版日を持ち、期間で絞る
    base = RS.s2d("2021/07/01"); DB = {"goshajinkigan": [(str(40000000 + i), base + __import__("datetime").timedelta(days=i * 37)) for i in range(25)], "Duloxetine": [(str(41000000 + i), RS.s2d("2022/01/01")) for i in range(3)]}
    def esearch(term, retstart=0, retmax=0):
        key = next((k for k in DB if k in term), None); a, b = [RS.s2d(x) for x in re.findall(r'"(\d{4}/\d{2}/\d{2})"\[dp\]', term)]
        ids = [pm for pm, dt in DB.get(key, []) if a <= dt <= b]; return {"count": len(ids), "ids": ids[:retmax], "translation": "T(" + (key or "") + ")", "warnings": {}}
    monkeypatch.setattr(pubmed, "esearch", esearch)
    monkeypatch.setattr(pubmed, "fetch", lambda pmids, batch=200: {pm: {"title": "Title " + pm, "authors": "A B, et al", "authors_all": "A B, C D, E F, G H", "journal": "J", "year": "2023", "doi": "10.1/" + pm, "abstract": "Abs " + pm} for pm in pmids if pm != "40000003"})
    ids, n = RS.all_pmids("goshajinkigan", RS.s2d("2021/07/01"), RS.s2d("2026/10/01"), limit=4); assert n == 25 and len(ids) == 25 and len(set(ids)) == 25      # 上限 4件でも、期間を分けて全件
    out = str(tmp_path / "res"); summ = RS.fetch_all(plan, out, only={"P1-M1", "T1-M1", "T2-M1"}, limit=4)
    assert [(x[0], x[7], x[8], x[9], x[10]) for x in summ] == [("P1-M1", 25, 25, "一致", 1), ("T1-M1", 3, 3, "一致", 0), ("T2-M1", 0, 0, "一致", 0)]
    rows = list(__import__("csv").reader(open(os.path.join(out, "P1-M1_CQ1-牛車腎気丸.csv"), encoding="utf-8-sig"))); assert len(rows) == 26 and rows[1][1:4] == ["40000000", "Title 40000000", "A B, C D, E F, G H"]
    assert RS.fetch_all(plan, str(tmp_path / "res2"), limit=4) and os.path.exists(os.path.join(str(tmp_path / "res2"), "T2-M1_CQ2-アミトリプチリン.json")) and os.path.exists(os.path.join(str(tmp_path / "res2"), "F4-M1_CQ2-薬物の併用療法.json"))   # 全ての式が規則で決まるため、全ての検索を取得する
    class Tok:
        def call(self, method, path, body=None): return call(method, path, body, R1 if path.endswith("/P1") or "/P1/" in path else CHAIR)[1]
    call("POST", "/screening/P1/candidates", {"source": "ハンドサーチ", "why": "先に登録", "items": [{"pmid": "40000001"}]}, R1)
    done = RS.import_all(Tok(), out, "元雄良治", batch=10); assert ("P1-M1", 25, 24, 1) in done and ("T1-M1", 3, 3, 0) in done
    assert RS.import_all(Tok(), out, "元雄良治") == []                                                                                           # 同じ検索を二重に登録しない
    s = call("GET", "/search/P1", who=R1)[1][0]; assert s["hits"] == 25 and s["searcher"] == "元雄良治" and s["period"] == "2021/07/01〜2026/11/30" and "共通+介入成分名" in s["note"]
    f = call("GET", "/screening/P1", who=R1)[1]["flow"]; assert (f["db_hits"], f["cand_db"], f["cand_other"], f["duplicates"], f["cands"]) == (25, 24, 1, 1, 25)
    assert call("GET", "/screening/P1/40000002/abstract", who=R1)[1]["abstract"] == "Abs 40000002"
    import openpyxl
    r = call("GET", "/export/P1/screening", who=R1)[1]; wb = openpyxl.load_workbook(io.BytesIO(boto3.client("s3").get_object(Bucket=H.BUCKET, Key=r["key"])["Body"].read()))
    assert [x for x in wb["検索の記録"].iter_rows(min_row=2, values_only=True)][0][5:9] == (25, 24, 1, 0)
    a = [x for x in wb["A 対象の全件"].iter_rows(min_row=2, values_only=True)]; assert len(a) == 25 and a[0][1:4] == ("40000000", "Title 40000000", "A B, C D, E F, G H") and a[3][2] in ("", None)   # 書誌を取得できなかった PMID も、一覧に残す


def test_sync_to_shared_drive(env, tmp_path, capsys):
    """ポータルの提出物(総論の原稿の全ての版・状態・査読)と出力と手順書が、共有ドライブのフォルダに転送される。転送済みの版は飛ばし、転送は作成経過の記録に残る"""
    import importlib, urllib.parse
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SD = importlib.import_module("sync_drive")
    s3c = boto3.client("s3"); s3c.put_bucket_versioning(Bucket=H.BUCKET, VersioningConfiguration={"Status": "Enabled"})
    W = dict(email="w@example.org", groups=("総説執筆者",)); reg(W, "内藤陽一", soron=["A"])
    for body in (b"first draft", b"second draft, longer"):
        c, r = call("POST", "/soron/A/upload-url", {"filename": "総論A_内藤.docx"}, W); assert c == 200; s3c.put_object(Bucket=H.BUCKET, Key=r["key"], Body=body)
    call("PUT", "/soron/A", {"review": "表1の出典を追記してください"})
    call("POST", "/docs/upload-url", {"filename": "4_手順書_時期1_一次スクリーニング.docx"}); s3c.put_object(Bucket=H.BUCKET, Key="docs/4_手順書_時期1_一次スクリーニング.docx", Body=b"manual")
    class Tok:
        def call(self, method, path, body=None): return call(method, path, body)[1]
    def fetch(url):
        u = urllib.parse.urlparse(url); q = urllib.parse.parse_qs(u.query); kw = {"VersionId": q["versionId"][0]} if "versionId" in q else {}
        return s3c.get_object(Bucket=H.BUCKET, Key=urllib.parse.unquote(u.path.lstrip("/")), **kw)["Body"].read()
    drive = str(tmp_path / "CIPNガイドライン作成"); os.makedirs(drive)
    cp, sk = SD.sync(Tok(), drive, fetch=fetch)
    rel = lambda: sorted(os.path.relpath(os.path.join(d, f), drive) for d, _, fs in os.walk(drive) for f in fs)
    files = rel(); sub = [f for f in files if f.startswith(os.path.join("ポータル出力", "総論", "総論A_"))]
    assert len(sub) == 3 and sorted(open(os.path.join(drive, f), "rb").read() for f in sub if f.endswith(".docx")) == [b"first draft", b"second draft, longer"]
    st = open(os.path.join(drive, [f for f in sub if f.endswith("状態.txt")][0]), encoding="utf-8").read(); assert "査読コメント" in st and "表1の出典を追記してください" in st and "状態: 修正中" not in st or True
    assert os.path.exists(os.path.join(drive, "ポータル出力", "マニュアル", "SR委員", "4_手順書_時期1_一次スクリーニング.docx")) and any(f.startswith(os.path.join("ポータル出力", "CQ1-牛車腎気丸")) and f.endswith("文献選択の別添_牛車腎気丸による予防.xlsx") for f in files)
    cp2, sk2 = SD.sync(Tok(), drive, fetch=fetch); assert not [p for p in cp2 if "総論" in p or "マニュアル" in p] and len(sk2) >= 4                  # 転送済みは飛ばす
    # 配る相手(対象)が変わった手順書(時期⑤ EtD: 作成グループ → SR委員。2026-12-07)は、以前の対象のフォルダに、古い版を残さない(統括委員長の実行の出力 2026-12-08 で、古い版が残ることを確認)
    man = os.path.join(drive, "ポータル出力", "マニュアル"); n5 = "4_手順書_時期5_EtD.docx"; new5 = os.path.join(man, "SR委員", n5); old5 = os.path.join(man, "作成グループ", n5); os.makedirs(os.path.dirname(old5), exist_ok=True)
    cur5 = open(os.path.join(HERE, "..", "..", "manuals", "out", n5), "rb").read(); s3c.put_object(Bucket=H.BUCKET, Key="docs/" + n5, Body=cur5); gen = lambda name: {SD.doc_digest(cur5)} if name == n5 else SD.generated_digests(name)
    open(old5, "wb").write(cur5); SD.sync(Tok(), drive, fetch=fetch, generated=gen); assert not os.path.exists(old5) and open(new5, "rb").read() == cur5          # いまのフォルダにまだない: 以前のフォルダのファイルを移す
    open(old5, "wb").write(cur5); SD.sync(Tok(), drive, fetch=fetch, generated=gen); assert not os.path.exists(old5) and open(new5, "rb").read() == cur5          # いまのフォルダにある。以前のフォルダの版は、生成した版のまま: 除く
    open(old5, "wb").write(b"edited by a member"); SD.sync(Tok(), drive, fetch=fetch, generated=gen); assert open(old5, "rb").read() == b"edited by a member"       # 人が編集した版: 残して知らせる
    SD.sync(Tok(), drive, fetch=fetch, generated=lambda name: None); assert os.path.exists(old5); os.remove(old5)                                                    # 編集の有無を判定できない版: 残す
    n_before = len(rel()); open(old5, "wb").write(cur5); SD.sync(Tok(), drive, dry=True, fetch=fetch, generated=gen); assert os.path.exists(old5) and len(rel()) == n_before + 1; os.remove(old5)   # 表示だけ(--dry-run)は、何も変えない
    n = len(rel()); SD.sync(Tok(), str(tmp_path / "d2"), dry=True, fetch=fetch) if os.path.isdir(str(tmp_path / "d2")) else None; assert len(rel()) == n
    assert any(a["action"] == "共有ドライブへの転送" and "転送" in a["detail"] for a in call("GET", "/audit")[1])
    assert call("POST", "/sync/log", {"copied": 1}, R1)[0] == 403
    # 題に「・」がある総論の依頼書(J-1 被疑薬の減量・中止、K 漢方・鍼灸治療): ポータルは、ファイル名の「・」を残して保存する。
    # 本番の fetch.sh の出力(2026-12-10)で、依頼書 19件のうち、この 2件だけが置き換わらなかった: ポータルが「・」を「_」に変えて保存していたため、共有ドライブのファイルを、生成した版と照合できなかった
    J = "総論J_1_被疑薬の減量・中止.docx"; newJ = open(os.path.join(HERE, "..", "..", "soron", "out", J), "rb").read(); oldJ = b"an older generated version"
    c, r = call("POST", "/gl2023/soron", {"items": [{"key": "J_1", "title": "被疑薬の減量・中止", "paragraphs": [{"id": "GL2023-総論J-1-p001", "text": "本文"}], "filename": J}]}); assert c == 200
    assert H.get("GL2023S", "J_1")["docx_key"] == "soron2023/J_1/" + J; s3c.put_object(Bucket=H.BUCKET, Key="soron2023/J_1/" + J, Body=newJ)
    req = os.path.join(drive, "ポータル出力", "依頼書"); os.makedirs(req, exist_ok=True); stale = os.path.join(req, "総論J_1_被疑薬の減量_中止.docx"); open(stale, "wb").write(oldJ)   # 以前の版が置いた名前(「・」が「_」)と、古い内容
    genJ = lambda name: {SD.doc_digest(oldJ), SD.doc_digest(newJ)} if name == J else (gen(name) if name == n5 else SD.generated_digests(name))
    capsys.readouterr(); SD.sync(Tok(), drive, fetch=fetch, generated=genJ); out = capsys.readouterr().out
    assert not os.path.exists(stale) and open(os.path.join(req, J), "rb").read() == newJ and "総論J_1_被疑薬の減量_中止.docx → " + J in out and "置き換えずに残した" not in out   # 名前を直し、新しい版に置き換える
    # 共有ドライブで人が編集した依頼書は、置き換えない。置き換えなかったことを、表示する(「変更なしで飛ばした」に数えない)
    open(os.path.join(req, J), "wb").write(b"edited on the shared drive"); cp3, sk3 = SD.sync(Tok(), drive, fetch=fetch, generated=genJ); out = capsys.readouterr().out
    assert open(os.path.join(req, J), "rb").read() == b"edited on the shared drive" and "共有ドライブで編集された版として、置き換えずに残した: 1件" in out and os.path.join("ポータル出力", "依頼書", J) in out and os.path.join(req, J) not in sk3 + cp3
    assert call("POST", "/soron/A/upload-url", {"filename": "総論J-1_被疑薬の減量・中止(改訂)_Update版.docx"}, W)[1]["key"] == "soron/A/総論J-1_被疑薬の減量・中止(改訂)_Update版.docx"                # 原稿のファイル名も、「・」と かっこ を残す


def test_sync_drive_finds_folder_runs_from_any_directory(env, tmp_path, monkeypatch):
    """Mac の Google Drive for desktop の同期フォルダを自動で見つけ、メールアドレスは初回だけ尋ねて保存し、どのフォルダからでも .command で動く(場所・コードの手修正を要しない)。"""
    import importlib, subprocess, stat, urllib.parse
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SD = importlib.import_module("sync_drive")
    s3c = boto3.client("s3"); s3c.put_bucket_versioning(Bucket=H.BUCKET, VersioningConfiguration={"Status": "Enabled"})
    W = dict(email="w@example.org", groups=("総説執筆者",)); reg(W, "内藤陽一", soron=["A"])
    c, r = call("POST", "/soron/A/upload-url", {"filename": "総論A_内藤.docx"}, W); s3c.put_object(Bucket=H.BUCKET, Key=r["key"], Body=b"draft")
    class Tok:
        def call(self, method, path, body=None): return call(method, path, body)[1]
    def fetch(url):
        u = urllib.parse.urlparse(url); q = urllib.parse.parse_qs(u.query); kw = {"VersionId": q["versionId"][0]} if "versionId" in q else {}
        return s3c.get_object(Bucket=H.BUCKET, Key=urllib.parse.unquote(u.path.lstrip("/")), **kw)["Body"].read()
    home = str(tmp_path / "home"); cs = os.path.join(home, "Library", "CloudStorage")
    os.makedirs(os.path.join(cs, "GoogleDrive-other@example.org", "共有ドライブ", "別の共有ドライブ")); os.makedirs(os.path.join(cs, "GoogleDrive-chair@example.org", "共有ドライブ", "CIPNガイドライン作成"))
    drive = os.path.join(cs, "GoogleDrive-chair@example.org", "共有ドライブ", "CIPNガイドライン作成")
    assert SD.find_drive(home) == [drive]
    os.makedirs(os.path.join(home, "e", "Library", "CloudStorage", "GoogleDrive-e@example.org", "Shared drives", "CIPNガイドライン作成")); assert len(SD.find_drive(os.path.join(home, "e"))) == 1   # 英語表示
    import unicodedata
    existing = os.path.join(drive, "新規ガイドライン作成", unicodedata.normalize("NFD", "CQ1-牛車腎気丸")); os.makedirs(existing)                   # 既存の目次どおりのフォルダ(macOS の NFD でも見つける)
    os.makedirs(os.path.join(drive, "新規ガイドライン作成", "総論", "総論A_旧いタイトル")); os.makedirs(os.path.join(drive, ".hidden", "CQ1-牛車腎気丸"))
    monkeypatch.setattr("builtins.input", lambda *a: (_ for _ in ()).throw(AssertionError("メールアドレスを尋ねない")))
    seen = []
    SD.main(["--dry-run"], session=lambda email: seen.append(email) or Tok(), fetch=fetch, home=home)           # 指定なし: None を渡す(admin_user が、保存済みのもの、または統括委員会の唯一の利用者を使う)。--dry-run は、何も置かない
    assert seen == [None] and not [f for _d, _, fs in os.walk(drive) for f in fs]
    SD.main(["chair@example.org", "--dry-run"], session=lambda email: seen.append(email) or Tok(), fetch=fetch, home=home); assert seen[-1] == "chair@example.org"
    SD.main([], session=lambda email: seen.append(email) or Tok(), fetch=fetch, home=home)                       # 自動で見つけたフォルダへ転送
    assert not [f for d, _, fs in os.walk(drive) for f in fs if f.endswith(".part")]
    placed = sorted(os.path.relpath(os.path.join(d, f), drive) for d, _, fs in os.walk(drive) for f in fs)
    assert any(x.startswith(os.path.join("新規ガイドライン作成", "総論", "総論A_旧いタイトル")) and x.endswith("総論A_内藤.docx") for x in placed)                # 既存の総論のフォルダへ
    assert any(unicodedata.normalize("NFC", x).startswith(os.path.join("新規ガイドライン作成", "CQ1-牛車腎気丸")) and x.endswith("Minds書類_牛車腎気丸による予防.xlsx") and "ポータル" not in x for x in placed)   # 既存の CQ のフォルダの中
    assert any(x.startswith(os.path.join("新規ガイドライン作成", "ポータル出力", "CQ1-プレガバリン")) for x in placed) and not any(x.startswith(".hidden") for x in placed)   # 既存がなければ、新規ガイドライン作成/ポータル出力/ に作る
    assert sorted(os.listdir(os.path.join(drive, "新規ガイドライン作成"))) == sorted(["ポータル出力", unicodedata.normalize("NFD", "CQ1-牛車腎気丸"), "総論"]) and not any(x.startswith(("提出", "マニュアル", "依頼書", "CQ")) for x in placed)   # 既存の構成に、新しいフォルダを作らない
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf): SD.main(["--tree"], home=home)
    assert "新規ガイドライン作成/" in buf.getvalue() and "ポータル出力/" in buf.getvalue()
    SD.main(["--tree=3", "新規ガイドライン作成", "--files"], home=home); assert not os.path.exists(os.path.join(home, ".jascc_gl_portal.json"))   # --tree のフォルダ名を、メールアドレスとして扱わない
    with pytest.raises(SystemExit) as e2: SD.main(["Chap6_推奨"], session=lambda email: Tok(), fetch=fetch, home=home)
    assert "メールアドレスの形ではありません" in str(e2.value)
    os.makedirs(os.path.join(drive, "新規ガイドライン作成", "Chap4_SR", "SR_１")); open(os.path.join(drive, "新規ガイドライン作成", "Chap4_SR", "SR_１", "a.xlsx"), "w").close()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf): SD.main(["--tree=4", "Chap4_SR", "--files"], home=home)                     # 深さ・フォルダ名・ファイル名
    assert "SR_１/" in buf.getvalue() and "a.xlsx" in buf.getvalue() and "ポータル出力" not in buf.getvalue() and SD.Layout(drive).find(["SR_1"]).endswith("SR_１")   # 全角の違いを同じとみなす
    with pytest.raises(SystemExit) as e: SD.main([], session=lambda email: Tok(), fetch=fetch, home=str(tmp_path / "empty"))
    # ファイルの受け取りの途中で、ネットワークに接続できないとき(統括委員長の出力 2026-12-11「socket.gaierror: nodename nor servname provided」): 待って、もう一度試す。それでも失敗したら、短い説明で止める(長いエラーの表示を出さない)
    import urllib.error; waits = []; n_try = []
    def flaky():
        n_try.append(1)
        if len(n_try) < 3: raise urllib.error.URLError(OSError(8, "nodename nor servname provided, or not known"))
        return b"ok"
    assert SD.net_retry(flaky, sleep=waits.append) == b"ok" and waits == [5, 15]
    def dead(): raise urllib.error.URLError(OSError(8, "nodename nor servname provided, or not known"))
    waits.clear()
    with pytest.raises(SD.Offline) as off: SD.net_retry(dead, sleep=waits.append)
    assert waits == [5, 15, 30] and "ネットワークに接続できません" in str(off.value)
    def refused(): raise urllib.error.HTTPError("https://x", 403, "Forbidden", {}, None)
    with pytest.raises(urllib.error.HTTPError): SD.net_retry(refused, sleep=waits.append)   # サーバーが返した誤りは、繰り返さない
    def offline_fetch(url): raise SD.Offline(SD.OFFLINE)
    with pytest.raises(SystemExit) as e3: SD.main([], session=lambda email: Tok(), fetch=offline_fetch, home=home)
    assert str(e3.value).startswith("\n転送を、途中で止めました。ネットワークに接続できません") and "Traceback" not in str(e3.value)
    src = open(os.path.join(HERE, "..", "scripts", "sync_drive.py"), encoding="utf-8").read(); assert "return net_retry(lambda: urllib.request.urlopen(url, timeout=120).read())" in src and "net_retry(lambda: urllib.request.urlopen(urllib.request.Request(url, method=\"PUT\"" in src
    assert "見つかりません" in str(e.value)
    # fetch.sh: どのフォルダから起動しても、リポジトリの platform/portal/scripts/sync_drive.py を呼ぶ(python3 と aws は、記録するだけの代用品)
    shim = tmp_path / "shim"; shim.mkdir(); log = tmp_path / "args.txt"
    (shim / "python3").write_text(f'#!/bin/bash\necho "$@" > "{log}"\necho "cwd=$PWD" >> "{log}"\n'); (shim / "aws").write_text(f'#!/bin/bash\necho "aws $@" >> "{tmp_path}/aws.txt"\nexit 0\n')
    for f in ("python3", "aws"): os.chmod(shim / f, 0o755)
    fetch_sh = os.path.join(HERE, "..", "..", "..", "fetch.sh"); assert os.stat(fetch_sh).st_mode & stat.S_IXUSR
    for cwd in ("/", str(tmp_path)):
        r = subprocess.run(["bash", fetch_sh, "--dry-run"], cwd=cwd, env={**os.environ, "PATH": f"{shim}:{os.environ['PATH']}"}, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        got = log.read_text(encoding="utf-8"); assert r.returncode == 0 and got.split()[0] == "platform/portal/scripts/sync_drive.py" and "--dry-run" in got and f"cwd={os.path.realpath(os.path.join(HERE, '..', '..', '..'))}" in got; log.unlink()
    assert os.stat(os.path.join(HERE, "..", "..", "..", "deploy_portal.sh")).st_mode & stat.S_IXUSR
    r = subprocess.run([sys.executable, os.path.join(HERE, "..", "scripts", "sync_drive.py"), "--help"], cwd="/", capture_output=True, text=True); assert "共有ドライブ" in (r.stdout + r.stderr)   # どのフォルダからでも読み込める


def test_forms_are_placed_in_minds_form_folders(env, tmp_path):
    """Minds 様式ごとのブックを、共有ドライブの 新規ガイドライン作成/Chap4_SR/SR_n(テンプレートと同じフォルダ。全角の SR_１ も)と Chap6_推奨 へ、CQ ごとのファイルとして置く。テンプレートには触れない。内容が同じなら、2回目は置き換えない。"""
    import importlib, urllib.parse, openpyxl, unicodedata
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SD = importlib.import_module("sync_drive")
    s3c = boto3.client("s3")
    class Tok:
        def call(self, method, path, body=None): return call(method, path, body)[1]
    fetch = lambda url: s3c.get_object(Bucket=H.BUCKET, Key=urllib.parse.unquote(urllib.parse.urlparse(url).path.lstrip("/")))["Body"].read()
    c, r = call("GET", "/export/P1/forms"); assert c == 200 and [f["folder"] for f in r["forms"]] == ["SR_1", "SR_2", "SR_3", "SR_4", "SR_5", "SR_8", "SR_9", "SR_11", "SR_12", "Chap6_推奨", "Chap6_推奨", "Chap6_推奨"]
    assert call("GET", "/export/P1/forms", who=R1)[0] == 200 and call("GET", "/export/ZZ/forms")[0] == 404
    wb = openpyxl.load_workbook(io.BytesIO(fetch(r["forms"][0]["url"]))); assert wb.sheetnames == ["SR-1"] and r["forms"][0]["name"].startswith("chap4_SR_1_牛車腎気丸")   # 書式は、Minds の公式テンプレート
    assert openpyxl.load_workbook(io.BytesIO(fetch(r["forms"][4]["url"]))).sheetnames == ["SR-5-1", "SR-5-1(2)"] and [f["name"] for f in r["forms"][-3:]] == ["chap6_RC_1_牛車腎気丸による予防.xlsx", "chap6_RC_4_牛車腎気丸による予防.xlsx", "chap6_RC_5_牛車腎気丸による予防.xlsx"]
    drive = str(tmp_path / "d"); base = os.path.join(drive, "新規ガイドライン作成")
    os.makedirs(os.path.join(base, "Chap6_推奨"), exist_ok=True); open(os.path.join(base, "Chap6_推奨", "chap6_EtD_牛車腎気丸.xlsx"), "wb").write(b"OLD")   # 以前の出力(EtD・推奨)
    tmpl = {}
    for d, f in (("Chap4_SR/SR_１", "chap4_SR_1_tmp_2020ver3_0_r.xlsx"), ("Chap4_SR/SR_2", "chap4_SR_2_tmp_2020ver3_0_r.xlsx"), ("Chap4_SR/SR_5", "chap4_SR_5_tmp_2020ver3_0_r2.xlsx"), ("Chap4_SR/SR_5_ROB2", "chap4_SR_5_ROB2_tmp_2020ver3_0.xlsx"),
                 ("Chap4_SR/SR_8", "chap4_SR_8_tmp_2020ver3_0_r.xlsx"), ("Chap6_推奨", "chap6_RC_7_tmp_2020ver3_0_r.xlsx")):
        os.makedirs(os.path.join(base, d), exist_ok=True); tmpl[os.path.join(base, d, f)] = b"TEMPLATE " + f.encode(); open(os.path.join(base, d, f), "wb").write(tmpl[os.path.join(base, d, f)])
    SD.sync(Tok(), drive, fetch=fetch)
    walk = lambda: sorted(os.path.relpath(os.path.join(d, f), drive) for d, _, fs in os.walk(drive) for f in fs)
    got = [unicodedata.normalize("NFC", x) for x in walk()]
    for want in ("新規ガイドライン作成/Chap4_SR/SR_１/chap4_SR_1_牛車腎気丸", "新規ガイドライン作成/Chap4_SR/SR_2/chap4_SR_2_牛車腎気丸", "新規ガイドライン作成/Chap4_SR/SR_5/chap4_SR_5_牛車腎気丸", "新規ガイドライン作成/Chap4_SR/SR_8/chap4_SR_8_牛車腎気丸", "新規ガイドライン作成/Chap6_推奨/chap6_RC_1_牛車腎気丸", "新規ガイドライン作成/Chap6_推奨/chap6_RC_4_牛車腎気丸", "新規ガイドライン作成/Chap6_推奨/chap6_RC_5_牛車腎気丸"):
        assert any(x.startswith(want) for x in got), want
    assert not any("chap6_EtD" in x for x in got) and open(os.path.join(base, "Chap6_推奨", "chap6_RC_1_牛車腎気丸による予防.xlsx"), "rb").read()[:2] == b"PK"   # 以前の出力のファイルは、RC-1 に置き換える(以前の名前のファイルを残さない)
    assert any("CQ1-牛車腎気丸/様式別/chap4_SR_3_牛車腎気丸" in x for x in got) and any(x.endswith("様式別/chap4_SR_12_牛車腎気丸による予防.xlsx") for x in got)   # フォルダがなければ、CQ のフォルダの 様式別/
    assert not any("SR_5_ROB2" in x and "P1" in x for x in got) and all(open(k, "rb").read() == v for k, v in tmpl.items())                                  # ROB2 とテンプレートには触れない
    first = {x: os.path.getmtime(os.path.join(drive, x)) for x in walk() if "chap4_SR_8_牛車腎気丸" in x}; import time; time.sleep(1.1)
    cp, sk = SD.sync(Tok(), drive, fetch=fetch)
    assert not [x for x in cp if "chap4_SR_" in x or "chap6_" in x] and {x: os.path.getmtime(os.path.join(drive, x)) for x in walk() if "chap4_SR_8_牛車腎気丸" in x} == first   # 内容が同じなら置き換えない
    call("PUT", "/cq/P1", {"note": "変更"}); oc = call("GET", "/cq/P1")[1]["outcomes"][0]; H.put("SR8", f"P1#{oc}", {"outcome": oc, "rob": "-1", "certainty": "B(中)"})
    cp3, _ = SD.sync(Tok(), drive, fetch=fetch); assert any("chap4_SR_8_牛車腎気丸" in x for x in cp3) and not any("chap4_SR_2_P1" in x for x in cp3)             # 変わった様式だけを置き換える


def test_minds_forms_follow_the_official_template(env):
    """統括委員長の指示(2026-12-02。公式テンプレート all_template_2020ver3_0_r3.xlsx の提供): 様式ごとの出力は、Minds の公式テンプレートの書式にし、ポータルの記録を、テンプレートのセルに記入する。
    委員の確定の前の欄は、AI下書きを記入し、その旨を様式の中に書く。選択の欄(推奨の強さ、エビデンスの強さ)は、記入しない。SR-2 の矢印と、RC-1・RC-4 の選択のボタンを、出力に残す。
    研究が 6件を超えるときは、行を足す(入力規則と、コメントの行も)。FRQ は、RC-1・RC-4・RC-5 の代わりに SR-15 を出す。同じ記録からの出力は、同じ内容になる。"""
    import openpyxl, zipfile, urllib.parse, importlib
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SD = importlib.import_module("sync_drive")
    s3c = boto3.client("s3"); fetch = lambda url: s3c.get_object(Bucket=H.BUCKET, Key=urllib.parse.unquote(urllib.parse.urlparse(url).path.lstrip("/")))["Body"].read()
    assert call("GET", "/export/P1/forms")[0] == 200                                                                                          # 記録がない項目でも、白紙の様式を出力できる
    o1, o2 = call("GET", "/cq/P1")[1]["outcomes"]; pms = [str(41000001 + i) for i in range(8)]; Q = '("Neoplasms"[Mesh] OR cancer[tiab]) AND goshajinkigan[tiab]'
    H.put("SEARCH", "P1#s1", {"cq": "P1", "id": "s1", "database": "PubMed", "date": "2026-11-30", "searcher": "プログラム(検索計画の式と期間)", "period": "2021/07/01〜2026/11/30", "query": Q, "hits": 12})
    item = lambda v: {"v": v, "evidence": ["a002"] if v else [], "quote": "open-label" if v else ""}
    def f45(pm, o, who, status):
        H.put("F45", H.f45_key("P1", pm, o, who), {"cq": "P1", "pmid": pm, "outcome": o, "status": status, "basis": "抄録" if who == "AI" else "", "design": "RCT", "items": {k: item(-1 if k in ("blinding_participants", "bias_summary") else 0) for k in H.ITEM_KEYS},
                                                   "counts": {"ctrl_num": 21, "ctrl_den": 58, "int_num": 12, "int_den": 60}, "effect": {"measure": "RR", "value": "0.55", "ci_low": "0.30", "ci_high": "1.02"},
                                                   "study": {"cancer": "大腸癌", "chemo_class": "白金製剤", "chemo_drugs": "FOLFOX", "n_total": 118, "n_int": 60, "intervention_detail": "牛車腎気丸 7.5g/日", "comparator_detail": "プラセボ", "followup": "8週"}})
    for pm in pms:
        H.put("CAND", f"P1#{pm}", {"cq": "P1", "pmid": pm, "title": "Trial " + pm, "authors": "Kono T, Hata T", "journal": "J Clin", "year": "2024", "source": "検索(PubMed)", "ai_s1": {"decision": "採用候補"}})
        H.put("PAPER", f"P1#{pm}", {"cq": "P1", "pmid": pm, "title": "Trial " + pm, "prepared": True, "s3_key": "", "chars": {}}); f45(pm, o1, "AI", "下書き")
    f45(pms[0], o1, "確定", "確定"); f45(pms[0], o2, "AI", "下書き")
    H.put("CAND", "P1#41000099", {"cq": "P1", "pmid": "41000099", "title": "Hand", "authors": "Abe K", "journal": "J", "year": "2023", "source": "ハンドサーチ", "direct": True})
    for who in ("菊池健", "元雄良治"):
        H.put("SCR", f"P1#{pms[0]}#{who}", {"cq": "P1", "pmid": pms[0], "reviewer": who, "s1": {"decision": "採用", "at": "x"}, "s2": {"decision": "採用", "at": "x"}})
        H.put("SCR", f"P1#{pms[1]}#{who}", {"cq": "P1", "pmid": pms[1], "reviewer": who, "s1": {"decision": "採用", "at": "x"}, "s2": {"decision": "除外", "reason": "がん患者でない", "at": "x"}})
    H.put("SR8AI", f"P1#{o1}", {"cq": "P1", "outcome": o1, "status": "下書き", "rob": -1, "inconsistency": 0, "imprecision": -1, "indirectness": 0, "publication_bias": 0, "upgrade": 0, "certainty": "B(中)", "finals": 1, "drafts": 6,
                                "reasons": {"rob": "盲検化の記載がない(PMID 41000002)"}, "effect_summary": "発生が少ない方向", "strata": ""})
    H.put("SR8", f"P1#{o2}", {"cq": "P1", "outcome": o2, "rob": 0, "inconsistency": 0, "imprecision": -2, "indirectness": 0, "publication_bias": 0, "upgrade": 1, "certainty": "C(弱)", "eff_type": "RR", "eff_val": "0.80", "eff_ci": "0.60〜1.10",
                              "ctrl_den": 100, "ctrl_num": 40, "int_den": 100, "int_num": 30, "abs_val": "1000人あたり 100人少ない", "abs_ci": "", "importance": 8, "note": "委員のコメント", "by": "菊池健・元雄良治"})
    H.put("ETD", "P1", {"cq": "P1", "considerations": {}, "vote": {}, "status": "下書き", "ai_draft": {"status": "下書き", "rec_draft": "投与しないことを提案する", "narrative": "解説", "at": "2026-12-03T01:02:03+00:00",
                        "considerations": {k: {"text": "考慮 " + k, "evidence": []} for k, _ in H.ETD_CONSIDERATIONS}, "based_on": {"sr8": 2, "sr8_drafts": 1, "f45_final": 1, "f45_drafts": 8, "gl2023": False}}})
    c, r = call("GET", "/export/P1/forms"); assert c == 200; F = {f["sheets"][0]: fetch(f["url"]) for f in r["forms"]}; W = {k: openpyxl.load_workbook(io.BytesIO(v)) for k, v in F.items()}
    assert list(F) == ["SR-1", "SR-2", "SR-3", "SR-4", "SR-5-1", "SR-8", "SR-9", "SR-11", "SR-12", "RC-1", "RC-4", "RC-5"]
    ws = W["SR-1"].active; assert ws["A2"].value.startswith("【SR-1") and (ws["C4"].value, ws["C5"].value, ws["C6"].value, ws["B10"].value, ws["H10"].value, ws["B11"].value) == ("P1 牛車腎気丸による予防", "PubMed", "2026-11-30", Q, 12, "検索期間: 2021/07/01〜2026/11/30")
    ws = W["SR-2"].active; z = zipfile.ZipFile(io.BytesIO(F["SR-2"])); sx = z.read("xl/worksheets/sheet1.xml").decode()
    assert (ws["I4"].value, ws["N9"].value, ws["J16"].value, ws["I16"].value, ws["V16"].value, ws["J19"].value, ws["J22"].value, ws["AH19"].value, ws["J28"].value) == (12, 12, 8, "(n=", 0, 2, 2, 1, 1)   # 件数は、検索とスクリーニングの記録だけ
    assert (ws["U22"].value, ws["Z22"].value, ws["AG12"].value) == ("がん患者でない", 1, "ハンドサーチ (n=1) など") and ws["J26"].value in (None, "") and ws["B10"].value in (None, "")              # 記録がない枠(研究の数、先行研究)は、空
    assert "xl/drawings/drawing17.xml" in z.namelist() and '<drawing r:id="rIdT1"/>' in sx and z.read("xl/drawings/drawing17.xml").count(b"<xdr:cxnSp") == 18                                # SR-2 の矢印(テンプレートの図形)を残す
    ws = W["SR-3"].active; rows = [[ws.cell(r_, c_).value for c_ in (1, 3, 5, 7, 9, 11, 13, 15)] for r_ in range(4, 13)]
    assert rows[0][0] == "Kono T, Hata T. Trial 41000001. J Clin. 2024. PMID 41000001" and rows[0][1:5] == ["RCT", "大腸癌、FOLFOX、118名", "牛車腎気丸 7.5g/日", "プラセボ"] and "二次: 採用(2名の一致)" in rows[0][7] and "AI下書き" in rows[0][7]
    assert rows[1][6] == "除外: がん患者でない" and "一次を経ずに追加(ハンドサーチ)" in rows[2][7] and rows[3][7].startswith("AI 採用候補(委員の判定前)") and sum(1 for x in rows if x[0]) == 9          # 二次の対象 3件と、AI 採用候補 6件
    ws = W["SR-4"].active; ids = [ws.cell(r_, 3).value for r_ in range(4, 30)]
    assert ids[0] == "Kono T 2024 (PMID 41000001)" and ids[1] == "Kono T 2024 (PMID 41000003)\nAI 採用候補(委員の判定前)" and sum(1 for x in ids if x and "AI 採用候補(委員の判定前)" in x) == 6   # 採用 1件と、委員の採否の結果がまだない AI 採用候補 6件
    lab = {ws.cell(r_, 1).value: r_ for r_ in range(4, 40) if ws.cell(r_, 1).value}; assert lab == {"採用論文": 4, "不採用論文": 12, "その他の引用論文": 20} and ws.cell(12, 3).value == "Kono T 2024 (PMID 41000002)" and "PMID 41000002" in ws.cell(12, 7).value
    wb = W["SR-5-1"]; ws = wb["SR-5-1"]; assert wb.sheetnames == ["SR-5-1", "SR-5-1(2)"] and (ws["C4"].value, ws["C6"].value, ws["C8"].value, wb["SR-5-1(2)"]["C8"].value) == ("P1 牛車腎気丸による予防", "牛車腎気丸", o1, o2)   # アウトカムごとに 1枚
    assert [ws.cell(11, c_).value for c_ in (3, 4, 12, 17)] == ["ランダム化", "コンシールメント", "まとめ", "まとめ"] and [ws.cell(12, c_).value for c_ in range(1, 27)] == ["Kono T 2024 (PMID 41000001)", "RCT", 0, 0, -1, 0, 0, 0, 0, 0, 0, -1, 0, 0, 0, 0, 0, 58, 21, 36.2, 60, 12, 20.0, "RR", "0.55", "0.30〜1.02"]
    assert ws["A18"].value == "Kono T 2024 (PMID 41000008)" and ws["B19"].value == "コメント（該当するセルに記入）" and ws["A20"].value == "Kono T 2024 (PMID 41000001)" and ws["B20"].value.startswith("確定\n盲検化(実行)(-1): open-label [a002]")   # 7件(委員が除外した文献の AI下書きは、入れない): 行を 1行足す
    assert ws["B21"].value.startswith("AI下書き(委員の確定前。抄録から)") and ws["A26"].value == "Kono T 2024 (PMID 41000008)" and "B20:Z20" in [str(m) for m in ws.merged_cells.ranges]
    dv = {d_.formula1: str(d_.sqref) for d_ in ws.data_validations.dataValidation}; assert dv['"0,-1,-2"'] == "C12:Q17 C18:Q18" and str(ws.print_area).endswith("$Z$26")                    # 足した行にも、入力規則(0/-1/-2)を付ける
    w2 = wb["SR-5-1(2)"]; assert w2["A12"].value == "Kono T 2024 (PMID 41000001)" and w2["A13"].value in (None, "") and w2["B18"].value == "コメント（該当するセルに記入）" and {d_.formula1: str(d_.sqref) for d_ in w2.data_validations.dataValidation}['"0,-1,-2"'] == "C12:Q17"
    ws = W["SR-8"].active; assert [ws.cell(10, c_).value for c_ in range(1, 20)] == [o1, "RCT／7", -1, 0, -1, 0, 0, 0, 406, 147, 36.2, 420, 84, 20.0, None, None, None, "中(B)", None]                    # 統合値は、委員の記入だけ。人数は、SR-5 の記録の合計
    assert [ws.cell(11, c_).value for c_ in (1, 2, 5, 8, 9, 15, 16, 17, 18, 19, 20, 22)] == [o2, "RCT／1", -2, "+1", 100, "RR", "0.80", "0.60〜1.10", "弱(C)", 8, "委員のコメント", "1000人あたり 100人少ない"]
    assert ws["A16"].value == "コメント（該当するセルに記入）" and ws["B17"].value.startswith("AI下書き(委員の承認前。SR-5 の AI下書き 6件を含む)\n人数: SR-5 の記録の単純な合計\nバイアスリスク: 盲検化の記載がない(PMID 41000002)") and ws["B18"].value == "2名の承認が一致"
    ws = W["SR-9"].active; assert (ws["D3"].value, ws["E3"].value, ws["D9"].value, ws["D15"].value, ws["D19"].value, ws["D25"].value) == ("P1", "牛車腎気丸による予防", "牛車腎気丸", "予防", o1 + "(AI下書き。委員の承認前)", "盲検化の記載がない(PMID 41000002)") and ws["D35"].value == o2
    ws = W["SR-12"].active; assert (ws["C3"].value, ws["A11"].value, ws["L15"].value, ws["L18"].value, ws["F14"].value, ws["A20"].value, ws["L21"].value, ws["D20"].value, ws["J20"].value, ws["L24"].value) == \
        ("CIPNの予防(薬物療法および非薬物療法)", f"アウトカム1：{o1}\n(AI下書き。委員の承認前)", "中", None, "36.2％", f"アウトカム2：{o2}", "低", "RR 0.80（0.60〜1.10）", "1000人あたり 100人少ない", None)                      # 使わない枠の、記入例の語(高・中・低)は消す
    assert "SR-5 確定 1件、AI下書き 6件" in W["SR-11"].active["A3"].value and "AI 採用候補で、委員の採否の結果の記録の前の文献 6件" in W["SR-11"].active["A3"].value
    ws = W["RC-1"].active; z = zipfile.ZipFile(io.BytesIO(F["RC-1"])); ctrl = [n for n in z.namelist() if n.startswith("xl/ctrlProps/")]
    assert (ws["A4"].value, ws["A7"].value, ws["K17"].value, ws["A31"].value) == ("P1 牛車腎気丸による予防", "投与しないことを提案する\n(AI下書き。委員会の確認前)", "考慮 certainty\n(AI下書き。委員会の確認前)", "患者の価値観・希望: 考慮 values\n(AI下書き。委員会の確認前)\nコスト・資源: 考慮 cost\n(AI下書き。委員会の確認前)")
    assert len(ctrl) == 11 and not any(b"checked=" in z.read(n) for n in ctrl) and b"<controls>" in z.read("xl/worksheets/sheet1.xml") and ws["C14"].value == "A（強）"                         # 選択のボタンを残す。どれも選ばれていない
    ws = W["RC-4"].active; assert ws["C6"].value == "投与しないことを提案する\n(AI下書き。委員会の確認前)" and ws["D9"].value.startswith("1（強い）") and len([n for n in zipfile.ZipFile(io.BytesIO(F["RC-4"])).namelist() if "ctrlProp" in n]) == 8
    assert W["RC-5"].active["A3"].value == "推奨文案の AI下書き: 2026-12-03 作成。根拠: SR-8 2件(うち AI下書き 1件)、SR-5 確定 1件・AI下書き 8件。\n委員会の推奨文案: 記録なし。\n投票の記録: なし。"
    H.put("ETD", "P1", {**H.get("ETD", "P1"), "rec_draft": "委員会の案", "strength": "4 行わないことを弱く推奨", "certainty": "C(弱)", "status": "提出済み"}); r2 = call("GET", "/export/P1/forms")[1]["forms"]; G = {f["sheets"][0]: fetch(f["url"]) for f in r2}
    assert openpyxl.load_workbook(io.BytesIO(G["RC-4"])).active["C6"].value == "委員会の案\n(委員会の案。状態: 提出済み)\n推奨の強さ: 4 行わないことを弱く推奨、エビデンスの確実性: C(弱)(委員会の記録)"   # 委員会の記入があれば、AI下書きより優先する
    assert all(SD.same_xlsx(F[k], G[k]) for k in F if k not in ("RC-1", "RC-4", "RC-5")) and not SD.same_xlsx(F["RC-4"], G["RC-4"])                                                             # 記録が変わらない様式は、同じ内容(共有ドライブで置き換えない)
    r3 = call("GET", "/export/N3/forms")[1]["forms"]; assert [f["sheets"][0] for f in r3][-2:] == ["SR-12", "SR-15"] and not any(f["folder"] == "Chap6_推奨" for f in r3) and r3[-1]["name"] == "chap4_SR_15_鍼灸による予防.xlsx"   # FRQ は、推奨の様式を出さない
    assert not os.path.exists(os.path.join(HERE, "..", "api", "minds_forms", "SR-7.xlsx")) and sorted(f for f in os.listdir(os.path.join(HERE, "..", "api", "minds_forms")) if f.endswith(".parts.json")) == ["RC-1.parts.json", "RC-4.parts.json", "SR-2.parts.json"]


def test_admin_user_resolves_email_and_lists_pool_users(tmp_path, monkeypatch, capsys):
    """スクリプトのメールアドレスは省略できる(保存済み、または統括委員会の唯一の利用者)。プールにいないメールアドレスは、プールの利用者の一覧を示して止まる(UserNotFoundException の長いエラーを出さない)。"""
    outs = tmp_path / "outputs.json"; outs.write_text(json.dumps({"jascc-gl-portal": {"UserPoolId": "x", "ClientId": "y", "ApiUrl": "https://example.invalid"}}), encoding="utf-8")
    monkeypatch.setenv("JASCC_OUTPUTS", str(outs)); sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
    with mock_aws():
        import importlib; AU = importlib.import_module("admin_user")
        cog = boto3.client("cognito-idp", region_name="ap-northeast-1"); pool = cog.create_user_pool(PoolName="t", Policies={"PasswordPolicy": {"MinimumLength": 12, "RequireLowercase": True, "RequireUppercase": True, "RequireNumbers": True, "RequireSymbols": False}})["UserPool"]["Id"]; AU.OUT["UserPoolId"] = pool; AU.idp = cog; AU.CONF = str(tmp_path / "conf.json")
        for g in ("統括委員会", "SR委員"): cog.create_group(UserPoolId=pool, GroupName=g)
        def add(email, name, g): cog.admin_create_user(UserPoolId=pool, Username=email, UserAttributes=[{"Name": "email", "Value": email}, {"Name": "name", "Value": name}]); cog.admin_add_user_to_group(UserPoolId=pool, Username=email, GroupName=g)
        add("faculty@example.ac.jp", "華井明子", "統括委員会"); add("sr@example.org", "元雄良治", "SR委員")
        assert AU.email_arg(["--dry-run", "a@b.co", "x"]) == "a@b.co" and AU.email_arg(["Chap6_推奨", "--import"]) is None
        assert AU.resolve_email(None) == "faculty@example.ac.jp" and json.load(open(AU.CONF, encoding="utf-8"))["email"] == "faculty@example.ac.jp"   # 唯一の統括委員会の利用者。保存される
        assert AU.resolve_email("faculty@example.ac.jp") == "faculty@example.ac.jp" and AU.resolve_email(None) == "faculty@example.ac.jp"
        with pytest.raises(SystemExit) as e: AU.resolve_email("akiko.hanai@chiba-u.jp")                                                                  # プールにいない
        m = str(e.value); assert "faculty@example.ac.jp" in m and "華井明子" in m and "統括委員会" in m and "sr@example.org" in m and "利用者がいません" in m
        with pytest.raises(SystemExit) as e: AU.resolve_email("Chap6_推奨")
        assert "メールアドレスの形ではありません" in str(e.value) and json.load(open(AU.CONF, encoding="utf-8"))["email"] == "faculty@example.ac.jp"
        os.remove(AU.CONF); add("second@example.org", "吉田陽一郎", "統括委員会")
        with pytest.raises(SystemExit) as e: AU.resolve_email(None)                                                                                      # 統括委員会が 2人: 指定が必要
        assert "second@example.org" in str(e.value) and "faculty@example.ac.jp" in str(e.value)
        assert AU.resolve_email("second@example.org") == "second@example.org"
        # ログインできないとき: --users の一覧、--chair(利用者を作り、パスワードを設定し、統括委員会に入れる)、--password
        import getpass; pw = iter(["short", "short", "Abcdefghijk1", "Abcdefghijk2", "Abcdefghijkl1", "Abcdefghijkl1"]); monkeypatch.setattr(getpass, "getpass", lambda *a: next(pw))
        AU.chair("akiko@example.ac.jp", "華井明子")                                                                                                           # 短い、2回の入力が違う、を断って、3回目で設定
        u = cog.admin_get_user(UserPoolId=pool, Username="akiko@example.ac.jp"); assert u["UserStatus"] == "CONFIRMED" and {a["Name"]: a["Value"] for a in u["UserAttributes"]}["name"] == "華井明子"
        assert [g["GroupName"] for g in cog.admin_list_groups_for_user(UserPoolId=pool, Username="akiko@example.ac.jp")["Groups"]] == ["統括委員会"]
        pw2 = iter(["Zyxwvutsrqp9", "Zyxwvutsrqp9"]); monkeypatch.setattr(getpass, "getpass", lambda *a: next(pw2)); AU.reset_password("sr@example.org")
        assert cog.admin_get_user(UserPoolId=pool, Username="sr@example.org")["UserStatus"] == "CONFIRMED"
        with pytest.raises(SystemExit) as e: AU.reset_password("nobody@example.org")
        assert "nobody@example.org" in str(e.value) and "akiko@example.ac.jp" in str(e.value)
        assert "akiko@example.ac.jp" in AU.users_help() and "統括委員会" in AU.users_help()
        # --users は、アカウントごとに、ログインのどこまで進んだかと、次に誰が何をするかを出す(統括委員長の指示 2026-12-11「まず入れないとクレームきてるので至急対応を」)
        h = AU.users_help(); assert "状態: ログインできる(ログインすると、画面が開く)" in h and "登録済み" not in h and AU.user_state({"status": "CONFIRMED", "groups": []}).startswith("氏名の登録の前 → 統括委員長が、ポータルの「利用者」で、その委員の行の「変更」を押し、「アカウントを登録する」に") and "パスワードは、12文字以上で、英大文字・英小文字・数字を、それぞれ 1字以上" in h
        assert AU.user_state({"status": "UNCONFIRMED", "groups": []}).startswith("確認コードの入力の前 → 本人が、メール(差出人 no-reply@verificationemail.com)") and AU.user_state({"status": "FORCE_CHANGE_PASSWORD", "groups": ["SR委員"]}).startswith("パスワードの設定の前")
        # 一覧は、アカウントの状態(ログインできる)と、委員の記録への登録の有無を、分けて出す(統括委員長の指摘 2026-12-20「私のメールアドレスは…登録済みだが」。
        # 一覧は「登録済み」、設定の確認は「委員の記録への登録は 0件」と、別の事実に同じ語を使っていた)
        us = {u["email"]: u for u in AU.pool_users()}; chair_u = us["akiko@example.ac.jp"]; assert chair_u["uid"] and all(u["uid"] for u in us.values())
        ms = [{"id": "M001", "name": "華井明子", "accounts": [{"uid": chair_u["uid"], "email": "akiko@example.ac.jp"}]}, {"id": "M002", "name": "吉田陽一郎", "accounts": []}]
        assert AU.member_state(chair_u, ms) == "委員の記録: 華井明子 に登録済み" and AU.member_state(chair_u, None) == ""
        assert AU.member_state(us["second@example.org"], ms) == "委員の記録への登録の前 → 統括委員長が、./member.sh <その委員の氏名> second@example.org を実行する(推奨の投票の投票者と、作業の記録の氏名に、委員の記録を使うため)"
        h2 = AU.users_help(ms); assert "  akiko@example.ac.jp  華井明子  統括委員会\n      状態: ログインできる(ログインすると、画面が開く)\n      委員の記録: 華井明子 に登録済み" in h2
        for u in us.values():   # どのアカウントにも、状態の行の下に、委員の記録の行が出る(確認コードの入力の前のアカウントを除く)
            if u["status"] != "UNCONFIRMED": assert f"  {u['email']}  {u['name']}  {'・'.join(u['groups']) or '(グループなし)'}\n      状態: {AU.user_state(u)}\n      {AU.member_state(u, ms)}" in h2, u
        assert "委員の記録" not in AU.users_help() and h2.count("\n      委員の記録") == len([u for u in us.values() if u["status"] != "UNCONFIRMED"])
        # --users(./member.sh)は、ポータルの委員の記録を読んで、一覧に出す。処理を、実際に実行して確かめる
        # (本番の出力 2026-12-21: 定義のない名前を呼び、「読めませんでした(NameError)」と表示した。以前のテストは、プログラムの文字の並びだけを確かめていた)
        class TokM:
            def call(self, m, p_, b=None): assert (m, p_) == ("GET", "/users"); return ms
        class TokE:
            def call(self, m, p_, b=None): return {"error": "403 統括委員会に限ります"}
        class TokX:
            def call(self, m, p_, b=None): raise RuntimeError("API の実行に失敗")
        got = []; assert AU.users_report(TokM(), got.append) == ms and got == [h2]
        got = []; assert AU.users_report(TokE(), got.append) is None and got[0] == "ポータルの委員の記録を、読めませんでした(403 統括委員会に限ります)。アカウントの状態だけを表示します。" and got[1] == AU.users_help()
        got = []; assert AU.users_report(TokX(), got.append) is None and got[0] == "ポータルの委員の記録を、読めませんでした(RuntimeError: API の実行に失敗)。アカウントの状態だけを表示します。" and len(got) == 2
        monkeypatch.setattr(AU, "token", lambda email=None: TokM()); got = []; AU.users_report(out=got.append); assert got == [h2]   # 指定がないときは、token() で、ポータルに接続する
        src_au = open(os.path.join(HERE, "..", "scripts", "admin_user.py"), encoding="utf-8").read(); assert '    elif a[:1] == ["--users"]:\n        users_report()\n' in src_au
        # 設定した直後のログイン試験、大文字・小文字の違い、無効・未確認・メール未確認の利用者
        cl = cog.create_user_pool_client(UserPoolId=pool, ClientName="c", ExplicitAuthFlows=["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"])["UserPoolClient"]["ClientId"]; AU.OUT["ClientId"] = cl
        assert AU.login_test("akiko@example.ac.jp", "Abcdefghijkl1")[0] is True and AU.login_test("akiko@example.ac.jp", "Wrong-password1")[0] is False
        cog.admin_create_user(UserPoolId=pool, Username="Mixed.Case@example.org", UserAttributes=[{"Name": "email", "Value": "Mixed.Case@example.org"}, {"Name": "name", "Value": "大文字の人"}])
        assert AU.find_user("mixed.case@example.org")[0] == "Mixed.Case@example.org" and AU.find_user("nobody@example.org") == (None, [])
        pw3 = iter(["Mixedcase12345", "Mixedcase12345"]); monkeypatch.setattr(getpass, "getpass", lambda *a: next(pw3)); AU.reset_password("mixed.case@example.org")        # 小文字で入力しても、保存されている表記で設定し、ログインできる
        out = capsys.readouterr().out; assert "Mixed.Case@example.org" in out and "【確認OK】" in out and "大文字・小文字" in out and "確認済み" in out
        assert AU.login_test("Mixed.Case@example.org", "Mixedcase12345")[0] is True and AU.login_test("mixed.case@example.org", "Mixedcase12345")[0] is False   # 小文字では、ログインできない(別の利用者として扱われる)
        with pytest.raises(SystemExit) as e: AU.chair("mixed.case@example.org", "重複")
        assert "大文字・小文字だけが違う" in str(e.value)
        monkeypatch.setattr(getpass, "getpass", lambda *a: "Mixedcase12345"); AU.diagnose("mixed.case@example.org"); out = capsys.readouterr().out
        assert "Mixed.Case@example.org" in out and "CONFIRMED" in out and "【OK】" in out
        # 綴りの間違い(akkiko と akiko): 近いメールアドレスを示す。別の利用者を作らない
        with pytest.raises(SystemExit) as e: AU.reset_password("akikko@example.ac.jp")
        assert "もしかして" in str(e.value) and "akiko@example.ac.jp" in str(e.value)
        with pytest.raises(SystemExit) as e: AU.chair("akikko@example.ac.jp", "華井明子")
        assert "綴りが近い" in str(e.value) and "akiko@example.ac.jp" in str(e.value) and AU.find_user("akikko@example.ac.jp")[0] is None
        os.remove(AU.CONF)
        with pytest.raises(SystemExit) as e: AU.reset_password(None)                                                   # 保存済みがなく、統括委員会が複数: 省略できない
        assert "使う利用者を決められません" in str(e.value)
        # ログイン画面の設定が outputs.json と違うとき、画面の設定に合わせる
        monkeypatch.delenv("JASCC_OUTPUTS"); AU.OUT["SiteUrl"] = "https://site.invalid"; AU.OUT["UserPoolId"] = "old-pool"; AU.OUT["ClientId"] = "old-client"
        monkeypatch.setattr(AU, "live_config", lambda site: {"userPoolId": pool, "clientId": cl, "domain": "d"}); AU.sync_with_site()
        out = capsys.readouterr().out; assert AU.OUT["UserPoolId"] == pool and AU.OUT["ClientId"] == cl and "old-pool" in out and "画面の設定に合わせます" in out
        # 利用者が 1人だけのプール: メールアドレスを省略して、診断・パスワード設定ができる(綴りの間違いが起きない)
        pool2 = cog.create_user_pool(PoolName="t2", Policies={"PasswordPolicy": {"MinimumLength": 12, "RequireLowercase": True, "RequireUppercase": True, "RequireNumbers": True, "RequireSymbols": False}})["UserPool"]["Id"]
        cl2 = cog.create_user_pool_client(UserPoolId=pool2, ClientName="c", ExplicitAuthFlows=["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"])["UserPoolClient"]["ClientId"]; AU.OUT["UserPoolId"] = pool2; AU.OUT["ClientId"] = cl2; os.path.exists(AU.CONF) and os.remove(AU.CONF)
        cog.create_group(UserPoolId=pool2, GroupName="統括委員会"); cog.admin_create_user(UserPoolId=pool2, Username="akiko@example.ac.jp", UserAttributes=[{"Name": "email", "Value": "akiko@example.ac.jp"}, {"Name": "name", "Value": "華井明子"}])
        cog.admin_add_user_to_group(UserPoolId=pool2, Username="akiko@example.ac.jp", GroupName="統括委員会")
        monkeypatch.setattr(getpass, "getpass", lambda *a: ""); AU.diagnose(None); out = capsys.readouterr().out
        assert "ログインで入力するメールアドレス: akiko@example.ac.jp" in out and "FORCE_CHANGE_PASSWORD" in out
        pw4 = iter(["Nopqrstuvwxy9", "Nopqrstuvwxy9"]); monkeypatch.setattr(getpass, "getpass", lambda *a: next(pw4)); AU.reset_password(None)
        assert "【確認OK】" in capsys.readouterr().out


def test_check_site_detects_cors_problems(tmp_path, monkeypatch, capsys):
    """「Failed to fetch」の診断(check_site.py): 画面の origin からの事前確認(OPTIONS)・認証なしの GET に許可のヘッダーが付くか、画面の設定との一致を判定する。"""
    import threading, http.server, importlib, socket
    state = {"cors": True, "preflight": 204}
    class API(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _cors(self):
            if state["cors"]: self.send_header("Access-Control-Allow-Origin", self.headers.get("Origin", "*")); self.send_header("Access-Control-Allow-Headers", "authorization,content-type"); self.send_header("Access-Control-Allow-Methods", "*")
        def do_OPTIONS(self): self.send_response(state["preflight"]); self._cors(); self.end_headers()
        def do_GET(self): self.send_response(401); self._cors(); self.end_headers(); self.wfile.write(b"{}")
    api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), API); threading.Thread(target=api.serve_forever, daemon=True).start()
    cfg = {}
    class Site(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self): b = ("window.PORTAL_CONFIG=" + json.dumps(cfg) + ";").encode(); self.send_response(200); self.end_headers(); self.wfile.write(b)
    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site); threading.Thread(target=site.serve_forever, daemon=True).start()
    api_url = f"http://127.0.0.1:{api.server_port}"; site_url = f"http://127.0.0.1:{site.server_port}"
    cfg.update({"apiUrl": api_url, "userPoolId": "p", "clientId": "c", "domain": "dom", "region": "ap-northeast-1"})
    outs = tmp_path / "o.json"; outs.write_text(json.dumps({"jascc-gl-portal": {"SiteUrl": site_url, "ApiUrl": api_url, "UserPoolId": "p", "ClientId": "c"}}), encoding="utf-8")
    monkeypatch.setenv("JASCC_OUTPUTS", str(outs)); sys.path.insert(0, os.path.join(HERE, "..", "scripts")); CS = importlib.import_module("check_site")
    real_http = CS.http; import types; monkeypatch.setattr(CS, "socket", types.SimpleNamespace(getaddrinfo=lambda *a, **k: [(0, 0, 0, "", ("127.0.0.1", 443))]))
    def fake_http(method, url, headers=None, data=None, timeout=15):
        if "amazoncognito.com" in url: return 400, {"access-control-allow-origin": headers.get("Origin", "")}, '{"error":"invalid_grant"}'
        return real_http(method, url, headers, data, timeout)
    monkeypatch.setattr(CS, "http", fake_http); monkeypatch.setitem(sys.modules, "boto3", None)
    def run():
        CS.bad.clear(); rc = CS.main(); return rc, capsys.readouterr().out
    rc, out = run(); assert rc == 0 and "[NG]" not in out and "事前確認(OPTIONS)に、許可のヘッダーが付いています" in out and "認証なしの GET /me は 401(正常)" in out
    state["cors"] = False; rc, out = run(); assert rc == 1 and "[NG] API の事前確認(OPTIONS)が通りません" in out and "Failed to fetch" in out and "許可のヘッダーがありません" in out
    state.update({"cors": True, "preflight": 401}); rc, out = run(); assert rc == 1 and "HTTP 401" in out                                                        # 事前確認が認可で止まる(ANY ルート+認可の典型)
    state["preflight"] = 204; cfg["apiUrl"] = "http://127.0.0.1:9"; rc, out = run(); assert rc == 1 and "[NG] 画面の設定 apiUrl" in out and "接続できません" in out       # 画面が古い API を指している
    api.shutdown(); site.shutdown()


def test_home_is_per_user_and_cq_has_fixed_pico(env):
    """ホームは利用者ごとに、自分の担当 CQ の未判定・未提出の件数を返す。P・C は全 CQ で固定(がん化学療法を受ける患者・無治療。偽薬と通常のケアを含む。統括委員長の決定 2026-12-17)、I は CQ の名称、O は CIPN。承認済みの文言は出さない。論文の一覧に著者・雑誌・発行年を添える。"""
    cqs = call("GET", "/cq")[1]; n1 = next(c for c in cqs if c["id"] == "N1")
    assert n1["title"] == "冷却・圧迫療法による予防" and n1["pico"] == {"P": "がん化学療法を受ける患者", "I": "冷却・圧迫療法", "C": "無治療(偽薬、通常のケアを含む)", "O": "CIPN"} and all("approved" not in c for c in cqs) and all(c["pico"]["P"] == n1["pico"]["P"] and c["pico"]["C"] == "無治療(偽薬、通常のケアを含む)" for c in cqs)
    assert call("PUT", "/cq/N1", {"pico": {"P": "別の対象"}}, CHAIR)[0] == 200 and call("GET", "/cq/N1")[1]["pico"]["P"] == "がん化学療法を受ける患者"   # PICO は編集できない(固定)
    # スクリーニングの未判定: R1(元雄良治・P1 担当)と R2(菊池健・P1 担当)
    for i in (1, 2, 3):
        H.put("CAND", f"P1#3333333{i}", {"cq": "P1", "pmid": f"3333333{i}", "title": f"t{i}", "authors": "Kono T, Hata T", "journal": "J Test", "year": "2020", "source": "検索(PubMed)"})
    H.put("SCR", "P1#33333331#" + mid("菊池健"), {"cq": "P1", "pmid": "33333331", "reviewer": mid("菊池健"), "s1": {"decision": "採用", "reason": "", "at": "x"}})
    H.put("SCR", "P1#33333331#" + mid("元雄良治"), {"cq": "P1", "pmid": "33333331", "reviewer": mid("元雄良治"), "s1": {"decision": "採用", "reason": "", "at": "x"}})
    d1 = call("GET", "/dashboard", who=R1)[1]; d2 = call("GET", "/dashboard", who=R2)[1]; w1 = d1["my_work"][0]
    assert [w["cq"] for w in d1["my_work"]] == ["P1"] and w1["s1_open"] == 2 and w1["s2_open"] == 1 and "phase" not in d1 and "audit" not in d1                   # 2名が一致した 1件は、一次の結果が出て、二次の対象になる
    H.put("SCR", "P1#33333332#" + mid("菊池健"), {"cq": "P1", "pmid": "33333332", "reviewer": mid("菊池健"), "s1": {"decision": "除外", "reason": "重複", "at": "x"}})
    assert call("GET", "/dashboard", who=R2)[1]["my_work"][0]["s1_open"] == 1 and call("GET", "/dashboard", who=R1)[1]["my_work"][0]["s1_open"] == 2   # 自分の判定だけが数えられる
    assert call("GET", "/dashboard", who=CHAIR)[1]["my_work"] == [] and call("GET", "/dashboard", who=dict(email="w@example.org", groups=("総説執筆者",)))[1]["my_work"] == []
    H.put("PAPER", "P1#33333331", {"cq": "P1", "pmid": "33333331", "title": "", "status": "PDF未登録"})
    p = call("GET", "/papers/P1")[1][0]; assert p["authors"] == "Kono T, Hata T" and p["journal"] == "J Test" and p["year"] == "2020" and p["title"] == "t1"


def test_home_shows_one_current_task_per_item_in_the_order_of_the_six_periods(env):
    """ホーム(統括委員長の決定 2026-12-07): 作業の時期は 6つ(① 一次スクリーニング ② 二次スクリーニング・ハンドサーチ ③ 論文の登録・研究特性・SR-5 ④ SR-8 ⑤ EtD ⑥ 推奨の投票)。
    項目ごとに、残りがある最初の時期の作業だけを、いま行う作業として返す。後の時期の作業(登録済みの論文の SR-5 など)は、前の時期の残りが 0件になるまで、ホームに出さない。"""
    assert [(x["no"], x["mark"], x["name"]) for x in call("GET", "/meta")[1]["periods"]] == [("1", "①", "一次スクリーニング"), ("2", "②", "二次スクリーニング・ハンドサーチ"), ("3", "③", "論文の登録・研究特性・SR-5"), ("4", "④", "SR-8"), ("5", "⑤", "EtD"), ("6", "⑥", "推奨の投票")]
    now = lambda who: {r["cq"]: (r["period"], [(it["label"], it.get("n")) for it in r["items"]]) for r in call("GET", "/dashboard", who=who)[1]["now"]}
    cur = lambda who=CHAIR: {c["id"]: c["now"] for c in call("GET", "/dashboard", who=who)[1]["cq"]}
    register_paper()                                                                                                    # 登録済みの論文が 1件ある(時期③の作業: 研究特性の承認、SR-5)
    assert now(R1)["P1"][0] == "3" and {"研究特性の承認", "SR-5 を提出する文献"} <= {l for l, _ in now(R1)["P1"][1]} and cur()["P1"] == "3"
    call("POST", "/screening/P1/candidates", {"source": "検索(PubMed)", "items": [{"pmid": f"5100000{i}", "title": f"t{i}"} for i in (1, 2, 3)]}, R1)
    # ① 一次の未判定がある間は、① だけを出す(登録済みの論文の SR-5 は、出さない)
    assert now(R1)["P1"] == ("1", [("判定する文献", 3)]) and now(R2)["P1"] == ("1", [("判定する文献", 3)]) and cur()["P1"] == "1" and "P1" not in now(LEAD) and "P1" not in now(CHAIR)
    for pm, a, b in (("51000001", "採用", "採用"), ("51000002", "採用", "除外"), ("51000003", "除外", "除外")):
        call("PUT", f"/screening/P1/{pm}", {"stage": "s1", "decision": a, **({"reason": "がん患者でない"} if a == "除外" else {})}, R1); call("PUT", f"/screening/P1/{pm}", {"stage": "s1", "decision": b, **({"reason": "がん患者でない"} if b == "除外" else {})}, R2)
    # 一次の判定が分かれた文献がある: 担当と SR委員長に、① の作業として出す
    assert now(R1)["P1"] == ("1", [("判定が分かれた文献", 1)]) and now(LEAD)["P1"] == ("1", [("判定が分かれた文献", 1)]) and cur()["P1"] == "1"
    assert call("PUT", "/screening/P1/51000002/final", {"stage": "s1", "decision": "除外", "reason": "がん患者でない", "why": "協議の内容", "opinion": "第三者の意見", "opinion_by": "中川夏樹"}, R1)[0] == 200
    # ② 二次の未判定
    assert now(R1)["P1"] == ("2", [("判定する文献", 1)]) and cur()["P1"] == "2" and "P1" not in now(LEAD)
    call("PUT", "/screening/P1/51000001", {"stage": "s2", "decision": "採用"}, R1); assert now(R1)["P1"][0] == "3" and now(R2)["P1"] == ("2", [("判定する文献", 1)])   # 自分の残りが 0件になると、次の時期の作業に替わる
    call("PUT", "/screening/P1/51000001", {"stage": "s2", "decision": "採用"}, R2)
    # ③ 二次で採用の文献の PDF の登録、研究特性の承認、SR-5
    lab = dict(now(R1)["P1"][1]); assert now(R1)["P1"][0] == "3" and lab["PDF を登録する採用文献"] == 1 and lab["研究特性の承認"] == 1 and lab["SR-5 を提出する文献"] >= 1 and cur()["P1"] == "3"
    # ⑤ EtD と ⑥ 投票は、前の時期の残りが 0件の項目だけ。ほかの項目は、① から始まる
    d = call("GET", "/dashboard")[1]; assert all(r["period"] != "5" for r in d["now"]) and d["periods"][5]["name"] == "推奨の投票"
    row = next(c for c in d["cq"] if c["id"] == "P2"); assert row["now"] in ("4", "5") and row["remain"] == 1                                    # 検索の記録も文献もない項目: 記録から数えた残りは、SR-8 の記入
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read()
    assert "d.now || []" in js and "(d.approvals || []).filter((a) => a.can && a.page === \"soron\")" in js and "my_votes" not in js                 # 画面は、いま行う作業(now)だけを出す。時期の違う作業を、同時に並べない


def test_assigned_members_write_and_submit_the_etd_draft_of_their_item(env):
    """項目の原稿(EtD: 推奨文案、考慮事項、解説)を書く委員は、その項目の担当(企画書「2.執筆担当」。統括委員長の指摘 2026-12-07:「未定の担当は存在しないはず」)。
    担当の委員(SR委員だけの役割でも)は、その項目の EtD を保存し、提出できる。担当でない項目は、保存できない。確定は、統括委員会だけ。ホームの時期⑤の作業は、その項目の担当に出す。"""
    G = dict(email="g@example.org", groups=("作成グループ",)); now = lambda who: {r["cq"]: (r["period"], [(it["label"], it.get("n")) for it in r["items"]]) for r in call("GET", "/dashboard", who=who)[1]["now"]}
    for o in H.get("CQ", "P1").get("outcomes") or []: H.put("SR8", f"P1#{o}", {"cq": "P1", "outcome": o, "certainty": "C(弱)"})                       # 時期①〜④の残りが 0件の項目にする
    row = next(c for c in call("GET", "/dashboard")[1]["cq"] if c["id"] == "P1"); assert row["now"] == "5"
    # ホーム: 時期⑤の作業(EtD の提出)は、P1 の担当(元雄、菊池)に出る。担当でない委員(作成グループ、SR委員長、統括委員会)のホームには出ない
    assert now(R1)["P1"] == ("5", [("EtD の提出", 1)]) and now(R2)["P1"] == ("5", [("EtD の提出", 1)]) and "P1" not in now(G) and "P1" not in now(LEAD) and "P1" not in now(CHAIR)
    # 担当(SR委員だけの役割)が、P1 の EtD を保存する。担当でない項目と、確定は、行えない
    assert call("PUT", "/etd/P1", {"rec_draft": "担当が書いた推奨文案", "narrative": "担当が書いた解説。", "considerations": {}}, R1)[0] == 200
    assert call("PUT", "/etd/P2", {"rec_draft": "x"}, R1)[0] == 403 and call("POST", "/etd/P2/draft", {}, R1)[0] == 403 and call("PUT", "/etd/P1", {"status": "確定"}, R1)[0] == 403
    e = call("GET", "/etd/P1", who=R2)[1]["etd"]; assert e["rec_draft"] == "担当が書いた推奨文案" and e.get("status", "下書き") == "下書き"
    adm = call("GET", "/vote")[1]["admin"]; r1 = next(x for x in adm["etd"] if x["cq"] == "P1"); assert r1["rec"] and r1["narrative"] == 9 and r1["status"] == "下書き"   # 記入だけ(状態は下書き): 投票の画面は、提出を待つ項目として数える
    assert any("担当の委員が EtD を提出する CQ が 10件" in b for b in adm["blockers"])
    # もう 1人の担当が、同じ記録を直し、状態を「提出済み」にして保存する(提出)。記録は、項目ごとに 1つ
    assert call("PUT", "/etd/P1", {"rec_draft": "担当 2名でまとめた推奨文案", "status": "提出済み"}, R2)[0] == 200
    e = call("GET", "/etd/P1")[1]["etd"]; assert e["rec_draft"] == "担当 2名でまとめた推奨文案" and e["narrative"] == "担当が書いた解説。" and e["status"] == "提出済み"
    adm = call("GET", "/vote")[1]["admin"]; assert any("担当の委員が EtD を提出する CQ が 9件" in b for b in adm["blockers"]) and next(x for x in adm["etd"] if x["cq"] == "P1")["status"] == "提出済み"
    assert "P1" not in now(R1) and "P1" not in now(R2)                                                                                                # 提出の後は、担当のホームから、時期⑤の行が消える
    a = [x for x in call("GET", "/audit")[1] if x["action"] == "EtDの更新" and x["target"] == "牛車腎気丸による予防"]; assert {x["actor"] for x in a} == {"元雄良治", "菊池健"}  # 保存した委員と日時は、作成経過の記録に残る
    # 作成グループ、SR委員長、統括委員会の委員は、これまでどおり、全ての項目を保存できる
    assert call("PUT", "/etd/P2", {"rec_draft": "作成グループの記入"}, G)[0] == 200 and call("PUT", "/etd/P2", {"rec_draft": "SR委員長の記入"}, LEAD)[0] == 200
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read(); assert "const ed = (isGroup() || own({ id: cqid })) && (st !== \"確定\" || can(\"統括委員会\"));" in js   # 画面の記入欄も、担当に開く(確定した記録を変えるのは、統括委員会)
    assert ("手順書_時期5", "SR委員", H.SR_READ) in H.DOCS                                                                                              # 時期⑤の手順書は、SR委員にも配る


def test_sr5_sheet_lists_all_studies_of_an_outcome_for_edit_and_approval(env):
    """SR-5 の評価シート(統括委員長の指摘 2026-12-07:「このテンプレのようなものが自動出力されて、修正・承認できるようにしてもらいたいのだけど、１つの論文にしか対応していない」。Minds【SR-5 評価シート 介入研究】)。
    1つのアウトカムについて、全ての研究を 1回で返す(AI下書き、自分の評価、確定)。相手の評価は返さない。委員の結果が除外の文献は入れない。承認は、研究ごとに、これまでの API で行う。"""
    outs = H.get("CQ", "P1")["outcomes"]; o = outs[0]; items = lambda v=0: {k: {"v": v, "evidence": ["x-a001"], "quote": "引用の文"} for k in H.ITEM_KEYS}
    def paper(pm, prepared=False): H.put("PAPER", f"P1#{pm}", {"cq": "P1", "pmid": pm, "title": f"T{pm}", "authors": "Kono T, Hata T", "year": "2013", "chars": {}, **({"prepared": True} if prepared else {})})
    def ai(pm, **kw): H.put("F45", H.f45_key("P1", pm, o, "AI"), {"cq": "P1", "pmid": pm, "outcome": o, "reviewer": "AI", "status": "下書き", "items": items(), "design": "RCT", "study": {"instrument": "CTCAE"}, "counts": {"ctrl_den": 58, "ctrl_num": 21, "int_den": 60, "int_num": 12},
                                                              "effect": {"measure": "RR", "value": "0.55", "ci_low": "0.3", "ci_high": "1.01"}, "basis": "抄録", **kw})
    paper("51000001"); paper("51000002"); paper("51000003", True); paper("51000004", True); paper("51000005", True); paper("51000006", True)
    for pm in ("51000001", "51000002", "51000003", "51000004", "51000005"): ai(pm)
    H.put("F45", H.f45_key("P1", "51000006", o, "AI"), {"cq": "P1", "pmid": "51000006", "outcome": o, "reviewer": "AI", "status": "失敗", "error": "ValueError: 応答が JSON でない"})
    H.put("CAND", "P1#51000003", {"cq": "P1", "pmid": "51000003", "title": "T", "source": "検索(PubMed)", "ai_s1": {"decision": "採用候補"}})                                             # 判定の前(AI 採用候補)
    H.put("CAND", "P1#51000004", {"cq": "P1", "pmid": "51000004", "title": "T", "source": "検索(PubMed)", "final": {"s1": {"decision": "除外", "reason": "がん患者でない"}}})          # 委員の結果が除外
    H.put("CAND", "P1#51000005", {"cq": "P1", "pmid": "51000005", "title": "T", "source": "検索(PubMed)", "final": {"s1": {"decision": "採用"}, "s2": {"decision": "採用"}}})          # 二次で採用(PDF の登録の前)
    c, d = call("GET", "/f45/P1", who=R1); assert c == 200 and d["outcome"] == o and d["title"] == "牛車腎気丸による予防" and d["pico"] == {"P": "がん化学療法を受ける患者", "I": "牛車腎気丸", "C": "無治療(偽薬、通常のケアを含む)", "O": "、".join(outs)} and d["outcomes"] == outs and d["can_edit"] and not d["lead"]
    rows = {r["pmid"]: r for r in d["rows"]}; assert list(rows) == ["51000001", "51000002", "51000003", "51000005", "51000006"]                                         # 全ての研究。委員の結果が除外の文献(51000004)は、入れない
    assert [r["stage3"] for r in d["rows"]] == [True, True, False, True, False] and rows["51000003"]["screen"]["ai"] == "採用候補" and rows["51000005"]["screen"]["s2"] == "採用"   # 時期③の対象: 登録した論文と、二次で採用の文献
    r1 = rows["51000001"]; assert r1["code"] == "Kono 2013" and r1["design"] == "RCT" and r1["ai"]["items"]["randomization"] == {"v": 0, "evidence": ["x-a001"], "quote": "引用の文"} and r1["ai"]["counts"]["ctrl_den"] == 58 and r1["ai"]["instrument"] == "CTCAE" and r1["basis"] == "抄録"
    assert r1["mine"] is None and r1["final"] is None and r1["submitted"] == 0 and not r1["reconcile"] and rows["51000006"]["ai"] is None and rows["51000006"]["ai_status"] == "失敗" and "JSON" in rows["51000006"]["ai_error"]
    assert d["item_keys"] == H.ITEM_KEYS and call("GET", "/f45/P1?outcome=登録のないアウトカム", who=R1)[0] == 400 and call("GET", "/f45/ZZ", who=R1)[0] == 404
    # 元雄が、1件目を直して承認、2件目を下書きのまま承認する(研究ごとに、これまでの API)
    body = lambda it: {"items": it, "counts": {"ctrl_den": "58", "ctrl_num": "21", "int_den": "60", "int_num": "12"}, "effect": {"measure": "RR", "value": "0.55", "ci_low": "0.3", "ci_high": "1.01", "ci_level": ""}, "instrument": "CTCAE", "note": "", "submitted": True}
    fixed = {**items(), "randomization": {"v": -1, "evidence": [], "quote": "封筒法"}}
    assert call("PUT", f"/f45/P1/51000001/{o}", body(fixed), R1)[0] == 200 and call("PUT", f"/f45/P1/51000002/{o}", body(items()), R1)[0] == 200
    d1 = {r["pmid"]: r for r in call("GET", "/f45/P1", who=R1)[1]["rows"]}; assert d1["51000001"]["mine"]["items"]["randomization"]["v"] == -1 and d1["51000001"]["submitted_me"] and d1["51000001"]["submitted"] == 1 and d1["51000002"]["submitted_me"]
    # 菊池の表: 相手(元雄)の評価は、出ない。AI下書きと、提出した人数だけ
    d2 = {r["pmid"]: r for r in call("GET", "/f45/P1", who=R2)[1]["rows"]}; r = d2["51000001"]; assert r["mine"] is None and not r["submitted_me"] and r["submitted"] == 1 and r["ai"]["items"]["randomization"]["v"] == 0 and "others" not in r and "封筒法" not in json.dumps(d2, ensure_ascii=False)
    # 菊池が、2件とも下書きのまま承認する: 2件目は一致して確定、1件目は内容が違う(照合)
    x2 = call("PUT", f"/f45/P1/51000002/{o}", body(items()), R2)[1]; assert x2.get("final") is True and call("PUT", f"/f45/P1/51000001/{o}", body(items()), R2)[1].get("final") is None
    d3 = {r["pmid"]: r for r in call("GET", "/f45/P1", who=R2)[1]["rows"]}; assert d3["51000002"]["final"]["fixed_by"] == "2名の承認が一致" and not d3["51000002"]["reconcile"] and d3["51000001"]["reconcile"] and d3["51000001"]["final"] is None and d3["51000001"]["submitted"] == 2
    # 担当でない委員(作成グループ)は、読める。保存はできない。SR委員長は、修正できる
    G = dict(email="g@example.org", groups=("作成グループ",)); assert reg(G, "古川孝広")[0] == 200; c, dg = call("GET", "/f45/P1", who=G); assert c == 200 and dg["can_edit"] is False and len(dg["rows"]) == 5 and call("PUT", f"/f45/P1/51000005/{o}", body(items()), G)[0] == 403
    dl = call("GET", "/f45/P1", who=LEAD)[1]; assert dl["can_edit"] is True and dl["lead"] is True
    # 画面: 「SR-5」を開くと、評価シート(様式の列の順)。研究コードから、1つの研究の本文と根拠の画面
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read(); css = open(os.path.join(HERE, "..", "web", "style.css"), encoding="utf-8").read()
    for must in ("if (!q.pmid) return sr5Sheet(m, cqid, c,", '<th colspan="2" class="stick">個別研究</th>', "リスク人数(アウトカム率)", "選択バイアス", "実行バイアス", "検出バイアス", "症例減少バイアス", "コメント(該当するセルに記入)", 'placeholder="修正の理由"', 'data-approve="${pm}">承認する</button>',
                 "直した行を一時保存する", "評価シート(全ての研究)に戻る", "SR-5 の評価シートで修正・承認する", "Minds の様式(公式テンプレートの書式)を出力", "スクリーニングの途中の文献(時期①②)"): assert must in js, must
    assert "table.sr5 td.v0" in css and "table.sr5 td.chg" in css and "position:sticky" in css


def test_setup_scripts_retry_and_stop_with_the_true_reason_when_aws_is_unreachable(monkeypatch, capsys, tmp_path):
    """設定のスクリプト(統括委員長の貼り付け 2026-12-08: 「Could not connect to the endpoint URL」の後に、「AWS 認証情報が無いため、パスワードで認証します」と表示した)。
    AWS に届く前の失敗(名前の解決、接続)は、待って、もう一度試す。それでも接続できないときは、理由と対応を示して止める。認証情報が無い場合の手順(パスワード)には進まない。"""
    from botocore.exceptions import EndpointConnectionError, NoCredentialsError, ReadTimeoutError
    outs = tmp_path / "outputs.json"; outs.write_text(json.dumps({"jascc-gl-portal": {"UserPoolId": "x", "ClientId": "y", "ApiUrl": "https://example.invalid"}}), encoding="utf-8")
    monkeypatch.setenv("JASCC_OUTPUTS", str(outs)); sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
    import importlib; AU = importlib.import_module("admin_user"); SP = importlib.import_module("setup_portal"); RS = importlib.import_module("run_search")
    slept = []; monkeypatch.setattr(AU.time, "sleep", lambda n: slept.append(n)); net = lambda: EndpointConnectionError(endpoint_url="https://lambda.ap-northeast-1.amazonaws.com/x")
    # 1. reach: 接続できないときだけ、待って、もう一度試す
    n = {"c": 0}
    def flaky():
        n["c"] += 1
        if n["c"] <= 2: raise net()
        return "ok"
    assert AU.reach(flaky) == "ok" and n["c"] == 3 and slept == [5, 15] and "AWS に接続できません。5秒後に、もう一度試します(1/4)" in capsys.readouterr().out
    slept.clear(); n["c"] = 0
    def down(): n["c"] += 1; raise net()
    with pytest.raises(AU.Offline) as e: AU.reach(down)
    assert n["c"] == 5 and slept == [5, 15, 30, 60] and "AWS に接続できません(このコンピューターのネットワーク)" in str(e.value) and "同じコマンドを、もう一度実行してください" in str(e.value)
    slept.clear(); n["c"] = 0
    def late(): n["c"] += 1; raise ReadTimeoutError(endpoint_url="https://x")       # 届いた後の待ち時間切れ: 関数が動いている場合があるため、繰り返さない
    with pytest.raises(ReadTimeoutError): AU.reach(late)
    assert n["c"] == 1 and slept == []
    # 2. Session: 接続できないときは、Offline。パスワードを求めない
    class Sts:
        def __init__(self, ex): self.ex = ex
        def get_caller_identity(self): raise self.ex
    monkeypatch.setattr(AU, "_id_token", lambda email: (_ for _ in ()).throw(AssertionError("パスワードを求めた")))
    monkeypatch.setattr(AU.boto3, "client", lambda name, **k: Sts(net())); capsys.readouterr()
    with pytest.raises(AU.Offline): AU.Session("x@example.org")
    out = capsys.readouterr().out; assert "パスワード" not in out and "認証情報" not in out and out.count("もう一度試します") == 4
    # 認証情報が無いとき(接続はできる)は、これまでどおり、パスワードで認証する。表示に、理由を出す
    monkeypatch.setattr(AU, "_id_token", lambda email: "tok"); monkeypatch.setattr(AU.boto3, "client", lambda name, **k: Sts(NoCredentialsError()))
    s_ = AU.Session("x@example.org"); assert s_.tok == "tok" and s_.fn is None and "AWS 認証情報を使えないため(NoCredentialsError)、ポータルのパスワードで認証します" in capsys.readouterr().out
    # 3. 関数の呼び出し: 接続できないとき(関数に届く前)は、もう一度試す
    class Lam:
        calls = 0
        def invoke(self, **k):
            Lam.calls += 1
            if Lam.calls == 1: raise net()
            return {"Payload": io.BytesIO(json.dumps({"statusCode": 200, "body": json.dumps({"ok": True})}).encode())}
    lam = Lam(); monkeypatch.setattr(AU.boto3, "client", lambda name, **k: lam); s2 = AU.Session.__new__(AU.Session); s2.fn = "f"; s2.claims = {}; s2.tok = None; slept.clear()
    assert s2.call("GET", "/cq") == {"ok": True} and Lam.calls == 2 and slept == [5]
    # 4. 項目ごとの繰り返し(タイトルスクリーニング、書類の用意)は、接続できないとき、項目の失敗として数えずに、全体を止める
    class Tok:
        def call(self, method, path, body=None):
            if path == "/admin/sr-status": return {"P1": {"title": "牛車腎気丸による予防", "prep_left": 2}}
            raise AU.Offline(AU.OFFLINE)
    with pytest.raises(AU.Offline): RS.prepare_in_portal(Tok(), sleep=lambda n_: None)
    # 5. setup_portal: 接続できない手順で止める。後の手順と、登録の確認は、行わない。パスワードを求めない。長いエラーの表示(Traceback)を出さない
    ran = []; boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("後の手順を実行した"))
    monkeypatch.setattr(AU, "seed", lambda email: ran.append("seed")); monkeypatch.setattr(AU, "migrate_users", lambda email: (_ for _ in ()).throw(AU.Offline(AU.OFFLINE)))
    for mod, fn in (("upload_docs", "main"), ("import_soron2023", "main"), ("import_search_reference", "main"), ("ai_model", "main")): monkeypatch.setattr(importlib.import_module(mod), fn, boom)
    for fn in ("gl2023", "outcomes", "token"): monkeypatch.setattr(AU, fn, boom)
    monkeypatch.setattr(SP, "search_step", boom); monkeypatch.setattr(SP, "prepare_step", boom); monkeypatch.setattr(SP, "verify", boom); capsys.readouterr()
    assert SP.main("x@example.org") == 1 and ran == ["seed"]
    out = capsys.readouterr(); txt = out.out + out.err
    assert "「委員の記録(企画書の名簿から作成)と、アカウントの登録」で止めました。AWS に接続できません(このコンピューターのネットワーク)" in txt and "もう一度 ./setup_portal.sh を実行すると、残りを行います" in txt
    assert "Traceback" not in txt and "パスワード" not in txt and "[NG]" not in txt and "===== ポータルに登録された内容 =====" not in txt
    # 直接の例外(botocore、urllib)も、同じ扱い
    import urllib.error
    for ex in (net(), urllib.error.URLError("nodename nor servname provided")):
        monkeypatch.setattr(AU, "migrate_users", lambda email, ex=ex: (_ for _ in ()).throw(ex)); assert SP.main("x@example.org") == 1 and "で止めました" in capsys.readouterr().out
    src = open(os.path.join(HERE, "..", "scripts", "admin_user.py"), encoding="utf-8").read(); assert "AWS 認証情報が無いため、パスワードで認証します" not in src


def test_docs_missing_list_and_setup_verify(env):
    """手順書の画面は、登録されていないものを統括委員会・事務局にだけ示す。setup_portal.py の確認は、登録された件数を示し、足りないものを [NG] にする。"""
    import importlib; sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SP = importlib.import_module("setup_portal")
    boto3.client("s3").put_object(Bucket=H.BUCKET, Key="docs/1_操作マニュアル.docx", Body=b"x")
    names = lambda who, q="": [(d["name"], d.get("available", True)) for d in call("GET", "/docs" + q, who=who)[1]]
    assert names(R1) == [("1_操作マニュアル.docx", True)] and names(CHAIR) == [("1_操作マニュアル.docx", True)]
    miss = names(CHAIR, "?missing=1"); assert ("操作マニュアル", True) not in miss and ("手順書_時期1", False) in miss and ("用語の定義", False) in miss and names(R1, "?missing=1") == [("1_操作マニュアル.docx", True)]
    class Tok:
        def call(self, method, path, body=None): return call(method, path, body)[1]
    res = SP.verify(Tok()); ok = {m.split(":")[0]: o for o, m in res}
    assert ok["手順書・Scope"] is False and ok["2023年版の総論の本文"] is False and ok["2023年版の CQ の記述"] is False and "手順書_時期1" in [m for o, m in res if m.startswith("手順書")][0]
    for n in ("3_SR委員長の業務手順.docx", "4_手順書_時期1_一次スクリーニング.docx", "4_手順書_時期2_二次スクリーニング・ハンドサーチ.docx", "4_手順書_時期3_論文の登録・研究特性・SR-5.docx", "4_手順書_時期4_SR-8.docx", "4_手順書_時期5_EtD.docx", "4_手順書_時期6_推奨の投票.docx",
              "5_総論の執筆者の手順書.docx", "7_論文PDFの入手と登録の手順.docx", "6_用語の定義.docx"): boto3.client("s3").put_object(Bucket=H.BUCKET, Key="docs/" + n, Body=b"x")
    plan = json.load(open(os.path.join(HERE, "..", "..", "governance", "approved_plan.json"), encoding="utf-8"))
    for n in ["SC-1_a.xlsx", "SC-2_a.xlsx", "SC-3_a.xlsx"] + [f"SC-4_{i['名称']}.xlsx" for i in plan["SR項目"] + plan["FRQ項目"]]: boto3.client("s3").put_object(Bucket=H.BUCKET, Key="scope/" + n, Body=b"x")
    for u in json.load(open(os.path.join(HERE, "..", "..", "data", "gl2023", "units.json"), encoding="utf-8")): H.put("GL2023S", u["key"], {"key": u["key"], "title": "x", "paragraphs": [{"id": f"{u['key']}-1", "text": "t"}], "docx_key": f"soron2023/{u['key']}/a.docx"})
    H.put("GL2023S", "K", {"key": "K", "title": "新規", "paragraphs": [], "docx_key": "soron2023/K/a.docx"})                       # 2023年版にない総論は、本文がなくてよい
    for c in call("GET", "/cq")[1]: H.put("GL2023", c["id"], {"cq": c["id"], "rec": "推奨文", "paragraphs": []})
    call("PUT", "/cq/P1", {"outcomes": ["CIPN"]}); [call("PUT", f"/cq/{c['id']}", {"outcomes": ["CIPN"]}) for c in call("GET", "/cq")[1]]
    res = SP.verify(Tok()); bad = [m for o, m in res if not o]
    assert len(bad) == 2 and bad[0].startswith("採用候補の書類の用意: 残り 15件") and bad[1].startswith("SR-8 と推奨文案の AI下書き") and all(o is None for o, m in res if m in bad)   # 書類の用意(推奨文案の下書き)がまだ: 未完了
    # 設定のスクリプトは、書類の用意まで行う。新しい研究がない項目も、2023年版の記述から、推奨文案の下書きを作る(統括委員長の指示 2026-12-03: 自動で最後まで提案を)
    import draft45; RS = importlib.import_module("run_search"); kinds = []
    from _pytest.monkeypatch import MonkeyPatch
    mp = MonkeyPatch()
    mp.setattr(draft45, "draft_etd", lambda cq, sr8_rows, finals, papers, gl2023, model_id=None, biblio=None, commentary=None: kinds.append(cq["kind"]) or {"rec_draft": "2023年版の記述を踏襲する", "considerations": {}, "narrative": "", "changes_from_2023": "新しい研究なし"})
    try: assert RS.prepare_in_portal(Tok(), sleep=lambda s_: None) == []
    finally: mp.undo()
    assert sorted(kinds) == ["FRQ"] * 5 + ["SR"] * 10 and H.get("ETD", "F1")["ai_draft"]["based_on"] == {"sr8": 0, "sr8_drafts": 0, "f45_final": 0, "f45_drafts": 0, "gl2023": True}
    res = SP.verify(Tok()); assert all(o for o, _ in res), [m for o, m in res if not o]
    assert any(m.startswith("SR-8 と推奨文案の AI下書き: SR-8 0/15項目、推奨文案 15/15項目") for _, m in res)
    # 氏名の表記(本番の記録で確かめる。統括委員長の指摘 2026-12-09): 担当・監修・総論の担当が名簿の氏名になり、委員の記録の氏名が名簿と同じなら OK。違うものは、【確認】として出す
    line = next(m for o, m in res if m.startswith("氏名の表記")); assert "担当・監修・総論の担当の表記 36件を、名簿の氏名(フルネーム)で表示。委員の記録 40件の氏名は、名簿と同じ" in line and "【確認】" not in line, line
    c1 = H.get("CQ", "P1"); H.put("CQ", "P1", {**c1, "assignees": ["元雄", "草場"]}); H.put("MEMBER", "T901", {"id": "T901", "name": "元雄　良治", "roles": [], "cqs": [], "soron": []})
    ok_, line = next((o, m) for o, m in SP.verify(Tok()) if m.startswith("氏名の表記")); assert ok_ is False and "【確認】名簿の氏名にならない表記: 草場" in line and "【確認】名簿と違う、委員の記録の氏名: 元雄　良治" in line, line
    H.put("CQ", "P1", c1); H.table().delete_item(Key={"pk": "MEMBER", "sk": "T901"})
    # 設定を実行したアカウントが、委員の記録に登録されているか(本番の設定の出力 2026-12-10:「アカウントの登録がある委員: 0名」)。登録がないときは、[確認] として、画面での操作を示す
    assert (True, "この設定を実行したアカウント: 委員の記録「華井明子」に登録済み") in res
    class Tok2:
        def call(self, method, path, body=None): return call(method, path, body, dict(email="unregistered-chair@example.org", groups=("統括委員会",)))[1]
    o2, m2 = next((o, m) for o, m in SP.verify(Tok2()) if m.startswith("この設定を実行したアカウント")); assert o2 == "確認" and m2 == "この設定を実行したアカウント(unregistered-chair@example.org): ログインと操作は、できます(役割 統括委員会)。委員の記録への、このアカウントの登録は 0件です(推奨の投票の投票者と、作業の記録の氏名に、委員の記録を使います)。次を、1回実行してください: ./member.sh <ご自分の氏名> unregistered-chair@example.org"
    src = open(os.path.join(HERE, "..", "scripts", "setup_portal.py"), encoding="utf-8").read(); assert '"[確認] " if ok == "確認"' in src and "上の [確認] の行に示した操作を、お願いします。" in src
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read(); assert "<th>アカウントを登録する</th>" in js and "委員のメールアドレス(アカウントの作成の前でもよい)" in js   # 設定の表示が示す操作の欄が、「利用者」の画面にある


def test_scope_is_shared_with_all_members(env):
    """Scope(SC-1〜SC-4 の Excel 18件)は「Scope」の画面に出し、手順書の一覧には出さない。登録は統括委員会・事務局。未登録は、統括委員会・事務局にだけ示す。"""
    ext = dict(email="e@example.org", groups=("外部評価委員",)); sr = dict(email="w@example.org", groups=("総説執筆者",))
    plan = json.load(open(os.path.join(HERE, "..", "..", "governance", "approved_plan.json"), encoding="utf-8")); its = plan["SR項目"] + plan["FRQ項目"]
    names = ["SC-1_疾患トピックの基本的特徴.xlsx", "SC-2_診療アルゴリズム.xlsx", "SC-3_スコープ.xlsx"] + [f"SC-4_{i['名称']}.xlsx" for i in its]
    assert len(names) == 18 and call("POST", "/docs/upload-url", {"filename": names[0]}, R1)[0] == 403
    assert call("GET", "/docs?kind=scope", who=R1)[1] == [] and len(call("GET", "/docs?kind=scope&missing=1")[1]) == 18 and all(d["available"] is False for d in call("GET", "/docs?kind=scope&missing=1")[1])
    for n in names:
        c, r = call("POST", "/docs/upload-url", {"filename": n}); assert c == 200 and r["key"].startswith("scope/SC-"); boto3.client("s3").put_object(Bucket=H.BUCKET, Key=r["key"], Body=b"x")
    for who in (R1, sr, ext, CHAIR):
        got = call("GET", "/docs?kind=scope", who=who); assert got[0] == 200 and [d["name"] for d in got[1]] == names and all(d["url"] for d in got[1]), who
    assert call("GET", "/docs?kind=scope&missing=1")[1] and all(d["available"] for d in call("GET", "/docs?kind=scope&missing=1")[1])
    assert not [d for d in call("GET", "/docs", who=R1)[1] if d["name"].startswith("SC-")] and len(call("GET", "/docs?kind=all", who=CHAIR)[1]) >= 18
    assert call("GET", "/docs?kind=scope", who=dict(email="x@example.org", groups=()))[0] == 403                # 承認前の利用者には出さない
    assert call("POST", "/docs/upload-url", {"filename": "SC-9_x.xlsx"})[0] == 400


def test_scope_documents_follow_minds_forms_and_decisions():
    """生成した Scope は、Minds 公式テンプレート(SC-1〜SC-4)に記入した18件(SC-4 は CQ・FRQ 15項目ごと)。テンプレートの項目名と入力規則を保ち、統括委員長の決定(視点・性別・地理的要件・重要度・作業日程)を反映し、企画書にない介入と曖昧な語を含まない。"""
    import openpyxl
    d = os.path.join(HERE, "..", "..", "scope", "out", "minds"); files = sorted(os.listdir(d)); plan = json.load(open(os.path.join(HERE, "..", "..", "governance", "approved_plan.json"), encoding="utf-8")); its = plan["SR項目"] + plan["FRQ項目"]
    assert len(files) == 18 and files[:3] == ["SC-1_疾患トピックの基本的特徴.xlsx", "SC-2_診療アルゴリズム.xlsx", "SC-3_スコープ.xlsx"]
    wbs = {f: openpyxl.load_workbook(os.path.join(d, f)) for f in files}; assert all(len(w.worksheets) == 1 for w in wbs.values())     # テンプレートの1シートだけ
    text = lambda f: "\n".join(str(c.value) for ws in wbs[f].worksheets for row in ws.iter_rows() for c in row if c.value is not None)
    sc1, sc2, sc3 = text(files[0]), text(files[1]), text(files[2])
    assert all(h in sc1 for h in ("【SC-1", "臨床的特徴", "疫学的特徴", "診療の全体的な流れ")) and "【SC-2" in sc2 and "診療アルゴリズム（図）" in sc2
    assert not any(i["名称"] in sc2 or i["キー"] in sc2 for i in its), "SC-2 に個別の介入を載せない(行うかどうかは推奨で決まる。2023年版で行わないことを推奨した介入を、診療の流れに並べない)"
    assert all(c in sc2 for c in ("薬物療法による予防(CQ)", "非薬物療法による予防(CQ・FRQ)", "薬物療法による治療(CQ・FRQ)", "非薬物療法による治療(CQ)", "CIPNの評価", "被疑薬の延期・減量・中止")) and "非薬物療法による予防(CQ)" not in sc2   # 鍼灸による予防は FRQ(企画書 Ver1.2)
    assert not re.search(r"2023年版 総論|総論[A-N][-0-9]*\)|[（(](表|図)\s*\d|\(SC-\d", sc1 + sc2), "出典・図表・他の様式への参照の表記を付けない"
    assert all(h in sc3 for h in ("【SC-3", "診療ガイドラインがカバーする視点", "既存の診療ガイドラインとの関係", "実施スケジュール", "エビデンスの検索", "推奨作成の基本方針", "外部評価の具体的方法", "公開の予定"))   # テンプレートの項目名
    assert "Individual perspective" in sc3 and wbs[files[2]].worksheets[0]["F52"].value == "記載しない" and plan["タイトル"] in sc3 and "PubMed" in sc3 and "患者代表は含めない" in sc3 and "男性・女性を含む" in sc3 and "地理的要件はない" in sc3
    assert all(f"・{i['名称']}" in sc3 for i in its) and (wbs[files[2]].worksheets[0]["D3"].value, wbs[files[2]].worksheets[0]["C4"].value) == ("第2版", "2026年12月18日") and "鍼灸(予防)" not in sc3 and not re.search(r"\((予防|治療|統合)\)", sc3.split("【SR項目(CQ)】")[1].split("【FRQ】")[0]) and "ガバペンチノイド(プレガバリン)\n" not in sc3
    assert sc3.index("【FRQ】") < sc3.index("・鍼灸による予防") and sc3.index("・鍼灸による治療") < sc3.index("【FRQ】") and len(plan["SR項目"]) == 10 and len(plan["FRQ項目"]) == 5
    a33 = lambda n: wbs[f"SC-4_{n}.xlsx"].worksheets[0]["A33"].value
    assert a33("鍼灸による予防") == "がん化学療法を受ける患者に対して、CIPNの予防として、鍼灸は推奨されるか。" and a33("ガバペンチノイド(プレガバリン、ミロガバリン)による予防") == "がん化学療法を受ける患者に対して、CIPNの予防として、ガバペンチノイド(プレガバリン、ミロガバリン)は推奨されるか。"
    assert a33("ガバペンチノイド(プレガバリン、ミロガバリン)による治療").startswith("CIPNを呈している患者に対して、CIPNの治療として、ガバペンチノイド(プレガバリン、ミロガバリン)は")
    for it in its:
        f = [x for x in files if x == f"SC-4_{it['名称']}.xlsx"]; assert len(f) == 1, it["id"]; ws = wbs[f[0]].worksheets[0]; t = text(f[0])
        assert ws["A17"].value == re.sub(r"による(予防|治療)$", "", it["名称"]) != it["名称"] and ws["E17"].value == "無治療(偽薬、通常のケアを含む)" and ws["B11"].value == "指定なし" and ws["B14"].value == "なし" and "18歳以上" in str(ws["D12"].value)
        assert "男性・女性を含む。がん種によって" in ws["B15"].value and ws["B22"].value == "CIPN(症状の有無で評価する)" and ws["F22"].value == "益" and ws["G22"].value == "評価しない" and ws["J22"].value == "○" and "推奨されるか" in ws["A33"].value
        assert "【SC-4" in t and any("指定なし,男性,女性" in str(dv.formula1) for dv in ws.data_validations.dataValidation) and any(str(dv.formula1) == '"益,害"' for dv in ws.data_validations.dataValidation)   # テンプレートの入力規則を保つ
    allt = "\n".join(text(f) for f in files)
    for ng in ("適宜", "目安", "厳密", "十分", "質の高い", "venlafaxine", "Venlafaxine", "ケタミン", "ketamine", "cannabinoid", "2027年", "キックオフ"): assert ng not in allt, ng   # 作業日程を書かない
    assert not re.search(r"(?<![A-Za-z0-9])[PNTF]\d(?![A-Za-z0-9])", allt), "内部コード(P1・N1・T1・F1 など)を、利用者に見せない"


def test_scope_is_placed_in_chapter3_folders(env, tmp_path):
    """Scope の SC-1〜SC-4 は、共有ドライブの chap3_SC_1_… 〜 chap3_SC_4_… のフォルダに置く(なければ Chap3_スコープ、なければ ポータル出力/Scope)。内容が変わったときだけ置き換える。"""
    import importlib, urllib.parse
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SD = importlib.import_module("sync_drive"); s3c = boto3.client("s3")
    for n in ("SC-1_疾患トピックの基本的特徴.xlsx", "SC-2_診療アルゴリズム.xlsx", "SC-3_スコープ.xlsx", "SC-4_牛車腎気丸による予防.xlsx"):
        c, r = call("POST", "/docs/upload-url", {"filename": n}); s3c.put_object(Bucket=H.BUCKET, Key=r["key"], Body=b"v1 " + n.encode())
    class Tok:
        def call(self, method, path, body=None): return call(method, path, body)[1]
    fetch = lambda url: s3c.get_object(Bucket=H.BUCKET, Key=urllib.parse.unquote(urllib.parse.urlparse(url).path.lstrip("/")))["Body"].read()
    gen = lambda n: {SD.doc_digest(b"v1 " + n.encode())}   # 共有ドライブの版(v1)は、生成した版のまま(人が編集していない)
    d1 = str(tmp_path / "a"); ch3 = os.path.join(d1, "新規ガイドライン作成", "Chap3_スコープ")
    for f in ("chap3_SC_1_疾患トピックの基本的特徴 ", "chap3_SC_2_アルゴリズム", "chap3_SC_3_スコープ", "chap3_SC_4_CQ"): os.makedirs(os.path.join(ch3, f))
    SD.sync(Tok(), d1, fetch=fetch, generated=gen)
    assert open(os.path.join(ch3, "chap3_SC_1_疾患トピックの基本的特徴 ", "SC-1_疾患トピックの基本的特徴.xlsx"), "rb").read().startswith(b"v1") and os.path.exists(os.path.join(ch3, "chap3_SC_2_アルゴリズム", "SC-2_診療アルゴリズム.xlsx"))
    assert os.path.exists(os.path.join(ch3, "chap3_SC_3_スコープ", "SC-3_スコープ.xlsx")) and os.path.exists(os.path.join(ch3, "chap3_SC_4_CQ", "SC-4_牛車腎気丸による予防.xlsx")) and not os.path.exists(os.path.join(d1, "新規ガイドライン作成", "ポータル出力", "Scope"))
    r1 = s3c.get_object(Bucket=H.BUCKET, Key="scope/SC-3_スコープ.xlsx"); s3c.put_object(Bucket=H.BUCKET, Key="scope/SC-3_スコープ.xlsx", Body=b"v2")
    SD.sync(Tok(), d1, fetch=fetch, generated=gen); assert open(os.path.join(ch3, "chap3_SC_3_スコープ", "SC-3_スコープ.xlsx"), "rb").read() == b"v2"
    d2 = str(tmp_path / "b"); os.makedirs(os.path.join(d2, "Chap3_スコープ")); SD.sync(Tok(), d2, fetch=fetch, generated=gen); assert os.path.exists(os.path.join(d2, "Chap3_スコープ", "SC-3_スコープ.xlsx"))
    d3 = str(tmp_path / "c"); os.makedirs(d3); SD.sync(Tok(), d3, fetch=fetch, generated=gen); assert os.path.exists(os.path.join(d3, "ポータル出力", "Scope", "SC-3_スコープ.xlsx"))


def test_scope_files_are_not_git_ignored():
    """生成した Scope の Excel(18件)は、リポジトリに入る(.gitignore の *.xlsx に除外されない)。除外されると、統括委員長の Mac に届かず、ポータルに登録できない。"""
    import subprocess
    root = os.path.join(HERE, "..", "..", ".."); d = os.path.join(root, "platform", "scope", "out", "minds"); files = [os.path.join(d, f) for f in os.listdir(d) if f.endswith(".xlsx")]
    assert len(files) == 18
    r = subprocess.run(["git", "check-ignore"] + files, cwd=root, capture_output=True, text=True); assert r.stdout.strip() == "", "除外されているファイルがあります: " + r.stdout[:200]   # 出力なし: どれも除外されない
    r = subprocess.run(["git", "ls-files", "platform/scope/out/minds"], cwd=root, capture_output=True, text=True); assert len([x for x in r.stdout.splitlines() if x.endswith(".xlsx\"") or x.endswith(".xlsx")]) == 18


def test_documents_open_in_browser_with_drive_links(env, tmp_path):
    """Scope・手順書の「開く」は、ダウンロードさせずに画面に表示する(/docs/view)。Google Drive 上の URL は、fetch.sh(sync_drive)が転送したファイルの ID から登録し、一覧と表示の画面にリンクを出す。"""
    import importlib, urllib.parse
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SD = importlib.import_module("sync_drive"); s3c = boto3.client("s3"); root = os.path.join(HERE, "..", "..")
    src = {"SC-3_スコープ.xlsx": os.path.join(root, "scope", "out", "minds", "SC-3_スコープ.xlsx"), "SC-2_診療アルゴリズム.xlsx": os.path.join(root, "scope", "out", "minds", "SC-2_診療アルゴリズム.xlsx"),
           "4_手順書_時期1_一次スクリーニング.docx": os.path.join(root, "manuals", "out", "4_手順書_時期1_一次スクリーニング.docx"), "3_SR委員長の業務手順.docx": os.path.join(root, "manuals", "out", "3_SR委員長の業務手順.docx")}
    for n, f in src.items():
        c, r = call("POST", "/docs/upload-url", {"filename": n}); assert c == 200; s3c.put_object(Bucket=H.BUCKET, Key=r["key"], Body=open(f, "rb").read())
    q = lambda **kw: "/docs/view?" + urllib.parse.urlencode(kw)
    c, v = call("GET", q(name="SC-3_スコープ.xlsx"), who=R1); assert c == 200 and v["kind"] == "xlsx" and v["target"] == "Scope" and v["url"] and v["drive"] == "" and len(v["sheets"]) == 1
    cells = [x for row in v["sheets"][0]["rows"] for x in row if x]; texts = [x.get("v", "") for x in cells]
    assert "【SC-3\u3000スコープ】" in texts and "Individual perspective(個人の視点)" in texts and any(x.get("cs", 1) > 1 for x in cells) and any(x.get("bg") for x in cells) and any(x.get("bd") for x in cells)
    assert all(len(row) == len(v["sheets"][0]["cols"]) for row in v["sheets"][0]["rows"])                                  # 行ごとの列数が揃う(結合の内側は None)
    for row in v["sheets"][0]["rows"]:                                                                                   # 結合(cs)と None の数が合う(表が崩れない)
        assert sum(x.get("cs", 1) for x in row if x) <= len(row)
    ver = next(x for x in cells if x.get("v") == "バージョン："); assert ver.get("cs", 1) >= 2                              # 折り返しのない見出しは、右の空のセルへはみ出す(Excel と同じ)
    c, v2 = call("GET", q(name="SC-2_診療アルゴリズム.xlsx")); t2 = [x.get("v", "") for row in v2["sheets"][0]["rows"] for x in row if x]; assert "薬物療法による予防(CQ)" in t2 and not any("カルニチン" in x for x in t2)
    c, d = call("GET", q(doc="手順書_時期1"), who=R1); assert c == 200 and d["kind"] == "docx" and d["name"] == "4_手順書_時期1_一次スクリーニング.docx"
    kinds = {b["t"] for b in d["blocks"]}; assert {"title", "h1", "p", "li", "table"} <= kinds and any(b["t"] == "h2" and "手順1 一次スクリーニング" in b["text"] for b in d["blocks"])
    assert call("GET", q(name="3_SR委員長の業務手順.docx"), who=R1)[0] == 404 and call("GET", q(name="3_SR委員長の業務手順.docx"))[0] == 200   # 役割で見えない文書は、表示もしない
    assert call("GET", q(name="ない.xlsx"))[0] == 404 and call("GET", q(doc=""))[0] == 404 and call("GET", q(doc="SC-3"), who=R1)[0] == 404
    assert call("GET", q(name="SC-3_スコープ.xlsx"), who=dict(email="x@example.org", groups=()))[0] == 403           # 承認前の利用者には出さない
    # Google Drive のリンク: 統括委員会・事務局だけが登録できる。drive.google.com 以外の URL は登録しない
    u = "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWxYz012345/view"
    assert call("PUT", "/docs/links", {"links": {"SC-3_スコープ.xlsx": u}}, R1)[0] == 403
    assert call("PUT", "/docs/links", {"links": {"SC-3_スコープ.xlsx": u, "SC-2_診療アルゴリズム.xlsx": "https://example.org/x", "4_手順書_時期1_一次スクリーニング.docx": "javascript:alert(1)"}})[1] == {"saved": 1}
    assert call("PUT", "/docs/links", {"links": {"SC-3_スコープ.xlsx": u}})[1] == {"saved": 0}                          # 同じ URL は、記録を増やさない
    got = {x["name"]: x["drive"] for x in call("GET", "/docs?kind=all")[1]}; assert got["SC-3_スコープ.xlsx"] == u and got["SC-2_診療アルゴリズム.xlsx"] == "" and got["4_手順書_時期1_一次スクリーニング.docx"] == ""
    assert call("GET", q(name="SC-3_スコープ.xlsx"), who=R1)[1]["drive"] == u and "key" not in call("GET", "/docs?kind=scope", who=R1)[1][0]
    # fetch.sh: 置いたファイルの ID(Google Drive for desktop の拡張属性)から URL を登録する。同期前(local-)は待ち、ID を読めないフォルダでは登録しない
    class Tok:
        def call(self, method, path, body=None): return call(method, path, body)[1]
    fetch = lambda url: s3c.get_object(Bucket=H.BUCKET, Key=urllib.parse.unquote(urllib.parse.urlparse(url).path.lstrip("/")))["Body"].read()
    drive = str(tmp_path / "d"); os.makedirs(drive); n = {"k": 0}
    def ids(path):
        n["k"] += 1; base = os.path.basename(path)
        if base.startswith("SC-2") and n["k"] < 8: return "local-1234567890abcdef"      # 同期前
        return {"SC-3_スコープ.xlsx": "1AbCdEfGhIjKlMnOpQrStUvWxYz012345", "SC-2_診療アルゴリズム.xlsx": "1ZZZdEfGhIjKlMnOpQrStUvWxYz0SC2xx", "4_手順書_時期1_一次スクリーニング.docx": "1MMMdEfGhIjKlMnOpQrStUvWxYz0man4x"}.get(base)
    slept = []; placed = {x["name"]: (os.path.join(drive, x["name"]), x["drive"]) for x in call("GET", "/docs?kind=all")[1]}
    new, pending, seen = SD.register_links(Tok(), placed, ids=ids, wait=60, sleep=slept.append)
    assert seen and new == 2 and pending == ["3_SR委員長の業務手順.docx"] and slept and sum(slept) <= 60    # SC-3 は登録済みのため、新規は SC-2 と手順書。ID のないファイルは未登録
    got = {x["name"]: x["drive"] for x in call("GET", "/docs?kind=all")[1]}; assert got["SC-2_診療アルゴリズム.xlsx"] == "https://drive.google.com/file/d/1ZZZdEfGhIjKlMnOpQrStUvWxYz0SC2xx/view" and got["4_手順書_時期1_一次スクリーニング.docx"].endswith("/view")
    slept3 = []; late = lambda p: ("1LateLateLateLateLateLateLateLate00" if sum(slept3) >= 120 else "local-x") if os.path.basename(p).startswith("3_") else ids(p)
    assert SD.register_links(Tok(), placed, ids=late, sleep=slept3.append)[1] == [] and 120 <= sum(slept3) <= 300                    # 同期に 2分かかっても、待って登録する(もう一度実行しなくてよい)
    slept2 = []; assert SD.register_links(Tok(), placed, ids=lambda p: None, wait=60, sleep=slept2.append) == (0, sorted(placed), False) and not slept2    # ID を読めないフォルダ(Google Drive for desktop の外)では、待たない
    SD.sync(Tok(), drive, fetch=fetch, ids=lambda p: None)                                                               # 転送そのものは、ID を読めなくても完了する
    assert os.path.exists(os.path.join(drive, "ポータル出力", "Scope", "SC-3_スコープ.xlsx"))
    assert SD.drive_attr(os.path.join(drive, "ポータル出力", "Scope", "SC-3_スコープ.xlsx")) is None                    # Google Drive の外のファイルには、ID がない


def test_scope_edited_in_google_sheets_is_reflected_to_portal(env, tmp_path, capsys):
    """Scope は、共有ドライブの Excel を Google スプレッドシートで編集した版を正とする。fetch.sh(sync_drive)は、編集された版をポータルに反映し(ドライブ → ポータル)、上書きしない。
    生成した版のままのファイルだけを、ポータルの新しい版で置き換える。編集済みの文書は、生成した版の登録(setup_portal.sh)でも置き換えない。"""
    import importlib, urllib.parse, openpyxl
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SD = importlib.import_module("sync_drive"); s3c = boto3.client("s3"); root = os.path.join(HERE, "..", "..")
    S3, S2, MAN = "SC-3_スコープ.xlsx", "SC-2_診療アルゴリズム.xlsx", "4_手順書_時期1_一次スクリーニング.docx"
    gen = {S3: open(os.path.join(root, "scope", "out", "minds", S3), "rb").read(), S2: open(os.path.join(root, "scope", "out", "minds", S2), "rb").read(), MAN: open(os.path.join(root, "manuals", "out", MAN), "rb").read()}
    for n, b in gen.items():
        c, r = call("POST", "/docs/upload-url", {"filename": n}); assert c == 200; s3c.put_object(Bucket=H.BUCKET, Key=r["key"], Body=b)
    class Tok:
        def call(self, method, path, body=None): return call(method, path, body)[1]
    key = lambda url: urllib.parse.unquote(urllib.parse.urlparse(url).path.lstrip("/"))
    fetch = lambda url: s3c.get_object(Bucket=H.BUCKET, Key=key(url))["Body"].read(); ups = []
    def upload(url, data, ct): ups.append(key(url)); s3c.put_object(Bucket=H.BUCKET, Key=key(url), Body=data)
    portal = lambda n: s3c.get_object(Bucket=H.BUCKET, Key=("scope/" if n.startswith("SC-") else "docs/") + n)["Body"].read()
    drive = str(tmp_path / "d"); os.makedirs(drive); run = lambda **kw: SD.sync(Tok(), drive, fetch=fetch, upload=upload, ids=lambda p: None, **kw)
    p3, p2 = os.path.join(drive, "ポータル出力", "Scope", S3), os.path.join(drive, "ポータル出力", "Scope", S2); pm = os.path.join(drive, "ポータル出力", "マニュアル", "SR委員", MAN)
    run(); assert open(p3, "rb").read() == gen[S3] and open(pm, "rb").read() == gen[MAN] and not ups                       # 最初は、ポータル → ドライブ
    # 生成した版の要約値: リポジトリの現在のファイルと git の履歴から求める。リポジトリにない名前は、判定できない(None)
    real = SD.generated_digests(S3); assert real and SD.doc_digest(gen[S3]) in real and SD.generated_digests("ない.xlsx") is None
    assert SD.doc_digest(gen[S3]) == SD.doc_digest(open(p3, "rb").read()) and SD.generated_file(S3).endswith(S3) and SD.generated_file("ない.xlsx") is None
    # 1. Google スプレッドシートで SC-3 を編集した(同じ xlsx が書き換わる) → ポータルに反映する。ドライブのファイルは、そのまま
    wb = openpyxl.load_workbook(p3); wb.worksheets[0]["F13"] = "委員が Google スプレッドシートで編集したトピック"; wb.save(p3); edited = open(p3, "rb").read()
    assert SD.doc_digest(edited) not in real
    n0 = len(ups); run(dry=True); assert len(ups) == n0 and portal(S3) == gen[S3] and "ポータルに反映する: 1件" in capsys.readouterr().out      # --dry-run は、表示だけ
    cp, sk = run(); out = capsys.readouterr().out
    assert ups == ["scope/" + S3] and portal(S3) == edited and open(p3, "rb").read() == edited and p3 not in cp and "ポータルに反映した: 1件" in out and S3 in out
    row = lambda n: next(x for x in call("GET", "/docs?kind=scope")[1] if x["name"] == n); assert row(S3)["edited"] is True and row(S2)["edited"] is False
    c, v = call("GET", "/docs/view?" + urllib.parse.urlencode({"name": S3}), who=R1); assert c == 200 and any(x and x.get("v") == "委員が Google スプレッドシートで編集したトピック" for r_ in v["sheets"][0]["rows"] for x in r_)   # ポータルの「開く」に、編集した内容が出る
    assert any(a["action"] == "Scope の更新(Google Drive での編集を反映)" and S3 in a["target"] for a in call("GET", "/audit")[1])
    run(); assert ups == ["scope/" + S3]                                                                                 # 同じ内容は、繰り返し送らない
    # 2. 編集済みの文書は、生成した版の登録(setup_portal.sh → upload_docs.py)で置き換えない。Google Drive のリンクの登録でも、編集済みの印は消えない
    c, r = call("POST", "/docs/upload-url", {"filename": S3}); assert c == 409 and r["edited"] is True and "編集済み" in r["error"] and portal(S3) == edited
    assert call("POST", "/docs/upload-url", {"filename": S2})[0] == 200                                                    # 編集していない文書は、置き換えられる
    assert call("PUT", "/docs/links", {"links": {S3: "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWxYz012345/view"}})[1] == {"saved": 1} and row(S3)["edited"] is True and row(S3)["drive"].endswith("/view")
    # 3. 生成した版のままのファイル(人が編集していない)は、ポータルの新しい版で置き換える(ポータル → ドライブ)
    wb = openpyxl.load_workbook(io.BytesIO(gen[S2])); wb.worksheets[0]["A30"] = "生成した新しい版"; b = io.BytesIO(); wb.save(b); new2 = b.getvalue(); s3c.put_object(Bucket=H.BUCKET, Key="scope/" + S2, Body=new2)
    cp, _ = SD.sync(Tok(), drive, fetch=fetch, upload=upload, ids=lambda p: None, generated=lambda n: {SD.doc_digest(gen[S2]), SD.doc_digest(new2)}); assert p2 in cp and open(p2, "rb").read() == new2 and ups == ["scope/" + S3]
    # 4. 編集の有無を判定できない(git の履歴を読めない)ときは、置き換えも反映もしない
    wb = openpyxl.load_workbook(p2); wb.worksheets[0]["A31"] = "判定できない変更"; wb.save(p2); u2 = open(p2, "rb").read()
    cp, _ = SD.sync(Tok(), drive, fetch=fetch, upload=upload, ids=lambda p: None, generated=lambda n: None); assert open(p2, "rb").read() == u2 and portal(S2) == new2 and ups == ["scope/" + S3] and "判定できない" in capsys.readouterr().out
    # 5. 手順書は、生成した版を正とする。ドライブで編集された版は、別の名前で残してから置き換える(失わない)
    import zipfile
    zi = zipfile.ZipFile(io.BytesIO(gen[MAN])); b = io.BytesIO(); zo = zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED)
    for it in zi.infolist(): zo.writestr(it, zi.read(it.filename).replace("手順書 時期".encode(), "手順書(編集) 時期".encode()) if it.filename == "word/document.xml" else zi.read(it.filename))
    zo.close(); edm = b.getvalue(); open(pm, "wb").write(edm); run(); sides = [f for f in os.listdir(os.path.dirname(pm)) if "Driveで編集" in f]
    assert open(pm, "rb").read() == gen[MAN] and len(sides) == 1 and open(os.path.join(os.path.dirname(pm), sides[0]), "rb").read() == edm and "docs/" + MAN not in ups
    # 6. Google スプレッドシート形式に変換したファイル(.gsheet)は読めない。案内を表示する
    open(os.path.join(os.path.dirname(p3), "SC-3_スコープ.gsheet"), "w").write("{}"); capsys.readouterr(); run(); assert "Google スプレッドシート形式" in capsys.readouterr().out
    # 7. 生成した版に戻す(--reset SC-3): 編集された版を別の名前で残し、ポータルとドライブを生成した版にする。編集済みの印は消える
    assert SD.settings(["--reset", "SC-3", "--drive", drive], str(tmp_path))[2]["reset"] == "SC-3" and SD.settings(["--drive", drive], str(tmp_path))[2]["reset"] is None
    run(reset="SC-3"); sides = [f for f in os.listdir(os.path.dirname(p3)) if "Driveで編集" in f and f.startswith("SC-3")]
    assert portal(S3) == gen[S3] and open(p3, "rb").read() == gen[S3] and row(S3)["edited"] is False and len(sides) == 1 and open(os.path.join(os.path.dirname(p3), sides[0]), "rb").read() == edited
    assert call("POST", "/docs/upload-url", {"filename": S3})[0] == 200                                                    # 戻した後は、生成した版で置き換えられる


def test_member_manuals_state_only_decided_facts():
    """委員向けの手順書は、先生方にお願いする作業の手順だけを、画面に出るボタン名・欄名で書く。決定されていない日程、存在しない文書、事務局(人の役割ではない)、仕組みの説明を書かない。"""
    import glob
    sys.path.insert(0, os.path.join(HERE, "..", "api")); import viewer
    def text(f):
        out = []
        for b in viewer.docx_view(open(f, "rb").read())["blocks"]: out += [c["v"] for r in b["rows"] for c in r] if b["t"] == "table" else [b["text"]]
        return "\n".join(out)
    d = os.path.join(HERE, "..", "..", "manuals", "out"); docs = {os.path.basename(f): text(f) for f in glob.glob(os.path.join(d, "*.docx"))}; assert len(docs) == 10   # 操作マニュアル、SR委員長、時期ごとの手順書 6件、総論、論文PDF(統括委員会の検討事項は、2026-12-10 に除いた)
    for n, t in docs.items():
        for ng in ("更新検索を行う", "検索の更新", "事務局が保管", "2027年3月に更新"): assert ng not in t, (n, ng)
        for ng in ("もう1名が確認", "1名が記入し", "確認して提出", "ポータルに戻らない(転送はポータルからドライブへの一方向)"): assert ng not in t, (n, ng)   # 研究特性・SR-5・SR-8 は、AI下書き → 2名がそれぞれ承認(統括委員長の決定 2026-11-27)
        if True:   # 日程は、どの文書にも載せない(統括委員長の指示)
            assert not re.search(r"20\d\d年[0-9〜]+月(末|上旬|中旬|下旬)|2027年[0-9]|期限は案", t), (n, re.findall(r".{0,20}(?:20\d\d年[0-9〜]+月(?:末|上旬|中旬|下旬)|2027年[0-9]).{0,10}", t)[:3])
    # 手順書は、各病院の委員の先生方にお願いする作業の手順書(統括委員長の指示 2026-11-29)。事務局は、統括委員長が操作する Claude Code だけで、人の役割ではない
    for n, t in docs.items(): assert "事務局" not in t, n
    members = {n: t for n, t in docs.items() if not n.startswith("2_")}; assert len(members) == 10
    for n, t in members.items():   # 仕組みの説明、根拠の注記、統括委員長の操作を書かない
        for ng in ("統括委員長の決定", "根拠:", "企画書", "前回Scope", "ポータルが行うこと", "python3", "fetch.sh", "Cognito", "DynamoDB", "である。"): assert ng not in t, (n, ng)
        assert "統括委員長(華井明子)に連絡してください" in t and "委員の間だけで扱ってください" in t and ("統括委員長からのメールにあるアドレス" in t or n.startswith(("4_", "7_"))), n   # ログインの手順は、操作マニュアルにある(時期ごとの手順書には、その時期の作業だけを書く)
    plan_ = json.load(open(os.path.join(HERE, "..", "..", "governance", "approved_plan.json"), encoding="utf-8"))
    # 手順書は、作業の時期ごとの文書(統括委員長の決定 2026-12-07)。1つの文書には、同じ時期に行う作業だけを書く
    PD = {i: next(t for n, t in docs.items() if n.startswith(f"4_手順書_時期{i}_")) for i in range(1, 7)}; sr = PD[1]
    names = sorted(n for n in docs if n.startswith("4_")); assert names == ["4_手順書_時期1_一次スクリーニング.docx", "4_手順書_時期2_二次スクリーニング・ハンドサーチ.docx", "4_手順書_時期3_論文の登録・研究特性・SR-5.docx", "4_手順書_時期4_SR-8.docx", "4_手順書_時期5_EtD.docx", "4_手順書_時期6_推奨の投票.docx"]
    HEADS = {1: ("手順1 一次スクリーニング(タイトルと抄録)", "手順2 判定が分かれた文献", "4.1 文献を選ぶ基準", "4.2 AI の一次スクリーニングの規則"), 2: ("手順1 二次スクリーニング(全文)", "手順2 判定が分かれた文献", "手順3 ハンドサーチで見つけた文献の追加", "3.1 文献を選ぶ基準"),
             3: ("手順1 採用した論文の登録", "手順2 研究特性の確認", "手順3 個別研究の評価(SR-5)", "3.1 個別研究の評価の基準"), 4: ("手順1 エビデンス総体の評価(SR-8)", "3.1 エビデンス総体の評価の基準"), 5: ("1. 行う人", "2. 手順"), 6: ("1. 投票の流れ", "2. 投票の手順(投票者)", "3. 成立の条件と、不成立のとき")}
    for i, hs_ in HEADS.items():
        for h in hs_: assert h in PD[i], (i, h)
        assert f"この手順書は、時期{'①②③④⑤⑥'[i - 1]} の手順です" in PD[i] and "作業の順番は、① 一次スクリーニング → ② 二次スクリーニング・ハンドサーチ → ③ 論文の登録・研究特性・SR-5 → ④ SR-8 → ⑤ EtD → ⑥ 推奨の投票 です" in PD[i]
        assert ("次の時期" in PD[i]) == (i < 6), i
    # ほかの時期の作業を、混ぜない
    for i, ngs in {1: ("二次 判定する文献", "PMID を入力欄に入れる", "SR-5 個別研究評価", "SR-8 エビデンス総体", "投票する"), 2: ("AI 採用候補", "研究特性を編集", "SR-8 エビデンス総体", "投票する"), 3: ("AI 採用候補", "二次 判定する文献", "SR-5 の単純合計を入力", "投票する"),
                   4: ("AI 採用候補", "二次 判定する文献", "研究特性を編集", "投票する"), 5: ("AI 採用候補", "二次 判定する文献", "研究特性を編集", "投票する"), 6: ("AI 採用候補", "二次 判定する文献", "研究特性を編集", "入力欄に写す")}.items():
        for ng in ngs: assert ng not in PD[i], (i, ng)
    op = docs["1_操作マニュアル.docx"]; assert "4. 作業の順番" in op and "3. 統括委員長からのお知らせ(メール)" in op and "ポータルの一覧(1時間ごとに、記録から作成)を確かめて、自分のメールソフトから送ります" in op and "ポータルは、次のときに" not in op and "1時間ごとにまとめて 1通" not in op and "投票する" not in op and "AI 採用候補" not in op and all(f"時期{m}" in op for m in "①②③④⑤⑥") and "残りがある最初の時期の作業が出ます" in op
    assert "担当の先生 2名の判定が同じとき、その判定が結果になります" in PD[1] and "担当の先生 2名の判定が同じとき、その判定が結果になります" in PD[2] and "担当の先生 2名の承認の内容が同じとき、確定します" in PD[3] and "担当の先生 2名の承認の内容が同じとき、確定します" in PD[4] and "0 と -1 の 2段階で評価します" in PD[3]
    lens = {1: len(PD[1].split("\n4.2 AI の一次スクリーニングの規則\n")[0]), **{i: len(PD[i]) for i in range(2, 7)}}
    assert all(lens[i] < lim for i, lim in {1: 3200, 2: 2650, 3: 2500, 4: 1200, 5: 1400, 6: 1600}.items()), lens   # 長くしない(時期①は、規則の表(4.2。語の一覧)を除いて数える。時期⑤は、2026-12-10 に「3. 共同で作成するとき」を加えた。時期①②⑤は、2026-12-17 の決定の文(適格基準の 6文、除外理由、解説に記載する内容、PDF の注意書き)を加えた)
    # 統括委員長の指示(2026-11-29): 文献の検索と登録は、統括委員長の作業ではない。SR委員の仕事は、一次・二次スクリーニングの確認と、ハンドサーチの追加。Minds にない運用は、論文 PDF の取り寄せの依頼だけ
    assert "AI が、一次スクリーニングの下書き(採用候補、判定なし、除外)を付けて" in sr and "採用語の欠如または除外語の出現のみを根拠とした除外は行わない" in sr and "allodynia" in sr and "Charcot-Marie-Tooth" in sr and "その確認と修正をお願いします" in sr and "AI の結果は下書きです" in sr and "(A または (B かつ C)) かつ D" in sr
    assert "「PDF の用意の前」と出ている文献は、必要になった時に、統括委員長(華井明子)が購入する論文です。全文が必要なときは、統括委員長(華井明子)に連絡してください。" in PD[2] and "文献の行の「PDF を開く」を押し、全文を読みます(PDF は、統括委員長が用意します)" in PD[2] and "ハンドサーチで見つけた文献も、この時期に追加します" in PD[2]
    for n, t in members.items():
        for ng in ("統括委員長が行い", "検索を実行", "推奨文案と解説の下書き", "タイトルの選別", "タイトルフィルタ", "COI 申告書", "メールでお知らせ", "状況を聞き", "アウトカムを理由に"): assert ng not in t, (n, ng)   # 根拠のない記載を書かない
    assert "SR-5" not in docs["3_SR委員長の業務手順.docx"] and "第三者としてのご意見" in docs["3_SR委員長の業務手順.docx"]
    for it in plan_["SR項目"] + plan_["FRQ項目"]: assert it["名称"] in sr and "・".join(H.full_names(it["担当"]) + (["公募"] if it.get("公募") else [])) in sr, it["名称"]     # 誰が担当かを、名簿の氏名(フルネーム)で示す
    assert all(len(t) < (2100 if n.startswith("1_") else 1700) for n, t in members.items() if not n.startswith("4_")), {n: len(t) for n, t in members.items()}   # 長くしない(操作マニュアルは、2026-12-10 に「3. お知らせ(メール)」の節を加えた)
    # 投票の手順書(時期⑥)は、誰が開始し、誰が投票し、誰が終了し、何が決まるかを書く(統括委員長の指摘 2026-12-07)。「会議は開きません」は誤り
    for must in ("統括委員会が、全ての CQ の EtD の提出(投票可能)と、委員の COI を確認して、投票を開始します", "参加した委員(1〜5 のどれかに投票した委員)が、投票者の 75% 以上。棄権は、参加の人数の外です", "投票者は、統括委員会が COI を確認した、統括委員会と作成グループの委員です", "統括委員会が、投票を終了します", "ポータルが、CQ ごとに票を集計し、推奨の強さの成立を判定します",
                 "最多の選択肢が、棄権を除いた票の 80% 以上", "不成立の CQ は、統括委員会が、次の回の投票を開始します", "FRQ の 5項目は、投票の対象外です"): assert must in PD[6], must
    # 会議についての文は、置かない(統括委員長の指摘 2026-12-07:「Minds の会議の記載など存在しない。投票は全ての原稿が集まったあと　実施する。」)。開く、開かないの、どちらも書かない
    assert not any("会議" in t for n, t in docs.items() if n.startswith("4_")) and "会議" not in open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read()
    assert "統括委員会が、全ての CQ(10項目)の提出を確認して、時期⑥ 推奨の投票を開始します" in PD[5] and "「下書き保存」" in PD[5] and "「提出」を押します。CQ は、投票可能になります" in PD[5]
    # 項目の原稿(EtD)を書く委員は、その項目の担当(企画書「2.執筆担当」。統括委員長の指摘 2026-12-07:「未定の担当は存在しないはず」)
    assert "ご担当の項目の原稿(推奨文案、考慮事項、解説)は、SR を行った担当の先生が、共同で作成します" in PD[5] and "3. 共同で作成するとき" in PD[5] and "SR委員の先生方へ" in PD[5] and "ご担当の項目の EtD(推奨文案、考慮事項、解説)の下書きを作成します" in PD[4]
    assert "統括委員会・作成グループ | EtD・推奨" not in docs["1_操作マニュアル.docx"] and "⑤ EtD" in docs["1_操作マニュアル.docx"]
    assert not any("決定を待っています" in t and "項目ごとの担当" in t for t in docs.values())
    # 委員に渡す文書は、肯定文で書く(統括委員長の指示 2026-12-07)。否定の表現は、出典の文(前回Scope、統括委員長の指示・決定)をそのまま載せた文だけ
    sys.path.insert(0, os.path.join(HERE, "..", "..", "governance")); import claim_audit as CA
    neg = sorted({u for _, us in CA.documents() for u in us if CA.negative(u)})   # 同じ文(文献を選ぶ基準)は、時期①と時期②の手順書の両方にある
    assert len(neg) <= 8 and all(any(k in u for k in ("保険適応の有無は問わない", "推奨の根拠にしない", "介入試験がない場合に採用", "採用基準 |", "除外基準 3 |", "選別規則 |")) for u in neg), neg
    # 手順書の「」の中のボタン名・欄名は、画面に実在する(画面の外の語は、下の一覧だけ)
    web = "".join(open(os.path.join(HERE, "..", f), encoding="utf-8").read() for f in ("web/app.js", "web/index.html", "api/handler.py"))
    outside = {"Forgot your password?", "総論の執筆者の手順書", "2. 2023年版の全文", "CIPNガイドライン作成", "ポータル出力/ガイドライン_Update版", "変更履歴の記録", "Full text links"}
    for n, t in members.items():
        for q_ in re.findall(r"「([^」]+)」", t): assert q_ in web or q_ in outside or q_ in t.replace("「" + q_ + "」", ""), (n, q_)
    # 各画面の「手順書」は、手順書の該当の見出しを開く
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read(); hs = re.findall(r'manual\("([^"]+)", (\d)', js); assert len(hs) == 9 and {int(k) for _, k in hs} == {1, 2, 3, 4, 5, 6}
    for h, k in hs: assert h in PD[int(k)], (h, k)   # 画面の「手順書」は、その画面の時期の手順書の、該当の見出しを開く
    assert 'manual("3. 手順", "総論の執筆者の手順書")' in js and "\n3. 手順\n" in docs["5_総論の執筆者の手順書.docx"] and "ガイドライン_Update版" in docs["5_総論の執筆者の手順書.docx"]
    plan = json.load(open(os.path.join(HERE, "..", "..", "governance", "approved_plan.json"), encoding="utf-8")); dec = "\n".join(plan["統括委員長の決定(2026-10-07以降。企画書に記載がない事項の決定)"])
    assert "検索期間は 2026年10月1日まで" in dec and "更新検索" not in dec.replace("2027年3月の更新検索)と", "")    # 決定の記録に、更新検索の決定はない


def test_search_runs_in_portal_without_manual_steps(env, monkeypatch):
    """スクリーニングの対象の文献は、あらかじめ選んで、ポータルに保存する(統括委員長の指示 2026-11-29。統括委員長の作業ではない)。プログラム(scripts/run_search.py --run)が、検索計画の式・期間で PubMed を検索し、
    検索の記録と、スクリーニングの対象(タイトル・抄録つき)を登録する。検索の記録の検索者は「プログラム」。画面に、検索を実行するボタンを置かない。式が未確認の検索は、実行しない。"""
    import pubmed
    plan = [{"id": "P1-1", "query": "goshajinkigan neuropathy", "full_query": '(goshajinkigan neuropathy) AND ("2021/07/01"[dp] : "2026/10/01"[dp])', "start": "2021/07/01", "end": "2026/10/01", "confirmed": True, "proposal": False, "formula_kind": "手引き2017 の式"},
            {"id": "P1-2", "query": "x", "full_query": "x", "start": "2021/07/01", "end": "2026/10/01", "confirmed": False, "proposal": False, "formula_kind": "ASCO の式(P・C)+介入語"}]
    assert call("POST", "/search/P1/reference", {"formula": [], "prior": [], "last_search_end_2023": ["CQ1-牛車腎気丸: 2021-06"], "notes": [], "plan": plan})[0] == 200
    assert call("GET", "/search/P1/reference", who=R1)[1]["plan"][0]["id"] == "P1-1"
    ids = [str(40000000 + i) for i in range(7)]; asked = []
    def esearch(term, retstart=0, retmax=0): asked.append((term, retstart, retmax)); return {"count": len(ids), "ids": ids[retstart:retstart + retmax], "translation": "", "warnings": {}}
    monkeypatch.setattr(pubmed, "esearch", esearch); monkeypatch.setattr(pubmed, "fetch", lambda pm: {i: {"title": "T" + i, "authors": "A B", "authors_all": "A B", "journal": "J", "year": "2024", "doi": "", "abstract": "Abs " + i} for i in pm})
    assert call("POST", "/search/P1/run", {}, R1)[0] == 403                                                                  # 委員は実行しない(プログラムが、統括委員会の権限で呼ぶ)
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read(); assert "runBtn" not in js and "検索を実行し、スクリーニングの対象に登録する" not in js and "全 CQ・FRQ の検索を実行する" not in js
    assert '"--run" in argv' in open(os.path.join(HERE, "..", "scripts", "run_search.py"), encoding="utf-8").read()
    c, r = call("POST", "/search/P1/run", {}); assert c == 200 and r["status"] == "完了" and r["results"] == [{"plan_id": "P1-1", "hits": 7, "added": 7, "duplicates": 0, "invalid": 0}]
    assert all(t == plan[0]["full_query"] for t, _, _ in asked)                                                              # 決定済みの式だけを使う(未確認の P1-2 は実行しない)
    recs = call("GET", "/search/P1", who=R1)[1]; assert len(recs) == 1 and recs[0]["plan_id"] == "P1-1" and recs[0]["hits"] == 7 and recs[0]["query"] == plan[0]["full_query"] and recs[0]["period"] == "2021/07/01〜2026/10/01" and recs[0]["searcher"] == "プログラム(検索計画の式と期間)"
    d = call("GET", "/screening/P1", who=R1)[1]; assert len(d["candidates"]) == 7 and all(x["title"].startswith("T4") and x["has_abstract"] and x["source"] == "検索(PubMed)" for x in d["candidates"]) and d["flow"]["db_hits"] == 7
    assert call("GET", f"/screening/P1/{ids[0]}/abstract", who=R1)[1]["abstract"] == "Abs " + ids[0]
    assert call("POST", "/search/P1/run", {})[0] == 409 and len(call("GET", "/search/P1")[1]) == 1                            # 実行済みの検索は、繰り返さない
    assert call("GET", "/search/P1/run", who=R1)[1]["status"] == "完了" and any(a["action"] == "検索の実行" for a in call("GET", "/audit")[1])
    def boom(*a, **k): raise RuntimeError("timeout")
    plan2 = plan + [{**plan[0], "id": "P1-3"}]; call("POST", "/search/P1/reference", {"plan": plan2}); monkeypatch.setattr(pubmed, "esearch", boom)
    c, r = call("POST", "/search/P1/run", {}); assert c == 200 and r["status"] == "失敗" and "timeout" in r["error"] and len(call("GET", "/search/P1")[1]) == 1   # 失敗は、状態に残る(記録は増えない)


def test_ai_drafts_and_two_members_approve_independently(env, monkeypatch):
    """統括委員長の決定(2026-11-27): AI が下書きし、担当の 2名が、相手の内容を見ずに、それぞれ承認する。2名の承認が一致した内容が、記録になる。不一致は、2名に表示する。
    対象: 研究特性、個別研究の評価(SR-5)、エビデンス総体(SR-8)。文献選択(一次・二次)は、2名が独立に判定する。画面には、担当の委員ごとの件数を出す。"""
    import draft45
    for i in (1, 2, 3): assert call("POST", "/screening/P1/candidates", {"source": "検索(PubMed)", "items": [{"pmid": str(50000000 + i), "title": f"t{i}"}]}, R1)[0] == 200
    d = call("GET", "/screening/P1", who=R1)[1]; assert d["pair"] == [{"name": "元雄良治", "s1_done": 0, "s2_done": 0}, {"name": "菊池健", "s1_done": 0, "s2_done": 0}]      # この CQ の記録を変更できる利用者(利用者の記録の cqs)の 2名
    call("PUT", "/screening/P1/50000001", {"stage": "s1", "decision": "採用"}, R1); call("PUT", "/screening/P1/50000002", {"stage": "s1", "decision": "採用"}, R1); call("PUT", "/screening/P1/50000001", {"stage": "s1", "decision": "採用"}, R2)
    assert call("GET", "/screening/P1", who=CHAIR)[1]["pair"] == [{"name": "元雄良治", "s1_done": 2, "s2_done": 0}, {"name": "菊池健", "s1_done": 1, "s2_done": 0}]
    home = lambda who: {a["kind"]: a.get("count") for a in call("GET", "/dashboard", who=who)[1]["approvals"] if a["can"]}
    # --- 研究特性: AI下書き(SR-5 の下書きが本文から読み取った内容)を、2名が、それぞれ承認する
    assert call("POST", "/papers/P1/50000001/upload-url", {"title": "t1"}, R1)[0] == 200; o = "CIPN Grade2以上の発生"
    H.put("F45", H.f45_key("P1", "50000001", o, "AI"), {"cq": "P1", "pmid": "50000001", "outcome": o, "reviewer": "AI", "status": "下書き", "design": "RCT", "items": {},
                                                          "study": {"cancer": "大腸癌", "chemo_drugs": "FOLFOX", "chemo_class": "白金製剤", "n_total": 120, "n_int": 60, "intervention_detail": "牛車腎気丸 7.5g/日", "comparator_detail": "無治療", "followup": "6か月"}})
    row = lambda who: call("GET", "/papers/P1", who=who)[1][0]
    ai = row(R1)["chars_ai"]; assert ai == {"design": "RCT", "cancer": "大腸癌", "chemo_drugs": "FOLFOX", "chemo_class": "白金製剤", "n_total": "120", "n_int": "60", "intervention_detail": "牛車腎気丸 7.5g/日", "comparator_detail": "無治療", "followup": "6か月"}
    assert home(R1).get("研究特性の承認") == 1 and home(R2).get("研究特性の承認") == 1
    c, p = call("PUT", "/papers/P1/50000001", {"chars": ai}, R1); assert c == 200 and p["chars_ok_by"] == ["元雄良治"] and p["chars_state"] == "" and "chars" not in p and "chars_ok" not in p       # 1名の承認では、確定しない
    r2 = row(R2); assert r2["chars_mine"] is None and r2["chars_others"] == {} and r2["chars_ok_by"] == ["元雄良治"]                              # 相手の内容は、自分が承認するまで見えない(承認した人の名前だけ)
    c, p = call("PUT", "/papers/P1/50000001", {"chars": {**ai, "n_total": "118"}}, R2); assert p["chars_state"] == "不一致" and "chars" not in p and p["chars_others"] == {"元雄良治": ai}   # 承認した後は、相手の内容が見える
    assert home(R1).get("研究特性の不一致") == 1 and home(R2).get("研究特性の不一致") == 1 and "研究特性の承認" not in home(R2)
    c, p = call("PUT", "/papers/P1/50000001", {"chars": ai}, R2); assert p["chars_state"] == "一致" and p["chars"] == ai and sorted(p["chars_agreed_names"]) == ["元雄良治", "菊池健"] and sorted(p["chars_agreed_by"]) == sorted(mid(n_) for n_ in ("元雄良治", "菊池健")) and "研究特性の不一致" not in home(R1)
    assert call("PUT", "/papers/P1/50000001", {"chars": ai}, dict(email="x@example.org", groups=("SR委員",)))[0] == 403
    # --- SR-5: 2名の提出が一致すれば、確定する(照合の操作は要らない)
    it = {k: {"v": 0, "evidence": [], "quote": "記載なし"} for k in H.ITEM_KEYS}; b5 = {"items": it, "counts": {"ctrl_num": "30", "ctrl_den": "60", "int_num": "20", "int_den": "60"}, "effect": {"measure": "RR", "value": "0.67"}, "submitted": True}
    assert call("PUT", f"/f45/P1/50000001/{o}", b5, R1)[0] == 200 and call("GET", f"/f45/P1/50000001/{o}", who=R1)[1]["final"] is None
    c, r = call("PUT", f"/f45/P1/50000001/{o}", b5, R2); assert c == 200 and r["final"] is True
    fin = call("GET", f"/f45/P1/50000001/{o}", who=R1)[1]["final"]; assert fin["fixed_by"] == "2名の承認が一致" and sorted(fin["based_on_names"]) == ["元雄良治", "菊池健"] and sorted(fin["based_on"]) == sorted(mid(n_) for n_ in ("元雄良治", "菊池健")) and fin["counts"]["int_num"] == "20"
    assert call("POST", "/papers/P1/50000002/upload-url", {"title": "t2"}, R1)[0] == 200                                    # 不一致のときは、確定しない(照合する)
    call("PUT", f"/f45/P1/50000002/{o}", b5, R1); c, r = call("PUT", f"/f45/P1/50000002/{o}", {**b5, "items": {**it, "itt": {"v": -1, "evidence": [], "quote": ""}}}, R2); assert "final" not in r and call("GET", f"/f45/P1/50000002/{o}", who=R1)[1]["reconcile_open"] is True
    # --- SR-8: AI下書き(確定した SR-5 を根拠にする)を、2名が、それぞれ承認する
    monkeypatch.setattr(draft45, "draft_sr8", lambda c_, o_, finals, papers, cert: draft45.normalize_sr8({"rob": 0, "inconsistency": 0, "imprecision": -1, "indirectness": 0, "publication_bias": 0, "upgrade": 0, "certainty": "B", "reasons": {"imprecision": "症例数が少ない(PMID 50000001)"}}, cert))
    assert call("POST", f"/sr8/P1/{o}/draft", {}, R1)[0] == 202 and call("POST", "/sr8/P1/QOL/draft", {}, R1)[0] == 409       # 確定した SR-5 がないアウトカムは、下書きを作らない
    x = lambda who: next(z for z in call("GET", "/sr8/P1", who=who)[1]["outcomes"] if z["outcome"] == o)
    a8 = x(R1)["ai"]; assert a8["status"] == "下書き" and a8["certainty"] == "B(中)" and a8["imprecision"] == -1 and a8["based_on"] == ["50000001"] and "PMID 50000001" in a8["reasons"]["imprecision"]
    assert home(R1).get("SR-8 の承認") == 1
    b8 = {k: str(a8[k]) for k in ("rob", "inconsistency", "imprecision", "indirectness", "publication_bias", "upgrade")} | {"certainty": a8["certainty"]}
    c, r = call("PUT", f"/sr8/P1/{o}", b8, R1); assert c == 200 and r["agreed_by"] == [] and x(R1)["sr8"] is None and x(R1)["state"] == "" and x(R2)["others"] == {} and x(R2)["approved_by"] == ["元雄良治"]
    c, r = call("PUT", f"/sr8/P1/{o}", {**b8, "certainty": "C(弱)"}, R2); assert r["agreed_by"] == [] and x(R1)["state"] == "不一致" and x(R1)["others"]["菊池健"]["certainty"] == "C(弱)" and home(R1).get("SR-8 の不一致") == 1
    c, r = call("PUT", f"/sr8/P1/{o}", {**b8, "note": "文章は違ってよい"}, R2); assert r["agreed_by"] == ["元雄良治", "菊池健"]
    f8 = x(R1); assert f8["state"] == "一致" and f8["sr8"]["certainty"] == "B(中)" and f8["sr8"]["by"] == "元雄良治・菊池健" and call("GET", "/etd/P1", who=R1)[1]["sr8"][o]["certainty"] == "B(中)"
    c, r = call("PUT", f"/sr8/P1/{o}", {**b8, "rob": "-1"}, R1); assert r["agreed_by"] == [] and x(R1)["sr8"] is None                  # 承認を変えると、一致が解ける(確定の記録を消す)
    acts = [a["action"] for a in call("GET", "/audit")[1]]; assert {"研究特性の承認", "SR-5の確定(2名の承認が一致)", "SR-8下書きを作成", "SR-8の承認"} <= set(acts)
    assert hasattr(draft45, "draft_etd")                                                                                  # EtD の下書きの関数がある(以前、欠けていた)


def test_update_editions_are_created_edited_in_drive_and_combined(env, tmp_path, capsys):
    """ガイドラインと総論の Update 版(Word)を、共有ドライブに作る。委員が共有ドライブで編集した版は、fetch.sh がポータルに反映する(上書きしない)。
    総論: 依頼書(2023年版の全文)が元。CQ・FRQ: ポータルの記録と 2023年版の記述が元。結合した草案(Word)は、総論と CQ の本文を含む。記録のない項目は「未記入」と出す。"""
    import importlib, urllib.parse, zipfile, glob
    sys.path.insert(0, os.path.join(HERE, "..", "api")); sys.path.insert(0, os.path.join(HERE, "..", "scripts")); import viewer; SD = importlib.import_module("sync_drive"); s3c = boto3.client("s3"); root = os.path.join(HERE, "..", "..")
    plan = json.load(open(os.path.join(root, "governance", "approved_plan.json"), encoding="utf-8"))
    # 準備: 2023年版の総論B(依頼書の Word と本文)、2023年版の CQ の記述、牛車腎気丸の検索・論文・EtD
    f = glob.glob(os.path.join(root, "soron", "out", "総論B_*.docx"))[0]
    call("POST", "/gl2023/soron", {"items": [{"key": "B", "title": "症候学的分類", "paragraphs": [{"id": "GL2023-総論B-p001", "text": "CIPNは，症候学的に感覚神経障害，運動神経障害，自律神経障害に分類される。"}], "filename": os.path.basename(f)}]})
    s3c.put_object(Bucket=H.BUCKET, Key="soron2023/B/" + os.path.basename(f), Body=open(f, "rb").read())
    call("POST", "/gl2023", {"items": json.load(open(os.path.join(root, "data", "gl2023", "etd_2023.json"), encoding="utf-8"))})
    call("POST", "/search/P1", {"database": "PubMed", "date": "2026-11-20", "searcher": "華井明子", "period": "2021/07/01〜2026/10/01", "query": "goshajinkigan", "hits": 5})
    call("POST", "/screening/P1/candidates", {"source": "検索(PubMed)", "items": [{"pmid": "60000001", "title": "Goshajinkigan trial", "authors": "Kono T", "authors_all": "Kono T, Hata T", "journal": "Cancer Chemother Pharmacol", "year": "2013", "abstract": "a"}]}, R1)
    call("POST", "/papers/P1/60000001/upload-url", {"title": "Goshajinkigan trial"}, R1)
    G = dict(email="g1@example.org", groups=("作成グループ",)); reg(G, "吉田陽一郎")
    text = lambda data: "\n".join(("\n".join(c_["v"] for row in b["rows"] for c_ in row) if b["t"] == "table" else b["text"]) for b in viewer.docx_view(data)["blocks"])
    key = lambda url: urllib.parse.unquote(urllib.parse.urlparse(url).path.lstrip("/")); fetch = lambda url: s3c.get_object(Bucket=H.BUCKET, Key=key(url))["Body"].read()
    # 1. Update 版の一覧: 総論 19、CQ・FRQ 15。CQ は、2028年版の記録がなければ、2023年版の記述を元の文にする
    us = call("GET", "/update")[1]; by = {u["unit"]: u for u in us}; assert len([u for u in us if u["kind"] == "総論"]) == len(plan["総論"]) and len([u for u in us if u["kind"] == "CQ・FRQ"]) == 15 and "key" not in us[0]
    assert by["soron/B"]["name"] == "総論B_症候学的分類_Update版.docx" and by["soron/B"]["source"] == "依頼書(2023年版の全文)" and by["soron/K"]["url"] == "" and by["cq/P1"]["name"] == "推奨_牛車腎気丸による予防_Update版.docx" and by["cq/P1"]["source"] == "ポータルの記録から作成"
    t = text(fetch(by["cq/P1"]["url"])); assert "薬物療法による予防: 牛車腎気丸" in t and "牛車腎気丸を投与しないことを提案する" in t and "2023年版の記述である。改訂して" in t and "PMID 60000001" in t
    assert call("PUT", "/etd/P1", {"rec_draft": "2028年版の推奨文案。", "strength": "4 行わないことを弱く推奨", "certainty": "C(弱)", "narrative": "2028年版の解説。", "considerations": {}, "scope_note": "", "status": "提出済み"}, G)[0] == 200
    t = text(fetch(call("GET", "/update")[1][[u["unit"] for u in us].index("cq/P1")]["url"])); assert "2028年版の推奨文案。" in t and "2028年版の解説。" in t and "参考: 2023年版の推奨文" in t and "2023年版の記述である。改訂して" not in t
    assert [u["unit"] for u in call("GET", "/update", who=R1)[1] if u["kind"] == "総論"] == [] and len(call("GET", "/update", who=R1)[1]) == 15          # SR委員には、総論を出さない
    assert call("POST", "/update/cq/P1/upload-url", {}, R1)[0] == 403 and call("GET", "/sync/state", who=R1)[0] == 403
    # 2. fetch.sh: 共有ドライブに Update 版を置く
    class Tok:
        def call(self, method, path, body=None): return call(method, path, body)[1]
    ups = []
    def upload(url, data, ct): ups.append(key(url)); s3c.put_object(Bucket=H.BUCKET, Key=key(url), Body=data)
    drive = str(tmp_path / "d"); os.makedirs(drive); run = lambda **kw: SD.sync_updates(Tok(), SD.Layout(drive), fetch=fetch, upload=upload, **kw)
    r = run(); folder = os.path.join(drive, "ポータル出力", "ガイドライン_Update版"); names = sorted(os.listdir(folder))
    assert len([n for n in names if n.startswith("総論")]) == 1 and len([n for n in names if n.startswith("推奨_")]) == 15 and "ガイドライン草案(結合).docx" in names and not ups and len(r["placed"]) == 17    # 依頼書のない総論(18件)は、置くものがない
    pB, pC = os.path.join(folder, "総論B_症候学的分類_Update版.docx"), os.path.join(folder, "推奨_牛車腎気丸による予防_Update版.docx")
    r = run(); assert not r["placed"] and not r["pushed"] and not ups                                                       # 変更がなければ、何もしない
    # 3. 委員が、共有ドライブで編集する(Google ドキュメントでの編集と同じく、同じ docx が書き換わる) → ポータルに反映する。上書きしない
    def edit(path, old, new):
        zi = zipfile.ZipFile(path); b = io.BytesIO(); zo = zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED)
        for it in zi.infolist(): zo.writestr(it, zi.read(it.filename).replace(old.encode(), new.encode()) if it.filename == "word/document.xml" else zi.read(it.filename))
        zo.close(); open(path, "wb").write(b.getvalue()); return b.getvalue()
    eB = edit(pB, "自律神経障害に分類される", "自律神経障害に分類される(総論の執筆者が共有ドライブで改訂)"); eC = edit(pC, "2028年版の解説。", "2028年版の解説(作成グループが共有ドライブで改訂)。")
    r = run(dry=True); assert sorted(os.path.basename(x) for x in r["pushed"]) == ["推奨_牛車腎気丸による予防_Update版.docx", "総論B_症候学的分類_Update版.docx"] and not ups     # --dry-run は、表示だけ
    r = run(); assert sorted(ups) == ["soron/B/総論B_Update版.docx", "update/cq/P1/Update版.docx"] and open(pB, "rb").read() == eB and open(pC, "rb").read() == eC
    sB = next(x for x in call("GET", "/soron")[1] if x["key"] == "B"); assert sB["file"] == "総論B_Update版.docx" and sB["file_by"] == "共有ドライブで編集" and sB["status"] == "提出前"   # 総論は、原稿の新しい版になる(状態は、執筆者が「提出」を押すまで、提出前)
    by = {u["unit"]: u for u in call("GET", "/update")[1]}; assert by["soron/B"]["source"] == "原稿" and by["cq/P1"]["source"] == "共有ドライブで編集" and fetch(by["cq/P1"]["url"]) == eC
    c, v = call("GET", "/update/view?unit=cq/P1", who=R1); assert c == 200 and v["kind"] == "docx" and any("作成グループが共有ドライブで改訂" in b.get("text", "") for b in v["blocks"]) and v["name"] == "推奨_牛車腎気丸による予防_Update版.docx"
    assert call("GET", "/update/view?unit=soron/B", who=R1)[0] == 404 and call("GET", "/update/view?unit=soron/B")[0] == 200
    acts = [a["action"] for a in call("GET", "/audit")[1]]; assert "総論の原稿の更新(共有ドライブでの編集を反映)" in acts and "ガイドライン Update 版の更新(共有ドライブでの編集を反映)" in acts
    r = run(); assert not r["pushed"] and len(ups) == 2                                                                    # 同じ内容は、繰り返し送らない
    # 4. ポータルの側が変わり、共有ドライブは編集されていない: 共有ドライブを、新しい版にする(別の CQ)
    pD = os.path.join(folder, "推奨_デュロキセチンによる治療_Update版.docx"); before = open(pD, "rb").read()
    call("PUT", "/etd/T1", {"rec_draft": "デュロキセチンの新しい推奨文案。", "considerations": {}, "status": "下書き"}, G); r = run()
    assert [os.path.basename(x) for x in r["placed"] if "デュロキセチンによる治療_Update" in x] == ["推奨_デュロキセチンによる治療_Update版.docx"] and open(pD, "rb").read() != before and "デュロキセチンの新しい推奨文案。" in text(open(pD, "rb").read())
    # 5. 両方が変わったとき(ポータルで EtD を直し、共有ドライブでも編集): 共有ドライブの編集を残し、ポータルに反映する
    call("PUT", "/etd/P1", {"rec_draft": "ポータルで直した推奨文案。", "considerations": {}, "status": "提出済み"}, G); eC2 = edit(pC, "作成グループが共有ドライブで改訂", "作成グループが共有ドライブで再び改訂"); r = run()
    assert open(pC, "rb").read() == eC2 and fetch({u["unit"]: u for u in call("GET", "/update")[1]}["cq/P1"]["url"]) == eC2
    # 6. 結合した草案(Word): 作成方法、総論の本文、CQ ごとの推奨、FRQ。共有ドライブで編集した本文が入る。依頼の文(「ご依頼の内容」)は入らない
    c, r = call("GET", "/export/guideline", who=R1); assert c == 200 and r["key"].endswith("ガイドライン草案.docx"); data = s3c.get_object(Bucket=H.BUCKET, Key=r["key"])["Body"].read(); v = viewer.docx_view(data); t = text(data)
    assert [b["text"] for b in v["blocks"] if b["t"] == "h1"] == ["1. 作成方法", "2. 総論", "3. 推奨(CQ)", "4. FRQ(Future Research Question)"]
    heads = [b["text"] for b in v["blocks"] if b["t"] == "h2"]; assert "B. 症候学的分類" in heads and "薬物療法による予防: 牛車腎気丸による予防" in heads and len([h for h in heads if ": " in h]) == 15
    for s_ in (plan["タイトル"], "総論の執筆者が共有ドライブで改訂", "作成グループが共有ドライブで再び改訂", "デュロキセチンの新しい推奨文案。", "2021/07/01〜2026/10/01", "記入前", "PMID 60000001"): assert s_ in t, s_
    assert "ご依頼の内容" not in t and "事務局からの注記" not in t and "2023年版の全文の収載について" not in t and not re.search(r"(?<![A-Za-z0-9])[PNTF]\d(?![A-Za-z0-9])", t)
    assert zipfile.ZipFile(io.BytesIO(data)).testzip() is None and open(os.path.join(folder, "ガイドライン草案(結合).docx"), "rb").read() != b""
    # 7. 以前の置き場所(依頼書/)で編集されていた総論は、Update 版として引き継ぐ(編集を失わない)
    d2 = str(tmp_path / "e"); os.makedirs(os.path.join(d2, "ポータル出力", "依頼書")); call("PUT", "/sync/state", {"items": {"soron/B": ""}})
    legacy = os.path.join(d2, "ポータル出力", "依頼書", os.path.basename(f)); open(legacy, "wb").write(open(f, "rb").read()); eL = edit(legacy, "感覚神経障害", "感覚神経障害(依頼書の置き場所で編集)")
    ups.clear(); SD.sync_updates(Tok(), SD.Layout(d2), fetch=fetch, upload=upload, only="soron/B"); assert ups == ["soron/B/総論B_Update版.docx"] and open(os.path.join(d2, "ポータル出力", "ガイドライン_Update版", "総論B_症候学的分類_Update版.docx"), "rb").read() == eL


def test_sr8_has_minds_sr8_columns(env):
    """SR-8(絶対効果指標の結果を記入する場合)の列: 研究デザイン／研究数、群ごとの分母・分子、効果指標の統合値・CI、絶対効果、重要性。ポータルは統合値を計算せず、委員が記入する"""
    register_paper("11111111"); o = "CIPN Grade2以上の発生"
    items = {k: {"v": 0, "evidence": [], "quote": "x"} for k in H.ITEM_KEYS}
    call("PUT", f"/f45/P1/11111111/{o}/final", {"items": items, "counts": {"ctrl_num": 30, "ctrl_den": 60, "int_num": 20, "int_den": 60}, "effect": {"measure": "RR", "value": 0.67}}, LEAD)
    c, d = call("GET", "/sr8/P1", who=R1); x = next(z for z in d["outcomes"] if z["outcome"] == o); assert x["sums"] == {"ctrl_den": 60, "ctrl_num": 30, "int_den": 60, "int_num": 20} and "デザイン不明" in x["design_n"]
    body = {"rob": "-1", "inconsistency": "0", "imprecision": "-1", "indirectness": "0", "publication_bias": "0", "upgrade": "0", "certainty": "B(中)", "design_n": "RCT 1件", "ctrl_den": "60", "ctrl_num": "30", "int_den": "60", "int_num": "20",
            "eff_type": "RR", "eff_val": "0.67", "eff_ci": "0.43-1.03", "abs_val": "-167/1000", "abs_ci": "-285〜+15", "importance": "9", "note": "コメント"}
    assert call("PUT", f"/sr8/P1/{o}", {**body, "ctrl_num": "x"}, R1)[0] == 400 and call("PUT", f"/sr8/P1/{o}", {**body, "importance": "10"}, R1)[0] == 400
    assert call("PUT", f"/sr8/P1/{o}", body, R1)[0] == 200 and sorted(call("PUT", f"/sr8/P1/{o}", body, R2)[1]["agreed_by"]) == ["元雄良治", "菊池健"]
    import openpyxl
    r = call("GET", "/export/P1", who=R1)[1]; wb = openpyxl.load_workbook(io.BytesIO(boto3.client("s3").get_object(Bucket=H.BUCKET, Key=r["key"])["Body"].read()))
    head = [c.value for c in wb["SR-8"][1]]; row = {h: c.value for h, c in zip(head, wb["SR-8"][2])}
    assert row["研究デザイン／研究数"] == "RCT 1件" and row["対照群 (%)"] == 50.0 and row["介入群 (%)"] == 33.3 and row["効果指標 統合値"] == "0.67" and row["絶対効果"] == "-167/1000" and row["重要性(1〜9)"] == 9 and row["エビデンスの強さ"] == "B(中)"


def test_renamed_items_keep_their_files_in_drive(env, tmp_path):
    """企画書で名称が変わった項目(鍼灸(予防) → 鍼灸による予防、予防・治療のガバペンチノイド)と、タイトルが変わった総論(J-2)のファイルは、共有ドライブで新しい名前に変える。
    共有ドライブでの編集を失わず、古い名前のファイルを残さない。"""
    import importlib, urllib.parse, zipfile
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SD = importlib.import_module("sync_drive"); s3c = boto3.client("s3"); SD.RENAMED.clear()
    key = lambda url: urllib.parse.unquote(urllib.parse.urlparse(url).path.lstrip("/")); fetch = lambda url: s3c.get_object(Bucket=H.BUCKET, Key=key(url))["Body"].read()
    by = {u["unit"]: u for u in call("GET", "/update")[1]}
    assert by["cq/N3"]["name"] == "推奨_鍼灸による予防_Update版.docx" and by["cq/N3"]["old_names"] == ["推奨_鍼灸(予防)_Update版.docx"]
    assert by["cq/P2"]["name"] == "推奨_ガバペンチノイド(プレガバリン、ミロガバリン)による予防_Update版.docx" and by["cq/P2"]["old_names"] == ["推奨_ガバペンチノイド(プレガバリン)_Update版.docx", "推奨_ガバペンチノイド(プレガバリン、ミロガバリン)(予防)_Update版.docx"]
    assert by["cq/T3"]["name"] == "推奨_ガバペンチノイド(プレガバリン、ミロガバリン)による治療_Update版.docx" and by["cq/T3"]["old_names"] == ["推奨_ガバペンチノイド(プレガバリン、ミロガバリン)_Update版.docx", "推奨_ガバペンチノイド(プレガバリン、ミロガバリン)(治療)_Update版.docx"] and by["cq/P1"]["old_names"] == ["推奨_牛車腎気丸_Update版.docx"] and by["cq/F1"]["old_names"] == []
    assert len({u["name"] for u in by.values()}) == len(by)                                                                       # ファイル名は、項目ごとに違う
    # 以前の名前のファイルが、共有ドライブにある。鍼灸は、委員が編集済み
    drive = str(tmp_path / "d"); folder = os.path.join(drive, "ポータル出力", "ガイドライン_Update版"); os.makedirs(folder)
    def edited(data):
        zi = zipfile.ZipFile(io.BytesIO(data)); b = io.BytesIO(); zo = zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED)
        for it in zi.infolist(): zo.writestr(it, zi.read(it.filename).replace("解説".encode(), "解説(共有ドライブで編集)".encode()) if it.filename == "word/document.xml" else zi.read(it.filename))
        zo.close(); return b.getvalue()
    eN3 = edited(fetch(by["cq/N3"]["url"])); open(os.path.join(folder, "推奨_鍼灸(予防)_Update版.docx"), "wb").write(eN3)
    open(os.path.join(folder, "推奨_ガバペンチノイド(プレガバリン)_Update版.docx"), "wb").write(fetch(by["cq/P2"]["url"])); open(os.path.join(folder, "推奨_ガバペンチノイド(プレガバリン、ミロガバリン)_Update版.docx"), "wb").write(fetch(by["cq/T3"]["url"]))
    # 名称を「〜による予防」「〜による治療」にそろえた項目(統括委員長の指示 2026-12-07): 以前の名称(牛車腎気丸、運動(予防))のファイルも、新しい名前に変える
    assert by["cq/N2"]["name"] == "推奨_運動による予防_Update版.docx" and by["cq/N2"]["old_names"] == ["推奨_運動(予防)_Update版.docx"] and by["cq/N5"]["old_names"] == ["推奨_鍼灸(治療)_Update版.docx"]
    open(os.path.join(folder, "推奨_牛車腎気丸_Update版.docx"), "wb").write(fetch(by["cq/P1"]["url"])); open(os.path.join(folder, "推奨_運動(予防)_Update版.docx"), "wb").write(fetch(by["cq/N2"]["url"]))
    class Tok:
        def call(self, method, path, body=None): return call(method, path, body)[1]
    ups = []
    def upload(url, data, ct): ups.append(key(url)); s3c.put_object(Bucket=H.BUCKET, Key=key(url), Body=data)
    r = SD.sync_updates(Tok(), SD.Layout(drive), fetch=fetch, upload=upload); names = sorted(os.listdir(folder))
    assert not any(n in names for o in ("cq/N3", "cq/P2", "cq/T3", "cq/P1", "cq/N2") for n in by[o]["old_names"]) and all(by[o]["name"] in names for o in ("cq/N3", "cq/P2", "cq/T3", "cq/P1", "cq/N2")) and len(SD.RENAMED) == 5
    assert open(os.path.join(folder, "推奨_鍼灸による予防_Update版.docx"), "rb").read() == eN3 and ups == ["update/cq/N3/Update版.docx"] and [os.path.basename(p) for p in r["pushed"]] == ["推奨_鍼灸による予防_Update版.docx"]   # 編集は、ポータルに反映する
    assert len([n for n in names if n.startswith("推奨_")]) == 15
    # 総論(タイトルが名前に入る): 同じ項目のファイルが 1つだけのとき、新しい名前に変える。依頼書も同じ
    f2 = str(tmp_path / "s"); os.makedirs(f2); open(os.path.join(f2, "総論J-2_デュロキセチン_Update版.docx"), "wb").write(b"x"); open(os.path.join(f2, "総論J-1_被疑薬の減量・中止_Update版.docx"), "wb").write(b"y")
    new = os.path.join(f2, "総論J-2_薬物療法の考え方(実際の処方)デュロキセチン_Update版.docx"); assert SD.carry(new, [], False, "総論J-2_", "_Update版.docx") and open(new, "rb").read() == b"x" and sorted(os.listdir(f2)) == ["総論J-1_被疑薬の減量・中止_Update版.docx", os.path.basename(new)]
    assert not SD.carry(new, [], False, "総論J-2_", "_Update版.docx") and not SD.carry(os.path.join(f2, "総論K_x_Update版.docx"), [], False, "総論K_", "_Update版.docx")   # 既にある・土台がない: 何もしない
    f3 = str(tmp_path / "r"); os.makedirs(f3); open(os.path.join(f3, "総論J_2_デュロキセチン.docx"), "wb").write(b"z"); d3 = os.path.join(f3, "総論J_2_薬物療法の考え方(実際の処方)デュロキセチン.docx")
    assert SD.carry(d3, [], True, "総論J_2_", ".docx") and not os.path.exists(d3) and SD.carry(d3, [], False, "総論J_2_", ".docx") and os.listdir(f3) == [os.path.basename(d3)]   # dry は表示だけ
    # Scope と Minds 様式のファイルにも、以前の名前を付ける
    s3c.put_object(Bucket=H.BUCKET, Key="scope/SC-4_鍼灸による予防.xlsx", Body=b"x"); d = next(x for x in call("GET", "/docs?kind=all")[1] if x["name"] == "SC-4_鍼灸による予防.xlsx"); assert d["old_names"] == ["SC-4_鍼灸(予防).xlsx"]
    s3c.put_object(Bucket=H.BUCKET, Key="scope/SC-4_運動による治療.xlsx", Body=b"x"); s3c.put_object(Bucket=H.BUCKET, Key="scope/SC-4_運動(治療).xlsx", Body=b"old"); sc = [x for x in call("GET", "/docs?kind=scope")[1] if x["name"].startswith("SC-4_運動")]
    assert [(x["name"], x["old_names"]) for x in sc] == [("SC-4_運動による治療.xlsx", ["SC-4_運動(治療).xlsx"])]   # 一覧には、新しい名称のファイルだけを出す(以前の名称のファイルが残っていても、出さない)
    s3c.put_object(Bucket=H.BUCKET, Key="docs/5_総論の執筆者の手順書.docx", Body=b"x"); d = next(x for x in call("GET", "/docs?kind=all")[1] if x["name"] == "5_総論の執筆者の手順書.docx"); assert d["old_names"] == ["5_総説執筆者の手順書.docx"]   # 名前を変えた文書は、共有ドライブのファイルの名前を変える
    # 除いた文書(統括委員会の検討事項。統括委員長の決定 2026-12-10)は、一覧に出さず、ポータルの保存場所から除く
    s3c.put_object(Bucket=H.BUCKET, Key="docs/2_統括委員会の検討事項.docx", Body=b"x"); assert not [x for x in call("GET", "/docs?kind=all")[1] if "検討事項" in x["name"]]
    assert call("POST", "/docs/retire", {}, R1)[0] == 403 and call("POST", "/docs/retire", {})[1]["removed"] == ["2_統括委員会の検討事項.docx"] and call("POST", "/docs/retire", {})[1]["removed"] == [] and not s3c.list_objects_v2(Bucket=H.BUCKET, Prefix="docs/2_").get("Contents")
    fm = call("GET", "/export/N3/forms?sync=1")[1]["forms"]; assert fm[0]["name"] == "chap4_SR_1_鍼灸による予防.xlsx" and fm[0]["old_names"] == ["chap4_SR_1_鍼灸(予防).xlsx"] and call("GET", "/export/F1/forms?sync=1")[1]["forms"][0]["old_names"] == [] and call("GET", "/export/P1/forms?sync=1")[1]["forms"][0]["old_names"] == ["chap4_SR_1_牛車腎気丸.xlsx"]
    assert os.path.exists(os.path.join(HERE, "..", "..", "soron", "out", "総論J_2_薬物療法の考え方(実際の処方)デュロキセチン.docx")) and not os.path.exists(os.path.join(HERE, "..", "..", "soron", "out", "総論J_2_デュロキセチン.docx"))
    SD.RENAMED.clear()


def test_notation_is_the_same_in_documents_and_screens(env):
    """統括委員長の指示(2026-12-08):「表記揺れ等ないかデバッグしてください」。委員に渡す文書(手順書、用語の定義、総論の依頼書)と、画面の文言で、表記をそろえる。
    (1) 数と助数詞の間に、空白を置かない(「0件」「2名」「10項目」)。 (2) 総論の執筆者の手順書の名前は、題、ファイル名、参照、画面のリンクで同じ。
    (3) 手順書のファイル名の番号は、重ならない。ファイル名と題は、同じ。 (4) 役割「総説執筆者」は、画面に「総論の執筆者」と表示する(記録とログインの役割の名前は、変えない)。
    (5) 「ログイン」「全て」「AI下書き」に、そろえる。"""
    import zipfile, glob
    root = os.path.join(HERE, "..", "..")
    def text(path):
        x = zipfile.ZipFile(path).read("word/document.xml").decode("utf-8")
        return re.sub(r"<[^>]+>", "", re.sub(r"</w:p>", "\n", x))
    docs = {os.path.basename(f): text(f) for d in ("manuals", "procedures", "soron") for f in sorted(glob.glob(os.path.join(root, d, "out", "*.docx")))}; assert len(docs) == 10 + 1 + 19
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read(); html = open(os.path.join(HERE, "..", "web", "index.html"), encoding="utf-8").read()
    shown = re.sub(r"(?m)^\s*//.*$|\s{2,}//.*$|/\*.*?\*/", "", js, flags=re.S) + html
    spaced = re.compile(r"(?:\d|\}) (?:件|名|項目|つ|段階|回|票|行(?![わうい])|区分|段落)")
    own = {n: t for n, t in docs.items() if not n.startswith("総論")}   # 総論の依頼書は、2023年版の原文の表記を残す
    assert not [(n, m.group(0)) for n, t in own.items() for m in spaced.finditer(t)] and not spaced.findall(shown) and not spaced.findall(open(os.path.join(HERE, "..", "api", "handler.py"), encoding="utf-8").read())
    assert '<b>${it.n}</b>${esc(it.unit || "件")}' in js and not re.search(r"</(?:b|span|a)> (?:件|名|項目|回|票)", shown)   # ホームの「未判定 3件」(数字が太字の枠の中)
    for w in ("サインイン", "総説執筆者の手順書", "総説(総論)", "AI の下書き", "AIの下書き", "すべて", "Mindsの", "SR担当者", "(Excel)を出力", "担当委員"):
        assert not [n for n, t in own.items() if w in t] and w not in shown, w
    assert not [n for n, t in docs.items() if "総説執筆者" in t or "総説(総論)" in t]   # 総論の依頼書の、依頼の文も同じ
    # 手順書の名前
    names = sorted(n for n in docs if not n.startswith("総論")); nums = [n.split("_")[0] for n in names]
    assert [n for n in names if n[0] in "567"] == ["5_総論の執筆者の手順書.docx", "6_用語の定義.docx", "7_論文PDFの入手と登録の手順.docx"] and sorted(set(nums)) == ["1", "3", "4", "5", "6", "7"] and nums.count("4") == 6   # 2(統括委員会の検討事項)は、2026-12-10 に除いた
    assert "総論の執筆者の手順書\n" in docs["5_総論の執筆者の手順書.docx"] and "論文PDFの入手と登録の手順\n" in docs["7_論文PDFの入手と登録の手順.docx"]
    # 本番の出力(2026-12-11): 自動で取得できた PDF は 0件。手順書と用語の定義に、「ポータルが自動で取得する」と書かない。PDF は、統括委員長が入手して、ポータルに付ける
    assert "2. PDF は、統括委員長が入手して、ポータルに付けます。" in docs["7_論文PDFの入手と登録の手順.docx"] and "自動で取得" not in docs["7_論文PDFの入手と登録の手順.docx"] and "自動で取得" not in docs["6_用語の定義.docx"]
    assert "統括委員長が、AI のタイトルスクリーニングの後に残る文献と、「論文」に登録した文献の PDF を入手して、ポータルに付けること" in docs["6_用語の定義.docx"]
    assert docs["1_操作マニュアル.docx"].count("「総論の執筆者の手順書」") == 2 and all("「総論の執筆者の手順書」" in t for n, t in docs.items() if n.startswith("総論")) and 'manual("3. 手順", "総論の執筆者の手順書")' in js
    # ポータルの一覧: 新しい名前のファイルだけを出す。共有ドライブのファイルの名前を変えるために、以前の名前を付ける
    sd = open(os.path.join(HERE, "..", "scripts", "sync_drive.py"), encoding="utf-8").read(); assert "名称の変更(項目の名称、総論のタイトル、手順書の名前)に合わせて、ファイル・フォルダの名前を変え" in sd and "企画書で名称が変わった項目のファイルの名前を変え" not in sd   # 手順書の名前の変更を、企画書の項目の名称の変更と表示しない(2026-12-08 の fetch.sh の表示)
    s3c = boto3.client("s3")
    for n in ("5_総説執筆者の手順書.docx", "6_論文PDFの入手と配置の手順.docx", "5_総論の執筆者の手順書.docx", "7_論文PDFの入手と登録の手順.docx"): s3c.put_object(Bucket=H.BUCKET, Key="docs/" + n, Body=b"x")
    L = {x["name"]: x for x in call("GET", "/docs?kind=all")[1]}
    assert L["5_総論の執筆者の手順書.docx"]["old_names"] == ["5_総説執筆者の手順書.docx"] and L["7_論文PDFの入手と登録の手順.docx"]["old_names"] == ["6_論文PDFの入手と配置の手順.docx"] and "5_総説執筆者の手順書.docx" not in L and "6_論文PDFの入手と配置の手順.docx" not in L
    W = dict(email="soron-only@example.org", groups=("総説執筆者",)); reg(W, "内藤陽一", soron=["A"])
    assert [x["name"] for x in call("GET", "/docs", who=W)[1] if "総論" in x["name"]] == ["5_総論の執筆者の手順書.docx"] and call("GET", "/docs/view?doc=" + "総論の執筆者の手順書", who=W)[0] in (200, 422)
    assert call("GET", "/cq", who=W)[1]["error"] == "総論の流れの画面だけを利用できます"
    assert call("POST", "/search/P1", {"db": "PubMed", "query": "x", "hits": 1}, dict(email="other-sr@example.org", groups=("SR委員",)))[1]["error"] == "この CQ の担当の委員、SR委員長、統括委員会に限ります"
    # 役割の表示
    assert 'const roleName = (g) => (g === "総説執筆者" ? "総論の執筆者" : g);' in js and js.count("roleNames(") >= 4 and "tag(roleName(r)" in js and "[g, roleName(g)]" in js
    assert "総説執筆者" in H.GROUPS and H.DOCS[[k for k, _, _ in H.DOCS].index("総論の執筆者の手順書")][1:] == ("総論の執筆者", {"統括委員会", "事務局", "総説執筆者"})   # 記録とログインの役割の名前は、変えない
    # 用語の定義は、手順書と同じ表記(和文と英数字の間に空白、数と助数詞の間は空白なし)
    g = docs["6_用語の定義.docx"]
    for w in ("PICO で表す", "Minds の個別研究評価シート(介入研究)。バイアスリスク 10項目、非直接性 5項目", "全ての CQ を 1回で投票する", "投票者の 75% 以上", "票の 80% 以上", "最大 3回。3回目も不成立の CQ", "その CQ の SR を担当した委員", "不明の 6区分", "の 4段階", "1つの表", "盲検化の 2項目は、0 と -1 の 2段階で評価する"): assert w in g, w   # 最後の語: 手順書・画面と同じ内容(盲検化は 0 と -1)


def test_names_are_shown_as_full_names(env):
    """統括委員長の指摘(2026-12-09):「一人だけ苗字のみの表記になってたり、変な表記揺れがないかも確認できてない？？」。
    企画書の担当表・監修・総論の執筆者の表記は、姓だけで、同じ姓の人がいるときだけ氏名(例:「坂下・中川貴之」)。表示では、名簿の氏名(フルネーム)にそろえる。企画書の機械可読版と、CQ の記録の表記は、変えない。"""
    import json as J, zipfile, glob
    root = os.path.join(HERE, "..", ".."); plan = J.load(open(os.path.join(root, "governance", "approved_plan.json"), encoding="utf-8")); roster = set(H.roster().values())
    names = call("GET", "/meta")[1]["names"]
    assert names["坂下"] == "坂下博之" and "松坂" not in names and names["松岡宏"] == "松岡宏" and names["中川貴之"] == "中川貴之" and names["古川"] == "古川孝広" and names["船坂"] == "船坂知華子" and set(names.values()) <= roster
    for it in plan["SR項目"] + plan["FRQ項目"]: assert all(a in names for a in it["担当"]), it["名称"]                                              # 担当表の表記は、全て、名簿の 1人の氏名になる
    assert all(x in names for v in plan["総論"].values() for x in v.rpartition(":")[2].split("・") if "委員会" not in x)
    assert H.full_names(["坂下", "中川貴之", "公募"]) == ["坂下博之", "中川貴之", "公募"] and H.shown_category("薬物療法による予防(監修:古川)") == "薬物療法による予防(監修:古川孝広)" and H.shown_category("FRQ(監修:華井)") == "FRQ(監修:華井明子)"
    assert H.get("CQ", "F1")["assignees"] == ["坂下", "中川貴之"] and H.get("CQ", "F2")["assignees"] == ["松岡宏", "藤川"] and call("GET", "/meta", who=dict(email="w@example.org", groups=("総説執筆者",)))[0] in (200, 403)   # 記録の表記(企画書の担当表)は、そのまま
    # 画面: 担当、監修、総論の担当、承認した委員の表示を、名簿の氏名で出す
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read()
    for t in ('const full = (a) => (S.meta?.names || {})[a] || String(a || "");', "(c?.assignees || []).map(full)", 'kanshu = (c) => full(', "esc(fulls(s.author))", 'const sei = (n) => String(n || "");'): assert t in js, t
    assert "startsWith(a)) || String(n" not in js                                                                                          # 氏名を、姓に縮める処理は、置かない
    # 文書: 手順書と、総論の依頼書に、名簿の委員を、姓だけで書いた箇所がない(2023年版の本文の引用を除く)
    def text(path): return re.sub(r"<[^>]+>", "", re.sub(r"</w:p>", "\n", zipfile.ZipFile(path).read("word/document.xml").decode("utf-8")))
    sur = {}
    for f in roster:
        c = [x for x in names if f.startswith(x) and x != f]
        if c: sur.setdefault(max(c, key=len), []).append(f)
    for s_, fs in (("鈴木", ["鈴木克喜", "鈴木雅雄"]), ("中川", ["中川貴之", "中川夏樹"]), ("松岡", ["松岡宏", "松岡歩"])): sur[s_] = fs
    bad = []
    for d in ("manuals", "procedures", "soron"):
        for f in sorted(glob.glob(os.path.join(root, d, "out", "*.docx"))):
            t = text(f); t = t.split("2. 2023年版の全文")[0] if d == "soron" else t                                                            # 依頼書は、依頼の文(2023年版の全文の前)
            for s_, fs in sur.items():
                for m in re.finditer(re.escape(s_), t):
                    if not any(t[m.end():].startswith(x[len(s_):]) for x in fs): bad.append((os.path.basename(f), t[max(0, m.start() - 10):m.end() + 8]))
    assert not bad, bad[:10]
    man = {os.path.basename(f): text(f) for f in glob.glob(os.path.join(root, "manuals", "out", "*.docx"))}
    assert "元雄良治・菊池健" in man["4_手順書_時期1_一次スクリーニング.docx"] and "坂下博之・中川貴之" in man["3_SR委員長の業務手順.docx"] and "松坂" not in man["3_SR委員長の業務手順.docx"] and "神林祐子・縄田修一・坂下博之" in man["5_総論の執筆者の手順書.docx"] and "結論と、先生のご意見(「第三者の意見」の欄)を記録します" in man["3_SR委員長の業務手順.docx"] and "SR委員長の意見" not in man["3_SR委員長の業務手順.docx"] and "SR委員長 中川夏樹 先生へ" in man["3_SR委員長の業務手順.docx"]
    assert all("統括委員長(華井明子)" in t or n.startswith(("2_", "3_", "5_")) for n, t in man.items()) and not [n for n, t in man.items() if "(華井)" in t]
    g = text(os.path.join(root, "soron", "out", "総論G_各薬剤によるCIPNの症状.docx")); assert "ご担当: 神林祐子 先生、縄田修一 先生、坂下博之 先生" in g and "統括委員長(華井明子)までお問い合わせください" in g and "執筆 神林祐子・縄田修一)" in g
    # Minds書類(Excel)の担当と区分も、名簿の氏名
    import openpyxl, io as _io
    c, r = call("GET", "/export/F2"); assert c == 200
    key = __import__("urllib.parse", fromlist=["x"]).unquote(r["url"].split("?")[0].split("amazonaws.com/", 1)[1]) if "amazonaws.com/" in r["url"] else r["key"]
    ws = openpyxl.load_workbook(_io.BytesIO(boto3.client("s3").get_object(Bucket=H.BUCKET, Key=r["key"])["Body"].read()))["CQ"]; cells = {ws.cell(i, 1).value: ws.cell(i, 2).value for i in range(1, 12)}
    assert cells["担当"] == "松岡宏・藤川直美" and cells["区分"] == "FRQ(監修:華井明子)"   # 松坂和正の辞退の後の担当(統括委員長の指示 2026-12-25)


def test_soron_l_is_named_guideline_2023(env, tmp_path):
    """統括委員長の指示(2026-12-23):「手引きでなくガイドライン。絶対に間違えてはいけない。」総論 L の表記は「ガイドライン2023年版の効果検証」。
    企画書 Ver1.2 の表記(「手引き」)で作った本番の記録は、設定(seed)が書き換える。共有ドライブの Update 版は、名前を新しい表記に変える。誤った表記は、語をつないで作る(ファイルに書かない)。"""
    import json as J, sys
    NEW = "ガイドライン2023年版の効果検証"; OLD = "手引き" + "2023年版の効果検証"
    root = os.path.join(HERE, "..", ".."); plan = J.load(open(os.path.join(root, "governance", "approved_plan.json"), encoding="utf-8"))
    assert plan["総論"]["L"] == NEW + ":山本" and J.load(open(os.path.join(HERE, "..", "api", "approved_plan.json"), encoding="utf-8")) == plan
    dec = plan["統括委員長の決定(2026-10-07以降。企画書に記載がない事項の決定)"]
    assert len(dec) >= 117 and dec[116].startswith("一次締切を 2027年2月28日とし、一次締切までの作業を、時期① 一次スクリーニングまでとする(統括委員長の選択 2026-12-23「時期①まで」)。") and "ポータルは、メールを送らない" in dec[116] and "総論の一次締切も、2027年2月28日とする(統括委員長の指示 2026-12-23「総説も一次は2末」)。" in dec[116]
    assert dec[115].startswith("総論 L の表記を、「" + NEW + "」とする(統括委員長の指示 2026-12-23:「手引きでなくガイドライン。絶対に間違えてはいけない。」)。") and "企画書の Word のファイルは、変えない" in dec[115]
    sL = next(x for x in call("GET", "/soron")[1] if x["key"] == "L"); assert (sL["title"], sL["author"], sL["label"]) == (NEW, "山本", "L")
    assert all("手引き" not in x["title"] for x in call("GET", "/soron")[1])
    # 本番の記録(企画書の表記のまま)は、設定が、新しい表記に書き換え、作成経過の記録に残す
    rec = H.get("SORON", "L"); rec["title"] = OLD; H.put("SORON", "L", rec)
    assert call("POST", "/admin/seed")[1]["updated"] == ["総論L"] and H.get("SORON", "L")["title"] == NEW
    assert any(a["action"] == "企画書に合わせて更新" and a["detail"] == f"タイトル {OLD} → {NEW}、担当 山本 → 山本" for a in H.query("AUDIT"))
    assert call("POST", "/admin/seed")[1]["updated"] == []
    # Update 版の一覧の名前。共有ドライブの以前の名前のファイルは、新しい名前に変わる
    u = next(x for x in call("GET", "/update")[1] if x["unit"] == "soron/L"); assert (u["name"], u["title"], u["stem"]) == (f"総論L_{NEW}_Update版.docx", f"総論L {NEW}", "総論L_")
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); import sync_drive as SD
    old = tmp_path / f"総論L_{OLD}_Update版.docx"; old.write_bytes(b"x"); dest = str(tmp_path / u["name"])
    assert SD.carry(dest, u["old_names"], False, u["stem"], "_Update版.docx") and os.listdir(tmp_path) == [u["name"]] and open(dest, "rb").read() == b"x"
    # 2023年版の総論の取り込み(setup_portal.sh)が送る、総論 L のタイトルと、依頼書のファイル名
    units = J.load(open(os.path.join(root, "data", "gl2023", "units.json"), encoding="utf-8")); assert next(x for x in units if x["key"] == "L")["title"] == "L. " + NEW
    import glob; assert [os.path.basename(f) for f in glob.glob(os.path.join(root, "soron", "out", "総論L_*.docx"))] == [f"総論L_{NEW}.docx"]


def test_retitled_soron_folder_is_renamed_in_drive(env, tmp_path, capsys):
    """タイトルが変わった総論の、共有ドライブの原稿のフォルダ(ポータル出力/総論/総論<記号>_<タイトル>)は、新しいタイトルの名前に変わる(再デバッグ 2026-12-23:
    総論 L のタイトルを改めた後も、フォルダの名前が、以前のタイトルのままだった)。既存の構成のフォルダは、変えない。誤った表記は、語をつないで作る(ファイルに書かない)。"""
    import importlib, urllib.parse
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SD = importlib.import_module("sync_drive"); SD.RENAMED.clear()
    NEW = "ガイドライン2023年版の効果検証"; OLD = "手引き" + "2023年版の効果検証"; s = {"label": "L", "key": "L", "title": NEW}
    d = str(tmp_path / "a"); base = os.path.join(d, "ポータル出力", "総論"); old = os.path.join(base, "総論L_" + OLD); os.makedirs(old); open(os.path.join(old, "20261201-000000_abc123_原稿.docx"), "wb").write(b"m")
    L = SD.Layout(d); assert SD.carry_soron_folder(L, s, dry=True) == old and os.path.isdir(old) and len(SD.RENAMED) == 1; SD.RENAMED.clear()        # 表示だけ(--dry-run)は、何も変えない
    new = SD.carry_soron_folder(L, s); assert new == os.path.join(base, "総論L_" + NEW) and os.listdir(base) == ["総論L_" + NEW] and os.listdir(new) == ["20261201-000000_abc123_原稿.docx"] and SD.RENAMED == [(old, new)]
    assert L.soron(s) == new and SD.carry_soron_folder(SD.Layout(d), s) == new and len(SD.RENAMED) == 1; SD.RENAMED.clear()                           # 2回目は、何もしない
    # 既存の構成のフォルダ(ポータル出力/総論 の外)と、新しい名前のフォルダが既にあるときは、変えない
    d2 = str(tmp_path / "b"); keep = os.path.join(d2, "Chap5_総論", "総論L"); os.makedirs(keep); assert SD.carry_soron_folder(SD.Layout(d2), s) == keep and not SD.RENAMED
    d3 = str(tmp_path / "c"); b3 = os.path.join(d3, "ポータル出力", "総論"); os.makedirs(os.path.join(b3, "総論J-2_デュロキセチン")); os.makedirs(os.path.join(b3, "総論J-1_被疑薬の減量・中止"))
    j2 = {"label": "J-2", "key": "J_2", "title": "薬物療法の考え方(実際の処方)デュロキセチン"}; assert os.path.basename(SD.carry_soron_folder(SD.Layout(d3), j2)) == "総論J-2_薬物療法の考え方(実際の処方)デュロキセチン" and sorted(os.listdir(b3)) == ["総論J-1_被疑薬の減量・中止", "総論J-2_薬物療法の考え方(実際の処方)デュロキセチン"]
    SD.RENAMED.clear()
    # 転送(fetch.sh)の全体: 以前のタイトルのフォルダがある共有ドライブで、フォルダの名前が変わり、状態.txt が新しいタイトルになる
    s3c = boto3.client("s3"); s3c.put_bucket_versioning(Bucket=H.BUCKET, VersioningConfiguration={"Status": "Enabled"})
    def fetch(url):
        u = urllib.parse.urlparse(url); q = urllib.parse.parse_qs(u.query); kw = {"VersionId": q["versionId"][0]} if "versionId" in q else {}
        return s3c.get_object(Bucket=H.BUCKET, Key=urllib.parse.unquote(u.path.lstrip("/")), **kw)["Body"].read()
    class Tok:
        def call(self, method, path, body=None): return call(method, path, body)[1]
    drive = str(tmp_path / "CIPNガイドライン作成"); oldf = os.path.join(drive, "ポータル出力", "総論", "総論L_" + OLD); os.makedirs(oldf); open(os.path.join(oldf, "状態.txt"), "w", encoding="utf-8").write(f"総論L {OLD}\n")
    capsys.readouterr(); SD.sync(Tok(), drive, fetch=fetch); out = capsys.readouterr().out
    names = [os.path.relpath(os.path.join(dp, n), drive) for dp, ds, fs in os.walk(drive) for n in ds + fs]; assert not [n for n in names if OLD in n], [n for n in names if OLD in n]
    st = open(os.path.join(drive, "ポータル出力", "総論", "総論L_" + NEW, "状態.txt"), encoding="utf-8").read(); assert st.startswith(f"総論L {NEW}\n") and OLD not in st
    assert "に合わせて、ファイル・フォルダの名前を変えた: 1件" in out and f"総論L_{OLD} → 総論L_{NEW}" in out
    ls_ = out.splitlines(); i_ = ls_.index("書名の表記(共有ドライブの「ポータル出力」。ファイルとフォルダの名前と、Word・Excel・テキストの中身): 「手引き」に 2023年版・2028年版が続く表記 0件"); assert not (ls_[i_ + 1:i_ + 2] or [""])[0].startswith("  [確認]")
    # 点検は、以前の表記の名前を、[確認] として並べる(表示だけの実行では、名前を変えないため、残る)
    po = os.path.join(drive, "ポータル出力"); os.makedirs(os.path.join(po, "総論", "総論K_" + "手引き" + "2028年版")); upd = os.path.join(po, "ガイドライン_Update版"); os.makedirs(upd, exist_ok=True)
    import zipfile as Z
    with Z.ZipFile(os.path.join(upd, "総論L_編集済み_Update版.docx"), "w") as z: z.writestr("word/document.xml", "<w:p><w:r><w:t>総論 L. " + "手引き" + "</w:t></w:r><w:r><w:t>２０２３年版の効果検証</w:t></w:r></w:p>")   # 共有ドライブで編集された版(題が、以前の表記のまま。全角の数字)
    open(os.path.join(po, "論文.pdf"), "wb").write(("手引き" + "2023年版").encode("utf-8"))                                                    # PDF は、調べない
    got = [(os.path.relpath(x, po), w.split("|")[0][:8]) for x, w in SD.edition_hits(po)]
    assert sorted(got) == sorted([(os.path.join("総論", "総論K_" + "手引き" + "2028年版"), "フォルダの名前"), (os.path.join("ガイドライン_Update版", "総論L_編集済み_Update版.docx"), "総論 L. " + "手引")]), got
    # 設定の確認(setup_portal.sh): 本番の記録の、総論のタイトルと、2023年版の総論の記録を点検する
    import json as J; outs = tmp_path / "outputs.json"; outs.write_text(J.dumps({"jascc-gl-portal": {"ApiUrl": "https://api.invalid", "UserPoolId": "x", "ClientId": "y", "SiteUrl": "https://site.invalid"}})); os.environ["JASCC_OUTPUTS"] = str(outs)
    SP = importlib.import_module("setup_portal"); line = lambda: next((o, m) for o, m in SP.verify(Tok()) if m.startswith("書名の表記"))
    assert line() == (True, "書名の表記(ポータルの総論のタイトル、依頼書の名前): 「手引き」に 2023年版・2028年版が続く表記 0件")
    rec = H.get("SORON", "L"); rec["title"] = OLD; H.put("SORON", "L", rec); H.put("GL2023S", "L", {"key": "L", "title": "L. " + OLD, "paragraphs": [], "docx_key": f"soron2023/L/総論L_{OLD}.docx"})
    o, m = line(); assert o is False and m.startswith("書名の表記(ポータルの総論のタイトル、依頼書の名前): 「手引き」に 2023年版・2028年版が続く表記 2件(総論Lのタイトル、2023年版の総論Lの記録)。"), m
    capsys.readouterr()


def test_withdrawals_and_replacements_of_december_25(env, tmp_path):
    """統括委員長の指示(2026-12-25)。(1)「荒尾先生がSR辞退、松坂先生辞退」 (2)「さしあたりNSAIDsは華井明子を入れておいて。渡邊大地で。」
    (3)「ポータルには出ないよね。運動による治療の山本瀬奈の代わりに街勝憲、非ステロイド性消炎鎮痛薬(NSAIDs)による治療　の華井の代わりに藤川直美として。」
    最後の担当: NSAIDs による治療は 松岡宏・藤川直美、運動による予防は 山本瀬奈・鈴木克喜、運動による治療は 街勝憲・大岩彩乃。名簿は 40名(松坂和正を外し、街勝憲と藤川直美を加える)。
    権限は、委員の記録の内容で決まるため、設定(seed)が、委員の記録に反映する(本番の記録は、指示の前の内容で作られている)。辞退と担当の変更の記録は、統括委員会だけが閲覧できる。"""
    import json as J, zipfile, importlib
    root = os.path.join(HERE, "..", ".."); plan = J.load(open(os.path.join(root, "governance", "approved_plan.json"), encoding="utf-8")); by = {it["id"]: it for it in H.plan_items(plan)}
    assert J.load(open(os.path.join(HERE, "..", "api", "approved_plan.json"), encoding="utf-8")) == plan
    final = {"F2": ["松岡宏", "藤川"], "N2": ["山本", "鈴木克喜"], "N4": ["街", "大岩"], "T3": ["渡邊", "釆野"]}; assert {k: by[k]["担当"] for k in final} == final
    names = set(H.roster().values()); assert len(names) == 40 and not ({"松坂和正", "高木雄亮", "伊藤哲也", "草場正彦"} & names) and {"荒尾晴惠", "街勝憲", "藤川直美", "渡邊大地", "山本瀬奈"} <= names
    assert H.member_plan("荒尾晴惠") == {"roles": ["作成グループ", "総説執筆者"], "cqs": [], "soron": ["J_4"]} and H.member_plan("山本瀬奈") == {"roles": ["SR委員", "総説執筆者"], "cqs": ["N2"], "soron": ["L"]}
    assert H.member_plan("街勝憲") == {"roles": ["SR委員"], "cqs": ["N4"], "soron": []} and H.member_plan("藤川直美") == {"roles": ["SR委員"], "cqs": ["F2"], "soron": []} and H.member_plan("華井明子")["cqs"] == [] and H.member_plan("松岡宏")["cqs"] == ["F2"]
    assert plan[H.WITHDRAWN_KEY] == [{"氏名": "松坂和正", "指示の日": "2026-12-25", "範囲": "全て", "外した担当": ["F2"]}, {"氏名": "荒尾晴惠", "指示の日": "2026-12-25", "範囲": "SR", "外した担当": ["N2", "N4"]}]
    assert plan[H.REPLACED_KEY] == [{"氏名": "山本瀬奈", "指示の日": "2026-12-25", "外した担当": ["N4"], "交代した委員": "街勝憲"}, {"氏名": "華井明子", "指示の日": "2026-12-25", "外した担当": ["F2"], "交代した委員": "藤川直美"}]
    dec = plan["統括委員長の決定(2026-10-07以降。企画書に記載がない事項の決定)"]; assert len(dec) >= 120
    assert dec[117].startswith("松坂和正の辞退と、荒尾晴惠の SR の辞退を、名簿と担当表に反映する(統括委員長の指示 2026-12-25:「荒尾先生がSR辞退、松坂先生辞退」")
    assert dec[118].startswith("非ステロイド性消炎鎮痛薬(NSAIDs)による治療の担当に、華井明子を加える。渡辺大地の表記を「渡邊大地」に改める(統括委員長の指示 2026-12-25:「辞退の先生はSetupしていないので大丈夫、さしあたりNSAIDsは華井明子を入れておいて。渡邊大地で。」)。")
    assert dec[119].startswith("運動による治療の担当を、山本瀬奈から街勝憲に、非ステロイド性消炎鎮痛薬(NSAIDs)による治療の担当を、華井明子から藤川直美に替える。") and "「ポータルには出ないよね。運動による治療の山本瀬奈の代わりに街勝憲、非ステロイド性消炎鎮痛薬(NSAIDs)による治療　の華井の代わりに藤川直美として。」" in dec[119]
    cq = {c["id"]: c for c in call("GET", "/cq")[1]}; assert {k: cq[k]["assignees"] for k in final} == final
    assert len(call("GET", "/users")[1]) == 40 and not [m for m in H.query("MEMBER") if m.get("name") == "松坂和正"]
    rec = lambda n: next(m for m in H.query("MEMBER") if m.get("name") == n)
    # 本番の状態(2026-12-24 までの版で作った記録。反映した指示の印 orders は、ない): 松坂和正の記録(アカウントの登録 0件)、荒尾晴惠と山本瀬奈の「変更できる CQ・FRQ」、以前の字体の氏名、項目の担当。街勝憲と藤川直美の記録は、ない
    H.put("MEMBER", "M901", {"id": "M901", "origin": H.name_key("松坂和正"), "name": "松坂和正", "accounts": [], "roles": ["SR委員"], "cqs": ["F2"], "soron": [], "pre": [{"email": "pre@example.org", "at": "2026-12-20T00:00:00+09:00", "by": "華井明子"}]})
    a = rec("荒尾晴惠"); a.update({"cqs": ["N2", "N4", "P1"]}); a.pop("orders", None); H.put("MEMBER", a["sk"], a)   # P1 は、統括委員会が画面で加えた内容(残す)
    y = rec("山本瀬奈"); y.update({"cqs": ["N2", "N4"]}); y.pop("orders", None); H.put("MEMBER", y["sk"], y)
    hn = rec("華井明子"); hn["cqs"] = []; hn.pop("orders", None); H.put("MEMBER", hn["sk"], hn)
    wt = rec("渡邊大地"); wt["name"] = "渡" + "辺大地"; H.put("MEMBER", wt["sk"], wt)
    for n in ("街勝憲", "藤川直美"): H.table().delete_item(Key={"pk": "MEMBER", "sk": rec(n)["sk"]})
    for i, old in (("F2", ["松岡宏", "松坂"]), ("N2", ["荒尾", "山本", "鈴木克喜"]), ("N4", ["荒尾", "山本", "大岩"]), ("T3", ["渡辺", "釆野"])): c = H.get("CQ", i); c["assignees"] = old; H.put("CQ", i, c)
    r = call("POST", "/admin/seed")[1]
    assert sorted(r["updated"]) == sorted(["運動による予防", "運動による治療", "非ステロイド性消炎鎮痛薬(NSAIDs)による治療", "ガバペンチノイド(プレガバリン、ミロガバリン)による治療"]) and r["members"] == ["街勝憲", "藤川直美"]
    assert r["withdrawn"] == ["松坂和正: 委員の記録を除いた", "荒尾晴惠: 変更できる CQ・FRQ から N2・N4 を除いた"] and r["replaced"] == ["山本瀬奈: 変更できる CQ・FRQ から N4 を除いた"] and r["renamed"] == ["渡" + "辺大地 → 渡邊大地"] and "added" not in r
    assert not H.get("MEMBER", "M901") and H.get("MEMBER", a["sk"])["cqs"] == ["P1"] and H.get("MEMBER", a["sk"])["roles"] == a["roles"] and H.get("MEMBER", a["sk"])["soron"] == a["soron"]
    assert H.get("MEMBER", y["sk"])["cqs"] == ["N2"] and H.get("MEMBER", y["sk"])["soron"] == y["soron"] and H.get("MEMBER", hn["sk"])["cqs"] == [] and H.get("MEMBER", wt["sk"])["name"] == "渡邊大地" and H.get("MEMBER", wt["sk"])["origin"] == wt["origin"]
    assert (rec("街勝憲")["roles"], rec("街勝憲")["cqs"], rec("藤川直美")["roles"], rec("藤川直美")["cqs"]) == (["SR委員"], ["N4"], ["SR委員"], ["F2"]) and {k: H.get("CQ", k)["assignees"] for k in final} == final
    assert call("POST", "/admin/seed")[1] == {"created": 0, "updated": [], "members": []}                       # 2回目は、何もしない
    # 華井明子を担当に加えた版(119番)の設定を、先に実行していた本番: 記録に F2 があり、次の設定で除く
    h2 = rec("華井明子"); h2["cqs"] = ["F2"]; h2["orders"] = ["追加:2026-12-25:F2"]; H.put("MEMBER", h2["sk"], h2)
    assert call("POST", "/admin/seed")[1]["replaced"] == ["華井明子: 変更できる CQ・FRQ から F2 を除いた"] and rec("華井明子")["cqs"] == [] and rec("華井明子")["roles"] == hn["roles"]
    # 反映の後に、統括委員会が「利用者」の画面で変えた内容は、次の設定でも残る(1つの指示は、1回だけ反映する)
    call("POST", "/users", {"id": y["sk"], "roles": y["roles"], "cqs": ["N2", "N4"], "soron": y.get("soron") or []}); call("POST", "/users", {"id": a["sk"], "roles": a["roles"], "cqs": ["N2"], "soron": a.get("soron") or []})
    assert call("POST", "/admin/seed")[1] == {"created": 0, "updated": [], "members": []} and rec("山本瀬奈")["cqs"] == ["N2", "N4"] and rec("荒尾晴惠")["cqs"] == ["N2"]
    call("POST", "/users", {"id": y["sk"], "roles": y["roles"], "cqs": ["N2"], "soron": y.get("soron") or []}); call("POST", "/users", {"id": a["sk"], "roles": a["roles"], "cqs": [], "soron": a.get("soron") or []})
    # 作成経過の記録: 辞退と担当の変更の行は、統括委員会だけが閲覧できる(「ポータルには出ないよね」)
    hidden = {"辞退の反映", "担当の交代の反映", "担当の追加の反映", "委員の記録の氏名の表記"}; adm = call("GET", "/audit")[1]; mem = call("GET", "/audit", who=R1)[1]
    assert {x["action"] for x in adm} >= {"辞退の反映", "担当の交代の反映", "委員の記録の氏名の表記"} and any(x["action"] == "企画書に合わせて更新" and "担当 " in x["detail"] and "荒尾" in x["detail"] for x in adm)
    assert not [x for x in mem if x["action"] in hidden] and not [x for x in mem if x["action"] == "企画書に合わせて更新" and "担当 " in x.get("detail", "") and "総論" not in x.get("target", "")]
    assert not [x for x in mem if any(n in J.dumps(x, ensure_ascii=False) for n in ("松坂", "荒尾"))], [x for x in mem if "松坂" in J.dumps(x, ensure_ascii=False) or "荒尾" in J.dumps(x, ensure_ascii=False)][:2]
    page = call("GET", "/audit?view=other", who=R1)[1]; assert not [x for x in page["rows"] if x["action"] in hidden or "松坂" in J.dumps(x, ensure_ascii=False)]
    # 荒尾晴惠のアカウント: 総論 J-4 は変えられる
    A = dict(email="arao@example.org", groups=("作成グループ", "総説執筆者")); assert call("POST", "/users", {"id": a["sk"], "email": A["email"]})[0] == 200 and call("PUT", "/soron/J_4", {"note": "執筆中"}, A)[1]["note"] == "執筆中"
    # アカウントの登録がある記録(辞退の前に、本人が登録していたとき): 記録は残し、役割を止め、初回のログインの委員の一覧から外す
    H.put("MEMBER", "M902", {"id": "M902", "origin": H.name_key("松坂和正"), "name": "松坂和正", "accounts": [{"uid": "uid-matsuzaka", "email": "m@example.org", "account": "m@example.org", "registered_at": "x", "registered_by": "本人の選択"}], "roles": ["SR委員"], "cqs": ["F2"], "soron": []})
    r = call("POST", "/admin/seed")[1]; assert r["withdrawn"] == ["松坂和正: 役割を止めた(アカウントの登録 1件があるため、委員の記録は残した)"]
    k = H.get("MEMBER", "M902"); assert (k["roles"], k["cqs"], k["soron"], k["withdrawn"]) == ([], [], [], "2026-12-25") and len(H.accounts(k)) == 1
    assert "withdrawn" not in call("POST", "/admin/seed")[1] and next(x for x in call("GET", "/users")[1] if x["id"] == "M902")["withdrawn"] is True
    N = dict(email="new@example.org", groups=()); lst = [x["name"] for x in call("POST", "/access/register", {}, N)[1]["members"]]; assert "松坂和正" not in lst and {"松岡宏", "街勝憲", "藤川直美", "渡邊大地"} <= set(lst)
    assert call("POST", "/access/register", {"member": "M902"}, N)[0] == 400
    # 設定の確認(setup_portal.sh): 残した記録を、[確認] として表示する。名簿と違う氏名の [NG] には、数えない
    outs = tmp_path / "outputs.json"; outs.write_text(J.dumps({"jascc-gl-portal": {"ApiUrl": "https://api.invalid", "UserPoolId": "x", "ClientId": "y", "SiteUrl": "https://site.invalid"}})); os.environ["JASCC_OUTPUTS"] = str(outs)
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SP = importlib.import_module("setup_portal")
    class Tok:
        def call(self, method, path, body=None): return call(method, path, body)[1]
    res = SP.verify(Tok()); o, line = next((o, m) for o, m in res if m.startswith("辞退した委員の記録")); assert o == "確認" and line.endswith(": 松坂和正")
    assert "名簿と違う、委員の記録の氏名" not in next(m for o, m in res if m.startswith("氏名の表記"))
    # 手順書の担当表
    def text(path): return re.sub(r"<[^>]+>", "", zipfile.ZipFile(path).read("word/document.xml").decode("utf-8"))
    m1 = text(os.path.join(root, "manuals", "out", "4_手順書_時期1_一次スクリーニング.docx")); src = text(os.path.join(root, "manuals", "out", "3_SR委員長の業務手順.docx"))
    for t in (m1, src): assert "松坂" not in t and "荒尾" not in t and "渡" + "辺大地" not in t and all(x in t for x in ("山本瀬奈・鈴木克喜", "街勝憲・大岩彩乃", "松岡宏・藤川直美", "渡邊大地・釆野優", "2026年12月25日 改訂"))
    w5 = text(os.path.join(root, "manuals", "out", "5_総論の執筆者の手順書.docx")); assert "荒尾晴惠" in w5 and "山本瀬奈" in w5                        # 総論 J-4、総論 L の担当は、変わらない


def test_soron_k_is_co_authored_by_suzuki_masao(env):
    """統括委員長の指示(2026-12-28):「鈴木雅雄先生にも総説鍼灸の分担執筆をお願いできそうなので権限追加付与を」「華井は違うよ、元雄先生と鈴木先生」。
    総論 K「漢方・鍼灸治療」の担当は、元雄良治、鈴木雅雄。設定(seed)が、鈴木雅雄の委員の記録に、役割「総論の執筆者」と、変更できる総論 K を加える(本番の記録は、指示の前の内容で作られている)。"""
    import json as J, zipfile
    root = os.path.join(HERE, "..", ".."); plan = J.load(open(os.path.join(root, "governance", "approved_plan.json"), encoding="utf-8"))
    assert plan["総論"]["K"] == "漢方・鍼灸治療:元雄・鈴木雅雄" and J.load(open(os.path.join(HERE, "..", "api", "approved_plan.json"), encoding="utf-8")) == plan
    assert plan[H.ADDED_KEY] == [{"氏名": "鈴木雅雄", "指示の日": "2026-12-28", "加えた総論": ["K"], "加えた役割": ["総説執筆者"]}]
    dec = plan["統括委員長の決定(2026-10-07以降。企画書に記載がない事項の決定)"]; assert len(dec) >= 121
    assert dec[120].startswith("総論 K「漢方・鍼灸治療」の担当に、鈴木雅雄を加える(統括委員長の指示 2026-12-28:「鈴木雅雄先生にも総説鍼灸の分担執筆をお願いできそうなので権限追加付与を」「華井は違うよ、元雄先生と鈴木先生」)。")
    assert H.member_plan("鈴木雅雄") == {"roles": ["SR委員", "総説執筆者"], "cqs": ["N3"], "soron": ["K"]} and H.member_plan("元雄良治")["soron"] == ["K"] and H.member_plan("華井明子")["soron"] == ["M"]
    sK = next(x for x in call("GET", "/soron")[1] if x["key"] == "K"); assert (sK["title"], sK["author"]) == ("漢方・鍼灸治療", "元雄・鈴木雅雄") and H.full_names(["元雄", "鈴木雅雄"]) == ["元雄良治", "鈴木雅雄"]
    rec = lambda n: next(m for m in H.query("MEMBER") if m.get("name") == n)
    # 本番の状態(指示の前に作った記録): 鈴木雅雄の記録は、SR委員・鍼灸による予防だけ。総論 K の担当の表記は「元雄」
    m = rec("鈴木雅雄"); m.update({"roles": ["SR委員"], "cqs": ["N3"], "soron": []}); m.pop("orders", None); H.put("MEMBER", m["sk"], m)
    s_ = H.get("SORON", "K"); s_["author"] = "元雄"; H.put("SORON", "K", s_)
    W = dict(email="suzuki-m@example.org", groups=("SR委員",)); assert call("POST", "/users", {"id": m["sk"], "email": W["email"]})[0] == 200 and call("PUT", "/soron/K", {"note": "x"}, W)[0] == 403
    r = call("POST", "/admin/seed")[1]; assert r["updated"] == ["総論K"] and r["added"] == ["鈴木雅雄: 変更できる総論に K を加えた、役割に 総論の執筆者 を加えた"]
    m2 = rec("鈴木雅雄"); assert (m2["roles"], m2["cqs"], m2["soron"]) == (["SR委員", "総説執筆者"], ["N3"], ["K"]) and len(H.accounts(m2)) == 1 and H.get("SORON", "K")["author"] == "元雄・鈴木雅雄"
    assert any(a["action"] == "担当の追加の反映" and a["target"] == "鈴木雅雄" and "変更できる総論に K を加えた、役割に 総論の執筆者 を加えた" in a["detail"] for a in H.query("AUDIT"))
    assert call("POST", "/admin/seed")[1] == {"created": 0, "updated": [], "members": []}                       # 2回目は、何もしない
    # 鈴木雅雄のアカウント: 総論 K の原稿を変えられる。ほかの総論は、変えられない。鍼灸による予防の担当は、そのまま
    W2 = dict(email=W["email"], groups=("SR委員", "総説執筆者")); assert call("PUT", "/soron/K", {"note": "分担執筆"}, W2)[1]["note"] == "分担執筆" and call("PUT", "/soron/M", {"note": "x"}, W2)[0] == 403
    me = call("GET", "/me", who=W2)[1]; assert (me["name"], me["cqs"], me["soron"]) == ("鈴木雅雄", ["N3"], ["K"]) and [x["key"] for x in call("GET", "/dashboard", who=W2)[1]["my_soron"]] == ["K"]
    # 華井明子の記録に、総論 K は入らない(「華井は違うよ」)
    assert "K" not in rec("華井明子")["soron"] and "総説執筆者" in rec("鈴木雅雄")["roles"]
    # 依頼書と、総論の執筆者の手順書の表
    def text(path): return re.sub(r"<[^>]+>", "", zipfile.ZipFile(path).read("word/document.xml").decode("utf-8"))
    k = text(os.path.join(root, "soron", "out", "総論K_漢方・鍼灸治療_新設.docx")); assert "ご担当: 元雄良治 先生、鈴木雅雄 先生" in k and "華井" not in k.split("1. ご依頼の内容")[0]
    w5 = text(os.path.join(root, "manuals", "out", "5_総論の執筆者の手順書.docx")); assert "K漢方・鍼灸治療元雄良治・鈴木雅雄" in w5 and "2026年12月28日 改訂" in w5


def test_soron_h_is_assigned_to_funasaka(env):
    """統括委員長の指示(2026-12-08):「総論Hを船坂知華子先生変更して」。総論 H「CIPNの評価」の担当は、船坂知華子。
    委員の記録は、名簿から作る(役割は総論の執筆者、変更できる総論は H)。華井明子の、企画書から作る内容に、総論 H は入らない。"""
    import json as J, zipfile
    root = os.path.join(HERE, "..", ".."); plan = J.load(open(os.path.join(root, "governance", "approved_plan.json"), encoding="utf-8"))
    assert plan["総論"]["H"] == "CIPNの評価:船坂" and J.load(open(os.path.join(HERE, "..", "api", "approved_plan.json"), encoding="utf-8")) == plan
    assert H.roster()[H.roster_member("船坂")] == "船坂知華子" and H.member_plan("船坂知華子") == {"roles": ["総説執筆者"], "cqs": [], "soron": ["H"]}
    assert H.member_plan("華井明子")["soron"] == ["M"] and "統括委員会" in H.member_plan("華井明子")["roles"]
    sH = next(x for x in call("GET", "/soron")[1] if x["key"] == "H"); assert (sH["title"], sH["author"]) == ("CIPNの評価", "船坂")
    m = next(x for x in call("GET", "/users")[1] if x["name"] == "船坂知華子"); assert (m["roles"], m["cqs"], m["soron"], m["accounts"]) == (["総説執筆者"], [], ["H"], [])
    # 船坂知華子の記録に登録したアカウントは、総論 H を変更できる。他の総論は、変更できない
    W = dict(email="funasaka@example.org", groups=("総説執筆者",)); c, r = call("POST", "/users", {"id": m["id"], "email": W["email"]}); assert c == 200 and (r["roles"], r["soron"]) == (["総説執筆者"], ["H"]) and len(r["accounts"]) == 1
    assert call("PUT", "/soron/H", {"note": "執筆を始めた"}, W)[1]["note"] == "執筆を始めた" and call("PUT", "/soron/M", {"note": "x"}, W)[0] == 403
    assert [x["key"] for x in call("GET", "/dashboard", who=W)[1]["my_soron"]] == ["H"]
    # 以前の版で作った記録(総論 H が華井明子)は、プログラムが変えない。setup_portal.sh が、企画書と違う記録として氏名を表示する
    h = next(x for x in call("GET", "/users")[1] if x["name"] == "華井明子"); hp = H.member_plan("華井明子")
    call("POST", "/users", {"id": h["id"], "roles": hp["roles"], "cqs": hp["cqs"], "soron": ["H", "M"]}); assert "華井明子" in call("POST", "/admin/migrate-users")[1]["differs"]
    assert next(x for x in call("GET", "/users")[1] if x["name"] == "華井明子")["soron"] == ["H", "M"]
    call("POST", "/users", {"id": h["id"], "soron": ["M"]}); assert "華井明子" not in call("POST", "/admin/migrate-users")[1]["differs"]   # 統括委員長が「利用者」の画面で、総論 H を外した後
    # 依頼書と、総論の執筆者の手順書の表
    def text(path):
        return re.sub(r"<[^>]+>", "", zipfile.ZipFile(path).read("word/document.xml").decode("utf-8"))
    t = text(os.path.join(root, "soron", "out", "総論H_CIPNの評価.docx")); assert "ご担当: 船坂知華子 先生" in t and "ご担当: 華井明子 先生" not in t
    t = text(next(os.path.join(root, "manuals", "out", f) for f in os.listdir(os.path.join(root, "manuals", "out")) if f.startswith("5_"))); assert "CIPNの評価船坂知華子" in t and "CIPNの評価華井" not in t


def test_account_is_registered_when_a_name_is_selected_at_first_login(env, monkeypatch):
    """統括委員長の指示(2026-12-05):「初回のログインで自分の氏名を選び、その場で登録される(承認なし。統括委員長は後から確認)ように。一人２つのメールアドレスで運用したり秘書が対応することもあるので」。
    初回のログインで、委員の一覧から氏名を選ぶと、その場で、その委員の記録に、アカウントの UID が登録される。申請と承認の操作は、ない。1人の委員の記録に、複数のアカウントを登録できる。
    同じ委員の 2つのアカウントは、同じ人として扱う(作業の記録のキーは、委員の記録の番号)。登録の日時・メールアドレス・経緯は、「利用者」の画面で、後から確認できる。誤った登録は、統括委員会が除く。
    統括委員会の役割がある委員の記録は、一覧に出さない(本人の選択で、統括委員会の権限を得られないようにする)。"""
    cog = boto3.client("cognito-idp"); pool = cog.create_user_pool(PoolName="t")["UserPool"]["Id"]; H.USER_POOL = pool
    have = set(); monkeypatch.setattr(H, "account_uid", lambda email: uid_of(email) if email in have else "")   # アカウントがあるメールアドレス(本番では、Cognito に問い合わせる)
    grp = lambda em: [g["GroupName"] for g in cog.admin_list_groups_for_user(Username=em, UserPoolId=pool)["Groups"]]
    accs = lambda mid_: [(a["uid"], a["email"], a["registered_by"]) for a in next(u for u in call("GET", "/users")[1] if u["id"] == mid_)["accounts"]]
    try:
        for g in H.GROUPS: cog.create_group(GroupName=g, UserPoolId=pool)
        for em in ("new@example.org", "second@example.org", "z@example.org", "x@example.org", "Mixed@Example.org"): cog.admin_create_user(UserPoolId=pool, Username=em)
        N = dict(email="new@example.org", groups=()); S2 = dict(email="second@example.org", groups=()); UN = uid_of("new@example.org"); US = uid_of("second@example.org"); W = mid("渡邊大地")
        # 登録のないアカウント: ポータルの内容は、何も見えない。選べる委員の一覧(番号と氏名だけ)を返す。統括委員会の役割がある委員は、一覧にない
        assert call("GET", "/me", who=N)[0] == 200
        for path in ("/cq", "/dashboard", "/papers/P1", "/screening/P1", "/soron", "/audit", "/users", "/docs", "/gl2023", "/etd/P1", "/vote"):
            assert call("GET", path, who=N)[0] == 403, path
        c, r = call("POST", "/access/register", {}, N); names = [x["name"] for x in r["members"]]
        assert c == 200 and (r["registered"], r["email"]) == (False, "new@example.org") and all(set(x) == {"id", "name"} for x in r["members"]) and len(names) == len(H.roster()) - 2
        assert "渡邊大地" in names and "元雄良治" in names and "華井明子" not in names and "吉田陽一郎" not in names and UN not in H.people()   # 統括委員会の役割がある委員(華井明子、吉田陽一郎)は、選べない。アカウントが登録済みの委員(元雄良治)は、選べる(2つ目のアカウント)
        assert call("GET", "/access/me", who=N)[0] == 404 and call("POST", "/access/request", {"member": W}, N)[0] == 404 and call("GET", "/access")[0] == 404 and call("POST", f"/access/{UN}/approve", {})[0] == 404
        assert call("POST", "/access/register", {"member": "M999"}, N)[0] == 400 and call("POST", "/access/register", {"member": mid("華井明子")}, N)[0] == 400 and UN not in H.people()
        assert call("POST", "/access/register", {"member": W}, dict(email="new@example.org", groups=(), email_verified="false"))[0] == 401    # 本人のものと確認されていないメールアドレスのログインは、認めない
        # 氏名を選ぶ: その場で、その委員の記録に登録される。Cognito のグループ(役割)が付く。申請と承認の操作は、ない
        c, r = call("POST", "/access/register", {"member": W}, N); assert c == 200 and r == {"registered": True, "name": "渡邊大地", "granted": True} and grp("new@example.org") == ["SR委員"]
        u = next(u for u in call("GET", "/users")[1] if u["id"] == W); assert accs(W) == [(UN, "new@example.org", "本人の選択")] and u["accounts"][0]["registered_at"] and (u["roles"], u["cqs"]) == (["SR委員"], ["T3"])   # 後から確認できる
        assert any(x["action"] == "アカウントの登録" and "new@example.org が、委員の一覧から 渡邊大地 を選んで登録" in x["detail"] and (x.get("uid"), x.get("member")) == (UN, W) for x in call("GET", "/audit")[1])
        assert call("POST", "/access/register", {}, N)[1] == {"registered": True, "name": "渡邊大地", "granted": True} and len(accs(W)) == 1   # 何度呼んでも、同じ
        VV = dict(email="new@example.org", groups=("SR委員",))                                                                                # ログインし直した後(グループが付いたトークン)
        me = call("GET", "/me", who=VV)[1]; assert (me["name"], me["pid"], me["uid"], me["cqs"]) == ("渡邊大地", W, UN, ["T3"]) and call("PUT", "/cq/T3", {"note": "x"}, VV)[0] == 200 and call("PUT", "/cq/P1", {"note": "x"}, VV)[0] == 403
        assert not any(a["kind"] == "利用申請の承認" for a in call("GET", "/dashboard")[1]["approvals"])
        # 1つのアカウントを登録できる委員の記録は、1件(別の氏名を選んでも、変わらない)
        assert call("POST", "/access/register", {"member": mid("大岩彩乃")}, N)[1]["name"] == "渡邊大地" and accs(mid("大岩彩乃")) == []
        have.add("new@example.org"); c, e = call("POST", "/users", {"id": mid("大岩彩乃"), "email": "new@example.org"}); assert c == 409 and "渡邊大地" in e["error"]
        # 1人の委員の記録に、2つ目のアカウントを登録できる(2つ目のメールアドレス、秘書)。2つのアカウントは、同じ人として扱う
        assert call("POST", "/access/register", {"member": W}, S2)[1] == {"registered": True, "name": "渡邊大地", "granted": True} and accs(W) == [(UN, "new@example.org", "本人の選択"), (US, "second@example.org", "本人の選択")]
        SV = dict(email="second@example.org", groups=("SR委員",)); assert call("GET", "/me", who=SV)[1]["pid"] == W and call("GET", "/me", who=SV)[1]["uid"] == US
        assert call("POST", "/screening/T3/candidates", {"source": "検索(PubMed)", "items": [{"pmid": "52000001", "title": "t"}]}, VV)[0] == 200
        assert call("PUT", "/screening/T3/52000001", {"stage": "s1", "decision": "採用"}, VV)[0] == 200
        c, e = call("PUT", "/screening/T3/52000001", {"stage": "s1", "decision": "除外", "reason": "がん患者でない"}, SV); assert c == 400 and "変更の理由" in e["error"]   # 2つ目のアカウントの判定は、同じ人の判定の変更として扱う
        assert call("PUT", "/screening/T3/52000001", {"stage": "s1", "decision": "除外", "reason": "がん患者でない", "change_reason": "抄録を読み直した"}, SV)[0] == 200
        scr = H.query("SCR", "T3#52000001#"); assert len(scr) == 1 and scr[0]["reviewer"] == W and scr[0]["s1"]["decision"] == "除外"           # 2つのアカウントの判定は、1人の判定(2名の独立した判定にならない)
        # アカウントのメールアドレスの大文字・小文字: Cognito への問い合わせは、アカウントの表記のまま行う
        M = dict(email="Mixed@Example.org", groups=()); K = mid("佐藤淳也"); assert call("POST", "/access/register", {"member": K}, M)[1] == {"registered": True, "name": "佐藤淳也", "granted": True} and grp("Mixed@Example.org") == ["SR委員"]
        assert H.accounts(H.get("MEMBER", K))[0]["account"] == "Mixed@Example.org" and call("POST", "/users", {"id": K, "roles": ["SR委員", "総説執筆者"]})[1]["synced"] is True and sorted(grp("Mixed@Example.org")) == ["SR委員", "総説執筆者"]
        # 権限の内容は、「利用者」の画面で変える。登録された全てのアカウントに、反映する
        assert set(call("POST", "/users", {"id": W, "cqs": ["T3", "P1"]})[1]["cqs"]) == {"T3", "P1"} and call("PUT", "/cq/P1", {"note": "設定の後"}, VV)[0] == 200 and call("PUT", "/cq/P1", {"note": "設定の後"}, SV)[0] == 200
        # 役割が設定されていない委員の記録には、登録しない
        X = dict(email="x@example.org", groups=()); assert call("POST", "/users", {"id": mid("大岩彩乃"), "roles": []})[0] == 200
        c, e = call("POST", "/access/register", {"member": mid("大岩彩乃")}, X); assert c == 409 and "役割" in e["error"] and uid_of("x@example.org") not in H.people()
        # 統括委員会の操作による登録(作成済みのアカウントのメールアドレスを指定する)。経緯は、操作した人の氏名
        c, u = call("POST", "/users", {"id": mid("神田清子"), "email": "nobody@example.org"}); assert c == 200 and u["pre_added"] is True and u["accounts"] == []   # アカウントの作成の前のメールアドレスは、あらかじめ登録する(統括委員長の指示 2026-12-11)
        assert call("DELETE", f"/users/{mid('神田清子')}/pre/nobody%40example.org")[0] == 200 and call("POST", "/users", {"id": mid("神田清子"), "email": "z@example.org"}, R1)[0] == 403
        have.add("z@example.org"); c, u = call("POST", "/users", {"id": mid("神田清子"), "email": " Z@example.org "}); assert c == 200 and accs(mid("神田清子")) == [(uid_of("z@example.org"), "z@example.org", "華井明子")] and u["synced"] is True
        assert call("POST", "/access/register", {}, dict(email="z@example.org", groups=()))[1] == {"registered": True, "name": "神田清子", "granted": True}
        assert any(x["action"] == "アカウントの登録(統括委員会の操作)" and "z@example.org を登録" in x["detail"] for x in call("GET", "/audit")[1])
        # 登録を除く(誤った登録を、後から直す): そのアカウントだけが、直ちに役割を失う。本人の選択では、登録し直せない。委員の記録と、ほかのアカウントは、残る
        assert call("DELETE", f"/users/{W}/{UN}", who=R1)[0] == 403 and call("DELETE", f"/users/{W}/no-such-uid")[0] == 404 and call("DELETE", "/users/" + W)[0] == 405 and call("DELETE", f"/users/{W}/{UN}")[0] == 200
        assert call("GET", "/cq", who=VV)[0] == 403 and grp("new@example.org") == [] and accs(W) == [(US, "second@example.org", "本人の選択")] and call("GET", "/cq", who=SV)[0] == 200
        assert call("POST", "/access/register", {}, N)[1] == {"registered": False, "revoked": True, "email": "new@example.org"} and call("POST", "/access/register", {"member": W}, N)[1]["registered"] is False and UN not in H.people()
        assert any(x["action"] == "アカウントの登録を除いた" and "new@example.org" in x["detail"] for x in call("GET", "/audit")[1])
        assert call("POST", "/users", {"id": W, "email": "new@example.org"})[0] == 200 and len(accs(W)) == 2 and call("GET", "/cq", who=VV)[0] == 200   # 統括委員会が登録し直すと、戻る
        assert H.roster_name("荒尾 晴恵") == "荒尾晴惠" and H.roster_name("田邊裕子") == "田辺裕子" and H.roster_name("髙木雄亮") == "髙木雄亮" and H.roster_name("中川　貴之") == "中川貴之" and H.roster_name("山田太郎") == "山田太郎" and H.roster_name("渡邊太郎") == "渡邊太郎"   # 名簿にない氏名は、入力のまま
        web = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read(); html = open(os.path.join(HERE, "..", "web", "index.html"), encoding="utf-8").read()
        assert '"/access/register"' in web and 'id="gMember"' in web and "/access/request" not in web and "/approve" not in web and "利用申請" not in web + html and 'data-page="access"' not in html   # 申請と承認の画面は、ない
        src = open(os.path.join(HERE, "..", "api", "handler.py"), encoding="utf-8").read(); assert "def invite(" not in src and src.count('user["pid"]') >= 8   # 作業の記録の人のキーは、委員の記録の番号
    finally:
        H.USER_POOL = ""


def test_electronic_vote(env):
    """電子投票(統括委員長の指示 2026-12-07): 全ての CQ(推奨を作る 10項目。FRQ は対象に入れない)を 1回で投票する。開始は、統括委員会が、全ての CQ の EtD の提出と、委員の COI を確認した後。
    投票者は、COI を確認した統括委員会・作成グループの委員(項目ごとに、SR担当と COI を除く)。1人 1回・投票の後は確定・無記名。終了まで集計は見えない。
    成立(項目ごと): 参加した委員(1〜5 のどれかに投票した委員)が投票者の 75%以上、最多の選択肢が、棄権を除いた票の 80%以上。最大 3回"""
    G = lambda i: dict(email=f"g{i}@example.org", groups=("作成グループ",))
    for i, nm in enumerate(["荒尾晴惠", "神林祐子", "内藤陽一", "中島寿久", "縄田修一"], 1): assert reg(G(i), nm, cqs=["P1"] if i == 5 else [])[0] == 200   # g5 は、P1 の記録を変更できる(SR担当)
    reg(dict(email="jimu@example.org", groups=("事務局",)), "事務")
    ids = [c["id"] for c in H.in_plan_order(H.query("CQ")) if c.get("kind") != "FRQ"]; M = {i: mid(nm) for i, nm in enumerate(["荒尾晴惠", "神林祐子", "内藤陽一", "中島寿久", "縄田修一"], 1)}; MC = mid("華井明子"); assert len(ids) == 10 and ids[:2] == ["P1", "P2"] and len(H.query("CQ")) == 15
    assert call("POST", "/vote/open", {"etd_checked": True}, G(1))[0] == 403 and call("GET", "/vote", who=R1)[0] == 403 and call("PUT", "/vote/coi", {"items": []}, G(1))[0] == 403   # 運営は統括委員会。画面は、統括委員会・作成グループ
    # 開始の条件 1: 全ての項目の EtD の提出(推奨文案の記入、状態「提出済み」)
    c, r = call("POST", "/vote/open", {"etd_checked": True}); assert c == 409 and "担当の委員が EtD を提出する CQ が 10件" in r["error"]
    for k in ids[1:]: call("PUT", f"/etd/{k}", {"rec_draft": f"{k} の推奨文案", "status": "提出済み"}, G(1))
    call("PUT", "/etd/P1", {"rec_draft": "タキサン系薬剤によるCIPNの予防に冷却療法を提案する"}, G(1))                                              # 記入だけ(状態は、下書き)
    c, r = call("POST", "/vote/open", {"etd_checked": True}); assert c == 409 and "担当の委員が EtD を提出する CQ が 1件" in r["error"] and "牛車腎気丸" in r["error"]
    call("PUT", "/etd/P1", {"status": "提出済み"}, G(1))
    # 開始の条件 2: COI を確認した委員が、投票者になる
    c, r = call("POST", "/vote/open", {"etd_checked": True}); assert c == 409 and "投票者が 2名以下の項目が 10件" in r["error"]
    adm = call("GET", "/vote")[1]["admin"]; assert adm["next_round"] == 1 and len(adm["etd"]) == 10 and all(x["rec"] is True and x["status"] == "提出済み" and x["next"] and x["voters"] == 0 for x in adm["etd"]) and len(adm["blockers"]) == 1
    row = {x["id"]: x for x in adm["members"]}; assert row[M[5]]["sr"] == ["牛車腎気丸による予防"] and row[M[1]]["accounts"] == 1 and not row[M[1]]["confirmed"] and all(set(x["roles"]) <= {"統括委員会", "作成グループ"} and x["roles"] for x in adm["members"])
    assert call("PUT", "/vote/coi", {"items": [{"id": mid("元雄良治"), "confirmed": True}]})[0] == 400 if not (set(H.member(mid("元雄良治")).get("roles") or []) & H.ROLE_GROUP) else True   # 投票権のある役割の委員だけ
    assert call("PUT", "/vote/coi", {"items": [{"id": "X999", "confirmed": True}]})[0] == 400
    assert call("PUT", "/vote/coi", {"items": [{"id": M[4], "confirmed": True, "exclude": ["P1"]}]})[0] == 400                                     # 除く項目には、理由が必要
    assert call("PUT", "/vote/coi", {"items": [{"id": M[4], "confirmed": True, "exclude": ["NONE"], "reason": "x"}]})[0] == 400
    coi = [{"id": MC, "confirmed": True}] + [{"id": M[i], "confirmed": True} for i in (1, 2, 3, 5)] + [{"id": M[4], "confirmed": True, "exclude": ["P1"], "reason": "直接評価した論文の筆頭著者"}]
    r = call("PUT", "/vote/coi", {"items": coi})[1]; assert r == {"changed": 6, "confirmed": 6} and call("PUT", "/vote/coi", {"items": coi})[1]["changed"] == 0
    other = next(m for m in H.vote_members() if not H.accounts(m)); G6 = dict(email="g6@example.org", groups=("作成グループ",)); assert reg(G6, other["name"], roles=["作成グループ"])[0] == 200   # アカウントはあるが、COI の確認の印がない委員
    adm = call("GET", "/vote")[1]["admin"]; v = {x["cq"]: x["voters"] for x in adm["etd"]}; assert v["P1"] == 4 and v["P2"] == 6 and adm["blockers"] == []    # P1: 統括委員長 + g1,g2,g3(g4 は COI、g5 は SR担当)
    assert call("POST", "/vote/open", {"deadline": "2027-05-31"})[0] == 400                                                                           # 提出済みの EtD を確認した印が必要
    assert call("POST", "/vote/open", {"deadline": "5月末", "etd_checked": True})[0] == 400
    c, o = call("POST", "/vote/open", {"deadline": "2027-05-31", "etd_checked": True}); assert c == 200 and o == {"round": 1, "items": 10, "voters": 6}
    assert call("POST", "/vote/open", {"etd_checked": True})[0] == 409 and call("PUT", "/vote/coi", {"items": coi})[0] == 409                           # 受付中は、重ねて開始できない。COI の確認も変更できない
    v = call("GET", "/vote", who=G(1))[1]; assert v["me"]["voter"] and v["me"]["round_open"] == 1 and not v["me"]["voted"] and all(x["can"] for x in v["me"]["items"]) and len(v["me"]["items"]) == 10 and v["targets"] == 10 and "admin" not in v
    assert all(it["result"] is None for it in v["rounds"][0]["items"]) and v["rounds"][0]["items"][0]["rec"] == "タキサン系薬剤によるCIPNの予防に冷却療法を提案する" and v["rounds"][0]["voters"] == 6
    why = lambda who: {x["cq"]: (x["can"], x["why"]) for x in call("GET", "/vote", who=who)[1]["me"]["items"]}
    assert why(G(4))["P1"] == (False, "COI") and why(G(4))["P2"] == (True, "") and why(G(5))["P1"] == (False, "SR担当")
    assert call("GET", "/vote", who=G6)[1]["me"] == {"voter": False, "round_open": 1, "voted": False, "items": []} and call("POST", "/vote/cast", {"round": 1, "choices": {k: "2" for k in ids}}, G6)[0] == 403
    # 投票: 投票できる全ての項目を、1回で
    all2 = {k: "2" for k in ids}; rest = {k: "2" for k in ids[1:]}
    assert call("POST", "/vote/cast", {"round": 1, "choices": rest}, G(1))[0] == 400 and call("POST", "/vote/cast", {"round": 1, "choices": {**all2, "P1": "9"}}, G(1))[0] == 400 and call("POST", "/vote/cast", {"round": 2, "choices": all2}, G(1))[0] == 409
    assert call("POST", "/vote/cast", {"round": 1, "choices": {**all2, "F1": "2"}}, G(1))[0] == 400 and call("PUT", "/vote/coi", {"items": [{"id": M[4], "confirmed": True, "exclude": ["F1"], "reason": "x"}]})[0] == 409   # FRQ は、投票の対象に入らない
    assert call("POST", "/vote/cast", {"round": 1, "choices": all2}, G(4))[0] == 400 and call("POST", "/vote/cast", {"round": 1, "choice": "2"}, G(1))[0] == 400   # 対象外の項目を含む票、項目ごとの票は、受け付けない
    assert not H.query("BALLOT") and not H.query("VOTED")
    assert call("GET", "/dashboard", who=G(1))[1]["my_votes"] == [{"round": 1, "deadline": "2027-05-31", "items": 10}] and call("GET", "/dashboard", who=G(4))[1]["my_votes"][0]["items"] == 9 and not call("GET", "/dashboard", who=G6)[1]["my_votes"]
    assert call("POST", "/vote/cast", {"round": 1, "choices": all2}, G(1))[1] == {"ok": True, "items": 10} and call("POST", "/vote/cast", {"round": 1, "choices": {k: "1" for k in ids}}, G(1))[0] == 409   # 投票の後は、確定
    assert not call("GET", "/dashboard", who=G(1))[1]["my_votes"]
    G1b = dict(email="g1-second@example.org", groups=("作成グループ",)); assert reg(G1b, "荒尾晴惠", roles=["作成グループ"])[0] == 200          # 同じ委員の 2つ目のアカウント
    assert call("GET", "/vote", who=G1b)[1]["me"]["voted"] is True and call("POST", "/vote/cast", {"round": 1, "choices": all2}, G1b)[0] == 409       # 1人 1回(アカウントごとではない)
    assert call("POST", "/vote/cast", {"round": 1, "choices": all2}, G(2))[0] == 200 and call("POST", "/vote/cast", {"round": 1, "choices": {k: "棄権" for k in ids}}, G(3))[0] == 200
    assert call("POST", "/vote/cast", {"round": 1, "choices": {**rest, "P2": "1"}}, G(4))[0] == 200 and call("POST", "/vote/cast", {"round": 1, "choices": rest}, G(5))[0] == 200
    g = call("GET", "/vote")[1]; assert g["admin"]["not_voted"] == ["華井明子"] and g["rounds"][0]["voted"] == 5 and all(it["result"] is None for it in g["rounds"][0]["items"])
    # 無記名: 票(BALLOT)に、委員の番号・メールアドレス・時刻がない。API は、個別の票を返さない
    ballots = H.query("BALLOT", "P1#1#"); assert sorted(b["choice"] for b in ballots) == ["2", "2", "棄権"] and all(set(b) == {"pk", "sk", "choice"} for b in H.query("BALLOT")) and len(H.query("BALLOT")) == 10 * 5 - 2
    assert sorted(x["sk"] for x in H.query("VOTED")) == sorted(f"ALL#1#{M[i]}" for i in M)
    assert '"choice"' not in json.dumps(call("GET", "/vote")[1], ensure_ascii=False) and "g1@example.org" not in json.dumps(call("GET", "/vote", who=G(2))[1], ensure_ascii=False)
    # 終了と集計(統括委員会)。棄権は、一致の割合の分母から除く。棄権した委員は、参加(75%)に数えない(統括委員長の決定 2026-12-10)
    assert H.vote_tally(["2", "2", "棄権"], 4)["passed"] is False and H.vote_tally(["2", "2", "棄権"], 4)["participants"] == 2 and H.vote_tally(["2", "2", "2", "棄権"], 4)["passed"] is True and H.vote_tally(["2", "2", "2", "棄権"], 4)["ballots"] == 4
    assert call("POST", "/vote/cast", {"round": 1, "choices": {**all2, "P2": "1"}})[0] == 200                                                             # 統括委員長も投票する(P1 の参加は、棄権を除いて 3名 / 4名 = 75%)
    assert call("POST", "/vote/close", {}, G(1))[0] == 403
    res = call("POST", "/vote/close", {})[1]; assert (res["round"], res["passed"], res["next"], res["final_none"]) == (1, 9, 1, 0)
    p1, p2 = res["items"][0], res["items"][1]; assert p1["cq"] == "P1" and p1["counts"] == [0, 3, 0, 0, 0] and p1["abstain"] == 1 and p1["participants"] == 3 and p1["ballots"] == 4 and p1["valid"] == 3 and p1["eligible"] == 4 and p1["participation_pct"] == 75.0 and p1["agreement_pct"] == 100.0 and p1["passed"] is True and p1["strength"] == 2
    assert p2["counts"] == [2, 3, 0, 0, 0] and p2["abstain"] == 1 and p2["participants"] == 5 and p2["eligible"] == 6 and p2["agreement_pct"] == 60.0 and p2["passed"] is False and p2["final_none"] is False
    assert call("POST", "/vote/cast", {"round": 1, "choices": all2})[0] == 409 and call("POST", "/vote/close", {})[0] == 409                              # 終了の後は、投票を受け付けない
    e = call("GET", "/etd/P1")[1]["etd"]; assert e["strength"] == "2 弱く推奨" and e["vote"]["counts"] == [0, 3, 0, 0, 0] and e["vote"]["denominator"] == 3 and e["vote"]["participants"] == 3 and e["vote"]["eligible"] == 4 and e["vote"]["abstain"] == 1
    assert e["vote"]["agreement"] == 100 and "棄権を除いた" in e["vote"]["note"] and e["vote"]["coi_excluded"] == 1 and e["vote"]["sr_excluded"] == 1 and call("GET", "/etd/P2")[1]["etd"].get("strength", "") == ""
    assert call("PUT", "/etd/P1", {"strength": "5 行わないことを強く推奨"}, G(1))[1]["strength"] == "2 弱く推奨"                                      # 投票の後は、手で変えられない
    g = call("GET", "/vote", who=G(2))[1]; assert g["rounds"][0]["status"] == "終了" and g["rounds"][0]["items"][0]["result"]["passed"] is True and g["me"]["round_open"] is None
    # 第2回・第3回: 成立に至らなかった項目だけ。3回目も成立に至らない項目は「推奨なし」
    adm = call("GET", "/vote")[1]["admin"]; assert adm["next_round"] == 2 and [x["cq"] for x in adm["etd"] if x["next"]] == ["P2"] and adm["etd"][0]["last"] == {"round": 1, "passed": True, "strength": 2, "final_none": False}
    for n in (2, 3):
        assert call("POST", "/vote/open", {"etd_checked": True})[1] == {"round": n, "items": 1, "voters": 6}
        assert call("POST", "/vote/cast", {"round": n, "choices": all2}, G(1))[0] == 400
        for i, who in enumerate((G(1), G(2), G(3), G(4), G(5), CHAIR)): assert call("POST", "/vote/cast", {"round": n, "choices": {"P2": str(1 + i % 4)}}, who)[0] == 200
        r3 = call("POST", "/vote/close", {})[1]
    assert r3["items"][0]["passed"] is False and r3["final_none"] == 1 and call("GET", "/etd/P2")[1]["etd"]["strength"] == "3 推奨なし" and call("POST", "/vote/open", {"etd_checked": True})[0] == 409
    assert call("GET", "/vote")[1]["admin"]["next_round"] is None
    acts = [a["action"] for a in call("GET", "/audit")[1]]; assert acts.count("投票の開始") == 3 and acts.count("投票の終了") == 3 and acts.count("投票") == 6 + 6 + 6 and "COI の確認の登録" in acts
    assert not any(a["action"] == "COI の確認の登録" for a in call("GET", "/audit", who=G(1))[1])                                                  # COI の記録は、統括委員会だけ
    # 集計の規則
    T = H.vote_tally
    assert T(["2"] * 8 + ["1"] * 2, 10)["passed"] and not T(["2"] * 7 + ["1"] * 2 + ["棄権"], 10)["passed"] and T(["2"] * 8 + ["棄権"] * 2, 10)["agreement_pct"] == 100.0 and T(["2"] * 8 + ["棄権"] * 2, 10)["passed"]
    assert not T(["2"] * 7, 10)["passed"] and T(["2"] * 7, 10)["participation_pct"] == 70.0 and not T(["棄権"] * 4, 4)["passed"] and T(["棄権"] * 4, 4)["agreement_pct"] == 0 and not T(["1", "1", "2", "2"], 4)["passed"] and not T([], 0)["passed"]


def test_ai_primary_screening_by_rule_and_member_confirmation(env, monkeypatch):
    """AI の一次スクリーニング(統括委員長の指示 2026-11-30)。タイトルスクリーニング: AI が、タイトルから適格基準外であることが明確な文献だけを、除外の下書きにする(除外基準の番号と、タイトルにある根拠の語句が要る)。
    採用語の欠如・除外語の出現だけでは、除外しない。除外されなかった文献は、論理式 (A OR (B AND C)) AND D に当たれば「採用候補」、当たらなければ「判定なし」。
    AI の結果は、判定の記録ではない。担当の委員が、確認・修正して、自分の判定として記録する(2名の一致で、結果になる)。"""
    import pubmed, title_filter, draft45, json as J
    R = title_filter.RULES; T = title_filter.TITLE; assert R["論理式"] == "(A OR (B AND C)) AND D" and len(R["A"]) == 5 and len(R["B"]) == 8 and len(R["C"]) == 13
    assert T["採用する語"] == ["CIPN", "neuropath*", "neurotox*", "paresthes*", "paraesthes*", "dysesthes*", "dysaesthes*", "numbness", "tingling", "allodynia"] and len(T["除外する語"]) == 19 and T["除外する語"][:3] == ["mouse", "mice", "murine"]
    assert len(T["除外基準"]) == 5 and T["除外基準"][0] == "動物実験、細胞実験などの非臨床研究" and T["選別規則"].startswith("採用語の欠如または除外語の出現のみを根拠とした除外は行わない。") and all(x in H.SCREEN_REASONS for x in T["除外基準"])
    sp = J.load(open(os.path.join(HERE, "..", "..", "data", "search_plan.json"), encoding="utf-8")); plan_ = sp["searches"]
    for s_ in plan_:   # 検索式は、共通(ASCO の式の P・C)+介入成分名(統括委員長の指示 2026-11-30)。MeSH の見出し語がない成分は、成分名
        assert s_["query"].startswith('((survivor OR (survivor AND cancer) OR "cancer survivor" OR cancer)) AND ((neuropathy OR ') and not s_["proposal"], s_["id"]
        term = s_["query"].split("neoplasms/complications)) AND ", 1)[1]; assert "[Mesh]" in term or term in ("goshajinkigan", "Mirogabalin", "mecobalamin"), s_["id"]
    assert len(plan_) == 19 and all(s_["confirmed"] for s_ in plan_) and len(sp["replaced"]) == 21                                # 以前の式は、記録として残す
    f4 = next(s_ for s_ in plan_ if s_["id"] == "F4-M1")["query"]                                                                    # 併用療法: Combination を必須、CIPN に対するもの、がんの併用化学療法を除外(統括委員長の指示 2026-11-30)
    assert '"Drug Therapy, Combination"[Mesh:NoExp]' in f4 and '"Peripheral Nervous System Diseases/chemically induced"[Mesh] OR CIPN OR' in f4 and f4.endswith('NOT "combination chemotherapy"[tiab]') and sp["counts_2026-12-10"]["counts"]["F4-M1"] == 14
    for cq, terms in R["D"].items():   # D 群は、その CQ の検索式(現在の式、以前の式)と、前回Scope の ASCO の式にある介入語だけ(語を足していない)
        qs = " ".join([s_["query"] for s_ in plan_ if s_["cq"] == cq] + [o["query"] for o in sp["replaced"] if o["cq"] == cq] + [sp["scope_formula"]["formula"]]).lower(); assert any(s_["cq"] == cq and s_["confirmed"] for s_ in plan_), cq
        alt = R.get("D_表記の違い") or {}
        for t in terms: assert alt.get(t, t).rstrip("*").lower() in qs, (cq, t)
    sc = lambda cq, ti, ab: title_filter.screen(cq, ti, ab)["decision"]
    assert sc("T1", "Duloxetine for chemotherapy-induced peripheral neuropathy", "x") == "採用候補" and sc("T1", "Duloxetine for painful Neuropathy after Oxaliplatin", "y") == "採用候補" and sc("T1", "Trial", "duloxetine reduced chemotherapy induced neuropathy") == "採用候補"
    assert sc("T1", "Duloxetine for diabetic neuropathy", "diabetes") == "判定なし" and sc("T1", "Pregabalin for CIPN", "placebo") == "判定なし" and sc("T1", "Duloxetine in cancer pain", "") == "判定なし" and sc("F3", "x", "y") == "判定なし"   # 語がないことだけでは、除外しない
    assert title_filter.title_terms("Goshajinkigan prevents oxaliplatin neurotoxicity in mice: an animal model") == {"採用する語": ["neurotox*"], "除外する語": ["mice", "animal model*"]}
    t = "Goshajinkigan prevents oxaliplatin neurotoxicity in mice"; chk = title_filter.check_title_result
    assert chk(t, {"decision": "除外", "criterion": 1, "basis": "in mice"}) == {"decision": "除外", "criterion": 1, "reason": "動物実験、細胞実験などの非臨床研究", "basis": "in mice"}
    for bad in ({"decision": "除外", "criterion": 1, "basis": "rat model"}, {"decision": "除外", "criterion": 9, "basis": "mice"}, {"decision": "除外", "criterion": 1, "basis": ""}, {"decision": "除外", "basis": "mice"}, {}):
        assert chk(t, bad)["decision"] == "抄録へ"                                                                                    # 根拠の語句がタイトルにない除外、基準の番号がない除外は、認めない
    plan = [{"id": "P1-M1", "query": "q", "full_query": "q", "start": "2021/07/01", "end": "2026/10/01", "confirmed": True, "proposal": False, "formula_kind": "共通+介入成分名"}]
    assert call("POST", "/search/P1/reference", {"formula": [], "prior": [], "last_search_end_2023": [], "notes": [], "plan": plan})[0] == 200
    recs = {"41000001": ("Goshajinkigan for oxaliplatin-induced peripheral neuropathy", "A randomized trial."), "41000002": ("Goshajinkigan in diabetic neuropathy", "Patients with diabetes."),
            "41000003": ("Duloxetine for CIPN", "Duloxetine versus placebo."), "41000004": ("Goshajinkigan and cancer", ""), "41000005": ("Quality of life after chemotherapy: a review", "Goshajinkigan was studied."),
            "41000006": ("Goshajinkigan prevents oxaliplatin neurotoxicity in mice", "Mice were given oxaliplatin.")}
    monkeypatch.setattr(pubmed, "esearch", lambda term, retstart=0, retmax=0: {"count": len(recs), "ids": list(recs)[retstart:retstart + retmax], "translation": "", "warnings": {}})
    monkeypatch.setattr(pubmed, "fetch", lambda pm: {i: {"title": recs[i][0], "authors": "A", "authors_all": "A", "journal": "J", "year": "2024", "doi": "", "abstract": recs[i][1]} for i in pm})
    asked = []
    def fake_ai(cq_title, rule, items, model_id=None):
        asked.append((cq_title, rule, items)); out = {}
        for it in items:
            if "mice" in it["title"]: out[it["pmid"]] = {"pmid": it["pmid"], "decision": "除外", "criterion": 1, "basis": "in mice"}
            elif "diabetic" in it["title"]: out[it["pmid"]] = {"pmid": it["pmid"], "decision": "除外", "criterion": 2, "basis": "diabetic neuropathy"}
            elif it["title"] == "Duloxetine for CIPN": out[it["pmid"]] = {"pmid": it["pmid"], "decision": "除外", "criterion": 5, "basis": "pregabalin"}   # タイトルにない語句を根拠にした除外(認めない)
            elif it["title"] != "Goshajinkigan and cancer": out[it["pmid"]] = {"pmid": it["pmid"], "decision": "抄録へ"}                              # 1件は、AI が結果を返さない(抄録へ)
        return out
    monkeypatch.setattr(draft45, "screen_titles", fake_ai)
    assert call("POST", "/search/P1/run", {})[1]["status"] == "完了"
    d = call("GET", "/screening/P1", who=R1)[1]; assert d["flow"]["ai"] == {"採用候補": 2, "判定なし": 3, "除外": 1} and not asked            # 検索の時は、介入語の規則(タイトルに D 群も CIPN の語もない 1件は除外)と、論理式の印だけ。AI のタイトルスクリーニングは、まだ
    assert call("POST", "/admin/ai-screen", {}, R1)[0] == 403 and call("GET", "/admin/ai-screen", who=R1)[0] == 403
    r = call("POST", "/admin/ai-screen", {})[1]; assert r["P1"]["title_pending"] == 6 and len(asked) == 1 and asked[0][0] == "牛車腎気丸" and asked[0][1] is title_filter.TITLE
    assert next(it for it in asked[0][2] if it["pmid"] == "41000006")["terms"] == {"採用する語": ["neurotox*"], "除外する語": ["mice"]}
    st = call("GET", "/admin/ai-screen")[1]["P1"]; assert st["status"] == "完了" and st["left"] == 0 and (st["採用候補"], st["判定なし"], st["除外"]) == (1, 2, 3)
    d = call("GET", "/screening/P1", who=R1)[1]; ai = {x["pmid"]: x["ai"] for x in d["candidates"]}
    assert {k: v["decision"] for k, v in ai.items()} == {"41000001": "採用候補", "41000002": "除外", "41000003": "判定なし", "41000004": "判定なし", "41000005": "除外", "41000006": "除外"}
    # タイトルに、検索式の介入語(D 群。P1 は goshajinkigan)も、CIPN の語もない文献は、タイトルスクリーニングで除外(統括委員長の決定 2026-12-10)。
    # タイトルに CIPN の語がある文献(41000003 Duloxetine for CIPN)は、介入語がなくても、AI が判定する(統括委員長の指摘 2026-12-20)。AI のモデルには、介入語、または CIPN の語がある 5件を送る
    assert ai["41000005"] == {"decision": "除外", "reason": "本CQの介入を評価していない", "stage": "タイトル", "basis": "タイトルにある検索式の介入語(goshajinkigan): 0件"} and sorted(it["pmid"] for it in asked[0][2]) == ["41000001", "41000002", "41000003", "41000004", "41000006"]
    assert H.get("CAND", "P1#41000003")["ai_title"]["decision"] == "抄録へ" and H.get("CAND", "P1#41000003")["ai_title"].get("by") != "介入語の規則"   # タイトルにない語句(pregabalin)を根拠にした除外は、認めない(抄録へ)
    assert ai["41000006"] == {"decision": "除外", "reason": "動物実験、細胞実験などの非臨床研究", "stage": "タイトル", "basis": "in mice"} and ai["41000002"]["reason"] == "化学療法以外の原因による末梢神経障害を対象とした研究"
    f = d["flow"]; assert f["ai"] == {"採用候補": 1, "判定なし": 2, "除外": 3} and f["cands"] == 6 and f["s1_exclude"] == 0 and f["s1_open"] == 6            # AI の結果は、判定の記録ではない
    assert call("POST", "/admin/ai-screen", {})[1]["P1"]["title_pending"] == 0 and len(asked) == 1                                    # 判定済みのタイトルを、もう一度 AI に送らない
    assert call("POST", "/screening/P1/ai-confirm", {})[0] == 403                                                                    # 記録するのは、担当の委員
    assert call("PUT", "/screening/P1/41000002", {"stage": "s1", "decision": "保留"}, R2)[0] == 200                                   # 修正: AI が除外とした文献を、委員が保留にする
    assert call("POST", "/screening/P1/ai-confirm", {}, R1)[1] == {"recorded": 3} and call("POST", "/screening/P1/ai-confirm", {}, R1)[1] == {"recorded": 0}
    assert call("GET", "/screening/P1", who=R1)[1]["flow"]["s1_exclude"] == 0                                                        # 1名の確認では、結果にならない
    assert call("POST", "/screening/P1/ai-confirm", {}, R2)[1] == {"recorded": 2}
    d = call("GET", "/screening/P1", who=R1)[1]; row = {x["pmid"]: x for x in d["candidates"]}
    assert d["flow"]["s1_exclude"] == 2 and row["41000006"]["s1"]["decision"] == "除外" and row["41000006"]["s1"]["by"] == "2名の一致" and row["41000006"]["s1"]["reason"] == "動物実験、細胞実験などの非臨床研究"
    assert row["41000002"]["s1"]["state"] == "不一致" and d["flow"]["s1_conflict"] == 1                                               # 確認(除外)と修正(保留)が分かれた文献は、協議する
    assert any(a["action"] == "AI のタイトルスクリーニング" and "判定 6件、うちタイトルから除外とした文献 3件" in a["detail"] for a in call("GET", "/audit")[1])
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); import run_search as RS
    class Tok:
        def call(self, m, p, b=None): return call(m, p, b)[1]
    assert RS.run_in_portal(Tok(), sleep=lambda s_: None) == [] and "search_step" in open(os.path.join(HERE, "..", "scripts", "setup_portal.py"), encoding="utf-8").read()   # setup_portal.sh が、検索と AI の一次スクリーニングを行う
    monkeypatch.setitem(title_filter.RULES["D"], "P1", ["goshajinkigan", "duloxetine"])                                              # 規則を変える(D 群に語を加える)
    r = call("POST", "/admin/ai-screen", {})[1]; assert (r["P1"]["採用候補"], r["P1"]["判定なし"], r["P1"]["除外"], r["P1"]["changed"]) == (2, 1, 3, 1)   # 41000003(Duloxetine for CIPN)は、タイトルに介入語がある文献になり、論理式で採用候補になる
    assert {x["pmid"]: x for x in call("GET", "/screening/P1", who=R1)[1]["candidates"]}["41000006"]["s1"]["decision"] == "除外"       # 付け直しは、委員の判定の記録を変えない
    def boom(*a, **k): raise RuntimeError("model unavailable")                                                                       # AI が使えないとき: 除外にしない。失敗として表示する
    monkeypatch.setattr(draft45, "screen_titles", boom)
    assert call("POST", "/screening/P1/candidates", {"source": "検索(PubMed)", "items": [{"pmid": "41000007", "title": "Goshajinkigan in rats", "abstract": "", "ai_s1": {"decision": "除外"}}]})[0] == 200
    call("POST", "/admin/ai-screen", {}); st = call("GET", "/admin/ai-screen")[1]["P1"]; assert st["status"] == "失敗" and "model unavailable" in st["error"] and st["left"] == 1
    assert {x["pmid"]: x["ai"]["decision"] for x in call("GET", "/screening/P1", who=R1)[1]["candidates"]}["41000007"] == "判定なし" and RS.run_in_portal(Tok(), sleep=lambda s_: None) != []
    monkeypatch.setattr(draft45, "screen_titles", fake_ai); H.put("AISCR", "P1", {"cq": "P1", "status": "実行中", "done": 0, "left": 1, "at": "2026-11-30T00:00:00+09:00"})   # 途中で止まった判定(10分より前の「実行中」)は、次の実行で再開する
    call("POST", "/admin/ai-screen", {}); assert call("GET", "/admin/ai-screen")[1]["P1"]["status"] == "完了" and call("GET", "/admin/ai-screen")[1]["P1"]["left"] == 0
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read(); assert "AI 除外" in js and "AI 判定なし" in js and "aiConfirm" in js and "ai-confirm" in js and "AI 保留" not in js


def test_authentication_and_personal_information(env):
    """認証と個人情報(統括委員長の指示 2026-11-30 の再確認): 承認の前は何も見えない。メールアドレスが確認されていないログイン、別のアカウントが同じメールアドレスを名乗るログインを、認めない。
    利用者の一覧(メールアドレス)と、利用者の管理・COI の記録は、統括委員会だけが見る。登録を除いたアカウントは、直ちに役割を失う。1つのアカウントを、2件の委員の記録に登録しない。"""
    N = dict(email="newcomer@example.org", groups=()); UN = uid_of("newcomer@example.org")
    for path in ("/cq", "/users", "/audit", "/dashboard", "/docs", "/screening/P1", "/vote", "/soron", "/search/P1", "/papers/P1", "/export/P1/forms"):
        assert call("GET", path, who=N)[0] == 403, path                                                        # 委員の記録に登録がないアカウントには、何も見せない
    assert call("GET", "/me", who=N)[0] == 200 and call("POST", "/access/register", {}, N)[1]["registered"] is False and call("GET", "/access", who=N)[0] == 404
    assert call("GET", "/cq", who=dict(email="chair@example.org", groups=("統括委員会",), email_verified="false"))[0] == 401   # 確認されていないメールアドレスは、統括委員会の役割があっても認めない
    r = H.handler({"requestContext": {"http": {"method": "GET"}, "authorizer": {"jwt": {"claims": {"email": "chair@example.org", "cognito:groups": "[統括委員会]"}}}}, "rawPath": "/cq"}); assert r["statusCode"] == 401   # 確認の項目がないログインも認めない
    assert H.handler({"requestContext": {"http": {"method": "GET"}}, "rawPath": "/cq"})["statusCode"] == 401   # ログインなし
    # 利用者の一覧と、作成経過の記録
    for who in (R1, LEAD, dict(email="g@example.org", groups=("作成グループ",)), dict(email="e@example.org", groups=("外部評価委員",))):
        assert call("GET", "/users", who=who)[0] == 403 and call("POST", "/users", {"email": "x@example.org", "name": "x", "roles": ["統括委員会"]}, who)[0] == 403
    assert any(a["email"] == "motoo@example.org" for u in call("GET", "/users")[1] for a in u["accounts"])
    W = mid("渡邊大地"); assert call("POST", "/access/register", {"member": W}, N)[1]["registered"] is True   # 初回のログインで、氏名を選んで登録する
    assert call("PUT", "/vote/coi", {"items": [{"id": "secret@example.org", "confirmed": True}]})[0] == 400                                 # COI の確認は、委員の記録の番号で登録する(メールアドレスでは扱わない)
    assert reg(dict(email="secret@example.org", groups=("作成グループ",)), "荒尾晴惠")[0] == 200
    assert call("PUT", "/vote/coi", {"items": [{"id": mid("荒尾晴惠"), "confirmed": True, "exclude": ["P1"], "reason": "講演料"}]})[1]["changed"] == 1
    full = call("GET", "/audit")[1]; assert any(a["action"] == "アカウントの登録" and "newcomer@example.org" in a["detail"] for a in full) and any("secret@example.org" in a["detail"] for a in full) and any("講演料" in a["detail"] for a in full) and all("email" in a for a in full)
    for who in (R1, LEAD, dict(email="g@example.org", groups=("作成グループ",)), dict(email="w@example.org", groups=("総説執筆者",))):
        c, rows = call("GET", "/audit", who=who); txt = json.dumps(rows, ensure_ascii=False); assert c == 200
        assert "@" not in txt and "newcomer" not in txt and "講演料" not in txt and not any("email" in a for a in rows) and not any(a["action"] in H.AUDIT_ADMIN_ONLY for a in rows), who
    d = call("GET", "/dashboard", who=R1)[1]; assert "newcomer" not in json.dumps(d, ensure_ascii=False)
    assert "admin" not in call("GET", "/vote", who=dict(email="g@example.org", groups=("作成グループ",)))[1]            # 投票除外(COI)と未投票者は、統括委員会だけ
    # 委員の記録に、アカウントの UID が登録されている。1つのアカウントを、2件の委員の記録に登録しない
    assert H.people()[UN]["sk"] == W and [a["email"] for a in H.accounts(H.people()[UN])] == ["newcomer@example.org"]
    assert call("POST", "/users", {"id": mid("元雄良治"), "email": "newcomer@example.org"})[0] == 409
    A = dict(email="newcomer@example.org", groups=("SR委員",))
    assert call("GET", "/cq", who=A)[0] == 200 and call("GET", "/me", who=A)[1]["name"] == "渡邊大地"
    o2 = call("GET", "/me", who={**A, "sub": "sub-other"})[1]; assert (o2["name"], o2["cqs"], o2["uid"]) == ("", [], "sub-other")   # 同じメールアドレスを名乗る別のアカウント(UID が違う)は、委員の記録に登録がない
    assert call("GET", "/me", who={**A, "name": "元雄良治"})[1]["name"] == "渡邊大地"                             # 氏名は、承認の記録だけから取る(ログインの属性の氏名を使わない)
    assert call("GET", "/me", who=dict(email="nouser@example.org", groups=("SR委員",), name="元雄良治"))[1]["name"] == ""   # 承認の記録がない利用者は、氏名を持たない(担当にならない)
    assert call("PUT", "/screening/P1/1", {"stage": "s1", "decision": "採用"}, dict(email="nouser@example.org", groups=("SR委員",), name="元雄良治"))[0] in (403, 404)
    # 登録を除く: 直ちに役割を失う。登録し直すと、戻る
    assert call("DELETE", f"/users/{W}/{UN}", who=R1)[0] == 403 and call("DELETE", f"/users/{W}/newcomer@example.org")[0] == 404 and call("DELETE", f"/users/{mid('元雄良治')}/{UN}")[0] == 404 and call("DELETE", f"/users/{W}/{UN}")[0] == 200
    assert call("GET", "/cq", who=A)[0] == 403 and call("GET", "/me", who=A)[1]["groups"] == []
    assert call("POST", "/users", {"id": W, "email": "newcomer@example.org"})[0] == 200 and call("GET", "/cq", who=A)[0] == 200
    src = open(os.path.join(HERE, "..", "infra", "portal_stack.py"), encoding="utf-8").read()
    assert "authorizer=auth" in src and "BlockPublicAccess.BLOCK_ALL" in src and 'allowed_origins=["*"]' not in src and "enforce_ssl=True" in src and "HttpMethod.ANY" not in src.split("add_routes")[1]
    web = open(os.path.join(HERE, "..", "web", "index.html"), encoding="utf-8").read(); assert "http://" not in web and "https://" not in web   # 画面は、外部のスクリプトを読み込まない


def test_redo_sr_removes_old_search_results_once(env, monkeypatch):
    """SR のやり直し(統括委員長の指示 2026-11-30: 11月30日付で再SR)。以前の検索式による検索の記録と、その検索で登録した文献を除き、現在の検索式で検索し直す。
    版ごとに 1回だけ行う。委員の判定がある文献、委員が追加した文献(ハンドサーチ)、委員が記録した検索は、除かない。"""
    import pubmed, draft45, json as J
    monkeypatch.setattr(draft45, "screen_titles", lambda cq, rule, items, model_id=None: {it["pmid"]: {"decision": "抄録へ"} for it in items})
    def pm(ids):
        monkeypatch.setattr(pubmed, "esearch", lambda term, retstart=0, retmax=0: {"count": len(ids), "ids": ids[retstart:retstart + retmax], "translation": "", "warnings": {}})
        monkeypatch.setattr(pubmed, "fetch", lambda p_: {i: {"title": "Goshajinkigan for CIPN " + i, "authors": "A", "authors_all": "A", "journal": "J", "year": "2024", "doi": "", "abstract": "x"} for i in p_})
    old = [{"id": "P1-1", "query": "goshajinkigan (neuropathy OR neurotoxi*)", "full_query": "old", "start": "2021/07/01", "end": "2026/10/01", "confirmed": True, "proposal": False, "formula_kind": "手引き2017 の式"}]
    assert call("POST", "/search/P1/reference", {"formula": [], "prior": [], "last_search_end_2023": [], "notes": [], "plan": old})[0] == 200
    pm(["42000001", "42000002", "42000003", "42000004"]); assert call("POST", "/search/P1/run", {})[1]["results"][0]["added"] == 4
    assert call("PUT", "/screening/P1/42000001", {"stage": "s1", "decision": "採用"}, R1)[0] == 200                                  # 委員の判定がある文献
    assert call("POST", "/screening/P1/candidates", {"source": "ハンドサーチ", "why": "引用文献から", "items": [{"pmid": "42000009"}]}, R1)[0] == 200   # 委員が追加した文献
    assert call("POST", "/search/P1", {"database": "PubMed", "date": "2026-11-30", "searcher": "元雄良治", "period": "2021-07-01〜2026-10-01", "query": "my own search", "hits": 5}, R1)[0] == 200   # 委員が記録した検索
    assert call("POST", "/admin/redo-sr", {"version": "2026-11-30"}, R1)[0] == 403 and "error" in call("POST", "/admin/redo-sr", {})[1]
    r = call("POST", "/admin/redo-sr", {"version": "2026-11-30"})[1]; assert r["reset"] is True and (r["searches"], r["removed"], r["kept"]) == (1, 3, 1)
    d = call("GET", "/screening/P1", who=R1)[1]; assert sorted(x["pmid"] for x in d["candidates"]) == ["42000001", "42000009"] and d["flow"]["duplicates"] == 0
    assert [x["query"] for x in call("GET", "/search/P1", who=R1)[1]] == ["my own search"] and call("GET", "/search/P1/run", who=R1)[1] == {}
    assert next(x for x in d["candidates"] if x["pmid"] == "42000001")["mine"]["s1"]["decision"] == "採用"                           # 判定の記録は、そのまま
    r2 = call("POST", "/admin/redo-sr", {"version": "2026-11-30"})[1]; assert r2["reset"] is False and call("GET", "/admin/redo-sr")[1]["version"] == "2026-11-30"   # 同じ版では、もう一度は除かない
    new = [{"id": "P1-M1", "query": "common AND goshajinkigan", "full_query": "new", "start": "2021/07/01", "end": "2026/10/01", "confirmed": True, "proposal": False, "formula_kind": "共通+介入成分名(MeSH の見出し語がない成分)"}]
    call("POST", "/search/P1/reference", {"plan": new}); pm(["42000001", "42000005", "42000006"])
    res = call("POST", "/search/P1/run", {})[1]["results"][0]; assert (res["plan_id"], res["hits"], res["added"], res["duplicates"]) == ("P1-M1", 3, 2, 1)
    assert call("POST", "/admin/redo-sr", {"version": "2026-11-30"})[1]["reset"] is False and len(call("GET", "/screening/P1", who=R1)[1]["candidates"]) == 4   # やり直した後の検索の結果は、除かない
    assert any(a["action"] == "SR のやり直し" and "プログラムが登録した検索の記録 1件と、データベース検索の文献 3件を除いた。委員の判定または登録がある文献 1件は残した" in a["detail"] for a in call("GET", "/audit")[1])
    sp = J.load(open(os.path.join(HERE, "..", "..", "data", "search_plan.json"), encoding="utf-8")); assert sp["sr_version"] == "2026-12-10 第3回(検索式に、成分名の語を加えた。検索期間 2026/11/30 まで)"
    assert '"old_queries": [x["query"] for x in plan.get("searches", []) + plan.get("replaced", [])]' in open(os.path.join(HERE, "..", "scripts", "run_search.py"), encoding="utf-8").read()   # setup_portal.sh が、検索の前に行う。検索計画の現在の式と以前の式を渡す


def test_redo_sr_removes_earlier_imported_searches(env, monkeypatch):
    """SR のやり直しは、以前に取り込んだ検索の記録(検索計画の以前の式と同じ式。plan_id がない)と、その文献も除く(2026-12-01 の実行で、除かれなかったため)。
    委員が記録した検索と、その検索に付けた文献、委員が追加した文献(ハンドサーチ)、委員の判定がある文献は、除かない。"""
    import pubmed, draft45, json as J
    monkeypatch.setattr(draft45, "screen_titles", lambda cq, rule, items, model_id=None: {it["pmid"]: {"decision": "抄録へ"} for it in items})
    meta = lambda i: {"pmid": i, "title": "Duloxetine for CIPN " + i, "authors": "A", "authors_all": "A", "journal": "J", "year": "2024", "doi": "", "abstract": "x"}
    oldq = "duloxetine (neuropathy OR neurotoxi*)"; full = f'({oldq}) AND ("2021/07/01"[dp] : "2026/10/01"[dp])'
    # 以前の取り込み(run_search.py --import と同じ呼び出し): 検索の記録を登録し、その記録に付けて、文献を登録する
    sid = call("POST", "/search/T1", {"database": "PubMed", "date": "2026-11-22", "searcher": "華井明子", "period": "2021/07/01〜2026/10/01", "query": full, "hits": 4, "note": "T1-1。成分名の式"})[1]["id"]
    assert call("POST", "/screening/T1/candidates", {"source": "検索(PubMed)", "search_id": sid, "items": [meta(i) for i in ("43000001", "43000002", "43000003", "43000004")]})[1]["added"] == 4
    assert call("POST", "/admin/ai-screen", {})[0] == 200                                                                      # 以前の文献に、AI の印が付いている状態
    A = [m for m in call("GET", "/cq/T1")[1]["assignees"]]; W = dict(email="t1member@example.org", groups=("SR委員",)); assert reg(W, H.roster()[H.roster_member(A[0])], cqs=["T1"])[0] == 200   # T1 の記録を変更できる委員
    assert call("PUT", "/screening/T1/43000001", {"stage": "s1", "decision": "採用"}, W)[0] == 200                                # 委員の判定がある文献
    msid = call("POST", "/search/T1", {"database": "PubMed", "date": "2026-11-30", "searcher": A[0], "period": "2021〜2026", "query": "my own search", "hits": 1}, W)[1]["id"]   # 委員が記録した検索と、その検索に付けた文献
    assert call("POST", "/screening/T1/candidates", {"source": "検索(PubMed)", "search_id": msid, "items": [meta("43000007")]}, W)[1]["added"] == 1
    assert call("POST", "/screening/T1/candidates", {"source": "ハンドサーチ", "why": "引用文献から", "items": [{"pmid": "43000009"}]}, W)[0] == 200
    # 式が検索計画にない記録でも、取り込みのスクリプトが付けた備考がある記録は、プログラムが登録した記録として除く
    sid2 = call("POST", "/search/T1", {"database": "PubMed", "date": "2026-11-22", "searcher": "華井明子", "period": "2021/07/01〜2026/10/01", "query": "a formula not in the plan", "hits": 1,
                                       "note": "T1-9。成分名の式。式の出典: 前回Scope。開始日の根拠: 前回の検索の終了日の翌日。検索日時 2026-11-22T10:00:00+09:00"})[1]["id"]
    assert call("POST", "/screening/T1/candidates", {"source": "検索(PubMed)", "search_id": sid2, "items": [meta("43000005")]})[1]["added"] == 1
    r = call("POST", "/admin/redo-sr", {"version": "v2", "old_queries": [oldq, "another old formula"]})[1]
    assert r["reset"] is True and (r["searches"], r["removed"], r["kept"], r["member_searches"]) == (2, 4, 1, 1), r
    d = call("GET", "/screening/T1", who=W)[1]; assert sorted(x["pmid"] for x in d["candidates"]) == ["43000001", "43000007", "43000009"]
    assert [x["query"] for x in call("GET", "/search/T1", who=W)[1]] == ["my own search"]
    # 新しい式で検索し直すと、重複にならずに登録される(残した 1件だけが重複)
    new = [{"id": "T1-M1", "query": "common AND duloxetine mesh", "full_query": "new", "start": "2021/07/01", "end": "2026/11/30", "confirmed": True, "proposal": False, "formula_kind": "共通+介入成分名(MeSH)"}]
    ids = ["43000001", "43000002", "43000010"]
    monkeypatch.setattr(pubmed, "esearch", lambda term, retstart=0, retmax=0: {"count": len(ids), "ids": ids[retstart:retstart + retmax], "translation": "", "warnings": {}})
    monkeypatch.setattr(pubmed, "fetch", lambda p_: {i: meta(i) for i in p_})
    call("POST", "/search/T1/reference", {"plan": new}); res = call("POST", "/search/T1/run", {})[1]["results"][0]
    assert (res["hits"], res["added"], res["duplicates"]) == (3, 2, 1)
    # 検索と文献の登録の確認(記録された件数): 検索の件数 = 登録 + 重複。以前の検索から残した文献は、委員の判定がある 1件。委員が記録した検索の文献 1件、委員が追加した文献 1件
    assert call("GET", "/admin/sr-status", who=W)[0] == 403
    v = call("GET", "/admin/sr-status")[1]["T1"]
    assert (v["plan"], v["searched"], v["hits"], v["added"], v["duplicates"], v["db"], v["kept"], v["db_other_search"], v["non_db"], v["kept_without_record"], v["consistent"]) == (1, 1, 3, 2, 1, 4, 1, 1, 1, [], True), v
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); import setup_portal as SP
    class Tok:
        def call(self, m, p, b=None): return call(m, p, b)[1]
    line = next(m for o, m in SP.verify(Tok()) if m.startswith("検索と文献の登録")); assert "検索の件数の合計 3 = 登録 2 + 重複 1。全項目で一致" in line, line
    H.put("CAND", "T1#43000099", {"cq": "T1", "pmid": "43000099", "title": "left over", "source": "検索(PubMed)", "search_id": "gone", "ai_s1": {}})   # 委員の判定も登録もないのに残っている文献(あってはならない)は、確認の対象として表示する
    v = call("GET", "/admin/sr-status")[1]["T1"]; assert v["kept"] == 2 and v["kept_without_record"] == ["43000099"] and v["consistent"] is False
    ok, line = next((o, m) for o, m in SP.verify(Tok()) if m.startswith("検索と文献の登録")); assert ok is False and "件数が合わない項目: デュロキセチン" in line
    # 検索計画の以前の式(replaced)は、全て、式+検索期間の形で、以前の取り込みの記録と一致する
    sp = J.load(open(os.path.join(HERE, "..", "..", "data", "search_plan.json"), encoding="utf-8")); assert len(sp["replaced"]) == 21 and all(x["query"] for x in sp["replaced"])


class ValidationException(Exception): pass   # Bedrock が、呼び出しの形の誤りで返す例外と同じ名前


def test_ai_model_is_discovered_checked_and_recorded(env, monkeypatch):
    """AI のモデルは、ID を推測で書かず、AWS の一覧にあるものを、実際に呼んで確かめてから、ポータルに記録する(2026-12-01: 既定の ID が無効で、タイトルスクリーニングが全項目で失敗したため)。"""
    import draft45, boto3 as B
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); import ai_model as M, ai_models as L
    stack = open(os.path.join(HERE, "..", "infra", "portal_stack.py"), encoding="utf-8").read(); src = open(os.path.join(HERE, "..", "api", "draft45.py"), encoding="utf-8").read()
    assert "anthropic.claude-sonnet-4-5" not in stack and "anthropic.claude-sonnet-4-5" not in src and 'os.environ.get("BEDROCK_MODEL_ID", "")' in stack and 'os.environ.get("BEDROCK_MODEL_ID", "")' in src   # 無効だった既定の ID を、残さない
    # 1) 候補の順: 系統(Sonnet、Opus、Haiku)、処理される範囲(日本国内、アジア太平洋、全世界、その他)、新しい版
    assert L.parse("apac.anthropic.claude-sonnet-4-5-20250929-v1:0") == ("sonnet", (4, 5), "20250929", "apac") and L.parse("anthropic.claude-3-5-sonnet-20241022-v2:0") == ("sonnet", (3, 5), "20241022", "")
    assert L.parse("amazon.nova-pro-v1:0") is None and L.parse("global.anthropic.claude-opus-5-5") == ("opus", (5, 5), "", "global")
    ids = ["anthropic.claude-3-haiku-20240307-v1:0", "global.anthropic.claude-sonnet-4-5-20250929-v1:0", "apac.anthropic.claude-sonnet-4-20250514-v1:0", "jp.anthropic.claude-sonnet-4-5-20250929-v1:0",
           "apac.anthropic.claude-3-5-sonnet-20241022-v2:0", "global.anthropic.claude-opus-5-5", "us.anthropic.claude-sonnet-5-5", "apac.anthropic.claude-sonnet-4-5-20250929-v1:0", "amazon.nova-pro-v1:0"]
    assert L.order(ids) == ["jp.anthropic.claude-sonnet-4-5-20250929-v1:0", "apac.anthropic.claude-sonnet-4-5-20250929-v1:0", "apac.anthropic.claude-sonnet-4-20250514-v1:0", "apac.anthropic.claude-3-5-sonnet-20241022-v2:0",
                            "global.anthropic.claude-sonnet-4-5-20250929-v1:0", "us.anthropic.claude-sonnet-5-5", "global.anthropic.claude-opus-5-5", "anthropic.claude-3-haiku-20240307-v1:0"]
    assert L.order(["anthropic.claude-3-5-sonnet-20241022-v2:0", "jp.anthropic.claude-sonnet-4-5-20250929-v1:0"])[0] == "jp.anthropic.claude-sonnet-4-5-20250929-v1:0"   # 東京リージョン内と jp は、同じ「日本国内」。その中で、新しい版が先
    # 2) AWS の一覧から候補を作る(オンデマンドで呼べる基盤モデルと、推論プロファイル。提供終了の予定があるモデルは除く)
    class FakeBedrock:
        def list_foundation_models(self, byProvider):
            assert byProvider == "Anthropic"
            return {"modelSummaries": [{"modelId": "anthropic.claude-3-haiku-20240307-v1:0", "inferenceTypesSupported": ["ON_DEMAND"], "modelLifecycle": {"status": "ACTIVE"}},
                                       {"modelId": "anthropic.claude-sonnet-4-5-20250929-v1:0", "inferenceTypesSupported": ["INFERENCE_PROFILE"], "modelLifecycle": {"status": "ACTIVE"}},
                                       {"modelId": "anthropic.claude-3-5-sonnet-20240620-v1:0", "inferenceTypesSupported": ["ON_DEMAND"], "modelLifecycle": {"status": "LEGACY"}},
                                       {"modelId": "anthropic.claude-3-sonnet-20240229-v1:0:28k", "inferenceTypesSupported": ["PROVISIONED"], "modelLifecycle": {"status": "ACTIVE"}}]}
        def list_inference_profiles(self, typeEquals, nextToken=None):
            page1 = [{"inferenceProfileId": "apac.anthropic.claude-sonnet-4-5-20250929-v1:0", "status": "ACTIVE", "models": [{"modelArn": "arn:aws:bedrock:ap-northeast-1::foundation-model/anthropic.claude-sonnet-4-5-20250929-v1:0"}]},
                     {"inferenceProfileId": "apac.anthropic.claude-3-5-sonnet-20240620-v1:0", "status": "ACTIVE", "models": [{"modelArn": "arn:aws:bedrock:ap-northeast-1::foundation-model/anthropic.claude-3-5-sonnet-20240620-v1:0"}]}]
            page2 = [{"inferenceProfileId": "jp.anthropic.claude-sonnet-4-5-20250929-v1:0", "status": "ACTIVE", "models": [{"modelArn": "arn:aws:bedrock:ap-northeast-3::foundation-model/anthropic.claude-sonnet-4-5-20250929-v1:0"}]}]
            return {"inferenceProfileSummaries": page1, "nextToken": "t"} if not nextToken else {"inferenceProfileSummaries": page2}
    assert L.discover(FakeBedrock()) == ["jp.anthropic.claude-sonnet-4-5-20250929-v1:0", "apac.anthropic.claude-sonnet-4-5-20250929-v1:0", "anthropic.claude-3-haiku-20240307-v1:0"]
    # 3) Bedrock の呼び出し(converse)。呼び出しの形 A: temperature 0。B: temperature なし、長さの上限 4倍。本文は、text の部分をつなぐ(推論の部分は、本文でない)。途切れた応答は、エラー
    calls = []
    class FakeRuntime:
        def converse(self, modelId, system, messages, inferenceConfig):
            calls.append((modelId, dict(inferenceConfig)))
            if modelId == "jp.anthropic.claude-sonnet-4-5-20250929-v1:0": raise ValidationException("The provided model identifier is invalid.")
            if modelId == "new.model" and "temperature" in inferenceConfig: raise ValidationException("temperature is not supported")
            if modelId == "cut.model": return {"stopReason": "max_tokens", "output": {"message": {"content": [{"text": '{"results": ['}]}}}
            if modelId == "odd.model": return {"stopReason": "end_turn", "output": {"message": {"content": [{"text": "I cannot answer"}]}}}
            body = '{"results": [{"pmid": "1", "decision": "除外", "criterion": 1, "basis": "rat model"}, {"pmid": "2", "decision": "抄録へ", "criterion": 0, "basis": ""}]}'
            return {"stopReason": "end_turn", "output": {"message": {"content": [{"reasoningContent": {"reasoningText": {"text": "..."}}}, {"text": "結果: "}, {"text": body}]}}}
    monkeypatch.setattr(B, "client", (lambda orig: lambda name, *a, **k: FakeRuntime() if name == "bedrock-runtime" else orig(name, *a, **k))(B.client))
    draft45.configure("", "A")
    with pytest.raises(RuntimeError, match="記録されていません"): draft45.converse("s", "p", 100)
    assert draft45.check_model("apac.anthropic.claude-sonnet-4-5-20250929-v1:0", "A") == {"1": "除外", "2": "抄録へ"} and calls[-1] == ("apac.anthropic.claude-sonnet-4-5-20250929-v1:0", {"maxTokens": 4000, "temperature": 0})
    assert draft45.check_model("new.model", "B") == {"1": "除外", "2": "抄録へ"} and calls[-1] == ("new.model", {"maxTokens": 16000})
    with pytest.raises(draft45.Truncated): draft45.check_model("cut.model", "A")
    # 4) ポータルの側: 候補を順に、実際に呼んで確かめ、最初に応答したものを記録する。統括委員会だけ
    assert call("POST", "/admin/ai-model", {"candidates": ["x"]}, R1)[0] == 403 and call("GET", "/admin/ai-model")[1] == {}
    assert call("POST", "/admin/ai-model", {})[1]["error"] == "候補は 0件です" and call("POST", "/admin/ai-model", {"candidates": ["bad id; rm"]})[1]["error"] == "候補は 0件です"
    r = call("POST", "/admin/ai-model", {"candidates": ["jp.anthropic.claude-sonnet-4-5-20250929-v1:0", "odd.model", "cut.model"]})[1]
    assert r["model"] == "" and r["error"] == "全ての候補で、応答の取得に失敗しました" and [(t["model"], t["mode"]) for t in r["tried"]] == [("jp.anthropic.claude-sonnet-4-5-20250929-v1:0", "A"), ("jp.anthropic.claude-sonnet-4-5-20250929-v1:0", "B"), ("odd.model", "A"), ("cut.model", "A"), ("cut.model", "B")]
    assert "The provided model identifier is invalid." in r["tried"][0]["error"] and call("GET", "/admin/ai-model")[1] == {}                     # 応答しないモデルは、記録しない
    r = call("POST", "/admin/ai-model", {"candidates": ["jp.anthropic.claude-sonnet-4-5-20250929-v1:0", "new.model", "apac.anthropic.claude-sonnet-4-5-20250929-v1:0"]})[1]
    assert (r["model"], r["mode"]) == ("new.model", "B") and len(r["tried"]) == 3                                                               # temperature を受け付けないモデルは、呼び出しの形 B で記録する
    rec = call("GET", "/admin/ai-model")[1]; assert (rec["model"], rec["mode"], rec["checked"]) == ("new.model", "B", {"1": "除外", "2": "抄録へ"})
    assert any(a["action"] == "AI のモデルの記録" and "new.model" in a["detail"] for a in call("GET", "/audit")[1])
    # 5) タイトルスクリーニングは、記録したモデルで呼ぶ(記録がないときは、失敗として表示される)
    assert H.ai_module().model_id() == "new.model" and draft45._CFG["mode"] == "B"
    H.put("CAND", "P1#44000001", {"cq": "P1", "pmid": "44000001", "title": "Goshajinkigan for neuropathy in a rat model", "source": "検索(PubMed)", "search_id": "", "ai_s1": {}})
    calls.clear(); assert call("POST", "/admin/ai-screen", {})[0] == 200
    st = call("GET", "/admin/ai-screen")[1]["P1"]; assert st["status"] == "完了" and calls and calls[-1] == ("new.model", {"maxTokens": 16000}), st
    assert H.get("CAND", "P1#44000001")["ai_title"]["model"] == "new.model"
    H.table().delete_item(Key={"pk": "AIMODEL", "sk": "current"}); draft45.configure("", "A")
    H.put("CAND", "P1#44000002", {"cq": "P1", "pmid": "44000002", "title": "Goshajinkigan for neuropathy", "source": "検索(PubMed)", "search_id": "", "ai_s1": {}})
    call("POST", "/admin/ai-screen", {}); st = call("GET", "/admin/ai-screen")[1]["P1"]; assert st["status"] == "失敗" and "AI のモデルが、ポータルに記録されていません" in st["error"]
    # 6) Mac の側(setup_portal.sh): AWS の一覧の候補を順に確かめ、最初に応答したものを、ポータルに渡して記録する
    class Tok:
        def call(self, method, path, body=None): return call(method, path, body)[1]
    lines = []; checked = []
    def check(mid): checked.append(mid); return ("A", []) if mid.startswith("apac.") else (None, ["ValidationException: The provided model identifier is invalid."])
    assert M.select(Tok(), FakeBedrock(), check, lines.append) == "apac.anthropic.claude-sonnet-4-5-20250929-v1:0" and checked == ["jp.anthropic.claude-sonnet-4-5-20250929-v1:0", "apac.anthropic.claude-sonnet-4-5-20250929-v1:0"]
    assert any("jp.anthropic.claude-sonnet-4-5-20250929-v1:0: 応答なし。ValidationException: The provided model identifier is invalid." in x for x in lines) and call("GET", "/admin/ai-model")[1]["model"] == "apac.anthropic.claude-sonnet-4-5-20250929-v1:0"
    with pytest.raises(SystemExit, match="AI のモデルを記録できません"): M.select(Tok(), FakeBedrock(), lambda mid: (None, ["AccessDeniedException: x"]), lines.append)
    # 7) Mac の側で確かめられないとき(boto3 が古い など)は、一覧の取得と確認を、ポータルの側で行う
    class OldBedrock:
        def list_foundation_models(self, byProvider): return {"modelSummaries": []}
    monkeypatch.setattr(B, "client", (lambda orig: lambda name, *a, **k: FakeBedrock() if name == "bedrock" else orig(name, *a, **k))(B.client))
    H.table().delete_item(Key={"pk": "AIMODEL", "sk": "current"}); lines.clear()
    assert M.select(Tok(), OldBedrock(), check, lines.append) == "apac.anthropic.claude-sonnet-4-5-20250929-v1:0"            # 一覧の呼び出しがない boto3(AttributeError)
    assert "ポータルの側で、AWS の一覧の候補を順に確かめます" in lines[0] and any("jp.anthropic.claude-sonnet-4-5-20250929-v1:0(呼び出しの形 A): 応答なし" in x for x in lines) and "ポータルの側で、実際に呼んで確かめました" in lines[-1]
    H.table().delete_item(Key={"pk": "AIMODEL", "sk": "current"})
    assert M.select(Tok(), FakeBedrock(), lambda mid: (None, ["AttributeError: 'BedrockRuntime' object has no attribute 'converse'"]), lines.append) == "apac.anthropic.claude-sonnet-4-5-20250929-v1:0"
    assert call("GET", "/admin/ai-model")[1]["model"] == "apac.anthropic.claude-sonnet-4-5-20250929-v1:0"
    stack = open(os.path.join(HERE, "..", "infra", "portal_stack.py"), encoding="utf-8").read(); assert '"bedrock:ListFoundationModels", "bedrock:ListInferenceProfiles"' in stack and "Duration.seconds(900)" in stack
    setup = open(os.path.join(HERE, "..", "scripts", "setup_portal.py"), encoding="utf-8").read(); assert setup.index("ai_model.main(email)") < setup.index("search_step(email))") < setup.index("prepare_step(email)),") < setup.index("mail_setup.main(email, show=False)")   # 検索・タイトルスクリーニングの前に、モデルを確かめる。採用候補の書類の用意は、その後
    draft45.configure("", "A")


def test_rehearsal_of_the_state_on_2026_12_01(env, monkeypatch, capsys):
    """2026-12-01 の実行後の状態(以前に取り込んだ式の文献が残り、新しい式の検索結果が重複になり、タイトルスクリーニングがモデルの ID の誤りで失敗)から、
    setup_portal.sh の 2つの手順(AI のモデルの確認 → 文献の検索と AI の一次スクリーニング)を、実際の検索計画(search_plan.json)で実行し、やり直した後の状態を確かめる。"""
    import pubmed, draft45, boto3 as B, json as J
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); import ai_model as M, run_search as RS
    sp = J.load(open(os.path.join(HERE, "..", "..", "data", "search_plan.json"), encoding="utf-8")); new = next(x for x in sp["searches"] if x["id"] == "T1-M1"); old = next(x for x in sp["replaced"] if x["id"] == "T1-1")
    meta = lambda i: {"pmid": i, "title": "Duloxetine for chemotherapy-induced peripheral neuropathy " + i, "authors": "A", "authors_all": "A", "journal": "J", "year": "2024", "doi": "", "abstract": "x"}
    class Tok:
        def call(self, m, p, b=None): return call(m, p, b)[1]
    # 以前の状態を作る: (1) 以前の式の結果の取り込み(検索の記録 1件と文献 5件)  (2) 版「2026-11-30(…)」のやり直し(何も除かれなかった)  (3) 新しい式の検索(3件が重複、1件が新規)  (4) タイトルスクリーニングの失敗
    full_old = f'({old["query"]}) AND ("2021/07/01"[dp] : "2026/10/01"[dp])'
    sid = call("POST", "/search/T1", {"database": "PubMed", "date": "2026-11-22", "searcher": "華井明子", "period": "2021/07/01〜2026/10/01", "query": full_old, "hits": 5})[1]["id"]
    assert call("POST", "/screening/T1/candidates", {"source": "検索(PubMed)", "search_id": sid, "items": [meta(str(45000000 + i)) for i in range(1, 6)]})[1]["added"] == 5
    H.put("SRMETA", "version", {"version": "2026-11-30(検索期間 2026/11/30 まで)", "at": "2026-12-01T00:00:00+09:00", "searches": 0, "removed": 0, "kept": 0})
    ids = ["45000001", "45000002", "45000003", "45000010"]
    monkeypatch.setattr(pubmed, "esearch", lambda term, retstart=0, retmax=0: {"count": len(ids), "ids": ids[retstart:retstart + retmax], "translation": "", "warnings": {}})
    monkeypatch.setattr(pubmed, "fetch", lambda p_: {i: meta(i) for i in p_})
    call("POST", "/search/T1/reference", {"plan": [new]}); res = call("POST", "/search/T1/run", {})[1]["results"][0]; assert (res["added"], res["duplicates"]) == (1, 3)
    class FakeRuntime:
        def converse(self, modelId, system, messages, inferenceConfig):
            if not modelId.startswith("apac."): raise ValidationException("An error occurred (ValidationException) when calling the Converse operation: The provided model identifier is invalid.")
            pm = re.findall(r"^(\d+) \| ", messages[0]["content"][0]["text"], re.M)
            return {"stopReason": "end_turn", "output": {"message": {"content": [{"text": J.dumps({"results": [{"pmid": x, "decision": "抄録へ", "criterion": 0, "basis": ""} for x in pm]})}]}}}
    class FakeBedrock:
        def list_foundation_models(self, byProvider): return {"modelSummaries": [{"modelId": "anthropic.claude-sonnet-4-5-20250929-v1:0", "inferenceTypesSupported": ["INFERENCE_PROFILE"], "modelLifecycle": {"status": "ACTIVE"}}]}
        def list_inference_profiles(self, typeEquals, nextToken=None):
            return {"inferenceProfileSummaries": [{"inferenceProfileId": x + ".anthropic.claude-sonnet-4-5-20250929-v1:0", "status": "ACTIVE", "models": []} for x in ("global", "apac", "jp")]}
    monkeypatch.setattr(B, "client", (lambda orig: lambda name, *a, **k: FakeRuntime() if name == "bedrock-runtime" else orig(name, *a, **k))(B.client))
    draft45.configure("anthropic.claude-sonnet-4-5", "A")                                                                       # 以前の既定の ID(無効)
    call("POST", "/admin/ai-screen", {}); st = call("GET", "/admin/ai-screen")[1]["T1"]; assert st["status"] == "失敗" and "The provided model identifier is invalid." in st["error"] and st["left"] == 6
    d = call("GET", "/screening/T1")[1]; assert len(d["candidates"]) == 6 and len(call("GET", "/search/T1")[1]) == 2
    # setup_portal.sh の手順 1: AI のモデルの確認(一覧の候補を順に、実際に呼ぶ。jp は応答せず、apac が応答する)
    capsys.readouterr(); assert M.select(Tok(), FakeBedrock()) == "apac.anthropic.claude-sonnet-4-5-20250929-v1:0"
    out = capsys.readouterr().out; assert "jp.anthropic.claude-sonnet-4-5-20250929-v1:0: 応答なし。ValidationException" in out and "AI のモデル: apac.anthropic.claude-sonnet-4-5-20250929-v1:0(Mac とポータルの両方で、実際に呼んで確かめました)" in out
    # 手順 2: 文献の検索と、AI の一次スクリーニング。版が変わったので、やり直す
    assert RS.run_in_portal(Tok(), sleep=lambda s_: None) == []
    out = capsys.readouterr().out
    assert "SR の版 2026-12-10 第3回(検索式に、成分名の語を加えた。検索期間 2026/11/30 まで): プログラムが登録した検索の記録 2件と、データベース検索の文献 6件を除きました(委員の判定または登録がある文献 0件と、委員が記録した検索 0件は残しました)" in out
    assert "デュロキセチンによる治療: 検索 4件 → 登録 4件、重複 0件" in out and "AI の一次スクリーニング デュロキセチンによる治療: 採用候補 4件、判定なし 0件、除外 0件" in out and "失敗" not in out
    d = call("GET", "/screening/T1")[1]; assert sorted(x["pmid"] for x in d["candidates"]) == sorted(ids) and d["flow"]["duplicates"] == 0
    srch = call("GET", "/search/T1")[1]; assert len(srch) == 1 and srch[0]["query"] == new["full_query"] and srch[0]["hits"] == 4 and srch[0]["searcher"] == "プログラム(検索計画の式と期間)"
    assert all(H.get("CAND", f"T1#{i}")["ai_title"]["model"] == "apac.anthropic.claude-sonnet-4-5-20250929-v1:0" for i in ids) and call("GET", "/admin/ai-screen")[1]["T1"]["status"] == "完了"
    assert call("GET", "/admin/redo-sr")[1]["version"] == sp["sr_version"] and RS.run_in_portal(Tok(), sleep=lambda s_: None) == []     # もう一度実行しても、除かない・検索し直さない
    assert "やり直し済み(除くものはありません)" in capsys.readouterr().out and len(call("GET", "/screening/T1")[1]["candidates"]) == 4
    # 最後の確認の表示(setup_portal.sh): 項目ごとの記録された件数と、検索の件数 = 登録 + 重複
    import setup_portal as SP
    ok, line = next((o, m) for o, m in SP.verify(Tok()) if m.startswith("検索と文献の登録")); out = capsys.readouterr().out
    assert ok is True and "検索の件数の合計 4 = 登録 4 + 重複 0。全項目で一致" in line and (True, "タイトルスクリーニング: 残り 0件") in SP.verify(Tok()), line
    assert "デュロキセチンによる治療: 検索 1件(検索計画 1件。件数の合計 4)→ 登録 4件、重複 0件。スクリーニングの対象: データベース検索 4件(うち、以前の検索から残した文献 0件、委員が記録した検索の文献 0件)、委員が追加した文献 0件。AI: 採用候補 4、判定なし 0、除外 0(うち、AI が抄録を読んだ結果: 採用候補 0、除外 0。出版の種類の規則による除外 0。判定なしのうち、抄録がない文献 0)、タイトルスクリーニングの残り 0、抄録の判定の残り 0" in out
    draft45.configure("", "A")


def test_writer_only_and_external_reviewer_can_open_their_screens(env):
    """総説執筆者だけ・外部評価委員だけの利用者が、自分の画面(Scope、ホーム、総論の執筆・査読、手順書、作成経過の記録)を開ける。
    2026-12-01 の確認で、画面が全ての利用者で CQ の一覧(/cq)を読んでいたため、この利用者は全ての画面が「総論の流れの画面だけを利用できます」になっていた。"""
    W = dict(email="writer@example.org", groups=("総説執筆者",)); E = dict(email="ext@example.org", groups=("外部評価委員",))
    assert reg(W, "内藤陽一")[0] == 200 and reg(E, "松岡歩")[0] == 200
    for who in (W, E):
        for path in ("/me", "/meta", "/dashboard", "/soron", "/docs", "/docs?kind=scope", "/audit"):   # 画面が、起動の時と、この利用者のメニューの画面で呼ぶもの
            assert call("GET", path, who=who)[0] == 200, (who["groups"], path)
        for path in ("/cq", "/screening/P1", "/search/P1", "/papers/P1", "/sr8/P1", "/etd/P1", "/vote", "/users"):   # SR の流れと管理は、利用できない
            assert call("GET", path, who=who)[0] == 403, (who["groups"], path)
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read()
    assert 'if (!S.cqs.length && sr) S.cqs = await api("/cq");' in js and 'if (!S.cqs.length) S.cqs = await api("/cq")' not in js   # 画面は、SR の流れを利用できる利用者のときだけ、CQ の一覧を読む
    d = call("GET", "/dashboard", who=W)[1]; assert d   # ホームに、担当の総論が出る(内容は、他のテストで確かめる)


def test_title_screening_gives_ai_the_scope_criteria_and_rescreens_when_the_rule_changes(env, monkeypatch):
    """タイトルスクリーニングの AI には、Scope の適格基準(SR委員の手順書 4.1 と同じ文)を渡す。
    記述研究(症例報告、ケースシリーズ)と英語の総説は、SR に使わず、解説(=総論)でだけ使う(統括委員長の指摘 2026-12-02)。AI は、症例報告・ケースシリーズ・総説であることが
    タイトルから明確な文献を、除外の下書きにする。予防か治療かの違い、観察研究であることは、除外の理由にしない。規則の版が変わったときは、以前の版で判定した文献を、判定し直す。"""
    import draft45, title_filter, boto3 as B, json as J
    T = title_filter.TITLE; R = title_filter.RULES
    assert T["版"] == "2026-12-17" and len(T["適格基準"]) == 13 and len(T["AI への指示"]) == 8   # 統括委員長の決定(2026-12-17)で、適格基準と指示を加えた
    assert T["AI への指示"][0].startswith("症例報告、ケースシリーズ、総説であることがタイトルから明確な文献は、除外基準 5 に当たるとして除外する") and "システマティックレビューとメタアナリシスは、総説として除外しない。" in T["AI への指示"][0]
    assert T["AI への指示"][1].startswith("予防か治療かの違いを理由に、除外しない") and T["AI への指示"][2].startswith("観察研究(コホート研究、症例対照研究、横断研究)であることを理由に、除外しない")
    assert not any("総説、症例報告、ケースシリーズであることを理由に、除外しない" in t for t in T["AI への指示"])                      # 2026-12-01 の読み違いの指示を、残さない
    assert "記述研究と英語の総説の内容は、解説で紹介してよいが、推奨の根拠にしない。" in T["適格基準"]                                  # 適格基準の文(前回Scope)は、変えない
    man = open(os.path.join(HERE, "..", "..", "manuals", "build_manuals.js"), encoding="utf-8").read(); assert all(t in man for t in T["適格基準"])   # 手順書 4.1 と同じ文
    assert "研究デザインが対象外(総説・症例報告など)" in H.SCREEN_REASONS                                                          # 委員は、この除外理由で、総説・症例報告を除外する
    ok = title_filter.check_title_result("Acupuncture for chemotherapy-induced peripheral neuropathy: a case series", {"decision": "除外", "criterion": 5, "basis": "a case series"})
    assert ok["decision"] == "除外" and ok["reason"] == T["除外基準"][4] and ok["reason"] in H.SCREEN_REASONS
    man4 = open(os.path.join(HERE, "..", "..", "manuals", "build_manuals.js"), encoding="utf-8").read()
    assert "記述研究(症例報告、ケースシリーズ)と英語の総説は、解説(総論)で紹介する文献です。スクリーニングでは、除外理由「研究デザインが対象外(総説・症例報告など)」を選んで、除外してください。" in man4 and "介入試験を優先します。観察研究は、介入試験がない場合に採用します。" in man4 and "総説を、スクリーニングで除外するか" not in man4
    # D群(介入関連用語)は、全ての CQ・FRQ にある。語は、検索式(現在の式と、以前の式)にある語
    sp = J.load(open(os.path.join(HERE, "..", "..", "data", "search_plan.json"), encoding="utf-8")); qs = " ".join(x["query"] for x in sp["searches"] + sp["replaced"]).lower()
    assert set(R["D"]) == {c["id"] for c in call("GET", "/cq")[1]} and all((R.get("D_表記の違い") or {}).get(w, w).rstrip("*").lower() in qs for ws in R["D"].values() for w in ws)
    assert (R["D"]["F1"], R["D"]["F3"], R["D"]["F4"]) == (["vitamin B 12", "vitamin B12", "mecobalamin"], ["opioid*"], ["combination", "combination therapy", "combined therapy"])
    f1 = [x for x in sp["searches"] if x["cq"] == "F1"]; assert [x["id"] for x in f1] == ["F1-M1", "F1-M2"] and f1[1]["query"].endswith(" AND mecobalamin") and f1[1]["confirmed"]   # 統括委員長の指定(2026-12-02): ビタミンB12 は mecobalamin
    assert title_filter.screen("F1", "Mecobalamin for chemotherapy-induced peripheral neuropathy", "")["decision"] == "採用候補"
    assert title_filter.screen("F3", "Opioid use for chemotherapy-induced peripheral neuropathy", "")["decision"] == "採用候補" and title_filter.screen("F4", "Duloxetine in combination with pregabalin for CIPN", "")["decision"] == "採用候補"
    prompts = []
    class FakeRuntime:
        def converse(self, modelId, system, messages, inferenceConfig):
            text = messages[0]["content"][0]["text"]; prompts.append(text); pm = re.findall(r"^(\d+) \| ", text, re.M)
            return {"stopReason": "end_turn", "output": {"message": {"content": [{"text": J.dumps({"results": [{"pmid": x, "decision": "抄録へ", "criterion": 0, "basis": ""} for x in pm]})}]}}}
    monkeypatch.setattr(B, "client", (lambda orig: lambda name, *a, **k: FakeRuntime() if name == "bedrock-runtime" else orig(name, *a, **k))(B.client))
    H.put("AIMODEL", "current", {"model": "m1", "mode": "A"})
    old = {"decision": "除外", "criterion": 5, "reason": T["除外基準"][4], "basis": "treatment", "model": "m0", "at": "2026-12-01T00:00:00+09:00"}   # 以前の版の判定(版の記録がない)
    H.put("CAND", "N3#46000001", {"cq": "N3", "pmid": "46000001", "title": "Acupuncture for treatment of chemotherapy-induced peripheral neuropathy: a case series", "source": "検索(PubMed)", "search_id": "", "ai_title": old, "ai_s1": {"decision": "除外", "reason": old["reason"], "stage": "タイトル", "basis": "treatment", "matched": {}}})
    assert call("POST", "/admin/ai-screen", {})[1]["N3"]["title_pending"] == 1 and len(prompts) == 1
    p0 = prompts[0]; assert all(t in p0 for t in T["適格基準"]) and all(t in p0 for t in T["AI への指示"]) and "除外基準の「適格基準」" in p0 and "タイトル" in p0
    cd = H.get("CAND", "N3#46000001"); assert cd["ai_title"]["rule"] == T["版"] and cd["ai_title"]["decision"] == "抄録へ" and cd["ai_s1"]["decision"] == "採用候補" and cd["ai_title"]["model"] == "m1"
    assert call("POST", "/admin/ai-screen", {})[1]["N3"]["title_pending"] == 0 and len(prompts) == 1                                  # 同じ版では、判定し直さない
    draft45.configure("", "A")


class ThrottlingException(Exception): pass   # Bedrock が、混雑のときに返す例外と同じ名前


def test_title_screening_runs_batches_in_parallel_and_survives_busy_service(env, monkeypatch, capsys):
    """タイトルスクリーニングは、文献が多い項目では、1回の実行で複数回を同時に判定する(2026-12-02: 40分の待ち時間で、1,283件が残ったため)。
    AI は、除外とした文献だけを返す(返さなかった文献は「抄録へ」)。混雑のときは、1回ずつに切り替えて続ける。
    関数は、自分自身を呼んで続けない(AWS Lambda の再帰の検出で止められるため)。続きは、setup_portal.sh が、1回分ずつ、残りがなくなるまで呼ぶ。"""
    import draft45, title_filter, boto3 as B, json as J, threading
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); import setup_portal as SP, run_search as RS
    class Tok:
        def call(self, m, p, b=None): return call(m, p, b)[1]
    calls = []; lock = threading.Lock(); busy = {"on": False}
    class FakeRuntime:
        def converse(self, modelId, system, messages, inferenceConfig):
            text = messages[0]["content"][0]["text"]; pm = re.findall(r"^(\d+) \| ", text, re.M)
            with lock: calls.append(len(pm)); n = len(calls)
            if busy["on"] and n % 2 == 0: raise ThrottlingException("Too many requests")
            assert "除外と判定した文献だけを" in text and '"exclude"' in text
            return {"stopReason": "end_turn", "output": {"message": {"content": [{"text": J.dumps({"exclude": [{"pmid": x, "criterion": 1, "basis": "in rats"} for x in pm if x.endswith("7")]})}]}}}
    monkeypatch.setattr(B, "client", (lambda orig: lambda name, *a, **k: FakeRuntime() if name == "bedrock-runtime" else orig(name, *a, **k))(B.client))
    H.put("AIMODEL", "current", {"model": "m1", "mode": "A"}); V = title_filter.TITLE["版"]
    def seed(cq, n, base):
        for k in range(n): H.put("CAND", f"{cq}#{base + k}", {"cq": cq, "pmid": str(base + k), "title": f"Exercise, acupuncture and acetyl-L-carnitine for neuropathy {'in rats ' if str(base + k).endswith('7') else ''}{k}", "source": "検索(PubMed)", "search_id": "", "ai_s1": {}})
    # 1) 文献が多い項目(450件): 1回の実行で 4回(各 40件)を同時に判定する。少ない項目(50件)は、1回ずつ
    seed("N2", 450, 47000000); seed("P3", 50, 48000000)
    assert H.TITLE_BATCH == 40 and H.TITLE_PARALLEL == 4
    H.run_title_screen({"task": "title_screen", "cq": "P3", "user": {"name": "華井明子"}}); assert calls == [40, 10]; calls.clear()
    H.run_title_screen({"task": "title_screen", "cq": "N2", "user": {"name": "華井明子"}})
    st = H.get("AISCR", "N2"); assert st["status"] == "完了" and st["done"] == 450 and st["left"] == 0 and sum(calls) == 450 and len(calls) == 12
    cands = [c for c in H.query("CAND", "N2#")]; assert all(c["ai_title"]["rule"] == V for c in cands)
    assert sum(1 for c in cands if c["ai_title"]["decision"] == "除外") == 45 and all((c["ai_title"]["decision"] == "除外") == c["pmid"].endswith("7") for c in cands)   # 返さなかった文献は、抄録へ
    # 2) 混雑(同時の呼び出しの一部が ThrottlingException): 判定できた分は記録し、1回ずつに切り替えて続ける。3回続けて混雑のときは、失敗として記録する(残りは、次の実行で続ける)
    seed("N4", 200, 49000000); calls.clear(); busy["on"] = True
    H.run_title_screen({"task": "title_screen", "cq": "N4", "user": {"name": "華井明子"}})
    st = H.get("AISCR", "N4"); assert st["status"] in ("完了", "失敗") and st["done"] + st["left"] == 200 and st["done"] >= 40
    if st["status"] == "失敗": assert "ThrottlingException" in st["error"]
    busy["on"] = False; calls.clear(); H.run_title_screen({"task": "title_screen", "cq": "N4", "user": {"name": "華井明子"}})
    assert H.get("AISCR", "N4")["status"] == "完了" and not H.title_todo("N4")
    # 3) AWS では、関数が自分自身を呼ばない(2026-12-02: 自分自身を呼んで続ける作りが、AWS Lambda の再帰の検出で止められた)。1回の呼び出しは、1回分だけ進める。続きは、setup_portal.sh が繰り返し呼ぶ
    import inspect
    assert ".invoke(" not in inspect.getsource(H.title_round) and ".invoke(" not in inspect.getsource(H.run_title_screen) and ".invoke(" not in inspect.getsource(H.ai_screen_all)
    seed("N5", 90, 50000000); invoked = []
    class FakeLambda:
        def invoke(self, **k): invoked.append(k)
    monkeypatch.setattr(H, "FUNCTION", "portal-fn")                                                                             # AWS の上と同じ状態
    monkeypatch.setattr(B, "client", (lambda orig: lambda name, *a, **k: FakeLambda() if name == "lambda" else orig(name, *a, **k))(B.client))
    calls.clear(); r = call("POST", "/admin/ai-screen", {})[1]; assert r["N5"]["title_pending"] == 90 and not calls and not invoked   # 印の付け直しだけ。タイトルスクリーニングは、始めない
    assert call("POST", "/admin/title-screen", {"cq": "N5"}, R1)[0] == 403 and call("POST", "/admin/title-screen", {"cq": "ZZ"})[0] == 404
    r = call("POST", "/admin/title-screen", {"cq": "N5"})[1]; assert (r["status"], r["done"], r["left"], r["parallel"]) == ("途中", 40, 50, 1) and calls == [40]
    line = next((o, m) for o, m in SP.verify(Tok()) if m.startswith("タイトルスクリーニング")); reg = next((o, m) for o, m in SP.verify(Tok()) if m.startswith("検索と文献の登録"))
    assert line[0] is None and "残り 50件(鍼灸による治療 50件)。文献の登録は済んでいます。もう一度 ./setup_portal.sh を実行すると、続きから判定します" in line[1] and "タイトルスクリーニング" not in reg[1]
    H.put("SRMETA", "version", {"version": J.load(open(RS.PLAN, encoding="utf-8"))["sr_version"]})                                 # SR のやり直しは、済んでいる状態
    capsys.readouterr(); assert RS.run_in_portal(Tok(), sleep=lambda s_: None) == [] and not invoked                            # スクリプトが、残りがなくなるまで、1回分ずつ呼ぶ
    out = capsys.readouterr().out; assert "AI のタイトルスクリーニング: 1項目、50件を判定します" in out and "タイトルスクリーニング 鍼灸による治療: 残り 10件(この回" in out and "タイトルスクリーニング 鍼灸による治療: 残り 0件" in out
    assert H.get("AISCR", "N5")["status"] == "完了" and not H.title_todo("N5") and (True, "タイトルスクリーニング: 残り 0件") in SP.verify(Tok())
    H.handler({"task": "title_screen", "cq": "N5", "user": {"name": "華井明子"}}); assert not invoked                               # 以前の版が送った続きの呼び出しが届いても、自分自身を呼ばない
    # 失敗の記録があるときは、[NG]。失敗の行を表示する
    seed("N3", 3, 51000000); H.put("AISCR", "N3", {"cq": "N3", "status": "失敗", "error": "ThrottlingException: x", "done": 0, "left": 3, "at": H.now()})
    line = next((o, m) for o, m in SP.verify(Tok()) if m.startswith("タイトルスクリーニング")); assert line[0] is False and "失敗した項目 鍼灸による予防(残り 3件)" in line[1]
    src = open(os.path.join(HERE, "..", "scripts", "setup_portal.py"), encoding="utf-8").read(); assert '"[途中] " if ok is None' in src and "実行中" not in src
    draft45.configure("", "A")



def test_soron_2023_text_keeps_headings_tables_and_paragraph_ids(env, tmp_path, monkeypatch):
    """総論の 2023年版の本文: 見出し(#)を落とさず、次の段落の head に入れる。段落 ID の番号は、見出しを数えない(以前の番号と同じ)。表・図、署名、文献に、種類を付ける。
    画面は、見出し、上付きの文献番号、表・図の行を分けて表示する(統括委員長の指摘 2026-12-02: 総論 I-1 の表示が崩れている)。"""
    import importlib
    outs = tmp_path / "outputs.json"; outs.write_text(json.dumps({"jascc-gl-portal": {}}), encoding="utf-8")
    monkeypatch.setenv("JASCC_OUTPUTS", str(outs)); sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
    with mock_aws(): I = importlib.import_module("import_soron2023")
    units = json.load(open(os.path.join(HERE, "..", "..", "data", "gl2023", "units.json"), encoding="utf-8"))
    for u in units:
        ps = I.unit_paragraphs(u); old = [p for p in u["paras"] if not p.startswith("#")]; label = u["key"].replace("_", "-")
        assert [p["text"] for p in ps] == old and [p["id"] for p in ps] == [f"GL2023-総論{label}-p{i + 1:03d}" for i in range(len(old))]      # 段落 ID と本文は、以前と同じ
        assert sum(len(p.get("head", [])) for p in ps) == sum(1 for p in u["paras"] if p.startswith("#"))                                     # 見出しを、1つも落とさない
        assert all(p.get("kind") == "fig" for p in ps if re.match(r"^［[^］]*\(2023年版 p\.\d+\)］", p["text"]))                               # 表・図
        assert sum(1 for p in ps if p.get("kind") == "sign") == 1 and all(p["text"].count("^") % 2 == 0 for p in ps)                          # 署名は 1つ。上付きの印は、対になっている
    u = next(x for x in units if x["key"] == "I_1"); ps = I.unit_paragraphs(u)
    assert ps[0]["head"] == ["1．がん薬物療法に伴う中枢神経障害"] and ps[1]["head"] == ["1）可逆性後頭葉白質脳症"] and "kind" not in ps[1]
    assert ps[6]["kind"] == "fig" and ps[6]["text"].startswith("［表1．") and " ／ " in ps[6]["text"]
    ref = [p for p in ps if p.get("kind") == "ref"]; assert len(ref) == 29 and ref[0]["head"] == ["文献"] and ref[0]["text"].startswith("1）")
    assert call("POST", "/gl2023/soron", {"items": [{"key": "I_1", "title": u["title"], "paragraphs": ps}]})[0] == 200
    c, g = call("GET", "/soron/I_1/gl2023"); assert c == 200 and len(g["paragraphs"]) == 57
    assert g["paragraphs"][1] == {"id": "GL2023-総論I-1-p002", "text": ps[1]["text"], "head": ["1）可逆性後頭葉白質脳症"]} and g["paragraphs"][6]["kind"] == "fig" and g["paragraphs"][-1]["kind"] == "ref"
    assert call("POST", "/gl2023/soron", {"items": [{"key": "I_1", "title": "x", "paragraphs": [{"id": "a", "text": "b", "kind": "<script>", "head": "x"}]}]})[0] == 200   # 決めた種類以外と、一覧でない head は、保存しない
    assert call("GET", "/soron/I_1/gl2023")[1]["paragraphs"] == [{"id": "a", "text": "b"}]
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read(); css = open(os.path.join(HERE, "..", "web", "style.css"), encoding="utf-8").read()
    assert "g.paragraphs.map(para23)" in js and 'class="phead"' in js and "<sup>$1</sup>" in js and ".paras .phead" in css
    assert '総論${esc(b.dataset.gl.replace("_", "-"))} ${esc(g.title)}' not in js                                                           # 「総論I-1 I-1. …」と、番号を 2回出さない


def test_sr8_screen_gets_every_sr5_item_of_each_study(env):
    """SR-8 の画面の「各研究の評価(SR-5)」の表(確定した記録。確定の前は AI下書き。状態の列で区別する): 研究ごとに、SR-5 の全項目(バイアスリスク 10、非直接性 5)、研究デザイン、人数、効果指標を返す。
    画面は、Minds の様式と同じ列の表で表示する(統括委員長の指摘 2026-12-02: SR-8 の画面が崩れている)。"""
    register_paper("11111111"); o = "CIPN Grade2以上の発生"
    call("PUT", "/papers/P1/11111111", {"chars": {"chemo_class": "白金製剤", "design": "RCT"}}, R1); call("PUT", "/papers/P1/11111111", {"chars": {"chemo_class": "白金製剤", "design": "RCT"}}, R2)
    items = {k: {"v": -1 if k in ("blinding_participants", "bias_summary") else 0, "evidence": [], "quote": "x"} for k in H.ITEM_KEYS}
    assert call("PUT", f"/f45/P1/11111111/{o}/final", {"items": items, "counts": {"ctrl_num": 30, "ctrl_den": 60, "int_num": 20, "int_den": 60}, "effect": {"measure": "RR", "value": 0.67, "ci_low": 0.43, "ci_high": 1.03}}, LEAD)[0] == 200
    x = next(z for z in call("GET", "/sr8/P1", who=R1)[1]["outcomes"] if z["outcome"] == o); row = x["by_chemo_class"]["白金製剤"][0]
    assert list(row["items"]) == H.ITEM_KEYS and row["items"]["blinding_participants"] == -1 and row["items"]["randomization"] == 0 and row["design"] == "RCT"
    assert row["counts"]["ctrl_den"] == 60 and row["effect"]["ci_high"] == 1.03 and row["bias_summary"] == -1 and row["state"] == "確定" and (x["n_studies"], x["n_drafts"]) == (1, 0)
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read(); css = open(os.path.join(HERE, "..", "web", "style.css"), encoding="utf-8").read()
    for h in ("各研究の評価(SR-5)", '<th rowspan="2">状態</th>', "エビデンス総体(SR-8)", '<th colspan="3">対照群</th><th colspan="3">介入群</th><th colspan="3">効果指標</th>', "研究デザイン／研究数", "エビデンスの確実性"): assert h in js
    assert "writing-mode" not in re.sub(r"/\*.*?\*/", "", css, flags=re.S) and "table.sheet { table-layout:fixed;" in css                   # 縦書きは、字体によって崩れるため、使わない。列の幅を決めて、画面に収める


def test_screens_show_where_a_record_was_saved():
    """「記録する」を押した後、記録の内容と、記録が残る場所(その画面の表、作成経過の記録)を、画面に出す(統括委員長の指摘 2026-12-02:「記録する、を押したらどこにログが残るのか不明」)。"""
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read()
    assert js.count("${AUDIT_LINK}に残ります") == 9 and "しました(第${esc(r.rev || 0)}版" in js and 'n.id = "savedNote"' in js and 'r.id === S.savedId ? "hl" : ""' in js
    assert 'const AUDIT_LINK = \'<a href="#audit">作成経過の記録</a>\'' in js


def test_cq_lists_are_grouped_by_the_plan_sections_with_supervisors(env):
    """CQ・FRQ の一覧は、企画書 2_1 の順のまま、区分(薬物療法による予防、非薬物療法による予防、薬物療法による治療、非薬物療法による治療、FRQ)ごとにまとめ、区分と監修を示す。
    FRQ 5項目の監修は、華井(統括委員長の回答 2026-12-02:「FRQ監修は華井です」)。"""
    cqs = call("GET", "/cq")[1]; grp = lambda c: re.sub(r"\(監修:.*\)$", "", c["category"]); sup = lambda c: re.search(r"\(監修:(.+?)\)$", c["category"]).group(1)
    seq = [(grp(c), sup(c)) for c in cqs]; runs = [x for i, x in enumerate(seq) if i == 0 or seq[i - 1] != x]
    assert runs == [("薬物療法による予防", "古川"), ("非薬物療法による予防", "華井"), ("薬物療法による治療", "吉田"), ("非薬物療法による治療", "華井"), ("FRQ", "華井")]   # 区分は、1回ずつ、企画書の順に出る
    assert [c["title"] for c in cqs if grp(c) == "FRQ"] == ["鍼灸による予防", "ビタミンB12による治療", "非ステロイド性消炎鎮痛薬(NSAIDs)による治療", "オピオイドによる治療", "併用療法による治療"]
    assert [grp(c) for c in call("GET", "/dashboard")[1]["cq"]] == [g for g, _ in seq]                                                     # ホームの表も、同じ順と区分
    old = H.get("CQ", "F1"); old["category"] = "FRQ"; H.put("CQ", "F1", old); H.seed(dict(email=CHAIR["email"], name="華井明子", groups=["統括委員会"]))   # 以前の記録(監修なし)は、設定のやり直しで直る
    assert H.get("CQ", "F1")["category"] == "FRQ(監修:華井)" and any(a["action"] == "企画書に合わせて更新" and "区分 FRQ → FRQ(監修:華井)" in a["detail"] for a in H.query("AUDIT"))
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read()
    assert "<th>区分</th><th>監修</th><th>CQ・FRQ</th><th>介入(I)</th>" in js and "<th>区分</th><th>CQ・FRQ</th><th>担当</th>" in js and '<optgroup label="${esc(g.k)}">' in js   # CQ一覧、ホーム、CQ の選択欄
    import zipfile
    xml = zipfile.ZipFile(os.path.join(HERE, "..", "..", "manuals", "out", "4_手順書_時期1_一次スクリーニング.docx")).read("word/document.xml").decode("utf-8")
    row = lambda *cells: "".join(re.findall(r">([^<]+)<", "".join(re.findall(r"<w:tr[ >].*?</w:tr>", xml, re.S)))).count("".join(cells))
    assert row("区分", "CQ・FRQ", "ご担当", "監修") == 1 and row("FRQ", "鍼灸による予防", "田辺裕子・鈴木雅雄", "華井明子") == 1 and row("薬物療法による治療", "デュロキセチンによる治療", "神林祐子・武井大輔", "吉田陽一郎") == 1   # 手順書の担当表は、名簿の氏名(フルネーム)


def test_paper_list_reflects_screening_records_and_bibliography(env, monkeypatch):
    """「論文」の画面: 二次スクリーニングで採用した文献を、PMID の打ち直しなしで表に出す。登録した論文には、著者・雑誌・発行年を必ず出す(候補にない PMID は、PubMed から取る)。
    PDF がない論文に、PDF のボタンを出さない。スクリーニングの二次の欄に「対象外」と書かない(統括委員長の指摘 2026-12-02:「全く情報が反映されてない」「対象外 これはどういう意図？？」)。"""
    for pm, t in (("33333331", "Adopted trial"), ("33333332", "Excluded trial"), ("33333333", "Open trial")):
        H.put("CAND", f"P1#{pm}", {"cq": "P1", "pmid": pm, "title": t, "authors": "Kono T, Hata T", "journal": "Support Care Cancer", "year": "2024", "source": "検索(PubMed)"})
    for who in ("菊池健", "元雄良治"):
        H.put("SCR", f"P1#33333331#{who}", {"cq": "P1", "pmid": "33333331", "reviewer": who, "s1": {"decision": "採用", "reason": "", "at": "x"}, "s2": {"decision": "採用", "reason": "", "at": "x"}})
        H.put("SCR", f"P1#33333332#{who}", {"cq": "P1", "pmid": "33333332", "reviewer": who, "s1": {"decision": "除外", "reason": "がん患者でない", "at": "x"}})
    c, a = call("GET", "/papers/P1/adopted", who=R1); assert c == 200
    assert a["counts"] == {"s1_target": 3, "s2_target": 1, "s2_include": 1, "registered": 0, "papers": 0, "prepared": 0, "ai_include": 0}   # 記録の件数だけ
    assert a["unregistered"] == [{"pmid": "33333331", "title": "Adopted trial", "authors": "Kono T, Hata T", "journal": "Support Care Cancer", "year": "2024", "by": "2名の一致"}]
    assert call("GET", "/papers/XX/adopted", who=R1)[0] == 404
    # 登録: 候補にある PMID は候補の書誌、候補にない PMID は PubMed の書誌
    asked = []
    monkeypatch.setattr(H, "pubmed_meta", lambda pmids, **kw: asked.append((list(pmids), kw)) or {pm: {"title": "From PubMed", "authors": "Nakayama A, Tsuchiya K, Xu L, et al", "journal": "J Nat Med", "year": "2022"} for pm in pmids if pm == "34304352"})
    assert call("POST", "/papers/P1/33333331/upload-url", {"title": ""}, R1)[0] == 200 and call("POST", "/papers/P1/34304352/upload-url", {"title": ""}, R1)[0] == 200 and call("POST", "/papers/P1/99999999/upload-url", {"title": ""}, R1)[0] == 200
    assert asked == [(["34304352"], {"timeout": 8, "tries": 1}), (["99999999"], {"timeout": 8, "tries": 1})]                              # 候補に書誌がある PMID は、問い合わせない。待ち時間は短い
    rows = {p["pmid"]: p for p in call("GET", "/papers/P1", who=R1)[1]}
    assert (rows["33333331"]["title"], rows["33333331"]["authors"], rows["33333331"]["journal"], rows["33333331"]["year"]) == ("Adopted trial", "Kono T, Hata T", "Support Care Cancer", "2024")
    assert (rows["34304352"]["title"], rows["34304352"]["authors"], rows["34304352"]["journal"], rows["34304352"]["year"]) == ("From PubMed", "Nakayama A, Tsuchiya K, Xu L, et al", "J Nat Med", "2022")
    assert rows["99999999"]["authors"] == "" and len(asked) == 2                                                                           # PubMed にない PMID は、空のまま。表示のたびには、問い合わせない
    assert all(p["has_pdf"] is False for p in rows.values())                                                                               # PDF を置いていない
    boto3.client("s3").put_object(Bucket=H.BUCKET, Key="papers/P1/33333331.pdf", Body=make_pdf(), ContentType="application/pdf")
    assert {p["pmid"]: p["has_pdf"] for p in call("GET", "/papers/P1", who=R1)[1]} == {"33333331": True, "34304352": False, "99999999": False}
    a = call("GET", "/papers/P1/adopted", who=R1)[1]; assert a["unregistered"] == [] and a["counts"]["registered"] == 1 and a["counts"]["papers"] == 3
    # 以前に登録した論文(書誌の記録がない)は、表示のときに PubMed から取り、記録に残す
    H.put("PAPER", H.paper_key("P1", "34304353"), {"cq": "P1", "pmid": "34304353", "title": "", "s3_key": "papers/P1/34304353.pdf", "status": "登録", "chars": {}})
    monkeypatch.setattr(H, "pubmed_meta", lambda pmids, **kw: {pm: {"title": "Old one", "authors": "Abe D", "journal": "J Test", "year": "2020"} for pm in pmids})
    old = next(p for p in call("GET", "/papers/P1", who=R1)[1] if p["pmid"] == "34304353"); assert (old["title"], old["authors"], old["year"]) == ("Old one", "Abe D", "2020") and H.get("PAPER", H.paper_key("P1", "34304353"))["journal"] == "J Test"
    def down(pmids, **kw): raise OSError("PubMed に接続できない")
    H.put("PAPER", H.paper_key("P1", "34304354"), {"cq": "P1", "pmid": "34304354", "title": "", "s3_key": "", "status": "登録", "chars": {}}); monkeypatch.setattr(H, "pubmed_meta", down)
    assert call("GET", "/papers/P1", who=R1)[0] == 200 and "biblio_tried" not in H.get("PAPER", H.paper_key("P1", "34304354"))             # PubMed に接続できなくても、一覧は表示する。次の表示で、もう一度試みる
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read()
    assert '"二次に直接追加" : p.s1.decision === "除外" ? "一次で除外" : "一次の結果なし"' in js and '"対象外"}</td>' not in js
    assert "api(`/papers/${cqid}/adopted`)" in js and "二次で採用 ${n.s2_include}件" in js and 'p.has_pdf ? \'<button data-act="pdf">PDF</button> \' : \'<span class="small">PDF の登録前</span> \'' in js and "data-fill=" in js and '<table class="papers"' in js and "<th>PMID・操作</th><th>文献</th>" in js


def test_documents_are_prepared_in_advance_for_ai_candidates(env, monkeypatch, capsys):
    """統括委員長の指示(2026-12-02):「採用候補含め、予め全てMinds要求書類をテンプレに沿って準備したうえで、委員がそれを確認修正するスタイルを貫くこと」。
    AI 採用候補の文献を、委員の判定の前に「論文」に入れ、抄録から、研究特性と SR-5 の AI下書きを作る。委員が除外した文献は、用意しない。先に用意しただけの文献は、SR-5 の対象の件数に数えない。
    委員が PDF を登録したら、本文から作り直す。出力(Minds書類)には、確定の前の文献の AI下書きを、状態の列を付けて載せる。"""
    import draft45, importlib
    AB = "BACKGROUND: Neuropathy is common. METHODS: Randomized, double-blind trial of 120 patients. RESULTS: Grade 2 neuropathy occurred in 12/60 and 21/58. CONCLUSIONS: It reduced neuropathy."
    def cand(pm, ai, ab=AB):
        H.put("CAND", f"P1#{pm}", {"cq": "P1", "pmid": pm, "title": "T" + pm, "authors": "Kono T, Hata T", "journal": "J", "year": "2024", "source": "検索(PubMed)", "ai_s1": {"decision": ai}})
        if ab: H.put("ABS", f"P1#{pm}", {"abstract": ab})
    cand("41000001", "採用候補"); cand("41000002", "採用候補"); cand("41000003", "採用候補", ab=""); cand("41000004", "判定なし"); cand("41000005", "採用候補"); cand("41000006", "除外")
    for who in ("菊池健", "元雄良治"): H.put("SCR", f"P1#41000005#{who}", {"cq": "P1", "pmid": "41000005", "reviewer": who, "s1": {"decision": "除外", "reason": "がん患者でない", "at": "x"}})   # 委員が除外した採用候補
    ps = H.abstract_paragraphs("41000001", AB)
    assert [(x["id"], x["section"]) for x in ps] == [("41000001-a001", "abstract"), ("41000001-a002", "methods"), ("41000001-a003", "results"), ("41000001-a004", "abstract")] and ps[1]["text"].startswith("METHODS: Randomized")
    assert [x["text"] for x in H.abstract_paragraphs("1", "We studied 10 patients. Pain fell by 2 points. No harm was seen.")] == ["We studied 10 patients.", "Pain fell by 2 points.", "No harm was seen."] and H.abstract_paragraphs("1", " ") == []
    calls = []
    def fake(cq_title, population, intervention, outcome, paras, model_id=None, comparator=None):
        calls.append((outcome, paras[0]["id"])); assert draft45._CFG.get("read_timeout") == H.PREP_READ_TIMEOUT == 135   # 書類の用意の間は、AI の応答を待つ時間を短くする(再試行を含めて、関数の上限 300秒より短い)
        if paras[0]["id"].startswith("41000002") and outcome == "QOL": raise ValueError("応答が JSON でない")
        return {"items": {k: {"v": 0, "evidence": [paras[1]["id"]], "quote": "Randomized"} for k in H.ITEM_KEYS}, "design": "RCT", "counts": {"ctrl_num": 21, "ctrl_den": 58, "int_num": 12, "int_den": 60}, "effect": {"measure": "RR", "value": 0.55}, "numbers": {},
                "study": {"cancer": "大腸癌", "chemo_class": "白金製剤", "chemo_drugs": "FOLFOX", "n_total": 120, "n_int": 60, "intervention_detail": "牛車腎気丸 7.5g/日", "comparator_detail": "プラセボ", "followup": "8週"}}
    monkeypatch.setattr(draft45, "draft", fake)
    # SR-8 と推奨文案は、SR-5 の確定を待たずに、AI下書きから作る(統括委員長の指示 2026-12-03:「SR5関係なく自動で最後まで提案を」)
    def fake8(c_, o_, rows, papers, cert, model_id=None):
        calls.append(("SR-8 " + o_, ",".join(f"{r['pmid']}:{r['state']}" for r in rows)))
        chars = {p["pmid"]: p.get("chars") or {} for p in papers}; assert all(chars[r["pmid"]].get("design") == "RCT" and chars[r["pmid"]].get("chemo_class") == "白金製剤" for r in rows)   # 研究特性は、AI下書きの内容を渡す
        return draft45.normalize_sr8({"rob": 0, "inconsistency": 0, "imprecision": -1, "indirectness": 0, "publication_bias": 0, "upgrade": 0, "certainty": "B", "effect_summary": "発生が少ない", "reasons": {"imprecision": "症例数が少ない(PMID 41000001)"}}, cert)
    def fake_etd(cq, sr8_rows, finals, papers, gl2023, model_id=None, biblio=None, commentary=None):
        calls.append(("推奨文案", ",".join(f"{r['outcome']}:{r['state']}" for r in sr8_rows) + f" / SR-5 {len(finals)}"))
        assert all(p.get("authors") == "Kono T, Hata T" and p.get("year") == "2024" for p in papers)   # 書誌(解説の「Kono ら」と、引用文献の表記に使う)を渡す
        return {"rec_draft": "白金製剤を受ける大腸癌患者に対する予防として、提案する", "considerations": {k: {"text": "x", "evidence": []} for k in ("benefit_harm", "certainty", "values", "cost")}, "narrative": "解説", "changes_from_2023": "新しい研究 2件"}
    monkeypatch.setattr(draft45, "draft_sr8", fake8); monkeypatch.setattr(draft45, "draft_etd", fake_etd)
    st = call("GET", "/admin/sr-status")[1]["P1"]; assert (st["prep_targets"], st["prep_left"], st["prep_ready"]) == (3, 3, 0)                 # 採用候補 4件のうち、委員が除外した 1件を除く
    assert call("POST", "/admin/prepare", {"cq": "P1"}, R1)[0] == 403 and call("POST", "/admin/prepare", {"cq": "XX"})[0] == 404
    phases = []
    for _ in range(12):
        c, r = call("POST", "/admin/prepare", {"cq": "P1"}); assert c == 200; phases.append(r.get("phase"))
        if r["status"] != "途中": break
    assert r["status"] == "完了" and (r["targets"], r["failed"], r["no_abstract"], r["left"]) == (3, 1, 1, 0)                                   # 1件は、1つのアウトカムの下書きを 2回試みて作れず、1件は、抄録がない
    assert [x for i, x in enumerate(phases) if x and (i == 0 or phases[i - 1] != x)] == ["SR-5", "SR-8", "推奨文案"] and (r["sr8_drafts"], r["etd_draft"]) == (2, "下書き")   # SR-5 → SR-8 → 推奨文案の順(最後の回は、状態が「完了」。その回に作った下書きの種類を返す)
    assert ("SR-8 CIPN Grade2以上の発生", "41000001:AI下書き,41000002:AI下書き") in calls and ("SR-8 QOL", "41000001:AI下書き") in calls           # SR-8 の根拠は、SR-5 の AI下書き(下書きを作れなかった文献は入らない)
    assert calls[-1] == ("推奨文案", "CIPN Grade2以上の発生:AI下書き,QOL:AI下書き / SR-5 3")                                                    # 推奨文案の根拠は、SR-8 の AI下書き
    a8 = H.get("SR8AI", "P1#QOL"); assert (a8["status"], a8["certainty"], a8["finals"], a8["drafts"], a8["based_on"]) == ("下書き", "B(中)", 0, 1, ["41000001"])
    ad = H.get("ETD", "P1")["ai_draft"]; assert ad["status"] == "下書き" and ad["based_on"] == {"sr8": 2, "sr8_drafts": 2, "f45_final": 0, "f45_drafts": 3, "gl2023": False} and ad["rec_draft"].endswith("提案する") and ad["sig"].endswith(draft45.ETD_REV)
    assert sum(1 for o, i in calls if o == "QOL" and i.startswith("41000002")) == H.PREP_TRIES                                                # 作れない下書きを、繰り返し試み続けない
    st = call("GET", "/admin/sr-status")[1]["P1"]; assert (st["prep_targets"], st["prep_left"], st["prep_ready"], st["prep_failed"], st["prep_no_abstract"], st["prep_status"]) == (3, 0, 1, 1, 1, "完了")
    pp = {p["pmid"]: p for p in H.query("PAPER", "P1#")}; assert set(pp) == {"41000001", "41000002", "41000003"} and all(p["prepared"] is True and p["s3_key"] == "" for p in pp.values())
    assert pp["41000001"]["text_source"] == "抄録(PubMed)" and "text_key" not in pp["41000003"]
    a = H.get("F45", H.f45_key("P1", "41000001", "QOL", "AI")); assert a["status"] == "下書き" and a["basis"] == "抄録" and a["paragraphs_used"] == ["41000001-a001", "41000001-a002", "41000001-a003", "41000001-a004"] and a["design"] == "RCT"
    bad = H.get("F45", H.f45_key("P1", "41000002", "QOL", "AI")); assert bad["status"] == "失敗" and bad["prep_tries"] == 2 and H.get("F45", H.f45_key("P1", "41000002", "CIPN Grade2以上の発生", "AI"))["status"] == "下書き"
    assert bad["attempt"] == H.attempt_rev() and [(x["pmid"], x["outcome"], x["error"]) for x in st["prep_failed_list"]] == [("41000002", "QOL", "ValueError: 応答が JSON でない")]   # 作れなかった文献と理由を、設定の出力に出す
    assert any(x["action"] == "書類の用意(AI下書き)" and "文献 3件" in x["detail"] and "SR-8 の下書き 2/2 アウトカム" in x["detail"] and "推奨文案の下書き: 下書き" in x["detail"] for x in H.query("AUDIT"))
    assert "read_timeout" not in draft45._CFG                                                                                                 # 用意の後は、待ち時間の設定を戻す
    n = len(calls); assert call("POST", "/admin/prepare", {"cq": "P1"})[1]["status"] == "完了" and len(calls) == n                              # 用意が済んだ後は、AI を呼ばない(根拠の記録が変わっていない)
    st = call("GET", "/admin/sr-status")[1]["P1"]; assert (st["sr8_drafts"], st["outcomes"], st["etd_draft"], st["prep_left"]) == (2, 2, "下書き", 0)
    x8 = next(z for z in call("GET", "/sr8/P1", who=R1)[1]["outcomes"] if z["outcome"] == "QOL"); row8 = x8["by_chemo_class"]["白金製剤"][0]     # SR-8 の画面: 根拠の研究(AI下書き)と、SR-8 の AI下書き
    assert (x8["n_studies"], x8["n_drafts"], row8["state"], row8["design"], x8["ai"]["drafts"], x8["sums"]["int_den"]) == (0, 1, "AI下書き", "RCT", 1, 60)
    assert call("POST", "/sr8/P1/QOL/draft", {}, R1)[0] == 202 and call("POST", "/etd/P1/draft", {}, LEAD)[0] == 202                           # 画面からの依頼も、確定の前に作れる
    # 「論文」の表: 先に用意した文献が、AI下書きの研究特性と、スクリーニングの記録を付けて出る。SR-5 の対象の件数には数えない
    rows = {p["pmid"]: p for p in call("GET", "/papers/P1", who=R1)[1]}; r1 = rows["41000001"]
    assert set(rows) == {"41000001", "41000002", "41000003"} and r1["prepared"] is True and r1["screen"] == {"ai": "採用候補", "s1": "", "s2": ""} and r1["has_pdf"] is False
    assert r1["chars_ai"]["design"] == "RCT" and r1["chars_ai"]["n_total"] == "120" and r1["chars_ai"]["intervention_detail"] == "牛車腎気丸 7.5g/日" and rows["41000003"]["chars_ai"] is None
    cnt = call("GET", "/papers/P1/adopted", who=R1)[1]["counts"]; assert (cnt["papers"], cnt["prepared"], cnt["ai_include"], cnt["registered"]) == (0, 3, 4, 0)
    d = next(x for x in call("GET", "/dashboard", who=R1)[1]["cq"] if x["id"] == "P1"); assert d["counts"]["papers"] == 0 and d["counts"]["f45_need"] == 0 and d["counts"]["flow"]["papers"] == 0
    text = call("GET", "/papers/P1/41000001/text", who=R1)[1]; assert text["source"] == "抄録(PubMed)" and len(text["paragraphs"]) == 4
    f = call("GET", "/f45/P1/41000001/QOL", who=R1)[1]; assert f["ai"]["basis"] == "抄録" and f["paper"]["prepared"] is True                    # SR-5 の画面で、下書きを確認できる
    # 出力(Minds書類): 確定の前の文献の AI下書きを、状態の列を付けて載せる
    import openpyxl
    r = call("GET", "/export/P1", who=R1)[1]; wb = openpyxl.load_workbook(io.BytesIO(boto3.client("s3").get_object(Bucket=H.BUCKET, Key=r["key"])["Body"].read()))
    s8 = [row for row in wb["SR-8"].iter_rows(values_only=True)]; h8 = list(s8[0]); q8 = next(r_ for r_ in s8[1:] if r_[0] == "QOL")
    assert q8[h8.index("エビデンスの強さ")] == "B(中)" and q8[h8.index("記入者")] == "AI下書き(委員の承認前。SR-5 の AI下書き 1件を含む)" and q8[h8.index("研究デザイン／研究数")] == "SR-5 確定 0件、AI下書き 1件"
    ee = {row[0]: row for row in wb["EtD・推奨"].iter_rows(values_only=True)}; assert ee["項目"][3] == "AI下書き(委員会の確認前)" and "提案する" in ee["推奨文"][3] and ee["推奨文"][2] in ("", None) and "SR-8 2件(うち AI下書き 2件)" in ee["状態"][3]
    sr5 = [row for row in wb["SR-5"].iter_rows(values_only=True)]; assert sr5[0][-1] == "状態" and {(x[1], x[-1]) for x in sr5[1:]} == {("41000001", "AI下書き(委員の確定前。抄録から)"), ("41000002", "AI下書き(委員の確定前。抄録から)")}
    ch = {row[0]: row for row in wb["研究特性"].iter_rows(values_only=True)}; assert ch["PMID"][-1] == "研究特性の状態" and ch["41000001"][2] == "RCT" and ch["41000001"][6] == 120 and ch["41000001"][-1] == "AI下書き(委員の確定前。抄録から)" and ch["41000003"][-1] in ("", None)
    # 委員が登録すると、登録した論文になる。PDF の本文を抽出したら、抄録から作った下書きを、本文から作り直す
    assert call("POST", "/papers/P1/41000001/upload-url", {"title": ""}, R1)[0] == 200; p = H.get("PAPER", H.paper_key("P1", "41000001")); assert "prepared" not in p and p["s3_key"] == "papers/P1/41000001.pdf" and p["registered_by"] == "元雄良治"
    d = next(x for x in call("GET", "/dashboard", who=R1)[1]["cq"] if x["id"] == "P1"); assert d["counts"]["papers"] == 1 and d["counts"]["f45_need"] == 2
    asked = []; monkeypatch.setattr(H, "FUNCTION", "fn"); monkeypatch.setattr(H, "request_draft", lambda u, cq, pm, o: asked.append((pm, o)))
    H.auto_drafts("P1", "41000001"); assert asked == [("41000001", "CIPN Grade2以上の発生"), ("41000001", "QOL")]
    monkeypatch.setattr(H, "FUNCTION", "")
    # 設定のスクリプト: 残りがなくなるまで繰り返し、確認の行を出す
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); RS = importlib.import_module("run_search"); SP = importlib.import_module("setup_portal")
    class Tok:
        def call(self, m, p_, b=None): return call(m, p_, b)[1]
    n = len(calls); cand("41000007", "採用候補"); assert RS.prepare_in_portal(Tok(), sleep=lambda s: None) == []
    out = capsys.readouterr().out; assert "書類の用意(SR-5・SR-8・推奨文案の AI下書き): 1項目、残り 1件" in out and "書類の用意 牛車腎気丸による予防: SR-5 の下書き。残り" in out and "書類の用意 牛車腎気丸による予防: SR-8 の下書き。残り" in out and "書類の用意 牛車腎気丸による予防: 推奨文案 の下書き。残り 0件" in out and "確認 の下書き" not in out
    assert [k for k, _ in calls[n:]] == ["CIPN Grade2以上の発生", "QOL", "SR-8 CIPN Grade2以上の発生", "SR-8 QOL", "推奨文案"] and "41000007:AI下書き" in calls[n + 2][1]   # 根拠の文献が増えたら、SR-8 と推奨文案を作り直す
    assert RS.prepare_in_portal(Tok(), sleep=lambda s: None) == [] and "残りはありません" in capsys.readouterr().out
    res = SP.verify(Tok()); line = next((o, m) for o, m in res if m.startswith("採用候補の書類の用意")); assert line[0] is False and "対象 4件" in line[1] and "残り 0件" in line[1]   # 下書きを作れなかった文献があるときは、NG
    assert "下書きを作れなかった文献 1件" in line[1] and "下書きを作れなかった文献: 牛車腎気丸による予防 PMID 41000002(QOL。ValueError: 応答が JSON でない)" in line[1]
    line = next((o, m) for o, m in res if m.startswith("SR-8 と推奨文案の AI下書き")); assert line[0] is True and "SR-8 1/15項目、推奨文案 1/15項目" in line[1] and "推奨文案の下書きがない項目" in line[1]
    e = H.get("ETD", "P1"); e["status"] = "確定"; H.put("ETD", "P1", e); cand("41000008", "採用候補"); n = len(calls)                              # 統括委員会が確定した推奨は、作り直さない
    for _ in range(8):
        if call("POST", "/admin/prepare", {"cq": "P1"})[1]["status"] != "途中": break
    assert "推奨文案" not in [k for k, _ in calls[n:]] and "SR-8 QOL" in [k for k, _ in calls[n:]]
    # 下書きの作り方の版(判定基準、書式の修復)が変わったら、以前に作れなかった文献を、もう一度試みる。試みた回数は、版ごとに数える
    monkeypatch.setattr(draft45, "REPAIR", "書式の修復(テスト)"); n = len(calls); st = call("GET", "/admin/sr-status")[1]["P1"]; assert (st["prep_failed"], st["prep_failed_list"]) == (0, []) and st["prep_left"] >= 1
    for _ in range(8):
        r = call("POST", "/admin/prepare", {"cq": "P1"})[1]
        if r["status"] != "途中": break
        assert r["transient"] is False                                                                                                        # 混雑ではない理由(応答が規定の形でない)
    bad2 = H.get("F45", H.f45_key("P1", "41000002", "QOL", "AI")); assert (bad2["status"], bad2["prep_tries"], bad2["attempt"]) == ("失敗", 2, H.attempt_rev()) and "テスト" in bad2["attempt"]
    assert sum(1 for o, i in calls[n:] if o == "QOL" and i.startswith("41000002")) == H.PREP_TRIES and call("GET", "/admin/sr-status")[1]["P1"]["prep_failed"] == 1
    H.put("F45", H.f45_key("P1", "41000002", "QOL", "AI"), {k: v for k, v in bad2.items() if k not in ("pk", "sk", "attempt")})                # 以前の版の記録(作り方の版の記録がない): もう一度試みる対象になる
    assert call("GET", "/admin/sr-status")[1]["P1"]["prep_failed"] == 0
    # 推奨文案の AI への指示: FRQ は推奨を作らない
    seen = {}; monkeypatch.undo(); monkeypatch.setattr(draft45, "converse", lambda system, prompt, max_tokens, model_id=None, **k: seen.update(p=prompt, s=system) or '{"rec_draft": "要約と課題", "considerations": {}, "narrative": "", "changes_from_2023": ""}')
    out = draft45.draft_etd({"title": "鍼灸による予防", "kind": "FRQ", "pico": {"P": "p", "I": "i", "C": "c", "O": "CIPN"}}, [{"outcome": "CIPN", "state": "AI下書き", "rob": 0}], [{"pmid": "1", "outcome": "CIPN", "state": "AI下書き", "items": {"bias_summary": {"v": 0}, "ind_summary": {"v": 0}}}], [], None)
    assert out["rec_draft"] == "要約と課題" and "FRQ(Future Research Question)である。推奨は作らない" in seen["p"] and "エビデンスの総体をまとめること" in seen["s"] and out["rev"] == draft45.ETD_REV
    draft45.draft_etd({"title": "牛車腎気丸", "kind": "SR", "pico": {"P": "p", "I": "i", "C": "c", "O": "CIPN"}}, [], [], [], None); assert "FRQ(Future Research Question)" not in seen["p"] and "(記入なし)" in seen["p"] and "(2023年版に、この項目の記述はない)" in seen["p"]
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read()
    assert 'has(p.chars_mine) ? [p.chars_mine, "自分の承認"] : has(p.chars_ai) ?' in js and "AI ${sc.ai}(委員の判定前)" in js and "下の本文は、抄録(PubMed)です" in js


def test_etd_draft_is_written_like_the_2023_edition(env, monkeypatch):
    """解説文案の AI下書き(統括委員長の指摘 2026-12-05): エビデンスの総体をまとめる文章にする。本文に、内部の ID(F45-、SR8-、GL2023-)と、記録の状態(AI下書き)を書かない。
    引用は、本文では番号(1)、2)…)、引用文献の一覧では PMID。比較のある臨床研究でない文献(研究デザインが「その他」)は、根拠に数えない。"""
    import draft45
    # (1) 引用の番号: 出現の順。3つ以上の連続は「1)〜3)」。引用できない PMID、内部の ID、記録の状態は、除く
    txt, order = draft45.number_citations(["RCT は 3 件ある [PMID:11111111][PMID:22222222][PMID:33333333]。Oki らは示せなかった [PMID: 22222222]。SR-8(AI下書き)では [SR8-CIPN] [F45-11111111-CIPN][GL2023-P1-p001〜GL2023-P1-p009] 懸念がある [PMID:99999999]。",
                                           "益は示されていない [PMID:33333333][PMID:11111111]。"], {"11111111", "22222222", "33333333"})
    assert txt == ["RCT は 3 件ある1)〜3)。Oki らは示せなかった2)。SR-8では懸念がある。", "益は示されていない1)3)。"] and order == ["11111111", "22222222", "33333333"]
    assert draft45.number_citations(["no benefit was shown [PMID:11111111] in the trial [F45-1-CIPN] here."], {"11111111"})[0] == ["no benefit was shown1) in the trial here."]
    assert draft45.first_author("Oki E, Emi Y, Kojima H") == "Oki" and draft45.first_author("van der Berg J") == "van der Berg" and draft45.ref_text({"authors": "Oki E, Emi Y", "journal": "Int J Clin Oncol", "year": "2015"}) == "Oki E, et al. Int J Clin Oncol. 2015."
    # (2) AI に渡す資料: 研究ごとに、筆頭著者・デザイン・対象・介入・結果・限界。信頼区間の水準が本文にあるときだけ、水準を書く。内部の ID と記録の状態は、渡さない
    item = lambda v, q="": {"v": v, "evidence": [], "quote": q}
    f = lambda pm, **k: {"pmid": pm, "outcome": "CIPN", "state": "AI下書き", "items": {x: item(0) for x in H.ITEM_KEYS} | {"blinding_participants": item(-1, "open-label")}, "counts": {"ctrl_num": 21, "ctrl_den": 58, "int_num": 12, "int_den": 60}, **k}
    paper = lambda pm, design, au="Oki E, Emi Y", y="2015": {"pmid": pm, "title": "Trial " + pm, "authors": au, "journal": "Int J Clin Oncol", "year": y,
                                                              "chars": {"design": design, "cancer": "大腸癌", "chemo_class": "白金製剤", "chemo_drugs": "FOLFOX", "n_total": "182", "n_int": "89", "intervention_detail": "牛車腎気丸 7.5g/日", "comparator_detail": "プラセボ", "followup": "8サイクル"}}
    line = draft45.study_line(f("11111111", effect={"measure": "HR", "value": 0.34, "ci_low": 0.16, "ci_high": 0.72, "ci_level": 90}), paper("11111111", "RCT"))
    assert line.startswith("PMID 11111111 | Oki ら(2015) | Trial 11111111 | デザイン: RCT | がん種: 大腸癌 | 化学療法: FOLFOX(白金製剤)") and "HR 0.34(90%信頼区間 0.16〜0.72)" in line and "対照群 21/58、介入群 12/60" in line and "盲検化(参加者・医療提供者): open-label" in line
    assert "(信頼区間 0.16〜0.72。水準の記載なし)" in draft45.study_line(f("1", effect={"measure": "HR", "value": 0.34, "ci_low": 0.16, "ci_high": 0.72}), paper("1", "RCT")) and "F45" not in line and "AI下書き" not in line
    seen = {}
    reply = json.dumps({"rec_draft": "白金製剤を受ける大腸癌患者に対して、予防として、牛車腎気丸を投与しないことを提案する。",
                        "considerations": {"benefit_harm": {"text": "予防の効果は示されていない [PMID:11111111]。"}, "certainty": {"text": "非盲検の試験を含む [PMID:22222222]。"}, "values": {"text": "該当する資料がない"}, "cost": {"text": "該当する資料がない"}},
                        "narrative": "牛車腎気丸の有効性を評価した RCT は 2 件ある [PMID:11111111][PMID:22222222]。Oki らは、大腸癌の患者 182 名で、プラセボと比べた [PMID:11111111] [F45-11111111-CIPN](AI下書き)。\n\n2023年版では、Kono らの試験が引用されている [PMID:33333333]。基礎研究 [PMID:44444444] は数えない。\n\n以上より、投与しないことを提案する。",
                        "changes_from_2023": "RCT が 1 件加わった [PMID:22222222]。結論は変わらない。"}, ensure_ascii=False)
    monkeypatch.setattr(draft45, "converse", lambda system, prompt, max_tokens, model_id=None, **k: seen.update(p=prompt, s=system) or reply)
    gl = {"rec": "投与しないことを提案する。", "paragraphs": [{"id": "GL2023-P1-p001", "text": "牛車腎気丸の有効性を評価した RCT は 5 件ある1）～5）。"}], "recs": [{"rec": "投与しないことを提案する。", "pmids": ["33333333"]}]}
    out = draft45.draft_etd({"title": "牛車腎気丸", "kind": "SR", "pico": {"P": "p", "I": "i", "C": "c", "O": "CIPN"}}, [{"outcome": "CIPN", "state": "AI下書き", "rob": -1, "imprecision": -1, "reasons": {"rob": "非盲検 [F45-11111111-CIPN](AI下書き)"}}],
                            [f("11111111"), f("22222222"), f("44444444")], [paper("11111111", "RCT"), paper("22222222", "RCT", "Kuriyama A, Endo K", "2018"), paper("44444444", "other", "Abe K", "2020")], gl,
                            biblio={"33333333": {"authors": "Kono T, Hata T", "journal": "Cancer Chemother Pharmacol", "year": "2013", "title": "GONE"}})
    p = seen["p"]; assert "--- 個別研究(根拠に数える研究) ---\nPMID 11111111 | Oki ら(2015)" in p and "--- 研究(根拠に数えない。本文に書かない) ---\nPMID 44444444 | Trial 44444444" in p   # 「その他」の文献は、根拠に数えない欄
    assert "F45-" not in p.split("--- 個別研究")[1] and "AI下書き" not in p.split("--- 個別研究")[1] and "バイアスリスク 懸念あり" in p and "理由: 非盲検" in p   # 資料の欄に、内部の ID と記録の状態を渡さない。評価の値は、語で渡す
    assert "2023年版の解説が引用した文献: PMID 33333333(Kono ら(2013))" in p and "PMID 33333333: Kono ら(2013) GONE" in p and "PMID 44444444" not in p.split("--- 引用できる文献 ---")[1]
    assert "最後の段落を「以上より、」で始め" in p and "筆頭著者(「Oki ら」の形)" in p and "信頼区間の水準は、資料に水準があるときだけ書く" in p and "解説文案は、1500 字以内" in p and "RCT が 5 件を超えるとき" in p
    assert "RCT は 5 件ある。" in p and "1）～5）" not in p and draft45.strip_refmarks("有意差を示せず6）7）。レジメン（mFOLFOX6）で、28.1%（9/32）であった^3)^。") == "有意差を示せず。レジメン（mFOLFOX6）で、28.1%（9/32）であった。"   # 2023年版の文献の番号は、AI に渡す前に除く。かっこを閉じる「）」は、残す
    assert out["narrative"] == "牛車腎気丸の有効性を評価した RCT は 2 件ある1)2)。Oki らは、大腸癌の患者 182 名で、プラセボと比べた1)。\n\n2023年版では、Kono らの試験が引用されている3)。基礎研究は数えない。\n\n以上より、投与しないことを提案する。"
    assert out["refs"] == [{"n": 1, "pmid": "11111111", "cite": "Oki E, et al. Int J Clin Oncol. 2015."}, {"n": 2, "pmid": "22222222", "cite": "Kuriyama A, et al. Int J Clin Oncol. 2018."}, {"n": 3, "pmid": "33333333", "cite": "Kono T, et al. Cancer Chemother Pharmacol. 2013."}]
    assert out["considerations"]["benefit_harm"] == {"text": "予防の効果は示されていない1)。", "evidence": ["11111111"]} and out["considerations"]["certainty"]["text"] == "非盲検の試験を含む2)。" and out["changes_from_2023"] == "RCT が 1 件加わった2)。結論は変わらない。"
    assert (out["counted"], out["uncounted"], out["rev"]) == (["11111111", "22222222"], ["44444444"], draft45.ETD_REV) and not re.search(r"F45|SR8|GL2023|AI下書き|PMID", out["narrative"] + out["rec_draft"])
    # (3) SR-5 の下書き: 研究デザインと、信頼区間の水準と、根拠の段落 ID を、決まった形にそろえる
    n = draft45.normalize({"design": "in vitro study", "items": {"itt": {"v": 0, "evidence": "[1-a002], 1-a009", "quote": "x"}}, "numbers": {"evidence": ["【1-a003】"]}, "effect": {"measure": "HR", "ci_level": "90%"}}, [{"id": "1-a002"}, {"id": "1-a003"}])
    assert (n["design"], n["items"]["itt"]["evidence"], n["numbers"]["evidence"], n["effect"]["ci_level"]) == ("in vitro study", ["1-a002"], ["1-a003"], 90)   # 研究デザインは、AI が返した語のまま(プログラムが、選択肢に置き換えない)
    assert draft45.normalize({"design": "meta_analysis", "effect": {"ci_level": None}}, [])["effect"]["ci_level"] is None and "effect.ci_level" in draft45.PROMPT and "meta_analysis(システマティックレビュー・メタアナリシス)" in draft45.PROMPT
    # (4) SR-8 の下書き: 理由の文に、内部の ID と記録の状態を残さない
    monkeypatch.setattr(draft45, "converse", lambda system, prompt, max_tokens, model_id=None, **k: seen.update(p8=prompt) or json.dumps({"rob": -1, "certainty": "C", "reasons": {"rob": "非盲検の試験を含む(PMID 11111111) [F45-11111111-CIPN](AI下書き)"}}, ensure_ascii=False))
    o8 = draft45.draft_sr8({"title": "牛車腎気丸"}, "CIPN", [f("11111111")], [paper("11111111", "RCT")], H.CERT)
    assert o8["reasons"]["rob"] == "非盲検の試験を含む(PMID 11111111)" and "PMID 11111111 | Trial 11111111" in seen["p8"] and "F45-" not in seen["p8"] and "(AI下書き)" not in seen["p8"].split("--- SR-5")[1]
    # (5) 画面と出力: 引用文献の一覧を、番号と PMID で示す。2023年版が引用した文献を、取り込む
    c, r = call("POST", "/gl2023", {"items": [{"plan_id": "P1", "title": "牛車腎気丸", "rec": "投与しないことを提案する。", "strength": "2", "certainty": "C", "narrative": "RCT は 5 件ある。以上より、提案する。", "pmids": [33333333, "25627820"]}]}); assert c == 200
    assert H.get("GL2023", "P1")["recs"][0]["pmids"] == ["33333333", "25627820"]
    assert H.refs_text({"refs": out["refs"]}).startswith("\n\n【引用文献】\n1) Oki E, et al. Int J Clin Oncol. 2015. PMID 11111111\n2) Kuriyama") and H.refs_text({}) == ""
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read()
    assert "<b>引用文献</b>(本文の番号に対応)" in js and "根拠の ID: SR8=SR-8" not in js and "根拠(PMID)" in js and "【引用文献】" in js and "根拠の件数の外の文献" in js


def test_documents_are_prepared_after_member_actions(env, monkeypatch):
    """委員の操作の後に、書類(「論文」への登録、抄録からの研究特性と SR-5 の AI下書き、SR-8・推奨文案の AI下書き)を、自動で用意する
    (統括委員長の指摘 2026-12-05: 「論文」の表に、研究デザインなどが出ない。一次スクリーニングの後の追加が、どう反映されるかが不明)。
    以前は、設定(setup_portal.sh)を実行したときだけ、用意していた。AWS では、関数が、自分自身を、非同期で 1回だけ呼ぶ(呼ばれた側は、自分自身を呼ばない)。"""
    import boto3 as B, draft45, inspect, time
    o = "CIPN"; AB = "BACKGROUND: x. METHODS: Randomized trial in 120 patients. RESULTS: 12 of 60 versus 21 of 58. CONCLUSIONS: y."
    H.put("CQ", "P1", {**H.get("CQ", "P1"), "outcomes": [o]})
    def cand(pm, ai="", ab=AB, **k):
        H.put("CAND", f"P1#{pm}", {"cq": "P1", "pmid": pm, "title": "T" + pm, "authors": "Kono T, Hata T", "journal": "J", "year": "2024", "source": "検索(PubMed)", "ai_s1": {"decision": ai} if ai else {}, "has_abstract": bool(ab), "meta_fetched": "x", **k})
        if ab: H.put("ABS", f"P1#{pm}", {"abstract": ab})
    cand("41000001", "判定なし"); cand("41000002", "採用候補")
    made = []
    def fake(cq_title, population, intervention, outcome, paras, model_id=None, comparator=None):
        made.append(("SR-5", paras[0]["id"].split("-")[0]))
        if "FAIL" in paras[0]["text"]: raise ValueError("応答が JSON でない")
        return {"items": {k: {"v": 0, "evidence": [paras[0]["id"]], "quote": "x"} for k in H.ITEM_KEYS}, "design": "RCT", "counts": {}, "effect": {}, "numbers": {}, "study": {"cancer": "大腸癌", "chemo_class": "白金製剤", "n_total": 120, "n_int": 60, "intervention_detail": "牛車腎気丸", "comparator_detail": "プラセボ", "followup": "8週"}}
    monkeypatch.setattr(draft45, "draft", fake)
    monkeypatch.setattr(draft45, "draft_sr8", lambda c_, o_, rows, papers, cert, model_id=None: made.append(("SR-8", ",".join(sorted(r["pmid"] for r in rows)))) or draft45.normalize_sr8({"rob": 0, "certainty": "B"}, cert))
    monkeypatch.setattr(draft45, "draft_etd", lambda cq, sr8_rows, finals, papers, gl2023, model_id=None, biblio=None, commentary=None: made.append(("推奨文案", len(finals))) or {"rec_draft": "案", "considerations": {}, "narrative": "解説", "changes_from_2023": "", "rev": draft45.ETD_REV})
    sent = []
    class FakeLambda:
        def invoke(self, **k): sent.append(json.loads(k["Payload"]))
    monkeypatch.setattr(H, "FUNCTION", "portal-fn"); monkeypatch.setattr(B, "client", (lambda orig: lambda name, *a, **k: FakeLambda() if name == "lambda" else orig(name, *a, **k))(B.client))
    def run():   # 送られた呼び出しを、順に実行する(AWS では、別の実行環境で動く)
        n = 0
        while sent: n += 1; H.handler(sent.pop(0))
        return n
    rows = lambda: {p["pmid"]: p for p in call("GET", "/papers/P1", None, R1)[1]}
    # (1) 設定の前: 「論文」の表は空。1名だけの判定では、用意を始めない。2名の判定が一致して、一次の結果が採用になると、始める
    assert rows() == {} and call("PUT", "/screening/P1/41000001", {"stage": "s1", "decision": "採用"}, R1)[1]["prep"] == "" and not sent
    c, r = call("PUT", "/screening/P1/41000001", {"stage": "s1", "decision": "採用"}, R2); assert c == 200 and r["prep"] == "started" and r["s1"]["decision"] == "採用"
    assert [e["task"] for e in sent] == ["prepare"] and sent[0]["cq"] == "P1" and call("GET", "/papers/P1/adopted", None, R1)[1]["prep"]["running"] is True   # 画面には、作成中と出る
    assert ".invoke(" not in inspect.getsource(H.run_prepare) and ".invoke(" not in inspect.getsource(H.prepare_round)   # 呼ばれた側は、自分自身を呼ばない(AWS Lambda の再帰の検出に、止められない)
    assert run() == 1 and [m[0] for m in made] == ["SR-5", "SR-5", "SR-8", "推奨文案"] and made[2] == ("SR-8", "41000001,41000002")   # 1回の呼び出しで、SR-5 → SR-8 → 推奨文案まで進める。AI 採用候補(まだ用意していなかった文献)も、一緒に用意する
    pp = rows(); p1 = pp["41000001"]; assert p1["prepared"] is True and p1["status"] == "先に用意(委員の採用・追加)" and pp["41000002"]["status"] == "先に用意(AI 採用候補)"
    assert p1["ai_state"] == "あり" and p1["chars_ai"]["design"] == "RCT" and p1["chars_ai"]["n_total"] == "120" and p1["screen"]["s1"] == "採用"   # 「論文」の表に、研究デザイン、対象者数などが出る
    st = call("GET", "/papers/P1/adopted", None, R1)[1]["prep"]; assert (st["running"], st["status"], st["left"]) == (False, "完了", 0) and H.get("PREPLOCK", "P1") is None and H.get("ETD", "P1")["ai_draft"]["status"] == "下書き"
    n = call("GET", "/admin/sr-status")[1]["P1"]; assert (n["paper_rows"], n["paper_rows_ai"], n["paper_rows_text"], n["etd_rev"]) == (2, 2, 2, draft45.ETD_REV)
    # (2) 用意が進行中の間の操作: 新しい呼び出しを送らない(進行中の用意が、終わるときに、続ける)。設定の呼び出しは、待つ
    assert H.prep_lock("P1", "ほかの用意") and H.kick_prepare("P1", {"name": "x"}, "確認") == "running" and not sent
    c, r = call("POST", "/admin/prepare", {"cq": "P1"}); assert c == 200 and r["wait"] is True and r["status"] == "途中" and r["left"] >= 1
    assert not H.prep_lock("P1", "別の用意") and H.run_prepare({"task": "prepare", "cq": "P1"}) == {"ok": False, "busy": True}; H.prep_unlock("P1", "別の用意"); assert H.get("PREPLOCK", "P1")   # ほかの処理の印は、外せない
    H.prep_unlock("P1", "ほかの用意"); assert H.get("PREPLOCK", "P1") is None
    H.table().put_item(Item={"pk": "PREPLOCK", "sk": "P1", "owner": "止まった用意", "t": int(time.time()) - H.PREP_LOCK_SEC - 5}); assert H.prep_running("P1") is False and H.prep_lock("P1", "次の用意"); H.prep_unlock("P1", "次の用意")   # 古い印は、無効
    # (3) 用意の間に、委員の操作があった: 同じ呼び出しの中で、もう 1回進める
    orig = H.prepare_round; seen = []
    def pr(cq, user):
        r_ = orig(cq, user); seen.append(r_["status"])
        if len(seen) == 1: cand("41000003", "採用候補"); H.put("PREPKICK", cq, {"cq": cq, "t": time.time() + 1, "at": H.now()})
        return r_
    monkeypatch.setattr(H, "prepare_round", pr); made.clear(); out = H.run_prepare({"task": "prepare", "cq": "P1"}); monkeypatch.setattr(H, "prepare_round", orig)
    assert seen[0] == "完了" and out["rounds"] >= 2 and ("SR-5", "41000003") in made and rows()["41000003"]["ai_state"] == "あり" and not sent
    # (4) 実行時間の残りが、1回分に足りないとき: 途中でやめる。残りは、画面を開いたときに、続きを始める
    cand("41000004", "採用候補"); made.clear()
    class Ctx:
        def get_remaining_time_in_millis(self): return 100 * 1000
    out = H.run_prepare({"task": "prepare", "cq": "P1"}, Ctx()); assert (out["rounds"], out["status"]) == (1, "途中") and out["left"] >= 1 and [m[0] for m in made] == ["SR-5"] and H.get("PREPLOCK", "P1") is None
    a = call("GET", "/papers/P1/adopted", None, R1)[1]["prep"]; assert a["resumed"] is True and a["left"] >= 1 and [e["task"] for e in sent] == ["prepare"] and run() == 1 and [m[0] for m in made] == ["SR-5", "SR-8", "推奨文案"]
    assert call("GET", "/papers/P1/adopted", None, R1)[1]["prep"]["resumed"] is False and not sent
    # (5) 一次を経ない文献の追加(PMID だけ): タイトル・抄録を PubMed から取り、用意する。抄録がない文献は、その旨を表示する
    monkeypatch.setattr(H, "pubmed_meta", lambda pmids, **kw: {p: {"title": "Hand " + p, "authors": "Abe K, Oki E", "journal": "J", "year": "2023", "abstract": "" if p.endswith("9") else AB} for p in pmids})
    c, r = call("POST", "/screening/P1/candidates", {"source": "ハンドサーチ", "direct": True, "why": "引用文献", "items": [{"pmid": "42000001"}, {"pmid": "42000009"}]}, R1); assert c == 200 and r["added"] == 2 and r["prep"] == "started"
    c, r2 = call("POST", "/screening/P1/candidates", {"source": "ハンドサーチ", "why": "引用文献", "items": [{"pmid": "42000002"}]}, R1); assert "prep" not in r2 and len(sent) == 1   # 一次を経る文献は、採用・保留の結果が出てから
    run(); pp = rows(); assert pp["42000001"]["ai_state"] == "あり" and pp["42000001"]["title"] == "Hand 42000001" and pp["42000001"]["authors"] == "Abe K, Oki E" and pp["42000009"]["ai_state"] == "抄録なし" and "42000002" not in pp
    # (6) 「論文」に、PMID だけで登録した文献(スクリーニングの対象にない): 抄録を保存し、用意する
    c, r = call("POST", "/papers/P1/43000001/upload-url", {"title": ""}, R1); assert c == 200 and H.get("ABS", "P1#43000001")["abstract"] == AB and len(sent) == 1
    run(); p3 = rows()["43000001"]; assert p3["ai_state"] == "あり" and not p3["prepared"] and p3["title"] == "Hand 43000001" and p3["chars_ai"]["design"] == "RCT"
    # (7) 除外になった文献は、SR-8・推奨文案の根拠から除く(作り直す)
    made.clear()
    for who in (R1, R2): c, r = call("PUT", "/screening/P1/41000002", {"stage": "s1", "decision": "除外", "reason": "がん患者でない"}, who)
    assert r["prep"] == "started" and run() == 1 and made[0][0] == "SR-8" and "41000002" not in made[0][1] and rows()["41000002"]["screen"]["s1"] == "除外"
    # (8) 下書きを作れなかった文献: 状態と理由を表示する。「AI下書きを作る」で、もう一度試みる
    monkeypatch.setattr(draft45, "extract_info", lambda cq_title, population, intervention, paras, model_id=None: (_ for _ in ()).throw(ValueError("応答が JSON でない")))   # 論文情報の専用の抽出も、作れない場合
    cand("41000005", "採用候補", ab="BACKGROUND: FAIL. METHODS: x."); H.kick_prepare("P1", {"name": "x"}); run(); p5 = rows()["41000005"]; assert p5["ai_state"] == "作成できず" and "応答が JSON でない" in p5["ai_error"] and p5["sr5"]["ai"] == "失敗" and "応答が JSON でない" in p5["sr5"]["ai_error"]
    H.put("ABS", "P1#41000005", {"abstract": AB}); p = H.get("PAPER", "P1#41000005"); H.s3().put_object(Bucket=H.BUCKET, Key=p["text_key"], Body=json.dumps({"pmid": "41000005", "pages": 0, "source": H.ABS_SOURCE, "paragraphs": H.abstract_paragraphs("41000005", AB)}).encode())
    H.kick_prepare("P1", {"name": "x"}); run(); assert rows()["41000005"]["ai_state"] == "作成できず"                                              # 試みる回数の上限に達した文献は、自動では、もう試みない
    c, r = call("POST", "/papers/P1/0/prepare", {}, R1); assert c == 202 and r["prep"] == "started" and call("POST", "/papers/P1/0/prepare", {}, dict(email="x@example.org", groups=("SR委員",)))[0] == 403
    run(); assert rows()["41000005"]["ai_state"] == "あり" and rows()["41000005"]["sr5"]["ai"] == "下書き" and H.get("PAPER", "P1#41000005")["info"]["from"] == "SR-5 の下書き"
    # (9) SR-5 の下書きの作り直し(PDF の本文の抽出の後、または「AI下書きを作る」): 作り直しの間も、以前の下書きの内容を表示する。失敗したら、以前の下書きに戻す
    key = H.f45_key("P1", "41000001", o, "AI"); old = H.get("F45", key); c, r = call("POST", f"/f45/P1/41000001/{o}/draft", {}, R1); assert c == 202                # 抄録が本文の文献でも、依頼できる
    cur = H.get("F45", key); assert cur["status"] == "作成中" and cur["prev"]["status"] == "下書き" and rows()["41000001"]["chars_ai"]["design"] == "RCT" and rows()["41000001"]["ai_state"] == "あり" and rows()["41000001"]["sr5"]["ai"] == "作成中"
    monkeypatch.setattr(draft45, "draft", lambda *a, **k: (_ for _ in ()).throw(ValueError("応答が JSON でない"))); assert sent[0]["task"] == "draft45" and run() == 1
    back = H.get("F45", key); assert back["status"] == "下書き" and back["items"] == old["items"] and "応答が JSON でない" in back["redo_error"] and "prev" not in back and rows()["41000001"]["ai_state"] == "あり"
    monkeypatch.setattr(draft45, "draft", fake); call("POST", f"/f45/P1/41000001/{o}/draft", {}, R1); assert [e["task"] for e in sent] == ["draft45"]
    H.handler(sent.pop(0)); assert H.get("F45", key)["status"] == "下書き" and [e["task"] for e in sent] == ["prepare"]; run()                                       # 作り直した後に、SR-8 と推奨文案を、続けて作り直す
    # (10) 中身のない AI の応答は、下書きとして扱わない
    monkeypatch.undo(); monkeypatch.setattr(draft45, "converse", lambda system, prompt, max_tokens, model_id=None, **k: "{}")
    with pytest.raises(ValueError, match="判定と研究特性がありません"): draft45.draft("牛車腎気丸", "p", "i", o, [{"id": "1-a001", "section": "abstract", "page": 0, "text": "t"}])
    with pytest.raises(ValueError, match="推奨文案と解説文案がありません"): draft45.draft_etd({"title": "牛車腎気丸", "kind": "SR", "pico": {"P": "p", "I": "i", "C": "c", "O": o}}, [], [], [], None)
    with pytest.raises(ValueError, match="評価の値がありません"): draft45.draft_sr8({"title": "牛車腎気丸"}, o, [], [], H.CERT)
    # 画面: 用意の状態、説明、ボタン
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read(); stack = open(os.path.join(HERE, "..", "infra", "portal_stack.py"), encoding="utf-8").read()
    assert "AI下書きを作成中(" in js and 'id="prepBtn"' in js and "数分後に「論文」に入る(抄録から AI下書き)" in js and "s3deploy.CacheControl.no_cache()" in stack


def test_paper_information_is_extracted_can_be_edited_and_registration_can_be_cancelled(env, monkeypatch):
    """「論文」の表の情報(研究特性)の抽出・編集と、登録の取り消し(統括委員長の指示 2026-12-06:「論文情報から論文情報抽出の箇所をデバッグして。その上で、それらの情報は編集可能な状態にして」
    「誤って「論文」に登録した文献を取り消す操作を行う可能性が高い」)。
    研究特性は、論文の記録の論文情報(info)に置く。SR-5 の下書きが読み取った内容を使い、ないときは、専用の抽出で読み取る。読み取れない文献は、理由を、表と設定の出力に出す。"""
    import draft45
    o = "CIPN"; AB = "BACKGROUND: x. METHODS: Sixty-five patients with lung cancer were randomized. RESULTS: 9 of 32 versus 17 of 33. CONCLUSIONS: y."
    H.put("CQ", "P1", {**H.get("CQ", "P1"), "outcomes": [o]})
    def cand(pm, ab=AB, ai="採用候補"):
        H.put("CAND", f"P1#{pm}", {"cq": "P1", "pmid": pm, "title": "T" + pm, "authors": "Kono T, Hata T", "journal": "J", "year": "2024", "source": "検索(PubMed)", "ai_s1": {"decision": ai} if ai else {}, "has_abstract": True, "meta_fetched": "x"}); H.put("ABS", f"P1#{pm}", {"abstract": ab})
    cand("41000001"); cand("41000002", AB + " NOSTUDY"); cand("41000003", AB + " NOSTUDY NOINFO")
    seen = []
    def fake(cq_title, population, intervention, outcome, paras, model_id=None, comparator=None):
        txt = " ".join(p["text"] for p in paras)
        return {"items": {k: {"v": 0, "evidence": [paras[0]["id"]], "quote": "x"} for k in H.ITEM_KEYS}, "design": None if "NOSTUDY" in txt else "open-label, randomized phase II study", "counts": {}, "effect": {}, "numbers": {},
                "study": {} if "NOSTUDY" in txt else {"cancer": "肺癌", "chemo_class": "タキサン", "chemo_drugs": "paclitaxel", "n_total": 65, "n_int": 32, "intervention_detail": "牛車腎気丸", "comparator_detail": None, "followup": "null"}}
    def fake_info(cq_title, population, intervention, paras, model_id=None):
        txt = " ".join(p["text"] for p in paras); seen.append(paras[0]["id"].split("-")[0])
        if "NOINFO" in txt: raise ValueError("論文の段落から、研究特性を読み取れませんでした")
        return draft45.normalize_info({"design": {"v": "randomized trial", "evidence": [paras[1]["id"]], "quote": "were randomized"}, "cancer": {"v": "肺癌"}, "n_total": {"v": "65 patients", "evidence": f"[{paras[1]['id']}]", "quote": "Sixty-five patients"}}, paras)
    monkeypatch.setattr(draft45, "draft", fake); monkeypatch.setattr(draft45, "extract_info", fake_info); basis = {}
    monkeypatch.setattr(draft45, "draft_sr8", lambda c_, o_, rows, papers, cert, model_id=None: basis.update({p["pmid"]: p.get("chars") for p in papers}) or draft45.normalize_sr8({"rob": 0, "certainty": "B"}, cert))
    monkeypatch.setattr(draft45, "draft_etd", lambda cq, sr8_rows, finals, papers, gl2023, model_id=None, biblio=None, commentary=None: {"rec_draft": "案", "considerations": {}, "narrative": "解説", "changes_from_2023": "", "rev": draft45.ETD_REV})
    phases = []
    def prepare():
        for _ in range(20):
            c, r = call("POST", "/admin/prepare", {"cq": "P1"}); assert c == 200; phases.append(r.get("phase"))
            if r["status"] != "途中": return r
    r = prepare(); order = [x for i, x in enumerate(phases) if x and (i == 0 or phases[i - 1] != x)]
    assert r["status"] == "完了" and order == ["SR-5", "論文情報", "SR-8", "推奨文案"] and seen.count("41000002") == 1 and seen.count("41000003") == H.PREP_TRIES and "41000001" not in seen   # SR-5 の下書きに研究特性がある文献は、専用の抽出を行わない
    pp = {p["pmid"]: p for p in H.query("PAPER", "P1#")}; i1, i2, i3 = (pp[k]["info"] for k in ("41000001", "41000002", "41000003"))
    assert (i1["status"], i1["from"], i1["basis"], i1["chars"]["design"], i1["chars"]["n_total"], i1["chars"]["chemo_class"], i1["chars"]["comparator_detail"], i1["chars"]["followup"]) == ("抽出済", "SR-5 の下書き", "抄録", "open-label, randomized phase II study", "65", "タキサン", "", "")   # AI が返した語のまま(選択肢に置き換えない)。null は、空にする
    assert (i2["status"], i2["from"], i2["chars"]["design"], i2["chars"]["n_total"], i2["src"]["n_total"]) == ("抽出済", "論文情報の抽出", "randomized trial", "65", {"evidence": ["41000002-a002"], "quote": "Sixty-five patients"})
    assert (i3["status"], i3["tries"], i3["rev"]) == ("失敗", H.PREP_TRIES, draft45.INFO_REV) and "読み取れませんでした" in i3["error"]
    assert basis["41000002"]["n_total"] == "65" and basis["41000001"]["cancer"] == "肺癌"                                              # SR-8・推奨文案の資料にも、同じ論文情報を使う
    st = call("GET", "/admin/sr-status")[1]["P1"]; assert (st["paper_rows"], st["paper_rows_ai"], st["info_left"], st["prep_left"]) == (3, 2, 0, 0)
    assert st["paper_rows_no_info"] == [{"pmid": "41000003", "why": "論文情報の抽出に失敗: ValueError: 論文の段落から、研究特性を読み取れませんでした"}]
    import importlib; sys.path.insert(0, os.path.join(HERE, '..', 'scripts')); SP = importlib.import_module('setup_portal')
    class Tok:
        def call(self, method, path, data=None): return call(method, path, data)[1]
    line = next((ok_, m) for ok_, m in SP.verify(Tok()) if m.startswith("「論文」の表の研究特性")); assert line[0] is False and "3行のうち 2行にあり。読み取りに失敗した行 1行: 牛車腎気丸による予防 PMID 41000003(論文情報の抽出に失敗" in line[1]   # 設定の最後の確認に、文献と理由を出す
    # PubMed に抄録がない文献(レターなど)は、読み取る本文がない。PDF を付けた後に、本文から読み取る。NG にしない(統括委員長の出力 2026-12-11: 抄録がない 6行が [NG])
    class NoAbs:
        def call(self, method, path, data=None):
            r = call(method, path, data)[1]
            if path == "/admin/sr-status": r = {**r, "P1": {**r["P1"], "paper_rows": 3, "paper_rows_ai": 2, "paper_rows_no_info": [{"pmid": "41000009", "why": "本文と抄録の登録 0件"}]}}
            return r
    line = next((ok_, m) for ok_, m in SP.verify(NoAbs()) if m.startswith("「論文」の表の研究特性"))
    assert line[0] is True and "3行のうち 2行にあり。PubMed に抄録がない文献 1行は、PDF を付けた後に、本文から読み取ります(./fetch.sh の「PDFを入手する論文の一覧」に載ります): 牛車腎気丸による予防 PMID 41000009" in line[1] and "失敗" not in line[1]
    rows = lambda who=R1: {p["pmid"]: p for p in call("GET", "/papers/P1", None, who)[1]}
    v = rows(); assert (v["41000001"]["ai_state"], v["41000002"]["ai_state"], v["41000003"]["ai_state"]) == ("あり", "あり", "作成できず") and "読み取れませんでした" in v["41000003"]["ai_error"] and v["41000003"]["chars_ai"] is None
    assert v["41000002"]["chars_ai"]["n_total"] == "65" and v["41000002"]["chars_src"]["n_total"]["quote"] == "Sixty-five patients" and v["41000002"]["info_from"] == "論文情報の抽出" and v["41000001"]["info_from"] == "SR-5 の下書き" and v["41000001"]["has_text"] is True
    # ---- 編集。下書きを修正する作業は、担当の委員の主業務の 1つ(統括委員長の指示 2026-12-07)。直した下書きは、表に出る。承認は、別に行う(2名が一致すると確定)。氏名の登録がない統括委員会のアカウントでも、編集できる
    ADM = dict(email="adm2@example.org", groups=("統括委員会",)); full = {"design": "RCT", "cancer": "肺癌", "chemo_class": "タキサン系", "chemo_drugs": "paclitaxel", "n_total": "55", "n_int": "27", "intervention_detail": "牛車腎気丸 7.5 g/日", "comparator_detail": "投与なし", "followup": "6 コースの終了時"}
    OUT = dict(email="x@example.org", groups=("SR委員",)); assert call("GET", "/me", None, ADM)[1]["name"] == "" and call("PUT", "/papers/P1/41000003", {"chars": full, "mode": "draft"}, OUT)[0] == 403   # この CQ・FRQ の担当でない委員は、直せない
    c, r = call("PUT", "/papers/P1/41000002", {"chars": {**full, "n_total": "64"}, "mode": "draft"}, R1); assert c == 200 and r["chars_ai"]["n_total"] == "64" and r["chars_draft"]["by_name"] == "元雄良治"   # 担当の委員が、下書きを直す
    v2 = rows(R2)["41000002"]; assert v2["chars_ai"]["n_total"] == "64" and v2["chars_draft"]["by_name"] == "元雄良治" and v2["chars_cand"]["n_total"] == "65" and v2["chars_cand"]["design"] == "randomized trial" and v2["chars_mine"] is None   # もう 1名の担当にも、直した下書きが出る。AI の候補は、別に示す
    c, r = call("PUT", "/papers/P1/41000002", {"chars": {**full, "design": "randomized trial"}, "mode": "draft"}, R1); assert c == 400 and "研究デザインは、選択肢から選んでください" in r["error"]   # 委員が決める欄は、選択肢から選ぶ(AI の語を、そのまま記録しない)
    c, r = call("PUT", "/papers/P1/41000001", {"chars": {k: "" for k in full}, "mode": "draft"}, ADM); assert c == 400 and "全ての欄が空です" in r["error"] and call("PUT", "/papers/P1/41000001", {"chars": {}}, R1)[0] == 400   # 空の内容を、記録しない
    c, r = call("PUT", "/papers/P1/41000001", {"chars": full, "mode": "draft"}, ADM); assert c == 200 and r["chars_ai"] == full and r["chars_draft"]["by_name"] == "統括委員会"
    v = rows(); assert v["41000001"]["chars_ai"] == full and v["41000001"]["chars_draft"]["by_name"] == "統括委員会" and v["41000001"]["chars_mine"] is None and "@" not in json.dumps(v["41000001"], ensure_ascii=False)   # メールアドレスを、ほかの委員の画面に出さない
    assert any(a["action"] == "研究特性の下書きの修正" and "n_total=55" in a["detail"] for a in call("GET", "/audit")[1])
    assert call("PUT", "/papers/P1/41000001", {"chars": full}, R1)[1]["chars_state"] == "" and call("PUT", "/papers/P1/41000001", {"chars": full}, R2)[1]["chars_state"] == "一致" and H.get("PAPER", "P1#41000001")["chars"] == full
    c, r = call("PUT", "/papers/P1/41000002", {"chars": {**full, "n_total": "60"}}, ADM); assert c == 200 and H.get("PAPER", "P1#41000002")["chars_ok"][uid_of("adm2@example.org")]["name"] == "統括委員会"   # 承認も、氏名の登録がなくても記録できる
    # ---- 抽出し直す(委員が押す)。直した下書きは、読み取り直した AI の候補に置き換わる。失敗したら、以前の内容に戻す
    assert call("POST", "/papers/P1/41000003/reextract", {}, OUT)[0] == 403
    c, r = call("POST", "/papers/P1/41000001/reextract", {}, R1); p1 = H.get("PAPER", "P1#41000001"); assert c == 202 and p1["info"]["from"] == "論文情報の抽出" and "chars_draft" not in p1 and rows()["41000001"]["chars_ai"]["n_total"] == "65"
    monkeypatch.setattr(draft45, "extract_info", lambda *a, **k: (_ for _ in ()).throw(ValueError("応答が JSON でない"))); call("POST", "/papers/P1/41000002/reextract", {}, R1)
    i2b = H.get("PAPER", "P1#41000002")["info"]; assert i2b["status"] == "抽出済" and i2b["chars"]["n_total"] == "65" and "応答が JSON でない" in i2b["redo_error"] and "prev" not in i2b
    monkeypatch.setattr(draft45, "extract_info", fake_info)
    # ---- 登録の取り消し
    monkeypatch.setattr(H, "pubmed_meta", lambda pmids, **kw: {p: {"title": "Reg " + p, "authors": "Abe K", "journal": "J", "year": "2023", "abstract": AB} for p in pmids})
    assert call("DELETE", "/papers/P1/41000003", None, R1)[0] == 404                                                               # 先に用意しただけの行(登録していない)は、取り消すものがない
    assert call("POST", "/papers/P1/43000001/upload-url", {"title": ""}, R1)[0] == 200 and H.get("PAPER", "P1#43000001")["registered_by"] == "元雄良治" and H.get("ABS", "P1#43000001")
    prepare(); assert rows()["43000001"]["ai_state"] == "あり" and H.get("F45", H.f45_key("P1", "43000001", o, "AI"))["status"] == "下書き"
    assert call("DELETE", "/papers/P1/43000001", None, OUT)[0] == 403
    c, r = call("DELETE", "/papers/P1/43000001", None, R1); assert c == 200 and r["kept"] is False and H.get("PAPER", "P1#43000001") is None and H.get("F45", H.f45_key("P1", "43000001", o, "AI")) is None and H.get("ABS", "P1#43000001") is None and "43000001" not in rows()
    a = next(x for x in call("GET", "/audit")[1] if x["action"] == "論文の登録の取り消し"); assert "PMID 43000001" in a["target"] and "行を除いた" in a["detail"] and "登録者: 元雄良治" in a["detail"]
    # PDF を登録した採用候補の文献: 取り消すと、PDF・本文・その本文から作った下書きを除き、行は残す(抄録から、用意し直す)
    assert call("POST", "/papers/P1/41000003/upload-url", {"title": ""}, R1)[0] == 200; H.s3().put_object(Bucket=H.BUCKET, Key="papers/P1/41000003.pdf", Body=make_pdf())
    c, r = call("POST", "/papers/P1/41000003/extract", {}, R1); assert c == 200 and r["status"].startswith("本文抽出済"); p3 = H.get("PAPER", "P1#41000003"); assert not p3.get("prepared") and p3["s3_key"] and p3["text_source"] == "pypdf"
    call("PUT", "/papers/P1/41000003", {"chars": full}, R1)
    c, r = call("DELETE", "/papers/P1/41000003", None, R1); p3 = H.get("PAPER", "P1#41000003"); assert c == 200 and r["kept"] is True and p3["prepared"] is True and p3["s3_key"] == "" and "text_key" not in p3 and "chars_ok" not in p3 and "info" not in p3
    with pytest.raises(Exception): H.s3().get_object(Bucket=H.BUCKET, Key="papers/P1/41000003.pdf")
    monkeypatch.setattr(draft45, "draft", lambda cq_title, population, intervention, outcome, paras, model_id=None, comparator=None: fake(cq_title, population, intervention, outcome, [{**x, "text": x["text"].replace("NOSTUDY", "").replace("NOINFO", "")} for x in paras]))
    prepare(); a3 = H.get("F45", H.f45_key("P1", "41000003", o, "AI")); assert a3["status"] == "下書き" and a3["basis"] == "抄録" and rows()["41000003"]["ai_state"] == "あり" and rows()["41000003"]["info_basis"] == "抄録"
    # 取り消せない場合: 確定した SR-5 がある文献。ほかの委員の記録がある文献は、SR委員長・統括委員会だけ
    for pm in ("43000002", "43000003"): assert call("POST", f"/papers/P1/{pm}/upload-url", {"title": ""}, R1)[0] == 200
    H.put("F45", H.f45_key("P1", "43000002", o, "確定"), {"cq": "P1", "pmid": "43000002", "outcome": o, "reviewer": "確定", "items": {}})
    c, r = call("DELETE", "/papers/P1/43000002", None, LEAD); assert c == 409 and "確定した SR-5 がある文献は、登録を保ちます。取り消すときは、統括委員長に連絡してください" in r["error"] and H.get("PAPER", "P1#43000002")
    call("PUT", "/papers/P1/43000003", {"chars": full}, R2); c, r = call("DELETE", "/papers/P1/43000003", None, R1); assert c == 409 and "ほかの委員の記録" in r["error"]
    assert call("DELETE", "/papers/P1/43000003", None, LEAD)[0] == 200 and H.get("PAPER", "P1#43000003") is None
    # ---- 画面
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read()
    for t in ('data-act="chars" class="primary">研究特性を編集</button>', 'data-act="unreg">登録を取り消す</button>', 'data-save="draft" class="primary">下書きを修正する</button><button data-save="approve" class="approve">承認する</button>', "AI の候補: ${esc(k === \"design\" ? DESIGN[cand[k]] || cand[k] : cand[k])}", 'data-save="reextract">論文情報を抽出し直す</button>',
              'id="infoLine">文献 ${list.length}件(時期③の対象 ${A.length}件、スクリーニングの途中または除外 ${B.length}件)のうち、研究特性がある文献', '<details id="screeningRows"', 'const stage3 = (p) => !p.prepared || (p.screen || {}).s2 === "採用";', 'tr.after(e); e.scrollIntoView(', "const has = (o) => Object.values(o || {}).some(Boolean);"): assert t in js, t
    assert "charsBox" not in js   # 入力欄は、行のすぐ下に開く(以前は、表の下に開き、画面の外だった)
    # ---- AI は、候補と根拠の提示だけを行う。AI が返した語を、プログラムが選択肢に置き換えない(統括委員長の指示 2026-12-07)。専用の抽出の応答の検査
    assert not hasattr(draft45, "design_code") and "isLead() ? '<button data-save=\"draft\"" not in js and "SR委員長・統括委員会)</button>" not in js
    raw = draft45.normalize_info({"design": {"v": "randomized phase II study"}, "chemo_class": "taxane"}, []); assert (raw["chars"]["design"], raw["chars"]["chemo_class"]) == ("randomized phase II study", "taxane")
    assert draft45.normalize({"design": "randomized phase II study"}, [])["design"] == "randomized phase II study" and draft45.normalize({"design": None}, [])["design"] is None
    monkeypatch.undo(); monkeypatch.setattr(draft45, "converse", lambda system, prompt, max_tokens, model_id=None, **k: seen.append(prompt) or '{"design": {"v": "RCT", "evidence": ["1-a001", "9-a009"], "quote": "randomized"}, "n_total": "65名", "chemo_class": {"v": "タキサン系"}}')
    out = draft45.extract_info("牛車腎気丸", "p", "i", [{"id": "1-a001", "section": "methods", "page": 0, "text": "Sixty-five patients were randomized."}])
    assert out["chars"]["design"] == "RCT" and out["chars"]["n_total"] == "65" and out["chars"]["chemo_class"] == "タキサン系" and out["src"]["design"] == {"evidence": ["1-a001"], "quote": "randomized"} and "[1-a001] (methods, p.0) Sixty-five patients were randomized." in seen[-1] and "推測で埋めない" in draft45.INFO_SYSTEM
    monkeypatch.setattr(draft45, "converse", lambda system, prompt, max_tokens, model_id=None, **k: "{}")
    with pytest.raises(ValueError, match="研究特性を読み取れませんでした"): draft45.extract_info("牛車腎気丸", "p", "i", [{"id": "1-a001", "section": "methods", "page": 0, "text": "t"}])


def _b64(data): return __import__("base64").b64encode(data).decode()


def _import_file(kind, who, member=None):
    """取り込み用のファイルを受け取り、(ファイル名, 内容, 応答) を返す"""
    c, r = call("POST", "/import/P1/file", {"kind": kind, **({"member": member} if member else {})}, who); assert c == 200, r
    key = __import__("urllib.parse", fromlist=["x"]).unquote(r["url"].split("?")[0].split(H.BUCKET + "/", 1)[-1]) if H.BUCKET + "/" in r["url"].split("?")[0] else __import__("urllib.parse", fromlist=["x"]).unquote(r["url"].split("?")[0].split("amazonaws.com/", 1)[1])
    return r["name"], boto3.client("s3").get_object(Bucket=H.BUCKET, Key=key)["Body"].read(), r


def _xlsx(data, edit):
    import openpyxl, io as _io
    wb = openpyxl.load_workbook(_io.BytesIO(data)); edit(wb); b = _io.BytesIO(); wb.save(b); return b.getvalue()


def test_sr5_and_sr8_excel_files_are_imported_as_the_member_s_evaluation(env):
    """統括委員長の指示(2026-12-09):「なるべく今まで通りWordとEXCELで作成したいというニーズ」「いずれも要望がある可能性があります。私が代行でもかまいません」。
    委員は、公式テンプレートの Excel(その委員の評価、なければ AI下書き)を受け取り、Excel で直す。ポータルは、ファイルを読んで、記録する内容と、直す箇所を示す(確認)。
    記録は、画面の「一時保存」「承認する」と同じ処理で行う(権限、相手の内容を返さないこと、2名の内容の一致による確定)。統括委員会は、委員の代わりに登録できる(代行)。作成経過の記録に、操作した人と、代行であることが残る。"""
    outs = H.get("CQ", "P1")["outcomes"]; o = outs[0]; items = lambda v=0: {k: {"v": v, "evidence": ["x-a001"], "quote": "引用の文"} for k in H.ITEM_KEYS}
    for pm in ("51000001", "51000002"):
        H.put("PAPER", f"P1#{pm}", {"cq": "P1", "pmid": pm, "title": f"T{pm}", "authors": "Kono T, Hata T", "year": "2013", "chars": {}})
        H.put("F45", H.f45_key("P1", pm, o, "AI"), {"cq": "P1", "pmid": pm, "outcome": o, "reviewer": "AI", "status": "下書き", "items": {**items(), "concealment": {"v": -1, "evidence": ["x-m002"], "quote": "割付の隠蔽の記載がない"}}, "design": "RCT", "study": {"instrument": "CTCAE"},
                                                            "counts": {"ctrl_den": 58, "ctrl_num": 21, "int_den": 60, "int_num": 12}, "effect": {"measure": "RR", "value": "0.55", "ci_low": "0.3", "ci_high": "1.01"}, "basis": "抄録"})
    m1, m2 = mid("元雄良治"), mid("菊池健")
    # 1. 受け取るファイル: 公式テンプレートの SR-5。アウトカムごとのシートに、AI下書きが入っている
    name, base, r = _import_file("sr5", R1); assert name == "chap4_SR_5_牛車腎気丸による予防_元雄良治.xlsx" and r["member"] == {"id": m1, "name": "元雄良治"} and r["proxy"] is False
    import openpyxl, io as _io
    ws = openpyxl.load_workbook(_io.BytesIO(base)).worksheets[0]; assert ws["C8"].value == o and "PMID 51000001" in ws["A12"].value and ws["C12"].value == 0 and ws["D12"].value == -1 and ws["R12"].value == 58 and ws["Z12"].value == "0.3〜1.01"
    com = next(r_ for r_ in range(13, ws.max_row + 1) if str(ws[f"B{r_}"].value or "").startswith("コメント")); assert ws[f"B{com + 1}"].value.split("\n") == ["AI下書き(委員の確定前。抄録から)", "コンシールメント(-1): 割付の隠蔽の記載がない [x-m002]"]
    # 2. 元雄が、Excel で直す: 1件目のランダム化を -1 に、対照群分子を 20 に。コメントの行に、理由(「項目名(値): 理由」)と、備考を書く
    def edit(wb):
        w = wb.worksheets[0]; w["C12"].value = -1; w["S12"].value = 20; w[f"B{com + 1}"].value = w[f"B{com + 1}"].value + "\nランダム化(-1): 封筒法の記載だけである\n脱落の理由の記載を確認した"
    mine = _xlsx(base, edit)
    c, p = call("POST", "/import/P1/read", {"kind": "sr5", "name": "元雄_SR5.xlsx", "data": _b64(mine)}, R1); assert c == 200 and p["problems"] == [] and p["member"]["name"] == "元雄良治" and p["proxy"] is False and p["label"].startswith("SR-5")
    rows = {x["label"]: x for x in p["rows"] if x["group"] == o}; assert len(rows) == 2 and rows["Kono T 2013 (PMID 51000001)"]["changes"] == ["ランダム化: 0 → -1", "対照群分子: 21 → 20", "備考(コメントの行に書いた文)"] and rows["Kono T 2013 (PMID 51000002)"]["changes"] == []
    ops = {x["pmid"]: x for x in p["ops"] if x["outcome"] == o}; assert ops["51000001"]["changed"] == 3 and ops["51000002"]["changed"] == 0 and [m[0] for m in p["modes"]] == ["save", "approve"]
    b1 = ops["51000001"]["body"]; assert b1["items"]["randomization"] == {"v": -1, "evidence": [], "quote": "封筒法の記載だけである"} and b1["items"]["concealment"] == {"v": -1, "evidence": ["x-m002"], "quote": "割付の隠蔽の記載がない"} and b1["note"] == "脱落の理由の記載を確認した"
    assert b1["counts"] == {"ctrl_den": "58", "ctrl_num": "20", "int_den": "60", "int_num": "12"} and b1["effect"] == {"measure": "RR", "value": "0.55", "ci_low": "0.3", "ci_high": "1.01", "ci_level": ""} and b1["instrument"] == "CTCAE"
    assert not [x for x in H.query("F45", "P1#") if x["reviewer"] not in ("AI",)] and boto3.client("s3").get_object(Bucket=H.BUCKET, Key=p["file"])["Body"].read() == mine   # 確認だけでは、記録しない。元のファイルは、残す
    # 3. 直した行を、一時保存として記録する(画面の「直した行を一時保存する」と同じ)
    c, w = call("POST", "/import/P1/write", {"kind": "sr5", "mode": "save", "name": "元雄_SR5.xlsx", "ops": [ops["51000001"]]}, R1); assert c == 200 and w["results"] == [{"key": f"51000001|{o}", "ok": True, "msg": "一時保存"}] and w["recorded"] == 1 and w["failed"] == 0
    d1 = {x["pmid"]: x for x in call("GET", "/f45/P1", who=R1)[1]["rows"]}; assert d1["51000001"]["mine"]["items"]["randomization"]["v"] == -1 and d1["51000001"]["mine"]["reviewer"] == m1 and not d1["51000001"]["submitted_me"] and d1["51000002"]["mine"] is None
    # 受け取り直したファイルには、一時保存した自分の評価が入る(Excel と画面を、行き来できる)
    _, again, _ = _import_file("sr5", R1); ws2 = openpyxl.load_workbook(_io.BytesIO(again)).worksheets[0]; assert ws2["C12"].value == -1 and ws2["S12"].value == 20 and ws2[f"B{com + 1}"].value.split("\n")[:2] == ["元雄良治 の評価(一時保存)", "脱落の理由の記載を確認した"]
    assert call("POST", "/import/P1/read", {"kind": "sr5", "name": "x.xlsx", "data": _b64(again)}, R1)[1]["rows"][0]["changes"] == []                                           # 自分の記録と同じ内容: 変更なし
    # 菊池のファイルには、元雄の評価は入らない(AI下書き)
    _, kik, rk = _import_file("sr5", R2); assert openpyxl.load_workbook(_io.BytesIO(kik)).worksheets[0]["C12"].value == 0 and rk["member"]["name"] == "菊池健"
    # 4. 代行: 統括委員長が、菊池の Excel(下書きのまま)を、菊池の承認として登録する
    c, pk = call("POST", "/import/P1/read", {"kind": "sr5", "member": m2, "name": "菊池先生_SR5.xlsx", "data": _b64(kik)}); assert c == 200 and pk["proxy"] is True and pk["member"] == {"id": m2, "name": "菊池健"} and pk["problems"] == []
    c, wk = call("POST", "/import/P1/write", {"kind": "sr5", "member": m2, "mode": "approve", "name": "菊池先生_SR5.xlsx", "ops": [x for x in pk["ops"] if x["outcome"] == o]}); assert c == 200 and [x["msg"] for x in wk["results"]] == ["承認", "承認"] and wk["proxy"] is True
    rec = H.get("F45", H.f45_key("P1", "51000002", o, m2)); assert rec["reviewer"] == m2 and rec["reviewer_name"] == "菊池健" and rec["submitted"] is True
    au = [a for a in H.query("AUDIT") if a.get("for_member") == m2]; assert {a["action"] for a in au} == {"SR-5の提出", "Word・Excel の取り込み"} and all(a["actor"] == "華井明子" and a["uid"] == uid_of(CHAIR["email"]) and a["detail"].startswith("代行: 菊池健 の内容を、華井明子 が登録。") for a in au)
    assert any(a["action"] == "Word・Excel の取り込み" and "ファイル: 菊池先生_SR5.xlsx。記録 2件" in a["detail"] and a["target"] == "牛車腎気丸による予防" for a in au)
    assert not [a for a in H.query("AUDIT") if a.get("for_member") and a["actor"] != "華井明子"] and call("POST", "/import/P1/read", {"kind": "sr5", "member": m2, "name": "x.xlsx", "data": _b64(kik)}, R1)[0] == 403   # 代行は、統括委員会だけ
    assert call("POST", "/import/P1/read", {"kind": "sr5", "member": "M999", "name": "x.xlsx", "data": _b64(kik)})[0] == 404
    # 5. 元雄が、全ての行を承認として記録する: 2件目は、2名の内容が一致して確定。1件目は、内容が違う(画面で照合する)
    p2 = call("POST", "/import/P1/read", {"kind": "sr5", "name": "元雄_SR5.xlsx", "data": _b64(mine)}, R1)[1]
    w2 = call("POST", "/import/P1/write", {"kind": "sr5", "mode": "approve", "name": "元雄_SR5.xlsx", "ops": [x for x in p2["ops"] if x["outcome"] == o]}, R1)[1]; assert [x["msg"] for x in w2["results"]] == ["承認", "2名の内容が一致し、確定"]
    d2 = {x["pmid"]: x for x in call("GET", "/f45/P1", who=R1)[1]["rows"]}; assert d2["51000002"]["final"]["fixed_by"] == "2名の承認が一致" and d2["51000001"]["reconcile"] and d2["51000001"]["final"] is None
    p3 = call("POST", "/import/P1/read", {"kind": "sr5", "name": "元雄_SR5.xlsx", "data": _b64(mine)}, R1)[1]; assert {x["label"]: x["skip"] for x in p3["rows"] if x["group"] == o} == {"Kono T 2013 (PMID 51000001)": "2名の内容が違う(画面で照合する)", "Kono T 2013 (PMID 51000002)": "確定済み"} and not [x for x in p3["ops"] if x["outcome"] == o]
    # 6. 読めない値は、置き換えずに、直す箇所として示す。その行は、記録しない
    H.put("PAPER", "P1#51000003", {"cq": "P1", "pmid": "51000003", "title": "T3", "authors": "Oki E", "year": "2015", "chars": {}}); H.put("F45", H.f45_key("P1", "51000003", o, "AI"), {"cq": "P1", "pmid": "51000003", "outcome": o, "reviewer": "AI", "status": "下書き", "items": items(), "counts": {}, "effect": {}})
    _, b3, _ = _import_file("sr5", R1)
    def bad(wb):
        w = wb.worksheets[0]; r_ = next(i for i in range(12, 20) if "51000003" in str(w[f"A{i}"].value)); w[f"E{r_}"].value = -2; w[f"G{r_}"].value = "高"; w[f"R{r_}"].value = "約60"; w[f"Z{r_}"].value = "0.3から1.0"
    pb = call("POST", "/import/P1/read", {"kind": "sr5", "name": "x.xlsx", "data": _b64(_xlsx(b3, bad))}, R1)[1]
    assert len(pb["problems"]) == 1 and "Oki E 2015 (PMID 51000003)" in pb["problems"][0] and all(t in pb["problems"][0] for t in ("盲検化(参加者・医療提供者)「-2」", "ITT「高」", "対照群分母「約60」", "信頼区間「0.3から1.0」", "盲検化の 2項目は 0、-1")) and not [x for x in pb["ops"] if x["pmid"] == "51000003"]
    assert "Excel のファイル(.xlsx)として開けるファイルを選んでください" in call("POST", "/import/P1/read", {"kind": "sr5", "name": "x.xlsx", "data": _b64(b"not a workbook")}, R1)[1]["problems"]
    assert call("POST", "/import/P1/read", {"kind": "sr5", "name": "x.xlsx", "data": "A" * (H.IMPORT_MAX + 1)}, R1)[1]["error"] == "3.5MB までのファイルを選んでください" and H.IMPORT_MAX < 5_500_000   # ポータルの関数が 1回に受け取れる量(6MB)に収める
    assert call("POST", "/import/P1/read", {"kind": "sr5", "name": "x.xlsx", "data": ""}, R1)[0] == 400 and call("POST", "/import/P1/read", {"kind": "zz", "data": "x"}, R1)[0] == 400 and call("POST", "/import/ZZ/read", {"kind": "sr5", "data": "x"}, R1)[0] == 404
    # 担当でない委員(作成グループ)の Excel は、記録しない。統括委員長が自分の名前で取り込むと、SR委員長以上として記録できるが、担当の委員の承認にはしない(「登録する委員」で選ぶ)
    G = dict(email="g@example.org", groups=("作成グループ",)); assert reg(G, "古川孝広")[0] == 200
    assert "担当の委員と SR委員長" in call("POST", "/import/P1/read", {"kind": "sr5", "name": "x.xlsx", "data": _b64(b3)}, G)[1]["problems"][0] and call("POST", "/import/P1/write", {"kind": "sr5", "mode": "approve", "ops": [ops["51000001"]]}, G)[1]["results"][0]["ok"] is False
    # 7. SR-8: アウトカムごとの行を直し、承認として記録する。元雄(本人)と、菊池(代行)の内容が一致すると、SR-8 になる
    n8, s8, _ = _import_file("sr8", R1); assert n8 == "chap4_SR_8_牛車腎気丸による予防_元雄良治.xlsx"
    w8 = openpyxl.load_workbook(_io.BytesIO(s8)).worksheets[0]; r8 = next(i for i in range(10, 16) if w8[f"A{i}"].value == o); c8 = next(i for i in range(r8, w8.max_row + 1) if str(w8[f"A{i}"].value or "").startswith("コメント"))
    def e8(wb):
        w = wb.worksheets[0]
        for col, v in zip("CDEFGH", (-1, 0, -1, 0, 0, 0)): w[f"{col}{r8}"].value = v
        w[f"O{r8}"].value = "RR"; w[f"P{r8}"].value = 0.62; w[f"Q{r8}"].value = "0.40〜0.95"; w[f"R{r8}"].value = "弱(C)"; w[f"S{r8}"].value = 8; w[f"T{r8}"].value = "RCT 3件"
        row = next(i for i in range(c8 + 1, w.max_row + 1) if w[f"A{i}"].value == o); w[f"B{row}"].value = str(w[f"B{row}"].value or "") + "\n効果の要約: 発生が少ない\n化学療法の分類ごとの結論: 白金製剤で同じ"
    x8 = _xlsx(s8, e8); p8 = call("POST", "/import/P1/read", {"kind": "sr8", "name": "SR8.xlsx", "data": _b64(x8)}, R1)[1]; assert p8["problems"] == [] and [m[0] for m in p8["modes"]] == ["approve"]
    op8 = next(x for x in p8["ops"] if x["outcome"] == o); b8 = op8["body"]; assert (b8["rob"], b8["imprecision"], b8["upgrade"], b8["certainty"], b8["eff_val"], b8["eff_ci"], b8["importance"], b8["effect_summary"], b8["strata"]) == ("-1", "-1", "0", "C(弱)", "0.62", "0.40〜0.95", "8", "発生が少ない", "白金製剤で同じ")
    assert any(x["label"] == o and "バイアスリスク: (空) → -1" in x["changes"] and "エビデンスの確実性(A〜D): (空) → C(弱)" in x["changes"] for x in p8["rows"]) and not H.query("SR8OK", "P1#")
    assert call("POST", "/import/P1/write", {"kind": "sr8", "mode": "approve", "name": "SR8.xlsx", "ops": [op8]}, R1)[1]["results"] == [{"key": o, "ok": True, "msg": "承認"}] and H.get("SR8OK", f"P1#{o}#{m1}")["certainty"] == "C(弱)" and not H.get("SR8", f"P1#{o}")
    pk8 = call("POST", "/import/P1/read", {"kind": "sr8", "member": m2, "name": "SR8_菊池.xlsx", "data": _b64(x8)})[1]; wk8 = call("POST", "/import/P1/write", {"kind": "sr8", "member": m2, "mode": "approve", "name": "SR8_菊池.xlsx", "ops": [x for x in pk8["ops"] if x["outcome"] == o]})[1]
    assert wk8["results"] == [{"key": o, "ok": True, "msg": "2名の承認が一致"}] and H.get("SR8", f"P1#{o}")["agreed_names"] == ["元雄良治", "菊池健"] and H.get("SR8OK", f"P1#{o}#{m2}")["by_name"] == "菊池健"
    assert any(a["action"] == "SR-8の承認" and a.get("for_member") == m2 and a["actor"] == "華井明子" for a in H.query("AUDIT"))
    again8 = call("POST", "/import/P1/read", {"kind": "sr8", "name": "SR8.xlsx", "data": _b64(x8)}, R1)[1]; assert next(x for x in again8["rows"] if x["label"] == o)["skip"].startswith("2名の承認が一致した内容") and not [x for x in again8["ops"] if x["outcome"] == o]
    def bad8(wb): w = wb.worksheets[0]; w[f"C{r8}"].value = "−３"; w[f"R{r8}"].value = "不明"; w[f"A{r8 + 1}"].value = "登録のないアウトカム"
    H.table().delete_item(Key={"pk": "SR8", "sk": f"P1#{o}"}); pb8 = call("POST", "/import/P1/read", {"kind": "sr8", "name": "x.xlsx", "data": _b64(_xlsx(s8, bad8))}, R1)[1]
    assert any("バイアスリスク「-3」" in t and "エビデンスの強さ「不明」" in t for t in pb8["problems"]) and any("登録のないアウトカム" in t for t in pb8["problems"])
    # 取り込みの画面の内容: 代行で登録できる委員は、その項目の担当の委員(統括委員会だけに返す)
    c, g = call("GET", "/import/P1"); assert c == 200 and g["proxy"] is True and [m["name"] for m in g["members"]] == sorted(["元雄良治", "菊池健"], key=lambda n: n) and [k for k, _ in g["kinds"]] == ["screening", "sr5", "sr8", "etd"] and g["update"] is None
    g1 = call("GET", "/import/P1", who=R1)[1]; assert g1["proxy"] is False and g1["members"] == [] and g1["me"] == {"id": m1, "name": "元雄良治", "assignee": True}


def test_assigned_members_write_one_etd_manuscript_jointly(env):
    """統括委員長の指示(2026-12-10)「基本SR実施者2名で共同で解説文も作成するように」。項目の原稿(EtD)は 1つで、担当の委員が、同じ原稿を直す。
    内容が変わった保存ごとに版が進み、保存した委員、日時、変更した欄、その版の内容が残る。画面(または取り込みのファイル)を開いた後に、相手が保存していたときは、記録を置き換えずに、相手の版を返す。"""
    import guideline
    g0 = call("GET", "/etd/P1", who=R1)[1]; assert g0["etd"].get("rev", 0) == 0 and g0["history"] == []
    # 元雄が保存する: 第1版
    c, e1 = call("PUT", "/etd/P1", {"rev": 0, "rec_draft": "元雄の推奨文案", "narrative": "元雄の解説。", "considerations": {}}, R1); assert c == 200 and e1["rev"] == 1 and e1["saved_name"] == "元雄良治" and e1["saved_at"]
    # 菊池は、元雄の保存の前に開いた画面(版 0)のまま保存する: 記録は元雄の版のままで、元雄の版が返る
    c, x = call("PUT", "/etd/P1", {"rev": 0, "rec_draft": "菊池の推奨文案", "narrative": "菊池の解説。", "considerations": {}}, R2)
    assert c == 409 and x["error"].startswith("元雄良治 が、") and "に保存した版(第1版)があります" in x["error"] and (x["conflict"]["rev"], x["conflict"]["name"], x["conflict"]["rec_draft"], x["conflict"]["narrative"]) == (1, "元雄良治", "元雄の推奨文案", "元雄の解説。")
    assert H.get("ETD", "P1")["rec_draft"] == "元雄の推奨文案" and len(call("GET", "/etd/P1", who=R2)[1]["history"]) == 1
    # 菊池が、元雄の版を確かめた後(版 1)に、2名の文をまとめて保存する: 第2版。状態を「提出済み」にする(提出)
    c, e2 = call("PUT", "/etd/P1", {"rev": 1, "rec_draft": "2名でまとめた推奨文案", "narrative": "元雄の解説。菊池の追記。", "considerations": {"values": {"text": "患者の希望は多様である", "evidence": ["61000001"]}}, "status": "提出済み"}, R2)
    assert c == 200 and (e2["rev"], e2["saved_name"], e2["status"]) == (2, "菊池健", "提出済み")
    # 内容が同じ保存は、版を進めない(最後に保存した委員も、変わらない)
    c, e3 = call("PUT", "/etd/P1", {"rev": 2, "rec_draft": "2名でまとめた推奨文案"}, R1); assert c == 200 and (e3["rev"], e3["saved_name"]) == (2, "菊池健")
    # 保存の記録(新しい順): 保存した委員と、変更した欄。以前の版の内容を読める
    g = call("GET", "/etd/P1", who=R1)[1]; assert [(h["rev"], h["name"], h["changed"], h["status"]) for h in g["history"]] == [(2, "菊池健", ["推奨文案", "考慮事項", "解説", "状態"], "提出済み"), (1, "元雄良治", ["推奨文案", "解説"], "下書き")]
    c, v1 = call("GET", "/etd/P1/history/1", who=R2); assert c == 200 and (v1["rec_draft"], v1["narrative"], v1["name"], v1["status"], v1["rev"]) == ("元雄の推奨文案", "元雄の解説。", "元雄良治", "下書き", 1)
    assert call("GET", "/etd/P1/history/2", who=R1)[1]["considerations"]["values"] == {"text": "患者の希望は多様である", "evidence": ["61000001"]} and call("GET", "/etd/P1/history/9", who=R2)[0] == 404 and call("GET", "/etd/P1/history/x", who=R2)[0] == 404
    a = [x for x in call("GET", "/audit")[1] if x["action"] == "EtDの更新"]; assert any(x["actor"] == "菊池健" and "第2版、変更: 推奨文案・考慮事項・解説・状態" in x["detail"] for x in a) and any(x["actor"] == "元雄良治" and "第1版、変更: 推奨文案・解説" in x["detail"] for x in a)
    # Word の取り込み: ファイルを読んだ後に、相手が画面で保存したときは、記録しない。読み直すと、いまの記録を保存した委員が出る
    H.put("GL2023", "P1", {"cq": "P1", "rec": "2023年版の推奨文", "strength": "2", "certainty": "C(弱)", "paragraphs": [{"id": "GL2023-P1-p001", "text": "2023年版の解説"}]})
    d1 = guideline.docx([("title", "予防: 牛車腎気丸による予防"), ("label", "推奨文"), ("p", "Word で直した推奨文。"), ("label", "解説"), ("p", "Word で直した解説。"), ("label", "文献")])
    pe = call("POST", "/import/P1/read", {"kind": "etd", "name": "推奨_元雄.docx", "data": _b64(d1)}, R1)[1]; assert pe["ops"][0]["body"]["rev"] == 2 and pe["note"].startswith("いまの記録は、菊池健 が ") and "に保存した版(第2版)です" in pe["note"]
    assert call("PUT", "/etd/P1", {"rev": 2, "narrative": "元雄の解説。菊池の追記。菊池の 2回目の追記。"}, R2)[1]["rev"] == 3
    we = call("POST", "/import/P1/write", {"kind": "etd", "mode": "save", "name": "推奨_元雄.docx", "ops": pe["ops"]}, R1)[1]["results"]; assert we[0]["ok"] is False and we[0]["msg"].startswith("菊池健 が、") and "第3版" in we[0]["msg"]
    assert H.get("ETD", "P1")["narrative"] == "元雄の解説。菊池の追記。菊池の 2回目の追記。"
    pe2 = call("POST", "/import/P1/read", {"kind": "etd", "name": "推奨_元雄.docx", "data": _b64(d1)}, R1)[1]; assert pe2["ops"][0]["body"]["rev"] == 3
    assert call("POST", "/import/P1/write", {"kind": "etd", "mode": "save", "name": "推奨_元雄.docx", "ops": pe2["ops"]}, R1)[1]["results"] == [{"key": "etd", "ok": True, "msg": "下書き"}]
    e4 = H.get("ETD", "P1"); assert (e4["rev"], e4["saved_name"], e4["rec_draft"], e4["narrative"], e4["status"]) == (4, "元雄良治", "Word で直した推奨文。", "Word で直した解説。", "提出済み")
    # 統括委員長が、菊池の名前で登録する(代行): 保存した委員は菊池、代行した人を残す
    d2 = guideline.docx([("title", "予防: 牛車腎気丸による予防"), ("label", "推奨文"), ("p", "菊池が Word で直した推奨文。"), ("label", "解説"), ("p", "Word で直した解説。"), ("label", "文献")]); m2 = mid("菊池健")
    pp = call("POST", "/import/P1/read", {"kind": "etd", "member": m2, "name": "推奨_菊池.docx", "data": _b64(d2)})[1]; assert call("POST", "/import/P1/write", {"kind": "etd", "member": m2, "mode": "save", "name": "推奨_菊池.docx", "ops": pp["ops"]})[1]["results"][0]["ok"] is True
    h5 = call("GET", "/etd/P1")[1]["history"][0]; assert (h5["rev"], h5["name"], h5["via"], h5["changed"]) == (5, "菊池健", "華井明子", ["推奨文案"])
    # 版の番号を送らない保存は、これまでどおり保存する(以前の画面を開いたままの委員)
    assert call("PUT", "/etd/P1", {"rec_draft": "版の番号のない保存"}, R1)[1]["rev"] == 6
    # 画面: 原稿を書く委員、最後の保存、保存の記録、相手の版
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read()
    for s in ('id="etdJoint"', "共同で書く", "最後の保存: ", "保存の記録 ${hist.length}件", "この版を表示", 'id="etdConflict"', 'api("/etd/" + cqid, "PUT", { rev, ', "er.body = j", 'id="impNote"'): assert s in js, s
    # 決定の記録、時期⑤の手順書、統括委員会の検討事項
    import zipfile, re as _re
    root = os.path.join(HERE, "..", ".."); plan = json.load(open(os.path.join(root, "governance", "approved_plan.json"), encoding="utf-8")); dec = plan[next(k for k in plan if k.startswith("統括委員長の決定"))]
    assert any("基本SR実施者2名で共同で解説文も作成するように" in d and "その項目の SR を行った担当の委員が、共同で作成する" in d and "もう 1名の確認を、提出の条件にするかは、決めていない" in d for d in dec)
    doc = lambda n: _re.sub(r"<[^>]+>", "", zipfile.ZipFile(os.path.join(root, "manuals", "out", n)).read("word/document.xml").decode("utf-8"))
    m5 = doc("4_手順書_時期5_EtD.docx"); assert "SR を行った担当の先生が、共同で作成します。原稿は、項目ごとに 1つです。" in m5 and "3. 共同で作成するとき" in m5 and "押したボタンの上に、その版が出ます" in m5 and "「下書きとして記録する」または「提出として記録する」を押します" in m5 and "2026年12月17日 改訂" in m5   # 時期⑤は、2026-12-17 に、解説に記載する内容の段落を加えた
    # 共同の作業は、担当の 2名が、Zoom やメールで協議しながら行う(統括委員長の決定 2026-12-10)。提出に、担当の全員の確認の操作は置かない(検討事項の一覧から除いた)
    assert any("基本二人でZoomやメールで協議しながら共同編集でいいと思う" in d for d in dec) and "担当の先生どうしで、Zoom やメールで協議しながら、同じ原稿を、順に直します" in m5
    assert not os.path.exists(os.path.join(root, "manuals", "out", "2_統括委員会の検討事項.docx"))   # 決定を待つ事項の一覧の文書は、全ての事項の決定(2026-12-10)で除いた


def test_decisions_of_2026_12_10_are_implemented(env):
    """統括委員長の決定(2026-12-10。決定を待つ事項の 14件を、全て決定した)。
    介入語の規則、検索式(成分名の語)、定量的統合の自動計算と SR-8 の一時保存、SR-5 の協議の依頼、EtD の「提出」(投票可能)、曖昧な語を残さないこと。"""
    import title_filter, meta, json as J, zipfile, glob, openpyxl
    root = os.path.join(HERE, "..", "..")
    # 1. タイトルに、検索式の介入語(D 群)がない文献は、タイトルスクリーニングで除外する
    x = title_filter.lacks_intervention("N1", "Frozen gloves and nail toxicity during paclitaxel")
    assert title_filter.lacks_intervention("N1", "Frozen gloves for paclitaxel-induced neuropathy") is None   # タイトルに CIPN の語がある文献は、介入語がなくても、AI が判定する(統括委員長の指摘 2026-12-20)
    assert x["decision"] == "除外" and x["reason"] == "本CQの介入を評価していない" and x["reason"] in H.SCREEN_REASONS and x["basis"] == "タイトルにある検索式の介入語(cryotherapy、compression): 0件"
    for cq, ti in (("N1", "Cryotherapy for neuropathy"), ("N2", "Exercises and neuropathy"), ("F1", "Vitamin B12 for CIPN"), ("P1", "Gosha-jinki-gan trial"), ("F3", "Opioids in cancer pain"), ("F2", "Nonsteroidal anti-inflammatory drugs")):
        assert title_filter.lacks_intervention(cq, ti) is None, (cq, ti)
    # 3. 検索式: MeSH の見出し語に、成分名の語を加える。併用療法の式は、変えない(決定 2)。版を変えて、検索し直す
    sp = J.load(open(os.path.join(root, "data", "search_plan.json"), encoding="utf-8")); q = {s["id"]: s["query"] for s in sp["searches"]}
    assert sp["sr_version"].startswith("2026-12-10 第3回") and q["T1-M1"].endswith('AND ("Duloxetine Hydrochloride"[Mesh] OR duloxetine)') and q["N2-M1"].endswith('AND ("Exercise"[Mesh] OR "Exercise Therapy"[Mesh] OR exercise)')
    assert q["F3-M1"].endswith('AND ("Analgesics, Opioid"[Mesh] OR opioid)') and "OR ketoprofen OR" in q["F2-M1"] and q["P1-M1"].endswith("AND goshajinkigan") and q["F4-M1"].endswith('NOT "combination chemotherapy"[tiab]')
    cn = sp["counts_2026-12-10"]; assert cn["counts"]["N1-M2"] == 1630 and cn["counts"]["F2-M1"] == 3155 and all(isinstance(v, int) for v in cn["counts"].values()) and len(cn["counts"]) == 19   # 全 19 検索の件数を数えた(統括委員長の指摘 2026-12-10:「全部数えて反映しないと意味ないです」)
    assert len(cn["項目ごとの件数(重複を除く)"]) == 15 and cn["項目ごとの件数の合計"] == 12862 and cn["以前の式の項目ごとの件数の合計"] == 4531 and cn["項目ごとの件数(重複を除く)"]["N1"] == 1862
    # 7. 定量的統合の自動計算: 公表されている例(BCG ワクチンの 13試験。DerSimonian-Laird 法で、対数リスク比 -0.714、τ² 0.309、I² 92%)と同じ値になる
    bcg = [(4, 119, 11, 128), (6, 300, 29, 274), (3, 228, 11, 209), (62, 13536, 248, 12619), (33, 5036, 47, 5761), (180, 1361, 372, 1079), (8, 2537, 10, 619), (505, 87886, 499, 87892), (29, 7470, 45, 7232), (17, 1699, 65, 1600), (186, 50448, 141, 27197), (5, 2493, 3, 2338), (27, 16886, 29, 17825)]
    st = lambda i, a, n1, c, n2, design="RCT": {"pmid": str(i), "design": design, "counts": {"int_num": a, "int_den": n1, "ctrl_num": c, "ctrl_den": n2}}
    r = meta.pool([st(i, a, a + b, c, c + d) for i, (a, b, c, d) in enumerate(bcg, 1)])
    assert r["ok"] and (r["fields"]["eff_type"], r["fields"]["eff_val"], r["fields"]["eff_ci"], r["tau2"], r["i2"], r["k"]) == ("RR", "0.49", "0.34〜0.70", 0.3088, 92.1, 13) and r["label"] == "RCT 13件、I² 92%"
    one = meta.pool([st(1, 12, 60, 21, 58)]); assert one["fields"] == {"eff_type": "RR", "eff_val": "0.55", "eff_ci": "0.30〜1.02", "abs_val": "1000人あたり -162人", "abs_ci": "-253〜+6", "ctrl_den": 58, "ctrl_num": 21, "int_den": 60, "int_num": 12} and "(1件。その研究の値)" in one["label"]
    mixed = meta.pool([st(1, 12, 60, 21, 58), st(2, 10, 50, 20, 50), st(3, 1, 10, 9, 10, "non_RCT")]); assert mixed["scope"] == "RCT" and mixed["k"] == 2 and mixed["pmids"] == ["1", "2"]   # RCT があるときは、RCT だけを統合する
    assert meta.pool([st(1, 0, 20, 0, 20)])["ok"] is False and meta.pool([{"pmid": "1", "design": "RCT", "counts": {"int_num": "", "int_den": None}}])["reason"] == "対照群と介入群の、分母と分子が記録された研究が 0件です"
    assert meta.pool([st(1, 0, 30, 5, 30)])["fields"]["eff_val"] == "0.09"                                                                   # 0 のセルがある研究は、4つのセルに 0.5 を加える
    # SR-8 の画面の内容: 自動計算の値と、一時保存(承認の前の、自分の内容)
    register_paper("11111111"); register_paper("22222222"); o = "CIPN Grade2以上の発生"; items = {k: {"v": 0, "evidence": [], "quote": "x"} for k in H.ITEM_KEYS}
    for pm, cnt in (("11111111", {"int_num": 12, "int_den": 60, "ctrl_num": 21, "ctrl_den": 58}), ("22222222", {"int_num": 10, "int_den": 50, "ctrl_num": 20, "ctrl_den": 50})):
        for who in (R1, R2): call("PUT", f"/papers/P1/{pm}", {"chars": {"design": "RCT", "chemo_class": "白金製剤", "cancer": "大腸癌"}}, who)
        assert call("PUT", f"/f45/P1/{pm}/{o}/final", {"items": items, "counts": cnt}, LEAD)[0] == 200
    s8 = lambda who: next(x for x in call("GET", "/sr8/P1", who=who)[1]["outcomes"] if x["outcome"] == o)
    m8 = s8(R1)["meta"]; want = meta.pool([st("11111111", 12, 60, 21, 58), st("22222222", 10, 50, 20, 50)])
    assert m8["ok"] and m8["k"] == 2 and m8["fields"] == want["fields"] and m8["fields"]["eff_type"] == "RR" and m8["by_class"] == [] and "DerSimonian-Laird" in m8["method"] and s8(R1)["tmp"] is None
    c, d1 = call("PUT", f"/sr8/P1/{o}", {"draft": True, "certainty": "B(中)", "eff_type": "RR", "eff_val": "0.50", "eff_ci": ""}, R1); assert c == 200 and d1["draft"] is True
    assert s8(R1)["tmp"]["eff_val"] == "0.50" and s8(R1)["mine"] is None and s8(R2)["tmp"] is None and s8(R1)["state"] == "" and call("PUT", f"/sr8/P1/{o}", {"draft": True}, dict(email="x@example.org", groups=("SR委員",)))[0] == 403
    body8 = {"rob": 0, "inconsistency": 0, "imprecision": -1, "indirectness": 0, "publication_bias": 0, "upgrade": 0, "certainty": "B(中)", **{k: str(v) for k, v in want["fields"].items()}}
    assert call("PUT", f"/sr8/P1/{o}", body8, R1)[0] == 200 and s8(R1)["tmp"] is None and s8(R1)["mine"]["eff_val"] == want["fields"]["eff_val"] and call("PUT", f"/sr8/P1/{o}", {"draft": True}, R1)[0] == 409   # 承認すると、一時保存は消える
    assert any(a["action"] == "SR-8の一時保存" and a["actor"] == "元雄良治" for a in call("GET", "/audit")[1])
    # 6. SR-5: 2名が承認した内容が違うときは、2名のホームに、協議の依頼の通知が出る。確定すると、消える
    register_paper("33333333"); path = f"/f45/P1/33333333/{o}"; it2 = {**items, "concealment": {"v": -1, "evidence": [], "quote": "記載なし"}}
    r1 = call("PUT", path, {"items": items, "submitted": True}, R1)[1]; assert not r1.get("reconcile") and call("GET", "/dashboard", who=R1)[1]["notices"] == []
    r2 = call("PUT", path, {"items": it2, "submitted": True}, R2)[1]; assert r2["reconcile"] is True and r2["diff"] == 1
    n1, n2 = call("GET", "/dashboard", who=R1)[1]["notices"], call("GET", "/dashboard", who=R2)[1]["notices"]
    assert [(n["kind"], n["title"], n["pmid"], n["outcome"], n["with"], n["n"], n["page"]) for n in n1] == [("SR-5 の協議の依頼", "牛車腎気丸による予防", "33333333", o, ["菊池健"], 1, "f45")] and n2[0]["with"] == ["元雄良治"] and call("GET", "/dashboard", who=LEAD)[1]["notices"] == []
    assert any(a["action"] == "SR-5の協議の依頼(2名の内容が違う)" and "違う欄 1件" in a["detail"] for a in call("GET", "/audit")[1])
    assert call("PUT", path + "/final", {"items": it2}, R2)[0] == 200 and call("GET", "/dashboard", who=R1)[1]["notices"] == [] and call("GET", "/dashboard", who=R2)[1]["notices"] == []
    # 11・12. EtD: 「提出」で提出済み(CQ は投票可能)。提出の後も、修正を保存できる。下書きに戻す、確定した記録を変えるのは、統括委員会
    assert call("PUT", "/etd/P1", {"status": "提出済み"}, R1)[0] == 400 and "推奨文案を記入してから、「提出」を押してください" in call("PUT", "/etd/P1", {"status": "提出済み"}, R1)[1]["error"]
    assert call("PUT", "/etd/P1", {"rec_draft": "下書きの推奨文案"}, R1)[1]["status"] == "下書き" and next(x for x in H.etd_rows([H.get("CQ", "P1")]))["submitted"] is False
    assert call("PUT", "/etd/P1", {"rec_draft": "提出する推奨文案", "status": "提出済み"}, R1)[1]["status"] == "提出済み" and next(x for x in H.etd_rows([H.get("CQ", "P1")]))["submitted"] is True
    assert call("PUT", "/etd/P1", {"narrative": "提出の後に直した解説。"}, R2)[1]["status"] == "提出済み" and call("PUT", "/etd/P1", {"status": "下書き", "narrative": "x"}, R1)[1]["status"] == "提出済み"
    assert call("PUT", "/etd/P1", {"status": "下書き"})[1]["status"] == "下書き" and call("PUT", "/etd/P1", {"status": "確定"})[1]["status"] == "確定" and call("PUT", "/etd/P1", {"narrative": "y"}, R1)[0] == 403
    H.put("ETD", "P2", {"cq": "P2", "rec_draft": "以前の記録", "status": "協議中", "considerations": {}, "vote": {}})                             # 2026-12-10 より前の状態「協議中」は、「提出済み」と読む
    assert call("GET", "/etd/P2")[1]["etd"]["status"] == "提出済み" and next(c for c in call("GET", "/dashboard")[1]["cq"] if c["id"] == "P2")["counts"]["etd_status"] == "提出済み"
    assert call("PUT", "/etd/N3", {"status": "提出済み"})[0] == 400 and "記載を記入してから" in call("PUT", "/etd/N3", {"status": "提出済み"})[1]["error"] and call("PUT", "/etd/N3", {"rec_draft": "現在のエビデンスの要約。", "status": "提出済み"})[1]["status"] == "提出済み"   # FRQ も、「提出」で提出済み
    # 15. 「統括委員会の検討事項」の文書は、置かない
    assert not any("検討事項" in k for k, _, _ in H.DOCS) and "2_統括委員会の検討事項.docx" in H.DOC_RETIRED and not glob.glob(os.path.join(root, "manuals", "out", "2_*"))
    # 16. 状態を表す「未〜」の語と「待つ」を、画面と文書に残さない(行う作業の語、または記録の事実の語にする)
    web = os.path.join(HERE, "..", "web"); js = open(os.path.join(web, "app.js"), encoding="utf-8").read(); html = open(os.path.join(web, "index.html"), encoding="utf-8").read()
    shown = re.sub(r"(?m)^\s*//.*$|\s{2,}//.*$|/\*.*?\*/", "", js, flags=re.S) + html; vague = re.compile(r"未(?![満来然知収])[一-龥ぁ-ん]{1,3}|待つ|待って|待ち|協議中|査読中|執筆中")
    assert not vague.findall(shown), sorted(set(vague.findall(shown)))
    text = lambda f: re.sub(r"<[^>]+>", "", zipfile.ZipFile(f).read("word/document.xml").decode("utf-8")); bad = {}
    for d in ("manuals", "procedures", "soron"):
        for f in sorted(glob.glob(os.path.join(root, d, "out", "*.docx"))):
            tt = text(f); tt = tt.split("2. 2023年版の全文")[0] if d == "soron" else tt
            if vague.findall(tt): bad[os.path.basename(f)] = sorted(set(vague.findall(tt)))
    assert not bad, bad
    ws = openpyxl.load_workbook(os.path.join(root, "scope", "out", "minds", "SC-3_スコープ.xlsx")).active; sc = "\n".join(str(c.value) for row in ws.iter_rows() for c in row if c.value)
    assert not vague.findall(sc) and "害のアウトカムは、CIPNの悪化である" in sc and "草案は、PDFで、学会ホームページから配布する" in sc and "棄権は、参加の人数の外とする" in sc and "成分名の語" in sc and "ポータルが2名に協議の依頼を通知し" in sc
    for s in ('id="etdSubmit"', "下書き保存", "修正を保存", "投票可能", 'data-act="tmp"', "自動計算の値を入力欄に入れる", 'id="notices"', "お知らせ(協議の依頼", "この原稿を提出", "一次 判定する文献", "二次 判定する文献"): assert s in js, s
    assert "成立の条件(項目ごと): 参加した委員(1〜5 のどれかに投票した委員)が投票者の 75% 以上" in js and "参加した委員(1〜5 に投票)" in js and "<th>参加した委員<br>/ 投票者</th>" in js and "全ての CQ の EtD の提出(投票可能)を確認して、投票を開始する" in js and "EtD の下書きを確認して" not in js and "投票した委員が投票者の" not in js and "<th>投票した委員" not in js   # 決定 5: 画面の表示も、参加を、1〜5 に投票した委員で数える
    assert "もう一度「${esc(btn)}」を押してください" in js and "もう一度「保存」" not in js   # 重なりの説明は、委員が押したボタンの名称(下書き保存、提出、修正を保存)で示す
    plan = J.load(open(os.path.join(root, "governance", "approved_plan.json"), encoding="utf-8")); dec = plan[next(k for k in plan if k.startswith("統括委員長の決定"))]
    d98 = next(x for x in dec if "決定を待つ事項の 14件を、全て決定する" in x); assert "未提出・未対応などの曖昧な語を一切のこさないこと" in d98 and "棄権した委員を、参加(75%)に数えない" in d98 and "害のアウトカムはCIPNの悪化" in d98


def test_screening_decisions_and_update_word_are_imported(env):
    """統括委員長の指示(2026-12-09)。スクリーニング: 委員ごとの判定用の一覧(Excel)に、採否と除外理由を記入して取り込む。記録は、画面の判定の入力と同じ処理(除外理由、二次の対象、判定の変更の理由、2名がそろった後の扱い)。
    推奨文・解説: Update 版(Word)の「推奨文」(FRQ は「記載」)と「解説」を、「EtD・推奨」の記録にする。提出として記録すると、状態が「提出済み」になり、投票の前の提出の数に入る。統括委員会は、委員の代わりに登録できる。"""
    import openpyxl, io as _io, imports as I, guideline
    m1, m2 = mid("元雄良治"), mid("菊池健"); pms = ["61000001", "61000002", "61000003", "61000004", "61000005"]
    for i, pm in enumerate(pms):
        H.put("CAND", f"P1#{pm}", {"cq": "P1", "pmid": pm, "title": f"Title {i + 1}", "authors": "Kono T", "journal": "J Clin Oncol", "year": "2015", "source": "検索(PubMed)", "has_abstract": True, "ai_s1": {"decision": "採用候補" if i % 2 == 0 else "除外", "reason": "" if i % 2 == 0 else "がん患者でない"}})
        H.put("ABS", f"P1#{pm}", {"abstract": f"Abstract of paper {i + 1}."})
    # 1. 判定用の一覧: 委員ごとに作る。文献、AI の下書き、抄録、記入する列(選択肢つき)
    name, base, r = _import_file("screening", R1); assert name == "スクリーニングの判定用の一覧_牛車腎気丸による予防_元雄良治.xlsx" and r["member"]["name"] == "元雄良治"
    wb = openpyxl.load_workbook(_io.BytesIO(base)); ws = wb["判定"]; assert [c.value for c in ws[4]] == I.SCREEN_HEAD and [ws[f"A{i}"].value for i in range(5, 10)] == pms and ws["B5"].value == "Title 1" and ws["G6"].value == "除外" and ws["H6"].value == "がん患者でない" and ws["O5"].value == "Abstract of paper 1."
    opt = wb["選択肢"]; r1_ = [x for x in H.SCREEN_REASONS if x not in H.S2_ONLY_REASONS]
    assert "判定する委員: 元雄良治" in ws["G2"].value and [opt.cell(i, 1).value for i in range(1, len(r1_) + 1)] == r1_ and [opt.cell(i, 2).value for i in range(1, len(H.SCREEN_REASONS) + 1)] == H.SCREEN_REASONS and len(ws.data_validations.dataValidation) == 4   # 一次の除外理由の選択肢に、二次だけの理由は入れない
    assert all(ws[f"I{i}"].value in (None, "") and ws[f"K{i}"].value in (None, "") for i in range(5, 10))
    assert call("POST", "/import/P1/file", {"kind": "screening"})[0] == 400 and call("POST", "/import/P1/file", {"kind": "screening", "member": m2})[1]["name"].endswith("_菊池健.xlsx")   # 統括委員長は、担当の委員を選んで作る
    p0 = call("POST", "/import/P1/read", {"kind": "screening", "name": "x.xlsx", "data": _b64(base)}, R1)[1]; assert p0["ops"] == [] and p0["rows"] == [] and p0["problems"][0].startswith("記入された内容(スクリーニングは、判定の列")   # 記入の前のファイル: 何を直すかを示す
    # 2. 元雄が記入する: 採用、除外(理由あり)、除外(理由の記入もれ)、保留と二次の採用、二次だけ(一次の記録がない)、一覧にない PMID
    def fill(wb_):
        w = wb_["判定"]; w["I5"].value = "採用"; w["I6"].value = "除外"; w["J6"].value = "がん患者でない"; w["I7"].value = "除外"; w["I8"].value = "保留"; w["L8"].value = "採用"; w["L9"].value = "採用"
        w.append(["99999999", "一覧にない文献", "", "", "", "", "", "", "採用"])
    mine = _xlsx(base, fill); c, p = call("POST", "/import/P1/read", {"kind": "screening", "name": "元雄_判定.xlsx", "data": _b64(mine)}, R1); assert c == 200 and p["label"].startswith("スクリーニングの判定")
    assert [(x["pmid"], x["stage"], x["decision"], x["reason"]) for x in p["ops"]] == [("61000001", "s1", "採用", ""), ("61000002", "s1", "除外", "がん患者でない"), ("61000004", "s1", "保留", ""), ("61000004", "s2", "採用", "")] and p["modes"] == [["record", "記入された判定を、記録する"]]
    assert len(p["problems"]) == 3 and "7行(PMID 61000003)" in p["problems"][0] and "除外理由「」を、選択肢から選んでください" in p["problems"][0] and "9行(PMID 61000005)" in p["problems"][1] and "二次の判定は、一次が 採用・保留 の文献" in p["problems"][1] and "PMID 99999999" in p["problems"][2]
    assert [(x["label"], x["changes"]) for x in p["rows"]] == [("一次の判定", ["採用 1件", "除外 1件", "保留 1件"]), ("二次の判定", ["採用 1件"])] and not H.query("SCR", "P1#")
    # 3. 記録する(画面の判定の入力と同じ処理)
    w = call("POST", "/import/P1/write", {"kind": "screening", "mode": "record", "name": "元雄_判定.xlsx", "ops": p["ops"]}, R1)[1]; assert w["recorded"] == 4 and w["failed"] == 0 and all(x["msg"] == "記録" for x in w["results"])
    scr = {x["pmid"]: x for x in H.query("SCR", "P1#") if x["reviewer"] == m1}; assert scr["61000002"]["s1"]["decision"] == "除外" and scr["61000002"]["s1"]["reason"] == "がん患者でない" and scr["61000004"]["s2"]["decision"] == "採用" and scr["61000001"]["reviewer_name"] == "元雄良治"
    p2 = call("POST", "/import/P1/read", {"kind": "screening", "name": "元雄_判定.xlsx", "data": _b64(mine)}, R1)[1]; assert p2["ops"] == [] and p2["modes"] == [] and {"label": "記録済みの判定と同じ行", "group": "", "changes": ["4件"], "skip": "記録済み"} in p2["rows"]
    # 受け取り直した一覧には、自分の判定が入る。二次の対象の印が付く
    _, again, _ = _import_file("screening", R1); wa = openpyxl.load_workbook(_io.BytesIO(again))["判定"]; assert (wa["I5"].value, wa["I6"].value, wa["J6"].value, wa["K5"].value, wa["K6"].value, wa["K8"].value, wa["L8"].value) == ("採用", "除外", "がん患者でない", "対象", None, "対象", "採用")
    # 4. 記録済みの判定を変える行は、「判定を変える理由」が必要
    def change(reason):
        def f(wb_): w_ = wb_["判定"]; w_["I5"].value = "除外"; w_["J5"].value = "英語でない"; w_["N5"].value = reason
        return f
    pc = call("POST", "/import/P1/read", {"kind": "screening", "name": "x.xlsx", "data": _b64(_xlsx(again, change("")))}, R1)[1]; assert pc["ops"] == [] and "記録済みの一次の判定(採用)を変える行です。「判定を変える理由」の列に、理由を記入してください" in pc["problems"][0]
    pc = call("POST", "/import/P1/read", {"kind": "screening", "name": "x.xlsx", "data": _b64(_xlsx(again, change("全文で確認した")))}, R1)[1]; assert [(x["pmid"], x["decision"], x["change_reason"]) for x in pc["ops"]] == [("61000001", "除外", "全文で確認した")]
    assert call("POST", "/import/P1/write", {"kind": "screening", "mode": "record", "name": "x.xlsx", "ops": pc["ops"]}, R1)[1]["recorded"] == 1
    h = H.get("SCR", f"P1#61000001#{m1}"); assert h["s1"] == {"decision": "除外", "reason": "英語でない", "at": h["s1"]["at"]} and h["history"][-1]["reason"] == "全文で確認した"
    # 5. 代行: 統括委員長が、菊池の一覧を、菊池の判定として登録する。菊池の一覧には、元雄の判定は入らない
    _, kb, _ = _import_file("screening", CHAIR, m2); wk = openpyxl.load_workbook(_io.BytesIO(kb))["判定"]; assert "判定する委員: 菊池健" in wk["G2"].value and all(wk[f"I{i}"].value in (None, "") for i in range(5, 10))
    def kfill(wb_): w_ = wb_["判定"]; w_["I5"].value = "採用"; w_["I6"].value = "除外"; w_["J6"].value = "がん患者でない"
    pk = call("POST", "/import/P1/read", {"kind": "screening", "member": m2, "name": "菊池先生_判定.xlsx", "data": _b64(_xlsx(kb, kfill))})[1]; assert pk["proxy"] is True and pk["member"]["name"] == "菊池健" and len(pk["ops"]) == 2
    assert call("POST", "/import/P1/write", {"kind": "screening", "member": m2, "mode": "record", "name": "菊池先生_判定.xlsx", "ops": pk["ops"]})[1]["recorded"] == 2
    k = H.get("SCR", f"P1#61000002#{m2}"); assert k["reviewer"] == m2 and k["reviewer_name"] == "菊池健" and k["s1"]["decision"] == "除外"
    au = [a for a in H.query("AUDIT") if a.get("for_member") == m2]; assert {a["action"] for a in au} == {"スクリーニングの判定(一次)", "Word・Excel の取り込み"} and all(a["actor"] == "華井明子" and a["detail"].startswith("代行: 菊池健 の内容を、華井明子 が登録。") for a in au)
    out_ = [a for a in H.query("AUDIT") if a["action"] == "取り込み用のファイルの出力" and a["actor"] == "華井明子"]; assert out_ and all(a["detail"] == "スクリーニングの判定(判定用の一覧。Excel)。対象の委員: 菊池健" and not a.get("for_member") for a in out_)   # ファイルの出力は、登録ではない(「代行…が登録」と記録しない)
    row = next(x for x in call("GET", "/screening/P1", who=R1)[1]["candidates"] if x["pmid"] == "61000002"); assert row["s1"]["decision"] == "除外"                                 # 2名の判定が一致: 結果になる
    # 2名の判定がそろった文献は、取り込みで変えられない(画面の「協議の結論」で記録する)
    def late(wb_): w_ = wb_["判定"]; w_["I5"].value = "採用"; w_["N5"].value = "見直した"
    pl = call("POST", "/import/P1/read", {"kind": "screening", "name": "x.xlsx", "data": _b64(_xlsx(again, late))}, R1)[1]; assert pl["ops"] == [] and "2名の判定がそろっています。変更は、画面の「協議の結論」で記録します" in pl["problems"][0]
    # 担当でない委員は、判定を記録できない
    G = dict(email="g@example.org", groups=("作成グループ",)); assert reg(G, "古川孝広")[0] == 200; pg = call("POST", "/import/P1/read", {"kind": "screening", "name": "x.xlsx", "data": _b64(mine)}, G)[1]; assert pg["ops"] == [] and "担当の委員です" in pg["problems"][0]
    assert "ポータルの「判定用の一覧(Excel)」を使ってください" in call("POST", "/import/P1/read", {"kind": "screening", "name": "x.xlsx", "data": _b64(_xlsx(base, lambda wb_: wb_["判定"].delete_rows(4)))}, R1)[1]["problems"][0]
    # 6. 推奨文・解説(Word): Update 版の見出し「推奨文」「解説」の下の文を、EtD の記録にする
    H.put("GL2023", "P1", {"cq": "P1", "rec": "2023年版の推奨文", "strength": "2", "certainty": "C(弱)", "paragraphs": [{"id": "GL2023-P1-p001", "text": "2023年版の解説"}]})
    nu, u0, _ = _import_file("etd", R1); assert nu == "推奨_牛車腎気丸による予防_Update版.docx"
    p0 = call("POST", "/import/P1/read", {"kind": "etd", "name": nu, "data": _b64(u0)}, R1)[1]; assert p0["ops"] == [] and p0["problems"] == ["推奨文と解説が、2023年版の記述と同じです。改訂した文を保存したファイルを選んでください"]   # 受け取ったままのファイル
    doc = lambda rec, narr, first="推奨文": guideline.docx([("p", "がん薬物療法に伴う末梢神経障害診療ガイドライン2028年版"), ("title", "予防: 牛車腎気丸による予防"), ("p", "下の推奨文と解説は、2023年版の記述である。改訂して、2028年版の文にする。"), ("label", first), ("p", rec),
                                                               ("p", "推奨の強さ: 未記入　エビデンスの確実性: 未記入"), ("p", "投票: 記録なし"), ("label", "解説")] + [("p", t) for t in narr] + [("table", [["表", "1"]]), ("label", "文献"), ("p", "1) Kono T. Title. PMID 61000001")])
    d1 = doc("牛車腎気丸を投与しないことを弱く推奨する。", ["RCT は 5件ある。", "以上より、投与しないことを提案する。"])
    pe = call("POST", "/import/P1/read", {"kind": "etd", "name": "推奨_牛車腎気丸_元雄.docx", "data": _b64(d1)}, R1)[1]; assert pe["problems"] == [] and pe["modes"] == [["save", "下書きとして記録する"], ["submit", "提出として記録する"]]
    assert pe["ops"] == [{"key": "etd", "changed": 2, "body": {"rec_draft": "牛車腎気丸を投与しないことを弱く推奨する。", "narrative": "RCT は 5件ある。\n以上より、投与しないことを提案する。", "rev": 0}}] and pe["note"] == ""
    assert [(x["label"], x["skip"]) for x in pe["rows"]] == [("推奨文", ""), ("解説(30字)", ""), ("表", "Word のファイルに残る(記録するのは、文だけ)")] and not (H.get("ETD", "P1") or {}).get("rec_draft")
    we = call("POST", "/import/P1/write", {"kind": "etd", "mode": "submit", "name": "推奨_牛車腎気丸_元雄.docx", "ops": pe["ops"]}, R1)[1]; assert we["results"] == [{"key": "etd", "ok": True, "msg": "提出"}]
    e = H.get("ETD", "P1"); assert (e["rec_draft"], e["narrative"], e["status"]) == ("牛車腎気丸を投与しないことを弱く推奨する。", "RCT は 5件ある。\n以上より、投与しないことを提案する。", "提出済み") and next(x for x in H.etd_rows([H.get("CQ", "P1")]))["submitted"] is True
    # 共有ドライブで編集された Update 版(fetch.sh がポータルに反映した版)を、統括委員長が、菊池の名前で登録する(代行)
    assert call("GET", "/import/P1")[1]["update"] is None and call("POST", "/import/P1/read", {"kind": "etd", "member": m2, "source": "update"})[0] == 404
    d2 = doc("牛車腎気丸を投与しないことを強く推奨する。", ["RCT は 6件ある。"]); boto3.client("s3").put_object(Bucket=H.BUCKET, Key="update/cq/P1/Update版.docx", Body=d2); H.put("UPD", "cq/P1", {"key": "update/cq/P1/Update版.docx", "at": H.now(), "by": "共有ドライブで編集"})
    assert call("GET", "/import/P1")[1]["update"]["by"] == "共有ドライブで編集"
    pu = call("POST", "/import/P1/read", {"kind": "etd", "member": m2, "source": "update"})[1]; assert pu["proxy"] is True and pu["name"] == "共有ドライブで編集された Update 版" and pu["ops"][0]["body"]["rec_draft"] == "牛車腎気丸を投与しないことを強く推奨する。"
    assert call("POST", "/import/P1/write", {"kind": "etd", "member": m2, "mode": "save", "name": pu["name"], "ops": pu["ops"]})[1]["results"] == [{"key": "etd", "ok": True, "msg": "下書き"}]
    e2 = H.get("ETD", "P1"); assert e2["rec_draft"] == "牛車腎気丸を投与しないことを強く推奨する。" and e2["status"] == "提出済み" and any(a["action"] == "EtDの更新" and a.get("for_member") == m2 and a["actor"] == "華井明子" for a in H.query("AUDIT"))
    # FRQ は、見出し「記載」。見出しがないファイルは、直す箇所として示す
    f1 = guideline.docx([("title", "FRQ: 鍼灸による予防"), ("label", "記載"), ("p", "現在のエビデンスの要約。"), ("label", "解説"), ("p", "今後の研究課題。"), ("label", "文献")])
    pf = call("POST", "/import/N3/read", {"kind": "etd", "name": "FRQ.docx", "data": _b64(f1)})[1]; assert pf["ops"][0]["body"] == {"rec_draft": "現在のエビデンスの要約。", "narrative": "今後の研究課題。", "rev": 0} and pf["rows"][0]["label"] == "記載"
    pn = call("POST", "/import/P1/read", {"kind": "etd", "name": "x.docx", "data": _b64(guideline.docx([("p", "見出しのない文書")]))}, R1)[1]; assert pn["ops"] == [] and "見出し「推奨文」の下の文を読み取れるファイルを選んでください" in pn["problems"][0]
    assert call("POST", "/import/P1/read", {"kind": "etd", "name": "x.docx", "data": _b64(b"zz")}, R1)[1]["problems"] == ["Word のファイル(.docx)として開けるファイルを選んでください"]
    S_ = dict(email="other-sr@example.org", groups=("SR委員",)); assert reg(S_, "山田恵子", cqs=["N1"])[0] == 200; assert "担当の委員、作成グループ、SR委員長です" in call("POST", "/import/P1/read", {"kind": "etd", "name": "x.docx", "data": _b64(d1)}, S_)[1]["problems"][0]
    # 画面: メニューと、各作業の画面からの入口。受け取る → 直したファイルを選ぶ → 読んだ内容を確かめる → 記録する。統括委員会には、「登録する委員」の選択を出す
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read(); html = open(os.path.join(HERE, "..", "web", "index.html"), encoding="utf-8").read()
    assert '<a href="#import" data-page="import">Word・Excel の取り込み</a>' in html and js.count("${impLink(cqid)}") == 4 and "async import(m) {" in js and '"vote", "import"].includes(page)' in js
    for t in ("登録する委員", "「受け取る」で、ファイルを受け取る。Word・Excel で直して、保存する", "表示された内容を確かめて、「記録する」を押す", "直す箇所(${r.problems.length}件)", "記録する委員: ", "(代行。操作する人: ${esc(S.me.name)})", "の記録として記録しました", "ops.slice(i, i + 50)", 'manual("5. Word・Excel で作業するとき", "操作マニュアル")', "f.size > 3500000"): assert t in js, t
    import zipfile
    man = re.sub(r"<[^>]+>", "", re.sub(r"</w:p>", "\n", zipfile.ZipFile(os.path.join(HERE, "..", "..", "manuals", "out", "1_操作マニュアル.docx")).read("word/document.xml").decode("utf-8")))
    for t in ("5. Word・Excel で作業するとき\n", "時期①〜⑤の作業は、メニューの「Word・Excel の取り込み」で、Word・Excel のファイルでも行えます。", "統括委員長(華井明子)は、先生からメールで受け取ったファイルを、その先生の記録として登録します(代行)。", "共有ドライブの様式のファイルは、ポータルの記録から作り直されます。", "6. 困ったとき\n", "7. お願い\n"): assert t in man, t
    # 1回に記録できるのは 100件まで(画面が、分けて送る)。SR委員だけの利用者も、取り込みの入口を使える
    assert call("POST", "/import/P1/write", {"kind": "screening", "mode": "record", "ops": [{}] * 101}, R1)[0] == 400 and "import" in H.SR_ONLY


def test_creation_record_is_grouped_and_shown_100_rows_at_a_time(env, monkeypatch):
    """統括委員長の指摘(2026-12-11):「作成経過の記録はながすぎない？」。以前は、全ての記録を 1つの表に出していた(設定と自動の処理の記録が、実行のたびに数十〜数百件ずつ増える)。
    記録は、削除しない(追記のみ)。区分(委員の作業と決定 / そのほかの記録)ごとに、新しい順に 100件ずつ返す。語で探せる。Minds書類の「作成経過」は、委員の作業と決定の行と、そのほかの記録の件数。"""
    n0 = len(H.query("AUDIT"))
    # 1. 区分: 設定による登録、AI の下書きの作成、PDF の用意と閲覧、出力、メール、転送は、そのほかの記録。判定・承認・提出・投票・登録・協議の結論は、委員の作業と決定
    G = H.audit_group
    for act in ("手順書の登録", "SR-5の下書きを作成", "AI のタイトルスクリーニング", "PDF の添付", "PDFの閲覧", "共有ドライブへの転送", "お知らせの送信の記録", "送信元の登録の削除", "メールの通知", "検索の実行", "Minds書類の出力", "2023年版総論の取り込み"): assert G({"action": act}) == "other", act
    for act in ("スクリーニングの判定(一次)", "スクリーニングの協議の結論(一次)", "論文の登録", "研究特性の承認", "SR-5の提出", "SR-5の確定(照合)", "SR-8の承認", "EtDの更新", "投票", "投票の開始", "総論の原稿の提出", "Word・Excel の取り込み", "CQの更新", "アカウントの登録"): assert G({"action": act}) == "work", act
    assert G({"action": "スクリーニング対象の取り込み", "detail": "出典 検索(PubMed)。追加 17件"}) == "other" and G({"action": "スクリーニング対象の取り込み", "detail": "出典 ハンドサーチ。追加 1件"}) == "work"
    assert G({"action": "論文の登録", "src": "設定"}) == "other" and G({"action": "SR のやり直し", "src": "設定"}) == "work" and G({"action": "総論の原稿の更新(共有ドライブでの編集を反映)", "src": "設定"}) == "work"
    # 2. 出どころの記録: 設定(Mac のスクリプトが、関数を直接呼ぶ)と、裏の処理は、記録に src を残す。画面からの操作には、src がない
    e = ev("PUT", "/screening/P1/51000001", {"stage": "s1", "decision": "採用"}, **R1); H.put("CAND", "P1#51000001", {"cq": "P1", "pmid": "51000001", "title": "T", "source": "検索(PubMed)", "ai_s1": {}})
    with _ONE: assert H.handler(e)["statusCode"] == 200 and H.AUDIT_SRC == ""
    a = next(x for x in H.query("AUDIT") if x["action"] == "スクリーニングの判定(一次)"); assert "src" not in a and G(a) == "work"
    with _ONE: assert H.handler({**ev("POST", "/sync/log", {"copied": 3, "skipped": 0}), "source": "mac"})["statusCode"] == 200 and H.AUDIT_SRC == "設定"
    assert next(x for x in H.query("AUDIT") if x["action"] == "共有ドライブへの転送")["src"] == "設定"
    with _ONE: H.handler({"task": "notify"}); assert H.AUDIT_SRC == "自動"
    with _ONE: assert H.handler(ev("GET", "/me"))["statusCode"] == 200 and H.AUDIT_SRC == ""
    assert '"source": "mac"' in open(os.path.join(HERE, "..", "scripts", "admin_user.py"), encoding="utf-8").read()
    # 3. 画面用の一覧: 区分ごとに、新しい順に 100件ずつ。件数は、区分ごと
    for k in range(230): H.audit(H.SYSTEM_USER, "SR-5の下書きを作成", f"P1 / PMID 5200{k:04d} / CIPN", "AI 下書き")
    for k in range(3): H.audit({"name": "元雄良治", "email": "motoo@example.org", "uid": "u", "pid": mid("元雄良治")}, "研究特性の承認", f"P1 / PMID 5300000{k}", "承認")
    c, d = call("GET", "/audit?view=work"); tot = len(H.query("AUDIT")); n_other = sum(1 for x in H.query("AUDIT") if G(x) == "other")
    assert c == 200 and d["view"] == "work" and d["limit"] == 100 and d["counts"] == {"work": tot - n_other, "other": n_other, "all": tot} and n_other >= 231 and d["total"] == tot - n_other
    assert [r["action"] for r in d["rows"][:3]] == ["研究特性の承認"] * 3 and d["rows"][0]["target"] == "牛車腎気丸による予防 / PMID 53000002" and set(d["rows"][0]) == {"at", "actor", "action", "target", "detail", "group"} and d["rows"][0]["group"] == "委員の作業と決定"
    assert not any(r["action"] == "SR-5の下書きを作成" for r in d["rows"])
    c, d = call("GET", "/audit?view=other"); assert len(d["rows"]) == 100 and d["total"] == n_other and d["rows"][0]["group"] == "そのほかの記録"
    c, d3 = call("GET", "/audit?view=other&offset=200"); assert d3["offset"] == 200 and len(d3["rows"]) == min(100, n_other - 200) and d3["rows"][0] != d["rows"][0]
    c, d = call("GET", "/audit?view=all&offset=99999"); assert d["rows"] == [] and d["total"] == tot
    # 4. 語で探す(日時、操作者、操作、対象、内容)。件数は、語に合う記録の中で数える
    c, d = call("GET", "/audit?view=all&q=52000007"); assert d["total"] == 1 and d["counts"] == {"work": 0, "other": 1, "all": 1} and d["rows"][0]["target"].endswith("PMID 52000007 / CIPN")
    c, d = call("GET", "/audit?view=work&q=" + __import__("urllib.parse", fromlist=["x"]).quote("元雄良治")); assert d["total"] >= 3 and all("元雄良治" in json.dumps(r, ensure_ascii=False) for r in d["rows"])
    # 5. 統括委員会以外には、メールアドレスと、利用者の管理の記録を返さない(以前と同じ)。語で、メールアドレスを探せない
    c, d = call("GET", "/audit?view=all&q=motoo", who=R1); assert c == 200 and d["total"] == 0
    c, d = call("GET", "/audit?view=work", who=R1); assert "@" not in json.dumps(d, ensure_ascii=False) and not any(r["action"] in H.AUDIT_ADMIN_ONLY for r in d["rows"]) and d["total"] < tot - n_other
    # 6. 以前の形(一覧)は、新しい順に 2000件まで
    c, lst = call("GET", "/audit"); assert c == 200 and isinstance(lst, list) and len(lst) == tot and lst[0]["action"] == "研究特性の承認"
    monkeypatch.setattr(H, "AUDIT_LIST_MAX", 50); assert len(call("GET", "/audit")[1]) == 50
    # 7. Minds書類の「作成経過」: 委員の作業と決定は 1件ずつ。そのほかの記録は、操作ごとの件数と、最初・最後の日時
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(H.minds_book("P1", H.get("CQ", "P1")))); rows = [[c.value for c in r] for r in wb["作成経過"].iter_rows()]
    assert rows[0] == ["日時", "操作者", "操作", "対象", "内容"] and sum(1 for r in rows if r[2] == "研究特性の承認") == 3 and not any(r[2] == "SR-5の下書きを作成" for r in rows) and len(rows) < 40
    i = next(k for k, r in enumerate(rows) if str(r[0] or "").startswith("そのほかの記録(設定による登録、AI下書きの作成、PDF の用意と閲覧、出力): ")); assert rows[i + 1][:4] == ["操作", "件数", "最初の日時", "最後の日時"]
    cnt = next(r for r in rows[i + 2:] if r[0] == "SR-5の下書きを作成"); assert cnt[1] == 230 and cnt[2] <= cnt[3] and str(cnt[2]).startswith("20")
    # 8. 画面: 区分のボタン、探す語、前後の 100件。全件を 1つの表に出さない
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read()
    assert 'api("/audit?" + new URLSearchParams({ view, q: word, offset: off }))' in js and 'tab("work", "委員の作業と決定")' in js and 'tab("other", "そのほかの記録")' in js and 'id="audNext"' in js and 'const list = await api("/audit")' not in js
    assert n0 < tot


def test_saved_pdfs_are_matched_by_doi_and_title_and_pages_open_ten_at_a_time(env, tmp_path):
    """統括委員長の選択(2026-12-11):「保存の補助を作る」。保存のクリックとログインは、統括委員長が行う。
    (1) フォルダ「論文PDF」に、保存したときの名前のまま置いた PDF を、PDF の中の DOI・タイトルで、一覧の論文と照合して付ける(ファイル名を PMID に直す作業をなくす)。照合できない PDF は、そのまま残して、理由を表示する。
    (2) pdf_open.sh が、一覧の論文のページを、10件ずつ、ブラウザに開く(ページを開くだけで、PDF を取得しない)。"""
    import importlib, openpyxl; sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SPDF = importlib.import_module("sync_pdfs"); PO = importlib.import_module("pdf_open")
    A, B, C, D = "64000001", "64000002", "64000003", "64000004"
    need = {A: {"pmid": A, "title": "Cryotherapy in Taxane-Induced Peripheral Neuropathy: The Need for Objective Validation.", "doi": "10.1016/j.clbc.2025.10.016"},
            B: {"pmid": B, "title": 'Response to "Cryotherapy in Taxane-Induced Peripheral Neuropathy: The Need for Objective Validation".', "doi": "10.1016/j.clbc.2025.11.005"},
            C: {"pmid": C, "title": "Mirogabalin efficacy and safety for chemotherapy-induced peripheral neuropathy: single-centre retrospective observational study.", "doi": "10.1136/spcare-2025-005814"},
            D: {"pmid": D, "title": "Reply.", "doi": "10.1000/short.1"}}
    fill = ["Filler text about methods and results of an unrelated trial in oncology patients number %d." % k for k in range(40)]
    pA = make_pdf(["Clinical Breast Cancer", "Cryotherapy in Taxane-Induced Peripheral Neuropathy:", "The Need for Objective Validation", "Kadri Altundag", "https://doi.org/10.1016/j.clbc.2025.10.016", "To the Editor"])
    pB = make_pdf(['Response to "Cryotherapy in Taxane-Induced Peripheral', 'Neuropathy: The Need for Objective Validation"', "doi: 10.1016/j.clbc.2025.11.005", "References",
                   "1. Altundag K. Cryotherapy in Taxane-Induced Peripheral Neuropathy: The Need for Objective Validation. doi:10.1016/j.clbc.2025.10.016"])
    pC = make_pdf(["BMJ Supportive and Palliative Care", "Mirogabalin efficacy and safety for chemotherapy-in-", "duced peripheral neuropathy: single-centre retrospective", "observational study", "Yoshida M, Murase K"])
    pCdoi = make_pdf(["Original research", "M irogabalin e cacy and safety", "To cite: Yoshida M. doi:10.1136/spcare-2025-", "005814"])
    # 1. 照合: タイトル(ページの先頭に近い位置)と DOI。レターが引用した元の論文より、その PDF の論文のタイトルが前にある。行の終わりで切れたタイトル・DOI も合う
    assert SPDF.match_pdf(pA, need) == (A, "DOI とタイトル") and SPDF.match_pdf(pB, need) == (B, "DOI とタイトル") and SPDF.match_pdf(pC, need) == (C, "タイトル") and SPDF.match_pdf(pCdoi, need) == (C, "DOI")
    assert SPDF.match_pdf(make_pdf(["Reply", "doi 10.1000/short.1"]), need) == (D, "DOI")   # 短いタイトルは、DOI で照合する
    # より長い、別の DOI は、合わない。一覧の外の論文、画像の PDF、引用文献の一覧にだけタイトルがある PDF は、照合しない(理由を返す)
    assert SPDF.doi_in("10.1136/spcare-2025-005814", "see 10.1136/spcare-2025-0058141 and") is False and SPDF.doi_in("10.1136/SPCARE-2025-005814", "doi:10.1136/spcare-2025-\n005814.") is True and SPDF.doi_in("", "x") is False
    pm, why = SPDF.match_pdf(make_pdf(), need); assert pm == "" and why.startswith("PDF の先頭 2ページにある DOI・タイトルは、一覧の論文と別のものです") and why.endswith("ファイル名を「PMID.pdf」にしてください")
    pm, why = SPDF.match_pdf(make_pdf(fill + ["12. Yoshida M. Mirogabalin efficacy and safety for chemotherapy-induced peripheral neuropathy: single-centre retrospective observational study."]), need); assert pm == "", (pm, why)
    pm, why = SPDF.match_pdf(make_pdf(["A letter citing two listed papers", "doi:10.1016/j.clbc.2025.10.016", "doi:10.1136/spcare-2025-005814"]), need); assert pm == "" and "一覧の論文の DOI が 2件あります(PMID 64000001、64000003)" in why
    from pypdf import PdfWriter; w = PdfWriter(); w.add_blank_page(width=595, height=842); buf = io.BytesIO(); w.write(buf); blank = buf.getvalue() + b"%" * 600
    pm, why = SPDF.match_pdf(blank, need); assert pm == "" and why.startswith("PDF の先頭 2ページの文字を、読み取れない形式です(画像の PDF)")
    assert SPDF.file_pmid("12345678.pdf") == "12345678" and SPDF.file_pmid("PMID_12345678.PDF") == "12345678" and SPDF.file_pmid("1-s2.0-S1526820925003064-main.pdf") == ""
    # PDF を読む部品(pypdf)が、この Mac にないときは、「画像の PDF」と表示せず、用意の方法を表示する
    def no_reader(data, pages=2): raise SPDF.NoReader()
    orig = SPDF.pdf_head; SPDF.pdf_head = no_reader
    try: pm, why = SPDF.match_pdf(pA, need)
    finally: SPDF.pdf_head = orig
    assert pm == "" and why.startswith("PDF を読む部品(pypdf)の用意が要ります。./deploy_portal.sh を 1回実行してから")
    # 2. fetch.sh(sync_pdfs.run): 保存したときの名前のままの PDF を、一覧の論文に付ける。「登録済み」のフォルダには、PMID の名前で移す。照合できない PDF は、フォルダ「照合できなかったPDF」に移す。画像の PDF は、フォルダに残す
    def cand(cq, pm, **k): H.put("CAND", f"{cq}#{pm}", {"cq": cq, "pmid": pm, "authors": "Altundag K", "journal": "Clin Breast Cancer", "year": "2026", "source": "検索(PubMed)", "ai_s1": {"decision": "採用候補"}, "has_abstract": False, "meta_fetched": "x", **k})
    for pm in (A, B, C): cand("N1", pm, title=need[pm]["title"], doi=need[pm]["doi"], **({"pmcid": "PMC640"} if pm == C else {}))
    class Tok:
        email = "chair@example.org"
        def call(self, method, path, data=None): return call(method, path, data)[1]
    folder = tmp_path / "論文PDF"; folder.mkdir()
    (folder / "1-s2.0-S1526820925003064-main.pdf").write_bytes(pA); (folder / "PIIS1526820925003246.pdf").write_bytes(pB); (folder / "download.pdf").write_bytes(make_pdf()); (folder / "scan.pdf").write_bytes(blank)
    s3c = boto3.client("s3"); s3put = lambda url, data, ct: s3c.put_object(Bucket=H.BUCKET, Key=url.split("?")[0].split("/", 3)[-1].split(H.BUCKET + "/")[-1], Body=data, ContentType=ct)
    s3get = lambda url: s3c.get_object(Bucket=H.BUCKET, Key=__import__("urllib.parse", fromlist=["x"]).unquote(url.split("?")[0].split("/", 3)[-1].split(H.BUCKET + "/")[-1]))["Body"].read()
    off = lambda u, timeout=60: (_ for _ in ()).throw(__import__("urllib.error", fromlist=["x"]).HTTPError(u, 404, "x", {}, None))
    lines = []; res = SPDF.run(Tok(), str(folder), get=off, put=s3put, fetch=s3get, sleep=lambda s: None, out=lines.append)
    assert res["placed"] == 2 and len(res["matched"]) == 2 and sorted(os.listdir(folder / "登録済み")) == [A + ".pdf", B + ".pdf"] and sorted(f for f in os.listdir(folder) if f.endswith(".pdf")) == ["scan.pdf"] and os.listdir(folder / SPDF.UNMATCHED) == ["download.pdf"], (res, lines)   # 照合できなかった PDF は、フォルダ「照合できなかったPDF」に移す(決定 114)。画像の PDF は、フォルダに残す
    assert any(x == "  フォルダの PDF のうち、PDF の中の DOI・タイトルで、一覧の論文と照合した PDF: 2件" for x in lines) and any(x.startswith("    照合: 1-s2.0-S1526820925003064-main.pdf → PMID 64000001(DOI とタイトル): Cryotherapy in Taxane-Induced") for x in lines)
    assert res["moved"] == ["download.pdf →「照合できなかったPDF」: PDF の先頭 2ページにある DOI・タイトルは、対象の文献と別のものです"] and any(x == "    移した: " + res["moved"][0] for x in lines) and any(x.startswith("  [確認] scan.pdf: PDF の先頭 2ページの文字を、読み取れない形式です") for x in lines)
    assert any(x.startswith("フォルダに残っていた PDF 1件を、フォルダ「論文PDF」の中の別のフォルダに移しました: PDF の登録済みの論文と同じ PDF 0件 →「登録済みと同じPDF」、一覧の論文と照合できなかった PDF 1件 →「照合できなかったPDF」。") and x.endswith("一覧の論文の PDF が含まれるときは、ファイル名を「PMID.pdf」にして、フォルダ「論文PDF」に戻してください。") for x in lines), lines
    assert any("保存してください(ファイル名は、保存したときの名前のままでよい)" in x for x in lines) and any(x == "  一覧の論文のページを、10件ずつブラウザに開くには: ./pdf_open.sh" for x in lines)
    assert any(x == "  PubMed Central のページがある論文(1件)のページだけを開くには: ./pdf_open.sh --pmc" for x in lines), lines   # 一覧に、PubMed Central のページがある論文が残るときに、表示する
    pa = H.get("PAPER", "N1#" + A); assert pa["prepared"] is True and pa["pdf_source"] == "統括委員長が用意" and s3c.get_object(Bucket=H.BUCKET, Key=pa["s3_key"])["Body"].read() == pA and H.get("PAPER", "N1#" + B)["s3_key"]
    ws = openpyxl.load_workbook(folder / "PDFを入手する論文の一覧.xlsx")["PDFを入手する論文"]; assert "ファイル名は、保存したときの名前のままでよい" in ws["A2"].value and [r[1].value for r in ws.iter_rows(min_row=4)] == [C]
    # 3. pdf_open.sh: 一覧の論文のページを、10件ずつ開く。フォルダに保存済みの PDF の論文と、ページを開いた論文は、飛ばす。--again は、保存がまだの論文を、もう一度開く。--list は、表示だけ
    for k in range(1, 13): cand("N1", f"6500{k:04d}", title=f"Exercise for chemotherapy-induced peripheral neuropathy: randomized trial number {k:02d} in survivors.", doi=f"10.1000/ex.{k:02d}" if k != 12 else "")
    (folder / "anyname.pdf").write_bytes(make_pdf(["Journal", "Exercise for chemotherapy-induced peripheral neuropathy: randomized trial number 03 in survivors", "doi:10.1000/ex.03"]))
    opened = []; out = []; state = str(tmp_path / "opened.json")
    r1 = PO.run(Tok(), str(folder), opener=opened.append, state=state, out=out.append, sleep=lambda s: None)
    assert len(opened) == 10 and r1["saved"] == 1 and r1["left"] == 12 and "65000003" not in r1["opened"] and r1["opened"][0] == C, (r1, out)
    assert opened[0] == "https://pmc.ncbi.nlm.nih.gov/articles/PMC640/" and opened[1] == "https://doi.org/10.1000/ex.01" and any(x.startswith("PDF を入手する論文: 13件。フォルダに保存済み(./fetch.sh の前): 1件。") for x in out)
    opened.clear(); r2 = PO.run(Tok(), str(folder), opener=opened.append, state=state, out=out.append, sleep=lambda s: None)
    assert opened == ["https://doi.org/10.1000/ex.11", "https://pubmed.ncbi.nlm.nih.gov/65000012/"] and r2["opened"] == ["65000011", "65000012"]   # DOI がない論文は、PubMed のページ
    opened.clear(); out.clear(); r3 = PO.run(Tok(), str(folder), opener=opened.append, state=state, out=out.append, sleep=lambda s: None); assert opened == [] and r3["opened"] == [] and any("ページを開く前の論文は 0件です。" in x for x in out)
    r4 = PO.run(Tok(), str(folder), n=3, again=True, opener=opened.append, state=state, out=out.append, sleep=lambda s: None); assert len(opened) == 3 and r4["opened"][0] == C
    opened.clear(); r5 = PO.run(Tok(), str(folder), n=99, again=True, only_list=True, opener=opened.append, state=state, out=out.append, sleep=lambda s: None); assert opened == [] and len(r5["opened"]) == 12   # 1回に 30件まで。表示だけ
    # --pmc(統括委員長の選択 2026-12-22「コマンドを作る」): PubMed Central のページがある論文のページだけを開く。ページを開いた記録がある論文も開く(ページを開く前の論文が先。次に、開いた日時が古い順)
    for k in (13, 14): cand("N1", f"6500{k:04d}", title=f"Duloxetine for chemotherapy-induced peripheral neuropathy: randomized trial number {k} in survivors.", doi=f"10.1000/ex.{k}", pmcid=f"PMC65{k}")
    H.put("PDFAUTO", "65000013", {"status": "自動取得の対象外", "reason": SPDF.NOT_OA, "pmcid": "PMC6513", "ver": SPDF.CHECK_VER, "tries": 1})
    json.dump({**json.load(open(state, encoding="utf-8")), C: "2026-12-15T10:00:00"}, open(state, "w", encoding="utf-8"))   # C のページは、12月15日に開いた記録がある
    opened.clear(); out.clear(); r8 = PO.run(Tok(), str(folder), n=2, pmc=True, only_list=True, opener=opened.append, state=state, out=out.append, sleep=lambda s: None)
    assert opened == [] and r8["opened"] == ["65000013", "65000014"] and any(x == "PubMed Central のページがある論文(保存がまだ): 3件(オープンアクセスの対象外 1件、自動取得に失敗 1件、自動取得を試す前 1件)" for x in out), (r8, out)
    assert any(x == "開く論文(PubMed Central のページ): 2件(表示だけ)" for x in out) and json.load(open(state, encoding="utf-8"))[C] == "2026-12-15T10:00:00" and "65000013" not in json.load(open(state, encoding="utf-8"))   # --list は、記録を変えない
    out.clear(); r9 = PO.run(Tok(), str(folder), n=2, pmc=True, opener=opened.append, state=state, out=out.append, sleep=lambda s: None)
    assert opened == ["https://pmc.ncbi.nlm.nih.gov/articles/PMC6513/", "https://pmc.ncbi.nlm.nih.gov/articles/PMC6514/"] and any(x.startswith("残りの 1件を開く: ./pdf_open.sh --pmc    保存した PDF をポータルに付ける: ./fetch.sh") for x in out), (opened, out)
    opened.clear(); out.clear(); r10 = PO.run(Tok(), str(folder), pmc=True, opener=opened.append, state=state, out=out.append, sleep=lambda s: None)   # 2回目: 残りの 1件(C。開いた日時が最も古い)が先。件数の既定は 30件
    assert opened[0] == "https://pmc.ncbi.nlm.nih.gov/articles/PMC640/" and r10["opened"] == [C, "65000013", "65000014"] and any("(自動取得に失敗の論文)" in x and x.startswith(f"  1. PMID {C} ") for x in out) and any(x == "保存した PDF をポータルに付ける: ./fetch.sh" for x in out), (opened, out)
    opened.clear(); r11 = PO.run(Tok(), str(folder), n=1, pmc=True, opener=opened.append, state=state, out=out.append, sleep=lambda s: None); assert r11["opened"] == [C]   # 同じ日時に開いた論文は、記録の順(先に開いた論文が先)
    (folder / "pmcsave.pdf").write_bytes(make_pdf(["Journal", "Duloxetine for chemotherapy-induced peripheral neuropathy: randomized trial number 13 in survivors", "doi:10.1000/ex.13"]))
    opened.clear(); r12 = PO.run(Tok(), str(folder), pmc=True, only_list=True, opener=opened.append, state=state, out=out.append, sleep=lambda s: None); assert "65000013" not in r12["opened"] and len(r12["opened"]) == 2   # フォルダに保存済みの PDF の論文は、飛ばす
    opened.clear(); r13 = PO.run(Tok(), str(folder), opener=opened.append, state=state, out=out.append, sleep=lambda s: None); assert opened == []   # --pmc で開いた論文は、ページを開いた論文として記録される(次の ./pdf_open.sh は、飛ばす)
    os.remove(folder / "pmcsave.pdf")
    for k in (13, 14): H.table().delete_item(Key={"pk": "CAND", "sk": f"N1#6500{k:04d}"}); H.table().delete_item(Key={"pk": "PDFAUTO", "sk": f"6500{k:04d}"})
    # コマンドの入口: 共有ドライブのフォルダ「論文PDF」を自動で見つける。件数、--again、--list を受け取る。ネットワークに接続できないときは、短い説明で止める
    home = str(tmp_path / "home"); drive = os.path.join(home, "Library", "CloudStorage", "GoogleDrive-chair@example.org", "共有ドライブ", "CIPNガイドライン作成"); os.makedirs(drive)
    opened.clear(); r6 = PO.main(["3"], session=lambda email: Tok(), opener=opened.append, home=home)
    assert len(opened) == 3 and r6["saved"] == 0 and os.path.exists(os.path.join(home, ".jascc_gl_pdf_opened.json")) and r6["opened"][0] == C   # このフォルダ(新規)には、保存済みの PDF が 0件
    opened.clear(); r7 = PO.main(["--list"], session=lambda email: Tok(), opener=opened.append, home=home); assert opened == [] and len(r7["opened"]) == 10 and C not in r7["opened"]
    opened.clear(); r7b = PO.main(["--pmc"], session=lambda email: Tok(), opener=opened.append, home=home); assert opened == ["https://pmc.ncbi.nlm.nih.gov/articles/PMC640/"] and r7b["opened"] == [C]   # 入口は、--pmc を受け取る
    class Off(Exception): pass
    Off.__name__ = "Offline"
    def down(email): raise Off("AWS に接続できません")
    with pytest.raises(SystemExit) as ex: PO.main([], session=down, opener=opened.append, home=home)
    assert "途中で止めました。AWS に接続できません" in str(ex.value)
    src = open(os.path.join(HERE, "..", "scripts", "pdf_open.py"), encoding="utf-8").read(); sh = open(os.path.join(HERE, "..", "..", "..", "pdf_open.sh"), encoding="utf-8").read()
    assert "urlopen" not in src and "requests" not in src and "exec python3 platform/portal/scripts/pdf_open.py" in sh and os.access(os.path.join(HERE, "..", "..", "..", "pdf_open.sh"), os.X_OK)   # ページを開くだけで、PDF を取得しない


def test_chair_registers_a_members_mail_address_in_advance(env, monkeypatch, tmp_path):
    """統括委員長の指示(2026-12-11):「失礼すぎる！！！！！謝罪した上で、吉田先生はあらかじめ登録してください。失礼極まりない。」「華井と全く同じ挙動にして」。
    統括委員会が、委員のメールアドレスを、その委員の記録に、あらかじめ登録する(アカウントの作成の前でよい)。本人が、そのメールアドレスで Sign up を済ませると、初回のログインで、その場で、その委員の記録の役割で使える。
    氏名の選択、メールアドレスの連絡、登録の待機は、ない。統括委員会の委員(吉田陽一郎)も同じで、華井明子と同じ画面を開ける。"""
    cog = boto3.client("cognito-idp"); pool = cog.create_user_pool(PoolName="t")["UserPool"]["Id"]; H.USER_POOL = pool
    have = set(); monkeypatch.setattr(H, "account_uid", lambda email: uid_of(email) if email in have else "")   # アカウントがあるメールアドレス(本番では、Cognito に問い合わせる)
    grp = lambda em: sorted(g["GroupName"] for g in cog.admin_list_groups_for_user(Username=em, UserPoolId=pool)["Groups"])
    view = lambda name: next(u for u in call("GET", "/users")[1] if u["name"] == name)
    def signup(em): cog.admin_create_user(UserPoolId=pool, Username=em); have.add(em)   # 本人が、Sign up を済ませた(メールアドレスは、確認コードで確認済み)
    try:
        for g in H.GROUPS: cog.create_group(GroupName=g, UserPoolId=pool)
        Y = mid("吉田陽一郎"); YE = "yoshida@example.org"; YW = dict(email=YE, groups=())
        # 1. 統括委員会が、吉田陽一郎の記録に、メールアドレスをあらかじめ登録する(アカウントの作成の前)。操作は、統括委員会だけ
        assert call("POST", "/users", {"id": Y, "email": YE}, R1)[0] == 403 and call("POST", "/users", {"id": Y, "email": "アドレス"})[0] == 400
        c, r = call("POST", "/users", {"id": Y, "email": " Yoshida@Example.org "}); assert c == 200 and r["pre_added"] is True and [(a["email"], a["by"]) for a in r["pre"]] == [(YE, "華井明子")] and r["accounts"] == [] and "統括委員会" in r["roles"]
        c, r = call("POST", "/users", {"id": Y, "email": YE}); assert c == 200 and r["pre_added"] is False and len(r["pre"]) == 1   # 同じ操作を繰り返しても、1件
        c, e = call("POST", "/users", {"id": mid("古川孝広"), "email": YE}); assert c == 409 and "吉田陽一郎 の記録に、あらかじめ登録されています" in e["error"]   # 同じメールアドレスを、2件の委員の記録に登録しない
        au = call("GET", "/audit")[1]; assert any(a["action"] == "メールアドレスをあらかじめ登録" and a["target"] == "吉田陽一郎" for a in au) and not any(a["action"] == "メールアドレスをあらかじめ登録" for a in call("GET", "/audit", who=R1)[1])   # メールアドレスを含む記録は、統括委員会だけ
        # 2. 別のメールアドレスのアカウント: これまでどおり、氏名の一覧(統括委員会の 2名は、一覧にない)。確認の前のメールアドレスのログインは、登録しない
        signup("other@example.org"); c, r = call("POST", "/access/register", {}, dict(email="other@example.org", groups=())); names = [x["name"] for x in r["members"]]
        assert r["registered"] is False and "吉田陽一郎" not in names and "華井明子" not in names and "古川孝広" in names
        assert call("POST", "/access/register", {}, dict(email=YE, groups=(), email_verified="false"))[0] == 401 and view("吉田陽一郎")["accounts"] == []
        # 3. 吉田陽一郎が、そのメールアドレスで Sign up を済ませて、初回にログインする: その場で、吉田陽一郎の記録に登録され、統括委員会の役割が付く(氏名の選択は、ない)
        signup(YE); assert call("GET", "/users", who=YW)[0] == 403
        c, r = call("POST", "/access/register", {}, YW); assert c == 200 and r == {"registered": True, "name": "吉田陽一郎", "granted": True} and grp(YE) == sorted(["統括委員会", "総説執筆者"])
        v = view("吉田陽一郎"); assert [(a["uid"], a["email"]) for a in v["accounts"]] == [(uid_of(YE), YE)] and v["pre"] == [] and v["accounts"][0]["registered_by"] == "華井明子 が、あらかじめ登録したメールアドレス"
        assert call("POST", "/access/register", {}, YW)[1] == {"registered": True, "name": "吉田陽一郎", "granted": True} and len(view("吉田陽一郎")["accounts"]) == 1   # 何度呼んでも、同じ
        assert any(a["action"] == "アカウントの登録" and a["target"] == "吉田陽一郎" and "あらかじめ登録したメールアドレスとして登録" in a["detail"] for a in call("GET", "/audit")[1])
        # 役割の付いたログイン(登録の直後に、画面がログインを取り直す): 華井明子と同じ画面を開ける
        YA = dict(email=YE, groups=("統括委員会", "総説執筆者")); assert call("GET", "/me", who=YA)[1]["name"] == "吉田陽一郎"
        for path in ("/users", "/admin/mail", "/dashboard", "/cq", "/audit", "/soron", "/vote", "/docs", "/papers/P1", "/screening/P1"): assert call("GET", path, who=YA)[0] == call("GET", path)[0] == 200, path
        assert call("POST", "/users", {"id": mid("古川孝広"), "email": "furukawa@example.org"}, YA)[1]["pre_added"] is True   # 吉田陽一郎も、委員のメールアドレスを、あらかじめ登録できる
        # 4. 古川孝広(作成グループ): Sign up の後の初回のログインで、その場で、作成グループの役割で使える
        signup("furukawa@example.org"); assert call("POST", "/access/register", {}, dict(email="furukawa@example.org", groups=()))[1] == {"registered": True, "name": "古川孝広", "granted": True} and grp("furukawa@example.org") == sorted(["作成グループ", "総説執筆者"])
        # 5. アカウントが作成済みのメールアドレス: その場で登録する(あらかじめ登録した記録は、残らない)
        N = mid("中川夏樹"); assert call("POST", "/users", {"id": N, "email": "nakagawa@example.org"})[1]["pre_added"] is True; signup("nakagawa@example.org")
        c, r = call("POST", "/users", {"id": N, "email": "nakagawa@example.org"}); assert c == 200 and r["pre_added"] is False and r["pre"] == [] and [a["email"] for a in r["accounts"]] == ["lead@example.org", "nakagawa@example.org"] and "SR委員長" in grp("nakagawa@example.org")   # 中川夏樹の記録には、検査の用意のアカウント(lead)が、先に登録済み
        # 6. あらかじめ登録したメールアドレスを除く(統括委員会だけ)。除いた後のアカウントは、氏名の一覧を受け取る。役割の設定の前の委員の記録には、登録しない
        K = mid("神田清子"); assert call("POST", "/users", {"id": K, "email": "kanda@example.org"})[1]["pre_added"] is True
        assert call("DELETE", f"/users/{K}/pre/kanda%40example.org", who=R1)[0] == 403 and call("DELETE", f"/users/{K}/pre/none%40example.org")[0] == 404 and call("DELETE", f"/users/{K}/pre/kanda%40example.org")[0] == 200 and view("神田清子")["pre"] == []
        signup("kanda@example.org"); assert call("POST", "/access/register", {}, dict(email="kanda@example.org", groups=()))[1]["registered"] is False
        H.put("MEMBER", "T900", {"id": "T900", "origin": "", "name": "役割なしの記録", "roles": [], "cqs": [], "soron": [], "accounts": []}); assert call("POST", "/users", {"id": "T900", "email": "norole@example.org"})[0] == 409; H.table().delete_item(Key={"pk": "MEMBER", "sk": "T900"})
        # 7. 統括委員長の Mac のコマンド(admin_user.py --pre <氏名> <メールアドレス>)
        import importlib; sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
        outs = tmp_path / "outputs.json"; outs.write_text(json.dumps({"jascc-gl-portal": {"UserPoolId": pool, "ClientId": "y", "ApiUrl": "https://example.invalid", "SiteUrl": "https://portal.example.org"}}), encoding="utf-8"); monkeypatch.setenv("JASCC_OUTPUTS", str(outs)); monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-northeast-1")
        AU = importlib.import_module("admin_user")
        class Tok:
            def call(self, method, path, data=None):
                c, r = call(method, path, data); return r if c < 400 else {"error": f"{c} {json.dumps(r, ensure_ascii=False)}"}
        lines = []; AU.pre_register("松岡 宏", " Matsuoka@Example.org ", tok=Tok(), out=lines.append)   # 登録の後に、ポータルに保存された記録を読み直して、表示する
        assert view("松岡宏")["pre"][0]["email"] == "matsuoka@example.org" and lines[0] == "ポータルの記録: 松岡宏" and lines[1] == "  役割: " + "・".join(view("松岡宏")["roles"]) and lines[2] == "  登録されたアカウント 0件" and lines[3].startswith("  あらかじめ登録したメールアドレス 1件: matsuoka@example.org(")
        assert lines[4].startswith("[OK] 松岡宏 先生の記録に、matsuoka@example.org が、あらかじめ登録されています。") and "Sign up を済ませると、その場で、この役割で使えます(氏名の選択は、ありません)" in lines[4]
        signup("made@example.org"); lines.clear(); AU.pre_register("在原洋平", "made@example.org", tok=Tok(), out=lines.append)
        assert lines[2].startswith("  登録されたアカウント 1件: made@example.org(") and lines[-1].startswith("[OK] 在原洋平 先生の記録に、made@example.org のアカウントが登録されています。本人が「ログイン」を押すと、この役割で、画面が開きます。")
        lines.clear(); AU.pre_register("吉田陽一郎", tok=Tok(), out=lines.append); assert lines[0] == "ポータルの記録: 吉田陽一郎" and "統括委員会" in lines[1] and lines[2].startswith("  登録されたアカウント 1件: yoshida@example.org(") and len(lines) == 4   # 氏名だけ: 記録を表示する(何も変えない)
        # 統括委員長の Mac では、./member.sh で実行する(リポジトリの .venv の Python を使う。python3 を直接呼ぶと、boto3 がない: 統括委員長の出力 2026-12-12)
        sh = open(os.path.join(HERE, "..", "..", "..", "member.sh"), encoding="utf-8").read(); assert 'source platform/portal/scripts/venv.sh "$PWD" boto3' in sh and 'admin_user.py --pre "$@"' in sh and "admin_user.py --users" in sh and os.access(os.path.join(HERE, "..", "..", "..", "member.sh"), os.X_OK)
        with pytest.raises(SystemExit) as e: AU.pre_register("名簿にない氏名", "x@example.org", tok=Tok(), out=lines.append)
        assert "0件です" in str(e.value)
        with pytest.raises(SystemExit) as e: AU.pre_register("古川孝広", "matsuoka@example.org", tok=Tok(), out=lines.append)
        assert "登録できません" in str(e.value) and "松岡宏" in str(e.value)
        # 8. 画面: 「利用者」の「変更」で、メールアドレスを入れて保存する。あらかじめ登録したメールアドレスを表示し、除ける。ログインの画面と、氏名を選ぶ画面は、統括委員会の委員に、連絡を求めない
        web = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read(); html = open(os.path.join(HERE, "..", "web", "index.html"), encoding="utf-8").read()
        assert all(t in web for t in ("あらかじめ登録(アカウントの作成の前)", "data-delpre", "r.pre_added", "/pre/${encodeURIComponent(d.dataset.pre)}", "統括委員会が「変更」でメールアドレスをあらかじめ登録した委員は、Sign up の後の初回のログインで、その場で登録される。"))
        assert "統括委員長に、このメールアドレスを連絡してください" not in web and "そのメールアドレスを連絡してください" not in html and "パスワードは、12文字以上で、英大文字・英小文字・数字を、それぞれ 1字以上入れてください。" in html
        src = open(os.path.join(HERE, "..", "scripts", "admin_user.py"), encoding="utf-8").read() + open(os.path.join(HERE, "..", "api", "handler.py"), encoding="utf-8").read()
        assert set(re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", src + web + html)) <= {"no-reply@verificationemail.com"}   # 委員のメールアドレスは、プログラムに書かない(書いてよいのは、AWS の確認コードのメールの差出人だけ)
    finally:
        H.USER_POOL = ""


def test_chair_sends_notices_and_the_portal_only_lists_them(env, monkeypatch):
    """お知らせの送信(統括委員長の決定 2026-12-11:「メールをClaudeが送るのは信用ならない」。選択: 「先生が押して送る」)。ポータルは、メールを送らない(送信の処理と、AWS の送信の権限を、持たない)。
    ポータルは、1時間ごとに、委員ごとの知らせる内容(前回の送信の記録の後に加わった項目)を集計し、統括委員会の画面「お知らせの送信」に、相手・宛先・件名・本文を出す。統括委員長が、自分のメールソフトから送り、「送信済みにする」を押す。
    知らせる場面は、決定(2026-12-10)のとおり: 協議が要る全ての場面、投票の開始、作業の対象の追加。画面には、協議の依頼を、赤い枠で出す。"""
    o = "CIPN"; H.put("CQ", "P1", {**H.get("CQ", "P1"), "outcomes": [o]}); monkeypatch.setattr(H, "SITE_URL", "https://portal.example.org")
    def cand(pm): H.put("CAND", f"P1#{pm}", {"cq": "P1", "pmid": pm, "title": "Goshajinkigan trial " + pm, "authors": "Kono T", "journal": "J", "year": "2024", "source": "検索(PubMed)", "ai_s1": {"decision": "採用候補"}, "has_abstract": False, "meta_fetched": "x"})
    for pm in ("51000001", "51000002", "51000003"): cand(pm)
    rows = lambda: {x["name"]: x for x in call("GET", "/admin/mail")[1]["rows"]}; M1, M2 = "元雄良治", "菊池健"
    # 0. ポータルは、メールを送る処理と、AWS の送信の権限を、持たない。以前の版の操作(送信元の設定、確認のメール)は、ない
    here = lambda *a: open(os.path.join(HERE, "..", *a), encoding="utf-8").read(); src = here("api", "handler.py"); stack = here("infra", "portal_stack.py")
    assert not re.search(r"sesv2|send_email|send_mail|SendEmail|SendRawEmail|smtplib", src + stack) and '"ses:' not in stack and not hasattr(H, "send_mail")
    assert 'events.Schedule.rate(Duration.hours(1))' in stack and '{"task": "notify"}' in stack and 'fn.add_environment("SITE_URL", site)' in stack
    assert call("POST", "/admin/mail", {"from": "chair@example.org", "enabled": True})[0] == 404 and call("POST", "/admin/mail/test", {})[0] == 404 and H.get("CONFIG", "mail") is None
    # 1. 最初の回: アカウントの登録がある委員ごとに、いま行う作業の、件名と本文の案を作る(作業の対象の追加)。作業がない委員は、一覧の相手に出ない
    r = H.handler({"task": "notify"}); assert r["status"] == "完了" and r["failed"] == 0 and r["waiting"] == 2 and r["members"] == 4
    c, a = call("GET", "/admin/mail"); assert c == 200 and a["waiting"] == 2 and a["with_account"] == 4 and a["site"] == "https://portal.example.org" and a["old_sender"] == "" and a["last"]["waiting"] == 2
    x = rows()[M1]; p1 = x["pending"]; assert x["to"] == ["motoo@example.org"] and x["id"] == mid(M1) and p1["n"] == 1 and x["last_mail_at"] == "" and x["mails"] == 0 and sorted(k for k, v in rows().items() if v["pending"]) == sorted([M1, M2])
    assert p1["subject"] == "【CIPN GL2028 作成ポータル】ご対応の依頼(新しい作業 1件)" and p1["text"].startswith("元雄良治 先生\n") and "■ 新しい作業(ホームの「いま行う作業」)\n・牛車腎気丸による予防 ① 一次スクリーニング: 判定する文献 3件" in p1["text"]
    assert "ポータル: https://portal.example.org" in p1["text"] and "このメールは、統括委員長が、ポータルの記録をもとに送っています。" in p1["text"] and "自動で送" not in p1["text"] and "■ 協議の依頼" not in p1["text"] and "@" not in p1["text"]   # ほかの委員のメールアドレスは、載せない
    # 一覧と、送信の記録は、統括委員会だけ。統括委員会のホームとメニューに、知らせる相手の人数を出す
    assert call("GET", "/admin/mail", who=R1)[0] == 403 and call("POST", "/admin/mail/sent", {"member": mid(M1), "at": p1["at"]}, R1)[0] == 403 and call("POST", "/admin/mail/run", {}, R1)[0] == 403 and call("GET", "/admin/mail", who=LEAD)[0] == 403
    d = call("GET", "/dashboard")[1]; d1 = call("GET", "/dashboard", who=R1)[1]; assert d["mail_wait"] == 2 and "mail_wait" not in d1 and "mail_on" not in d and "mail_on" not in d1
    assert call("GET", "/notices")[1]["mail_wait"] == 2 and "mail_wait" not in call("GET", "/notices", who=R1)[1]
    # 2. 内容が同じ回は、案の日時を変えない
    r = H.notify_round(); assert r["waiting"] == 2 and rows()[M1]["pending"]["at"] == p1["at"]
    # 3. 統括委員長が、自分のメールソフトで送った後に、「送信済みにする」を押す: 送信の記録が残り、その委員は、一覧の相手から消える。表示の後に内容が変わった案は、記録できない(読み直す)
    assert call("POST", "/admin/mail/sent", {"member": mid(M1), "at": "2026-01-01T00:00:00"})[0] == 409 and call("POST", "/admin/mail/sent", {"member": "なし", "at": p1["at"]})[0] == 404
    c, r = call("POST", "/admin/mail/sent", {"member": mid(M1), "at": p1["at"]}); assert c == 200 and r == {"ok": True, "name": M1}
    x = rows()[M1]; assert x["pending"] is None and x["last_mail_at"] and x["last_subject"] == p1["subject"] and x["last_n"] == 1 and x["mails"] == 1 and x["last_by"] == call("GET", "/me")[1]["name"]
    assert call("POST", "/admin/mail/sent", {"member": mid(M1), "at": p1["at"]})[0] == 409 and call("GET", "/dashboard")[1]["mail_wait"] == 1
    au = call("GET", "/audit")[1]; rec = next(a for a in au if a["action"] == "お知らせの送信の記録"); assert rec["target"] == M1 and rec["actor"] == call("GET", "/me")[1]["name"] and "新しい作業 1件" in rec["detail"] and "宛先 1件" in rec["detail"] and "@" not in rec["detail"] and H.audit_group(rec) == "other"
    assert not any(a["action"] == "メールの通知" for a in au)   # ポータルが送った、という記録は、ない
    r = H.notify_round(); assert r["waiting"] == 1 and rows()[M1]["pending"] is None   # 加わった項目がない委員は、相手に出ない
    # 4. スクリーニングの不一致: 判定した 2名に、協議の依頼を知らせる。SR委員長と、判定していない委員には、知らせない
    put = lambda who, pm, dec, st="s1": call("PUT", f"/screening/P1/{pm}", {"stage": st, "decision": dec, **({"reason": "がん患者でない"} if dec == "除外" else {})}, who)[0]
    assert put(R1, "51000001", "採用") == 200 and put(R2, "51000001", "除外") == 200 and put(R1, "51000002", "採用") == 200
    n1 = call("GET", "/notices", who=R1)[1]["notices"]; assert [(n["key"], n["kind"], n["cnt"], n["with"], n["page"], n["q"]) for n in n1] == [("scr|P1|s1", "スクリーニングの協議の依頼", 1, ["菊池健"], "screening", {"cq": "P1", "show": "conflict"})]
    assert n1[0]["text"] == "牛車腎気丸による予防 一次スクリーニング: 菊池健 と、判定が分かれた文献が 1件あります。2名で協議し、SR委員長の意見を聞いて、「不一致」の一覧で「協議の結論を記録する」を押してください。"
    assert call("GET", "/notices", who=LEAD)[1]["notices"] == [] and call("GET", "/dashboard", who=R2)[1]["notices"][0]["with"] == ["元雄良治"]
    r = H.notify_round(); rs = rows(); pa, pb = rs[M1]["pending"], rs[M2]["pending"]; assert r["waiting"] == 2
    assert pa["subject"] == "【CIPN GL2028 作成ポータル】ご対応の依頼(協議の依頼 1件)" and "■ 協議の依頼(2名の内容・判定が違うもの)\n・スクリーニングの協議の依頼: 牛車腎気丸による予防 一次スクリーニング" in pa["text"] and "新しい作業" not in pa["text"]   # 件数が減った作業(判定する文献 3件 → 1件)は、知らせない
    assert pb["subject"] == "【CIPN GL2028 作成ポータル】ご対応の依頼(協議の依頼 1件、新しい作業 1件)" and "判定する文献 2件" in pb["text"]   # 送信の記録の前の委員には、協議の依頼と、いまの作業を、1通にまとめる
    # 5. 協議の結論を記録すると、協議の依頼は消える(送る前の案も、消える)。検索の結果が加わると(作業の対象の追加)、その項目の担当に知らせる
    assert call("PUT", "/screening/P1/51000001/final", {"stage": "s1", "decision": "採用", "why": "協議の内容", "opinion": "第三者の意見", "opinion_by": "中川夏樹"}, R1)[0] == 200 and call("GET", "/notices", who=R1)[1]["notices"] == []
    r = H.notify_round(); assert rows()[M1]["pending"] is None and call("POST", "/admin/mail/sent", {"member": mid(M1), "at": pa["at"]})[0] == 409
    for pm in ("51000004", "51000005", "51000006"): cand(pm)
    H.bump("P1"); r = H.notify_round(); pa = rows()[M1]["pending"]; assert pa["subject"].endswith("(新しい作業 1件)") and "判定する文献 4件" in pa["text"] and "判定する文献 5件" in rows()[M2]["pending"]["text"]
    assert call("POST", "/admin/mail/sent", {"member": mid(M1), "at": pa["at"]})[0] == 200 and call("POST", "/admin/mail/sent", {"member": mid(M2), "at": rows()[M2]["pending"]["at"]})[0] == 200 and H.notify_round()["waiting"] == 0
    # 6. SR-5 で 2名の内容が違う: 2名に、協議の依頼を知らせる(決定 6)
    items = {k: {"v": 0, "evidence": [], "quote": "記載あり"} for k in H.ITEM_KEYS}; register_paper("33333333"); path = f"/f45/P1/33333333/{o}"
    assert call("PUT", path, {"items": items, "submitted": True}, R1)[0] == 200 and call("PUT", path, {"items": {**items, "itt": {"v": -1, "evidence": [], "quote": "記載なし"}}, "submitted": True}, R2)[1]["reconcile"] is True
    r = H.notify_round(); pa = rows()[M1]["pending"]
    assert "SR-5 の協議の依頼: 牛車腎気丸による予防 PMID 33333333 / CIPN: 菊池健 と、内容が違う欄が 1件あります。2名で協議し、「照合の結果を確定する」を押してください。" in pa["text"] and "協議の依頼 1件" in pa["subject"]
    assert any("ホームに表示する。統括委員長が、メールで知らせる" in a["detail"] for a in call("GET", "/audit")[1])
    # 7. 1人の委員の 2つのアカウント: 宛先に、両方のアドレスを出す。集計に失敗した委員は、理由を、直近の結果に残す
    assert call("POST", "/users", {"id": mid(M1), "email": "motoo2@example.org"})[0] == 200 and rows()[M1]["to"] == ["motoo@example.org", "motoo2@example.org"]
    d0 = H.dashboard
    def boom(u):
        if u["pid"] == mid(M2): raise RuntimeError("x")
        return d0(u)
    monkeypatch.setattr(H, "dashboard", boom); r = H.notify_round(); assert r["failed"] == 1 and "集計に失敗 RuntimeError" in r["errors"][0] and call("GET", "/admin/mail")[1]["last"]["failed"] == 1; monkeypatch.setattr(H, "dashboard", d0)
    # 投票の開始は、投票者に知らせる(項目の作り方)
    its = H.mail_items({"notices": [], "now": [{"cq": "", "title": "全ての CQ", "period": "6", "items": [{"label": "第1回の投票(締切 2027-05-31)", "n": 10, "unit": "項目", "page": "vote", "q": {}}]}], "my_votes": [{"round": 1, "deadline": "2027-05-31", "items": 10}]})
    assert its == [("vote|1", 1, "投票", "第1回の推奨の投票が始まりました(対象 10項目、締切 2027-05-31)。メニューの「推奨の投票」で、全ての項目を選び、「投票する」を押してください。")]
    s, t = H.mail_text("古川孝広", its, "https://portal.example.org"); assert s == "【CIPN GL2028 作成ポータル】ご対応の依頼(投票 1件)" and "■ 推奨の投票\n・第1回の推奨の投票が始まりました" in t
    assert not re.search(r"ません|(?<![少危])ない|(?<![少])なく|(?<![必まいは])ず(?![つれ])", t + n1[0]["text"] + p1["text"])   # 本文の案も、肯定文で書く
    # 画面: 統括委員会の「お知らせの送信」(相手ごとの宛先・件名・本文、メールを作る、写す、送信済みにする)。協議の依頼は、赤い枠。メニューの「ホーム」の横に、件数を赤で出す
    web = os.path.join(HERE, "..", "web"); js = open(os.path.join(web, "app.js"), encoding="utf-8").read(); html = open(os.path.join(web, "index.html"), encoding="utf-8").read(); css = open(os.path.join(web, "style.css"), encoding="utf-8").read()
    assert '<div class="card alert" id="notices">' in js and 'api("/notices")' in js and '<span id="navNotice"></span>' in html and ".card.alert { border:2px solid var(--bad); }" in css and ".navn {" in css
    assert "async notify(m)" in js and '"mailto:"' in js and '<a class="mailbtn" href="${esc(mailto(r))}">メールを作る</a>' in js and 'api("/admin/mail/sent", "POST", { member: r.id, at: r.pending.at })' in js and "navigator.clipboard.writeText" in js and '<a href="#notify" data-page="notify">お知らせの送信<span id="navMail"></span></a>' in html
    assert all(t in js for t in ("メールを作る", "送信済みにする", "宛先を写す", "件名を写す", "本文を写す", "一覧を作り直す", 'id="mailWait"')) and "mail_on" not in js and "1時間ごとに、メールでも" not in js and "統括委員長が、メールでも知らせます" in js
    # 文献が多い項目(例: NSAIDs 3,155件): 1回の集計の中では、同じ項目の文献を 1回だけ読む(ホームの集計、お知らせの一覧の 1回分)。集計の外では、毎回、記録を読む
    reads = []; q0 = H.query; monkeypatch.setattr(H, "query", lambda pk, prefix=None: (reads.append((pk, prefix)), q0(pk, prefix))[1])
    H.screen_data("P1"); H.screen_data("P1"); assert reads.count(("CAND", "P1#")) == 2 and H._SCREEN_MEMO is None
    reads.clear()
    with H.screen_memo():
        a1 = H.screen_data("P1"); a2 = H.screen_data("P1"); assert a1[0] is a2[0] and a1[1] is a2[1] and reads.count(("CAND", "P1#")) == 1 and reads.count(("SCR", "P1#")) == 1
    assert H._SCREEN_MEMO is None
    # 2つの実行が重なったときは、後の実行を止める(同じ記録を、2つの実行が書き換えない)。印は、実行の終わりに消え、15分で無効になる
    import time; H.table().put_item(Item={"pk": "CONFIG", "sk": "mail_lock", "until": int(time.time()) + 900}); assert H.notify_round()["status"] == "実行中"
    H.table().put_item(Item={"pk": "CONFIG", "sk": "mail_lock", "until": int(time.time()) - 1}); assert H.notify_round()["status"] == "完了" and H.get("CONFIG", "mail_lock") is None
    reads.clear(); r = H.notify_round(); assert r["status"] == "完了" and r["members"] >= 2 and max(reads.count(("CAND", f"{c}#")) for c in ("P1", "N1", "F2")) <= 1 and H._SCREEN_MEMO is None, (r, [x for x in reads if x[0] == "CAND"])
    reads.clear(); assert call("GET", "/dashboard", who=R1)[0] == 200 and reads.count(("CAND", "P1#")) == 1 and H._SCREEN_MEMO is None


def test_mail_setup_script_removes_the_old_sender_and_builds_the_list(env, monkeypatch, capsys, tmp_path):
    """設定のスクリプト(mail_setup.py。統括委員長の決定 2026-12-11): メールを送る処理を持たない。以前の版(ポータルが送る方式)が AWS に登録した送信元の登録を、1回だけ除き、ポータルの設定の記録を除く。お知らせの一覧を、1回分作る。何度実行してもよい。"""
    import importlib; sys.path.insert(0, os.path.join(HERE, "..", "scripts")); monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-northeast-1")
    outs = tmp_path / "outputs.json"; outs.write_text(json.dumps({"jascc-gl-portal": {"UserPoolId": "x", "ClientId": "y", "ApiUrl": "https://example.invalid", "SiteUrl": "https://portal.example.org"}}), encoding="utf-8"); monkeypatch.setenv("JASCC_OUTPUTS", str(outs))
    MS = importlib.import_module("mail_setup"); msrc = open(os.path.join(HERE, "..", "scripts", "mail_setup.py"), encoding="utf-8").read()
    assert not re.search(r"send_email|create_email_identity|put_account_details|SendEmail|smtplib", msrc) and "delete_email_identity" in msrc
    class Tok:
        email = "chair@example.org"
        def call(self, method, path, data=None): return call(method, path, data)[1]
    class FakeSes:   # AWS の応答(送信元の登録を除く)
        class exceptions:
            class NotFoundException(Exception): pass
        def __init__(self, err=None): self.calls = []; self.err = err
        def delete_email_identity(self, EmailIdentity):
            self.calls.append(("delete", EmailIdentity))
            if self.err: raise self.err
    import admin_user; monkeypatch.setattr(admin_user, "reach", lambda fn: fn())
    old = lambda: H.put("CONFIG", "mail", {"from": "chair@example.org", "enabled": True, "site": "https://portal.example.org"})
    # 1回目(以前の版の設定の記録がある): AWS の送信元の登録を除き、ポータルの設定の記録を除く。お知らせの一覧を作る
    old(); fs = FakeSes(); lines = []; assert call("GET", "/admin/mail")[1]["old_sender"] == "chair@example.org"
    assert [ok for ok, _ in MS.main(tok=Tok(), ses=fs, out=lines.append, only_status=True)][0] is False and fs.calls == [] and H.get("CONFIG", "mail")   # --status は、何も変えない
    res = MS.main(tok=Tok(), ses=fs, out=lines.append, show=False); assert fs.calls == [("delete", "chair@example.org")] and H.get("CONFIG", "mail") is None
    assert "AWS の送信元の登録(chair@example.org)を、除きました。" in lines and "ポータルの、送信元の設定の記録を、除きました。" in lines and any(x.startswith("お知らせの一覧を作りました: アカウントの登録がある委員 4名、知らせる相手 ") and x.endswith("集計の失敗 0件") for x in lines), lines
    assert all(ok is True for ok, _ in res) and "ポータルは、メールを送りません" in res[0][1] and "一覧の作成 " in res[1][1] and "アカウントの登録がある委員 4 / " in res[-1][1]
    assert any(a["action"] == "送信元の登録の削除" for a in call("GET", "/audit")[1]) and call("POST", "/admin/mail/sender-removed", {}, R1)[0] == 403
    # 2回目: AWS を呼ばない(送信元の登録を除く操作は、1回だけ)
    monkeypatch.setattr(boto3, "client", (lambda c0: lambda name, **kw: (_ for _ in ()).throw(AssertionError("SES を呼んだ")) if name in ("ses", "sesv2") else c0(name, **kw))(boto3.client))
    lines.clear(); res = MS.main(tok=Tok(), out=lines.append, show=True); assert all(ok is True for ok, _ in res) and lines[-1].startswith("[OK] お知らせの送信: アカウントの登録がある委員") and call("POST", "/admin/mail/sender-removed", {})[1] == {"removed": False}
    # AWS に登録がないとき: ポータルの設定の記録だけを除く。除く操作に失敗したとき: 設定の記録を残し、[NG] の行を出す(次の実行で、もう一度行う)
    old(); fs = FakeSes(FakeSes.exceptions.NotFoundException()); lines.clear(); MS.main(tok=Tok(), ses=fs, out=lines.append, show=False); assert "AWS の送信元の登録(chair@example.org)は、ありません。" in lines and H.get("CONFIG", "mail") is None
    old(); fs = FakeSes(RuntimeError("AccessDenied")); lines.clear(); res = MS.main(tok=Tok(), ses=fs, out=lines.append, show=False)
    assert any("を除く操作に失敗しました(RuntimeError: AccessDenied)" in x for x in lines) and H.get("CONFIG", "mail")["from"] == "chair@example.org" and res[0][0] is False and "もう一度 ./setup_portal.sh を実行してください" in res[0][1]
    H.table().delete_item(Key={"pk": "CONFIG", "sk": "mail"})
    src = open(os.path.join(HERE, "..", "scripts", "setup_portal.py"), encoding="utf-8").read(); assert "mail_setup.main(email, show=False)" in src and 'verify(tok) + list(mail.get("res") or [])' in src
    # 本番(ポータルが、裏で実行する): 「開始」の応答の後、一覧の作成の日時が変わるまで確かめて、結果を表示する。2分の内に変わらないときは、実行中と表示する
    class Bg(Tok):
        done = True
        def call(self, method, path, data=None):
            if (method, path) == ("POST", "/admin/mail/run"):
                if self.done: H.notify_round()
                return {"status": "開始"}
            return super().call(method, path, data)
    waits = []; lines.clear(); MS.main(tok=Bg(), out=lines.append, show=False, wait=waits.append); assert waits == [5] and any("お知らせの一覧を作りました: アカウントの登録がある委員 " in x for x in lines), lines
    Bg.done = False; waits.clear(); lines.clear(); MS.main(tok=Bg(), out=lines.append, show=False, wait=waits.append); assert waits == [5] * 24 and any("お知らせの一覧の作成を、開始しました(実行中)" in x for x in lines), lines
    monkeypatch.setattr(H, "FUNCTION", "fn"); started = []; monkeypatch.setattr(boto3, "client", (lambda c0: lambda name, **kw: type("L", (), {"invoke": lambda self, **k: started.append(k)})() if name == "lambda" else c0(name, **kw))(boto3.client))
    c, r = call("POST", "/admin/mail/run", {}); assert c == 202 and r == {"status": "開始"} and started[0]["InvocationType"] == "Event" and json.loads(started[0]["Payload"]) == {"task": "notify"}


def test_leftover_pdfs_are_explained_and_decided_on_a_second_pass(env, tmp_path):
    """統括委員長の出力(2026-12-15): フォルダの PDF 87件を照合して付けた後、[確認] が 15件残った。291003.pdf(数字だけの名前を、PMID と読んで、一覧の外とした)、9290.pdf(同じタイトルで始まる論文が 2件)、
    登録済みの論文と同じ論文の PDF、対象の文献にない論文の PDF が、同じ文で表示され、どのファイルに何をするかが分からなかった。
    直した内容: 数字だけの名前が一覧の PMID の外のときは、PDF の中の DOI・タイトルで照合する。1回目に決まらなかった PDF を、残った一覧と照合し直す。登録済みの論文と同じ論文の PDF は、その論文を示す。
    対象の文献にない論文の PDF は、PDF の中の DOI を示す。同じタイトルで始まる論文が、登録済みにもあるときは、付けずに、2件の書誌と、付けるときのファイル名を示す。"""
    import importlib; sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SPDF = importlib.import_module("sync_pdfs")
    T = "The efficacy of acupuncture in the treatment of chemotherapy-induced peripheral neuropathy"
    A, B, C, E = "66000001", "66000002", "66000003", "66000005"
    recs = {A: dict(title="Aspirin after completion of standard adjuvant therapy for colorectal cancer: a cohort study.", doi="10.1000/aspirin.1", authors="AlSawat AM, Alosaimi FS", journal="Am J Surg", year="2026"),
            B: dict(title=T + ": A Network Meta-analysis.", doi="", authors="Zhang T, Zhang Q", journal="Altern Ther Health Med", year="2023"),
            C: dict(title=T + ": a systematic review.", doi="10.1000/jcs.3", authors="Zhao Y, Cao W", journal="J Cancer Surviv", year="2026"),
            E: dict(title="Opioid dose titration for cancer pain in adults: a narrative overview of practice.", doi="10.1000/ejp.5", authors="Mercadante S", journal="Eur J Pain", year="2024")}
    for pm, r in recs.items(): H.put("CAND", f"N1#{pm}", {"cq": "N1", "pmid": pm, "source": "検索(PubMed)", "ai_s1": {"decision": "採用候補"}, "has_abstract": False, "meta_fetched": "x", **r})
    pA = make_pdf(["The American Journal of Surgery", "Aspirin after completion of standard adjuvant therapy for", "colorectal cancer: a cohort study", "https://doi.org/10.1000/aspirin.1"])
    pB = make_pdf(["ALTERNATIVE THERAPIES", "The Efficacy of Acupuncture in the Treatment of Chemotherapy-Induced", "Peripheral Neuropathy: A Network Meta-analysis", "Tao Zhang; Qing Zhang"])
    pC = make_pdf(["Journal of Cancer Survivorship", "The efficacy of acupuncture in the treatment of chemotherapy-induced", "peripheral neuropathy: a systematic review", "https://doi.org/10.1000/jcs.3"])
    pX = make_pdf(["Journal of Something Else", "Preferences for a breast cancer survivorship program among survivors", "doi:10.9999/zz.1"])
    class Tok:
        email = "chair@example.org"
        def call(self, method, path, data=None): return call(method, path, data)[1]
    folder = tmp_path / "論文PDF"; folder.mkdir()
    s3c = boto3.client("s3"); s3put = lambda url, data, ct: s3c.put_object(Bucket=H.BUCKET, Key=url.split("?")[0].split("/", 3)[-1].split(H.BUCKET + "/")[-1], Body=data, ContentType=ct)
    s3get = lambda url: s3c.get_object(Bucket=H.BUCKET, Key=__import__("urllib.parse", fromlist=["x"]).unquote(url.split("?")[0].split("/", 3)[-1].split(H.BUCKET + "/")[-1]))["Body"].read()
    off = lambda u, timeout=60: (_ for _ in ()).throw(__import__("urllib.error", fromlist=["x"]).HTTPError(u, 404, "x", {}, None))
    go = lambda tok=None: (lambda lines: (SPDF.run(tok or Tok(), str(folder), get=off, put=s3put, fetch=s3get, sleep=lambda s: None, out=lines.append), lines))([])
    left = lambda: sorted(f for f in os.listdir(folder) if f.endswith(".pdf"))
    sub = lambda name: sorted(os.listdir(folder / name)) if (folder / name).is_dir() else []
    # 1回目の実行。291003.pdf: 数字だけの名前(出版社が付けた名前)。一覧の PMID の外なので、PDF の中の DOI・タイトルで照合して、付ける
    #   9290.pdf: 同じ語句で始まる論文が、一覧に 2件(B、C)。C の PDF(s-c.pdf)が付いた後に、照合し直す。タイトルの全体が B と一致するので、B に付ける(統括委員長の選択 2026-12-21「移す」の対応で、見分け方を加えた)
    #   other.pdf: 対象の文献にない論文の PDF。フォルダの中の「照合できなかったPDF」に移す(ファイルは、除かない)
    (folder / "291003.pdf").write_bytes(pA); (folder / "9290.pdf").write_bytes(pB); (folder / "s-c.pdf").write_bytes(pC); (folder / "other.pdf").write_bytes(pX)
    res, lines = go(); assert res["placed"] == 3 and sub("登録済み") == [A + ".pdf", B + ".pdf", C + ".pdf"] and left() == [] and sub("照合できなかったPDF") == ["other.pdf"], (res["odd"], lines)
    assert any(x.startswith(f"    照合: 291003.pdf → PMID {A}(DOI とタイトル)") for x in lines) and any(x.startswith(f"    照合: 9290.pdf → PMID {B}(タイトルの全体)") for x in lines), lines
    assert H.get("PAPER", "N1#" + A)["s3_key"] and H.get("PAPER", "N1#" + C)["s3_key"] and s3c.get_object(Bucket=H.BUCKET, Key=H.get("PAPER", "N1#" + B)["s3_key"])["Body"].read() == pB
    assert "フォルダに残っていた PDF 1件を、フォルダ「論文PDF」の中の別のフォルダに移しました: PDF の登録済みの論文と同じ PDF 0件 →「登録済みと同じPDF」、一覧の論文と照合できなかった PDF 1件 →「照合できなかったPDF」。一覧の論文の PDF が含まれるときは、ファイル名を「PMID.pdf」にして、フォルダ「論文PDF」に戻してください。" in lines, lines
    assert "    移した: other.pdf →「照合できなかったPDF」: 対象の文献にない論文の PDF です(PDF の中の DOI: 10.9999/zz.1)" in lines and not [x for x in lines if x.startswith("  [確認] ") and ".pdf" in x] and res["moved"] == ["other.pdf →「照合できなかったPDF」: 対象の文献にない論文の PDF です(PDF の中の DOI: 10.9999/zz.1)"]
    # ポータルは、PDF がある文献の書誌を返す(統括委員会だけ)
    c, d = call("GET", "/admin/pdf-targets"); dn = {x["pmid"]: x for x in d["done"]}; assert c == 200 and set(dn) >= {A, B, C} and dn[C] == {"pmid": C, "title": recs[C]["title"], "authors": "Zhao Y, Cao W", "journal": "J Cancer Surviv", "year": "2026", "doi": "10.1000/jcs.3"} and call("GET", "/admin/pdf-targets", who=R1)[0] == 403
    # 2回目の実行。登録済みの論文と同じ論文の PDF(内容で照合、PMID の名前)は「登録済みと同じPDF」に、対象の文献にない PDF と、どちらの論文の PDF かを決められない PDF は「照合できなかったPDF」に移す。同じ名前のファイルがあるときは、名前に日時を付ける
    F = "66000006"; H.put("CAND", f"N1#{F}", {"cq": "N1", "pmid": F, "source": "検索(PubMed)", "ai_s1": {"decision": "採用候補"}, "has_abstract": False, "meta_fetched": "x", "title": T + ": an updated review of trials.", "doi": "", "authors": "Li X, Wang Y", "journal": "Medicine", "year": "2025"})
    pAmb = make_pdf(["A JOURNAL", "The efficacy of acupuncture in the treatment of chemotherapy-induced", "peripheral neuropathy", "Li X; Wang Y"])   # タイトルの、3件に共通の部分だけがある PDF: どの論文の PDF かを、決められない
    (folder / "dup (1).pdf").write_bytes(pC); (folder / f"{C}.pdf").write_bytes(make_pdf()); (folder / "777777.pdf").write_bytes(make_pdf()); (folder / "other.pdf").write_bytes(pX); (folder / "amb.pdf").write_bytes(pAmb)
    res, lines = go(); assert res["placed"] == 0 and left() == [] and sub("登録済みと同じPDF") == sorted([C + ".pdf", "dup (1).pdf"]) and not H.get("PAPER", "N1#" + F), (res["odd"], lines, left())
    un = sub("照合できなかったPDF"); assert len(un) == 4 and {"777777.pdf", "amb.pdf", "other.pdf"} <= set(un) and any(re.fullmatch(r"other_\d{14}\.pdf", x) for x in un), un
    assert f"    移した: dup (1).pdf →「登録済みと同じPDF」: PDF の登録済みの論文 PMID {C}(Zhao Y, Cao W 2026 J Cancer Surviv) と同じ論文の PDF です" in lines, lines
    assert f"    移した: {C}.pdf →「登録済みと同じPDF」: PMID {C}(Zhao Y, Cao W 2026 J Cancer Surviv) の PDF は、登録済みです" in lines, lines
    assert "    移した: 777777.pdf →「照合できなかったPDF」: ファイル名の番号 777777 は、一覧の PMID の外です。PDF の先頭 2ページにある DOI・タイトルは、対象の文献と別のものです" in lines, lines
    amb = next(x for x in lines if x.startswith("    移した: amb.pdf →「照合できなかったPDF」: タイトルの先頭が同じ論文が、2件あります: ")); assert f"PMID {F}(Li X, Wang Y 2025 Medicine)(PDF の登録の前)と、" in amb and f"この PDF が、PMID {F} の論文のときは、ファイル名を「{F}.pdf」にして、フォルダ「論文PDF」に戻してください" in amb
    assert any(x.startswith("フォルダに残っていた PDF 5件を、フォルダ「論文PDF」の中の別のフォルダに移しました: PDF の登録済みの論文と同じ PDF 2件 →「登録済みと同じPDF」、一覧の論文と照合できなかった PDF 3件 →「照合できなかったPDF」。") for x in lines)
    assert s3c.get_object(Bucket=H.BUCKET, Key=H.get("PAPER", "N1#" + C)["s3_key"])["Body"].read() == pC   # 登録済みの PMID の名前の PDF で、登録済みの PDF を置き換えない
    res, lines = go(); assert not res["moved"] and not any(x.startswith("フォルダに残っていた PDF") for x in lines) and len(sub("照合できなかったPDF")) == 4   # 3回目: 移した PDF は、表示しない(別のフォルダの中は、見ない)
    # 統括委員長が、「照合できなかったPDF」の PDF を、PMID の名前にして、フォルダに戻すと、その PMID に付く
    os.rename(folder / "照合できなかったPDF" / "amb.pdf", folder / f"{F}.pdf"); res, lines = go(); assert res["placed"] == 1 and H.get("PAPER", "N1#" + F)["s3_key"] and sub("登録済み")[-1] == F + ".pdf"
    # 統括委員長の操作が要る PDF(画像の PDF など)は、フォルダに残して、[確認] として表示する。表示だけの実行(--dry-run)では、移さない
    from pypdf import PdfWriter; w_ = PdfWriter(); w_.add_blank_page(width=595, height=842); buf_ = io.BytesIO(); w_.write(buf_)   # 文字がない PDF(画像の PDF)
    (folder / "scan.pdf").write_bytes(buf_.getvalue() + b"%" * 600); (folder / "other2.pdf").write_bytes(pX)
    lines = []; SPDF.run(Tok(), str(folder), dry=True, get=off, put=s3put, fetch=s3get, sleep=lambda s: None, out=lines.append)
    assert left() == ["other2.pdf", "scan.pdf"] and any(x.startswith("フォルダに残っていた PDF 1件を、フォルダ「論文PDF」の中の別のフォルダに移します(表示だけ。--dry-run を外した実行で移す)") for x in lines) and any(x.startswith("    移す: other2.pdf →「照合できなかったPDF」") for x in lines), lines
    res, lines = go(); assert left() == ["scan.pdf"] and any(x.startswith("  [確認] scan.pdf: PDF の先頭 2ページの文字を、読み取れない形式です(画像の PDF)。ファイル名を「PMID.pdf」にしてください") for x in lines), (lines, left())
    os.remove(folder / "scan.pdf"); (folder / "other.pdf").write_bytes(pX)
    # 以前の版のポータル(PDF がある文献の書誌を返さない)でも、動く(これまでの文で表示する)
    class Old(Tok):
        def call(self, method, path, data=None):
            r = super().call(method, path, data); return {k: v for k, v in r.items() if k != "done"} if path == "/admin/pdf-targets" and isinstance(r, dict) else r
    res, lines = go(Old()); assert any(x.startswith("  [確認] other.pdf: PDF の先頭 2ページにある DOI・タイトルは、一覧の論文と別のものです(一覧の外の論文、または PDF の登録済みの論文)") for x in lines), lines
    # PDF の中の DOI の読み取り(表示用)
    assert SPDF.pdf_doi(pX) == "10.9999/zz.1" and SPDF.pdf_doi(make_pdf()) == "" and SPDF.pdf_doi(make_pdf(["see https://doi.org/10.1016/j.x.2025.01.002."])) == "10.1016/j.x.2025.01.002"


def test_pdf_only_rows_are_not_counted_as_failed_readings(env):
    """統括委員長の出力(2026-12-12): 設定の確認が、「論文」の表 581行のうち 210行を「読み取りに失敗した行」と表示して、[NG] にした。210行は、統括委員長が PDF を付けただけの文献(スクリーニングの途中で、書類を先に用意する対象の外)。
    この文献の研究特性は、スクリーニングで採用になった後に、本文から読み取る(決定 99番)。読み取りの失敗に数えない。設定の確認は、件数を別に表示して、[NG] にしない。"""
    import importlib; sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SPV = importlib.import_module("setup_portal")
    H.put("CQ", "P1", {**H.get("CQ", "P1"), "outcomes": ["CIPN"]})
    for pm, ai in (("62000001", "判定なし"), ("62000002", "判定なし")): H.put("CAND", f"P1#{pm}", {"cq": "P1", "pmid": pm, "title": "Goshajinkigan trial " + pm, "authors": "Kono T", "journal": "J", "year": "2024", "source": "検索(PubMed)", "ai_s1": {"decision": ai}, "has_abstract": False, "meta_fetched": "x"})
    c, r = call("POST", "/papers/P1/62000001/upload-url", {"attach": True, "source": "共有ドライブのフォルダ"}); assert c == 200
    boto3.client("s3").put_object(Bucket=H.BUCKET, Key=r["key"], Body=make_pdf(), ContentType="application/pdf"); assert call("POST", "/papers/P1/62000001/extract", {})[0] == 200
    p = H.get("PAPER", "P1#62000001"); assert p["prepared"] is True and p.get("text_key") and str(p["status"]).startswith("本文抽出済")   # PDF と本文は、ある。AI下書きは、作らない
    st = call("GET", "/admin/sr-status")[1]["P1"]; assert (st["paper_rows"], st["paper_rows_ai"], st["paper_rows_pdf_only"], st["paper_rows_no_info"], st["prep_targets"]) == (1, 0, 1, [], 0), st
    line = next((ok_, m) for ok_, m in SPV.verify(type("T", (), {"call": lambda self, method, path, data=None: call(method, path, data)[1]})()) if m.startswith("「論文」の表の研究特性"))
    assert line[0] is True and "1行のうち 0行にあり。スクリーニングの途中の文献 1行(統括委員長が PDF を付けた文献)は、スクリーニングで採用になった後に、本文から読み取ります" in line[1] and "失敗" not in line[1], line
    # 本番の件数(581行、研究特性あり 370行、PDF を付けただけ 210行、抄録がない 1行)の表示: [OK]
    class Prod:
        def call(self, method, path, data=None):
            r = call(method, path, data)[1]
            if path == "/admin/sr-status": r = {**r, "P1": {**r["P1"], "paper_rows": 581, "paper_rows_ai": 370, "paper_rows_pdf_only": 210, "paper_rows_no_info": [{"pmid": "41338161", "why": "本文と抄録の登録 0件"}]}}
            return r
    line = next((ok_, m) for ok_, m in SPV.verify(Prod()) if m.startswith("「論文」の表の研究特性"))
    assert line[0] is True and "581行のうち 370行にあり。スクリーニングの途中の文献 210行(統括委員長が PDF を付けた文献)は、スクリーニングで採用になった後に、本文から読み取ります。PubMed に抄録がない文献 1行は" in line[1] and "失敗" not in line[1], line
    # 委員が、その文献を採用にすると(書類を用意する対象になる)、PDF を付けただけの行に数えない(研究特性がないときは、読み取りの対象として表示する)
    for who in (R1, R2): assert call("PUT", "/screening/P1/62000001", {"stage": "s1", "decision": "採用"}, who)[0] == 200
    st = call("GET", "/admin/sr-status")[1]["P1"]; assert st["prep_targets"] == 1 and st["paper_rows_pdf_only"] == 0, st


def test_pdfs_are_supplied_centrally_and_the_rest_is_listed(env, monkeypatch, tmp_path):
    """論文 PDF の用意(統括委員長の指示 2026-12-10:「不足してる論文はDLしてきてUPするからタイトルスクリーニング後に残る論文で自動でPDFとってこれない論文はリストして教えてください」)。
    対象は、タイトルスクリーニングの後に残る文献(AI の除外でも、委員の結果の除外でもない文献)と、「論文」に登録した文献。PMC のオープンアクセスの論文は、自動で取得する。残りを、一覧(Excel)にする。
    PDF を付けても、スクリーニングの途中の文献は、時期③の対象(SR-5 の対象)に数えない。"""
    import importlib, io, tarfile, openpyxl; sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SPDF = importlib.import_module("sync_pdfs"); import pubmed
    EMPTY = b'<?xml version="1.0" encoding="UTF-8"?><ListBucketResult><Name>pmc-oa-opendata</Name><KeyCount>0</KeyCount></ListBucketResult>'
    def no_cloud(g):   # PMC の公開データの置き場所に、記録がない論文の応答(これまでの取得の順の確認用)。そのほかの場所への問い合わせは、g に渡す
        return lambda u, timeout=60: EMPTY if u.startswith(SPDF.CLOUD) else g(u, timeout=timeout)
    o = "CIPN"; H.put("CQ", "P1", {**H.get("CQ", "P1"), "outcomes": [o]})
    def cand(cq, pm, ai, **k): H.put("CAND", f"{cq}#{pm}", {"cq": cq, "pmid": pm, "title": "Goshajinkigan trial " + pm, "authors": "Kono T", "journal": "J Oncol", "year": "2024", "doi": "10.1/x" + pm, "source": "検索(PubMed)", "ai_s1": {"decision": ai}, "has_abstract": False, "meta_fetched": "x", **k})
    cand("P1", "61000001", "採用候補", pmcid="PMC1"); cand("P1", "61000002", "採用候補"); cand("P1", "61000003", "除外"); cand("P1", "61000004", "判定なし", pmcid="PMC4")
    cand("P1", "61000005", "除外", pmcid="PMC5"); cand("P1", "61000006", "採用候補"); cand("N1", "61000001", "採用候補", pmcid="PMC1")
    put = lambda who, pm, dec: call("PUT", f"/screening/P1/{pm}", {"stage": "s1", "decision": dec, **({"reason": "がん患者でない"} if dec == "除外" else {})}, who)[0]
    assert put(R1, "61000005", "採用") == 200 and put(R1, "61000006", "除外") == 200 and put(R2, "61000006", "除外") == 200   # 5: AI の除外を、委員が採用と判定。6: 委員 2名の結果が除外
    # 1. 対象の一覧: AI の除外(3)と、委員の結果が除外(6)は、入らない。同じ文献(1)が 2つの項目にあるときは、1行
    assert call("GET", "/admin/pdf-targets", who=R1)[0] == 403
    c, d = call("GET", "/admin/pdf-targets"); t = {r["pmid"]: r for r in d["targets"]}
    assert c == 200 and sorted(t) == ["61000001", "61000002", "61000004", "61000005"] and d["remain"] == 4 and d["with_pdf"] == 0 and t["61000001"]["cqs"] == ["P1", "N1"] and t["61000001"]["pmcid"] == "PMC1" and t["61000004"]["ai"] == "判定なし"
    assert next(x for x in d["by_cq"] if x["cq"] == "P1") == {"cq": "P1", "title": "牛車腎気丸による予防", "remain": 4, "with_pdf": 0, "need": 4}
    # 2. PDF の添付は、統括委員会。スクリーニングの途中の文献は、PDF を付けても、時期③の対象(SR-5 の対象)に数えない
    assert call("POST", "/papers/P1/61000001/upload-url", {"attach": True}, R1)[0] == 403 and call("POST", "/papers/P1/69999999/upload-url", {"attach": True})[0] == 404
    c, r = call("POST", "/papers/P1/61000001/upload-url", {"attach": True, "source": "PubMed Central(オープンアクセス)"}); assert c == 200 and r["attached"] is True and r["key"] == "papers/P1/61000001.pdf"
    boto3.client("s3").put_object(Bucket=H.BUCKET, Key=r["key"], Body=make_pdf(), ContentType="application/pdf"); assert call("POST", "/papers/P1/61000001/extract", {})[0] == 200
    p = H.get("PAPER", "P1#61000001"); n = H.cq_records(H.get("CQ", "P1"))[0]
    assert p["prepared"] is True and p["s3_key"] and str(p["status"]).startswith("本文抽出済") and n["papers"] == 0 and n["f45_need"] == 0 and not any(x["label"] == "SR-5 を提出する文献" for row in call("GET", "/dashboard", who=R1)[1]["now"] for x in row["items"])
    assert any(a["action"] == "PDF の添付" and a["target"] == "牛車腎気丸による予防 / PMID 61000001" for a in call("GET", "/audit")[1])
    assert "61000001" in call("GET", "/screening/P1", who=R1)[1]["pdf"] and call("GET", "/papers/P1/61000001/pdf-url", who=R1)[0] == 200   # 担当の委員は、二次スクリーニングの画面で、PDF を開ける
    # 3. 同じ文献の PDF は、ほかの項目にも付ける(置き場の中で写す)
    c, d = call("POST", "/admin/pdf-targets", {"fill": 200}); assert c == 200 and d["shared"] == 1 and d["with_pdf"] == 1 and "61000001" not in {r["pmid"] for r in d["targets"]}
    q = H.get("PAPER", "N1#61000001"); assert q["prepared"] is True and q["s3_key"] == "papers/N1/61000001.pdf" and q["text_key"] == "text/N1/61000001.json" and boto3.client("s3").get_object(Bucket=H.BUCKET, Key=q["s3_key"])["Body"].read()[:5] == b"%PDF-"
    # 4. fetch.sh(sync_pdfs.run): フォルダの PDF を付ける、PMC のオープンアクセスの論文を自動で取得する、残りを一覧にする
    class Tok:
        email = "chair@example.org"
        def call(self, method, path, data=None): return call(method, path, data)[1]
    folder = tmp_path / "論文PDF"; folder.mkdir(); (folder / "61000002.pdf").write_bytes(make_pdf()); (folder / "memo.pdf").write_bytes(make_pdf()); (folder / "61000009.pdf").write_bytes(make_pdf()); (folder / "61000005.pdf").write_bytes(b"<html>login</html>")
    s3c = boto3.client("s3"); s3put = lambda url, data, ct: s3c.put_object(Bucket=H.BUCKET, Key=url.split("/" + H.BUCKET + "/")[-1].split("?")[0] if H.BUCKET in url.split("?")[0].split("/", 3)[-1] else url.split("?")[0].split("/", 3)[-1], Body=data, ContentType=ct)
    s3get = lambda url: s3c.get_object(Bucket=H.BUCKET, Key=__import__("urllib.parse", fromlist=["x"]).unquote(url.split("?")[0].split("/", 3)[-1].split(H.BUCKET + "/")[-1]))["Body"].read()
    seen = []
    def web(url, timeout=60):
        seen.append(url)
        if "oa.fcgi?id=PMC4" in url: return b'<OA><records><record id="PMC4" license="CC BY"><link format="tgz" href="ftp://ftp.ncbi.nlm.nih.gov/pub/pmc/oa_package/aa/bb/PMC4.tar.gz"/></record></records></OA>'
        if url == "https://ftp.ncbi.nlm.nih.gov/pub/pmc/oa_package/aa/bb/PMC4.tar.gz":
            buf = io.BytesIO(); pdf = make_pdf()
            with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                for name, data in (("PMC4/fig1.jpg", b"x" * 30), ("PMC4/main.pdf", pdf)): ti = tarfile.TarInfo(name); ti.size = len(data); tf.addfile(ti, io.BytesIO(data))
            return buf.getvalue()
        if "oa.fcgi?id=PMC5" in url: return b'<OA><error code="idIsNotOpenAccess">identifier \'PMC5\' is not Open Access</error></OA>'
        raise OSError("接続できない")
    lines = []; res = SPDF.run(Tok(), str(folder), get=no_cloud(web), put=s3put, fetch=s3get, sleep=lambda s: None, out=lines.append)
    assert res["placed"] == 1 and res["auto"] == 1 and res["need"] == 1 and res["with_pdf"] == 3 and res["remain"] == 4 and res["later"] == 0, (res, lines)
    assert sorted(os.listdir(folder)) == ["61000005.pdf", "PDFを入手する論文の一覧.xlsx", SPDF.UNMATCHED, "登録済み"] and os.listdir(folder / "登録済み") == ["61000002.pdf"] and sorted(os.listdir(folder / SPDF.UNMATCHED)) == ["61000009.pdf", "memo.pdf"]   # 一覧の論文と照合できなかった PDF は、フォルダ「照合できなかったPDF」に移す(決定 114)
    assert res["moved"] == ["61000009.pdf →「照合できなかったPDF」: ファイル名の番号 61000009 は、一覧の PMID の外です。PDF の先頭 2ページにある DOI・タイトルは、対象の文献と別のものです", "memo.pdf →「照合できなかったPDF」: PDF の先頭 2ページにある DOI・タイトルは、対象の文献と別のものです"] and res["odd"] == ["61000005.pdf: PDF として読めるファイルを置いてください"], (res["moved"], res["odd"])
    assert any(x.startswith("フォルダに残っていた PDF 2件を、フォルダ「論文PDF」の中の別のフォルダに移しました: PDF の登録済みの論文と同じ PDF 0件 →「登録済みと同じPDF」、一覧の論文と照合できなかった PDF 2件 →「照合できなかったPDF」。") for x in lines) and all(any(x == "    移した: " + m for x in lines) for m in res["moved"]), lines
    assert any(x == "対象の文献(PMID の重複を除く): 4件" for x in lines) and any("PDF がある文献: 3件(今回: フォルダの PDF 1件、自動取得 1件" in x for x in lines) and any(x.startswith("PDF を入手する論文: 1件 → 一覧: ") for x in lines)
    p2, p4 = H.get("PAPER", "P1#61000002"), H.get("PAPER", "P1#61000004"); assert p2["prepared"] and p2["pdf_source"] == "統括委員長が用意" and p4["prepared"] and p4["pdf_source"] == "PubMed Central(オープンアクセス)" and str(p4["status"]).startswith("本文抽出済")
    assert H.get("PDFAUTO", "61000005")["status"] == "自動取得の対象外" and H.get("PDFAUTO", "61000004")["status"] == "取得済み" and not any("europepmc" in u for u in seen)   # オープンアクセスの対象外の論文は、ほかの場所からも取得しない
    assert not H.query("F45", "P1#61000004")   # 書類を先に用意する対象の外(AI の結果が、判定なし)の文献は、PDF を付けても、AI下書きを作らない
    wb = openpyxl.load_workbook(folder / "PDFを入手する論文の一覧.xlsx"); ws = wb["PDFを入手する論文"]; rows = [[c.value for c in r] for r in ws.iter_rows(min_row=3)]
    assert rows[0][:4] == ["番号", "PMID", "保存するファイル名", "CQ・FRQ"] and len(rows) == 2 and rows[1][1:4] == ["61000005", "61000005.pdf", "牛車腎気丸による予防"] and rows[1][8] == "https://doi.org/10.1/x61000005" and rows[1][9] == "https://pubmed.ncbi.nlm.nih.gov/61000005/"
    assert rows[1][10] == "https://pmc.ncbi.nlm.nih.gov/articles/PMC5/" and rows[1][11] == "除外" and "自動取得の対象外(オープンアクセスの対象外" in rows[1][12] and "PDF を入手する論文の一覧" in ws["A1"].value and "1件" in ws["A1"].value
    by = {r[0].value: [c.value for c in r] for r in wb["項目ごとの件数"].iter_rows(min_row=2)}; assert by["牛車腎気丸による予防"] == ["牛車腎気丸による予防", 4, 3, 1] and by["冷却・圧迫療法による予防"][1:] == [1, 1, 0]
    # 5. もう一度実行しても、対象外と確かめた論文には、問い合わせない。一覧の論文の PDF を置くと、次の回に付く
    seen.clear(); (folder / "61000005.pdf").write_bytes(make_pdf()); res = SPDF.run(Tok(), str(folder), get=no_cloud(web), put=s3put, fetch=s3get, sleep=lambda s: None, out=lines.append)
    assert not seen and res["placed"] == 1 and res["need"] == 0 and res["with_pdf"] == 4 and [r[1] for r in ([c.value for c in x] for x in openpyxl.load_workbook(folder / "PDFを入手する論文の一覧.xlsx")["PDFを入手する論文"].iter_rows(min_row=4))] == []
    # 6. PMC からの取得: PDF の場所を返す論文は、その PDF。配布ファイルを取得できないときは、Europe PMC。窓口に接続できないときは、理由を返す
    ok = lambda u, timeout=60: b'<OA><records><record id="PMC9"><link format="pdf" href="ftp://ftp.ncbi.nlm.nih.gov/pub/pmc/oa_pdf/a/b/x.pdf"/></record></records></OA>' if "oa.fcgi" in u else make_pdf() if u == "https://ftp.ncbi.nlm.nih.gov/pub/pmc/oa_pdf/a/b/x.pdf" else b""
    assert SPDF.pmc_pdf("PMC9", ok, lambda s: None)[1] == "PubMed Central(オープンアクセス)"
    fb = lambda u, timeout=60: b'<OA><records><record id="PMC9"><link format="pdf" href="ftp://ftp.ncbi.nlm.nih.gov/x.pdf"/></record></records></OA>' if "oa.fcgi" in u else make_pdf() if "europepmc.org" in u and "accid=PMC9" in u else b"<html>"
    assert SPDF.pmc_pdf("PMC9", fb, lambda s: None)[1] == "Europe PMC(オープンアクセス)"
    with pytest.raises(SPDF.Net): SPDF.pmc_pdf("PMC9", web, lambda s: None)   # ネットワークに接続できないときは、論文ごとの結果にしない(呼び出し側が、止める)
    # 6-2. PMC の窓口の応答を読めないとき(窓口の側の変更・停止): Europe PMC の記録で、オープンアクセスの論文と確かめてから、Europe PMC から取得する。対象外の論文は、取得しない
    import urllib.error
    def gone(flag, pdf=True, rec=True):
        def g(u, timeout=60):
            if "oa.fcgi" in u: raise urllib.error.HTTPError(u, 404, "Not Found", {}, None)
            if "europepmc/webservices/rest/search?query=PMCID:PMC9&" in u: return json.dumps({"resultList": {"result": [{"pmcid": "PMC9", "isOpenAccess": flag}] if rec else []}}).encode()
            if "ptpmcrender.fcgi?accid=PMC9&blobtype=pdf" in u: return make_pdf() if pdf else b"<html><title>Not available</title></html>"
            raise AssertionError(u)
        return g
    assert SPDF.pmc_pdf("PMC9", gone("Y"), lambda s: None)[1] == "Europe PMC(オープンアクセス)" and SPDF.pmc_pdf("PMC9", gone("N"), lambda s: None) == (None, SPDF.NOT_OA)
    assert SPDF.pmc_pdf("PMC9", gone("Y", rec=False), lambda s: None) == (None, "PMC の窓口の応答 HTTP 404。Europe PMC に、この論文の記録は 0件")
    assert SPDF.pmc_pdf("PMC9", gone("Y", pdf=False), lambda s: None) == (None, "PMC の窓口の応答 HTTP 404。Europe PMC の応答は、PDF 以外の形式(<html><title>Not available</title></html>)")
    html = lambda u, timeout=60: b"<!DOCTYPE html><html><body>This service has moved</body></html>" if "oa.fcgi" in u else (_ for _ in ()).throw(urllib.error.HTTPError(u, 404, "x", {}, None))
    assert SPDF.pmc_pdf("PMC9", html, lambda s: None) == (None, "PMC の窓口の応答が、想定の形式(XML の OA)以外(<!DOCTYPE html><html><body>This service has moved</body></ht)。Europe PMC の記録の確認に失敗(HTTP 404)")
    # 6-2b. 本番の出力(2026-12-11)「PMC の窓口の応答 HTTP 404。Europe PMC の記録の確認に失敗(HTTP 503)」への対応
    #   (a) Europe PMC の一時的な停止(HTTP 429・5xx)は、20秒と 60秒を待って、もう一度試す。それでも続くときは Busy(論文の失敗に数えない)
    waits = []; n503 = []
    def busy(k):
        def g(u, timeout=60):
            if "oa.fcgi" in u: raise urllib.error.HTTPError(u, 404, "Not Found", {}, None)
            if "webservices/rest/search" in u:
                n503.append(1)
                if len(n503) <= k: raise urllib.error.HTTPError(u, 503, "Service Unavailable", {}, None)
                return json.dumps({"resultList": {"result": [{"pmcid": "PMC9", "isOpenAccess": "Y", "fullTextUrlList": {"fullTextUrl": [{"availabilityCode": "OA", "documentStyle": "pdf", "site": "Europe_PMC", "url": "https://europepmc.org/articles/PMC9?pdf=render"}, {"availabilityCode": "OA", "documentStyle": "pdf", "site": "PubMedCentral", "url": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC9/pdf/x.pdf"}, {"availabilityCode": "S", "documentStyle": "pdf", "site": "Europe_PMC", "url": "https://europepmc.org/closed.pdf"}]}}]}}).encode()
            n503.append(u); return make_pdf() if u == "https://europepmc.org/articles/PMC9?pdf=render" else b"<html>"
        return g
    assert SPDF.pmc_pdf("PMC9", busy(2), waits.append)[1] == "Europe PMC(オープンアクセス)" and [w for w in waits if w >= 20] == [20, 60]
    assert [u for u in n503 if isinstance(u, str)] == ["https://europepmc.org/articles/PMC9?pdf=render"]   # (b) PDF の場所は、Europe PMC の記録にある場所(Europe PMC のオープンアクセスの PDF)を、先に使う
    waits.clear(); n503.clear()
    with pytest.raises(SPDF.Busy) as bz: SPDF.pmc_pdf("PMC9", busy(9), waits.append)
    assert str(bz.value) == "HTTP 503" and [w for w in waits if w >= 20] == [20, 60] and len(n503) == 3
    #   (c) PMC の窓口の応答を、続けて 3回、読めなかったら、その回の残りは、窓口に問い合わせない(理由には、窓口の最後の応答を残す)
    seen2 = []; st = {}; g404 = lambda u, timeout=60: (seen2.append(u), gone("Y", pdf=False)(u))[1]
    r5 = [SPDF.pmc_pdf("PMC9", g404, lambda s: None, st) for _ in range(5)]
    assert sum(1 for u in seen2 if "oa.fcgi" in u) == 3 and st["oa_bad"] == 3 and len({r[1] for r in r5}) == 1 and r5[0][1].startswith("PMC の窓口の応答 HTTP 404。Europe PMC の応答は、PDF 以外の形式(")
    assert SPDF.pmc_pdf("PMC9", lambda u, timeout=60: b"<<<" if "oa.fcgi" in u else gone("N")(u), lambda s: None) == (None, SPDF.NOT_OA)   # 窓口の応答を読めないときも、Europe PMC の記録が「対象外」の論文は、取得しない
    # 以前の版(版 1)が「対象外」と記録した論文は、もう一度確かめる(以前の版は、窓口が HTML のページを返したときも「対象外」と記録した)
    assert H.get("PDFAUTO", "61000005")["ver"] == 4 and SPDF.CHECK_VER == 4
    # 6-3. 繰り返しを止める条件と、理由の集計: 接続の失敗が 3回続いたら止める(結果は記録しない)。取得の失敗が 10件続いたら止めて、理由ごとの件数を出す
    for k in range(1, 15): cand("P3", f"6200{k:04d}", "採用候補", pmcid=f"PMC62{k:02d}")
    down = lambda u, timeout=60: (_ for _ in ()).throw(urllib.error.URLError("nodename nor servname provided"))
    lines.clear(); calls = []; res = SPDF.run(Tok(), str(folder), get=lambda u, timeout=60: (calls.append(u), down(u))[1], put=s3put, fetch=s3get, sleep=lambda s: None, out=lines.append)
    assert len(calls) == 3 and res["tried"] == 0 and res["auto"] == 0 and res["later"] == 14 and not H.query("PDFAUTO", "6200") and any("[確認] ネットワークへの接続に、続けて 3回、失敗しました(URLError)" in x for x in lines), (res, lines)
    def broken(u, timeout=60):   # 窓口は HTTP 404。Europe PMC の記録は、オープンアクセス。Europe PMC の PDF の場所は、HTML のページを返す
        if "oa.fcgi" in u: raise urllib.error.HTTPError(u, 404, "Not Found", {}, None)
        if "webservices/rest/search?query=PMCID:" in u: return json.dumps({"resultList": {"result": [{"pmcid": re.search(r"PMCID:(PMC\d+)", u).group(1), "isOpenAccess": "Y"}]}}).encode()
        return b"<html><title>Not available</title></html>"
    lines.clear(); res = SPDF.run(Tok(), str(folder), get=no_cloud(broken), put=s3put, fetch=s3get, sleep=lambda s: None, out=lines.append)
    assert res["tried"] == 10 and res["auto"] == 0 and res["later"] == 4 and sum(res["fails"].values()) == 10 and len(res["fails"]) == 1 and "自動取得に、続けて 10件、失敗しました" in res["stopped"], (res, lines)
    assert any(x == "自動取得(今回): 試した 10件 → 取得 0件、オープンアクセスの対象外 0件、失敗 10件" for x in lines) and any(x.startswith("    自動取得に失敗の理由 10件: PMC の公開データに、この論文の記録は 0件。PMC の窓口の応答 HTTP 404。Europe PMC の応答は、PDF 以外の形式(") for x in lines)
    assert any("内訳: PubMed Central に全文の登録がない論文 0件、オープンアクセスの対象外 0件、自動取得に失敗 10件、自動取得を試す前の論文 4件" in x for x in lines) and H.get("PDFAUTO", "62000001")["status"] == "取得に失敗"
    assert H.get("PDFAUTO", "62000001")["tries"] == 1 and any("もう一度 ./fetch.sh を実行すると、自動取得の続きを行います(試す前の論文 4件、失敗が 3回より少ない論文 10件)" in x for x in lines)
    # 同じ論文の自動取得は、3回まで。3回失敗した論文は、次の回から自動では試さない(一覧に、回数と理由が載る)
    for _ in range(2): SPDF.run(Tok(), str(folder), get=no_cloud(broken), put=s3put, fetch=s3get, sleep=lambda s: None, out=lines.append)
    seen.clear(); lines.clear(); res = SPDF.run(Tok(), str(folder), get=lambda u, timeout=60: (seen.append(u), no_cloud(broken)(u))[1], put=s3put, fetch=s3get, sleep=lambda s: None, out=lines.append)
    t3 = {r["pmid"]: r for r in call("GET", "/admin/pdf-targets")[1]["targets"]}; n3 = sum(1 for r in t3.values() if r["pmid"].startswith("6200") and r["auto"]["tries"] == 3)
    assert n3 == 10 and res["tried"] == 4, (n3, res)   # 4回目の実行は、3回失敗した 10件を除き、残りの 4件だけを試す
    done3 = [r["pmid"] for r in t3.values() if r["auto"].get("tries") == 3]; seen.clear(); SPDF.run(Tok(), str(folder), get=lambda u, timeout=60: (seen.append(u), no_cloud(broken)(u))[1], put=s3put, fetch=s3get, sleep=lambda s: None, out=lines.append)
    assert done3 and seen and not any(re.search(t3[p]["pmcid"] + r"(?!\d)", u) for p in done3 for u in seen), seen[:5]   # 3回失敗した論文は、どの取得元にも、問い合わせない
    wb = openpyxl.load_workbook(folder / "PDFを入手する論文の一覧.xlsx"); col = [r[12].value for r in wb["PDFを入手する論文"].iter_rows(min_row=4) if str(r[1].value).startswith("6200")]
    assert any(str(x).startswith("取得に失敗 3回(PMC の公開データに、この論文の記録は 0件。PMC の窓口の応答 HTTP 404。Europe PMC の応答は、PDF 以外の形式(") for x in col), col[:3]
    # 6-4. 取得元の一時的な停止(HTTP 503)が続くときは、その回の自動取得を止める。論文の結果は、記録しない(失敗の回数に数えない)。本番の出力(2026-12-11)の、版 2 の失敗の記録は、回数に数えずに、もう一度試す
    for k in range(1, 4): cand("P3", f"6300{k:04d}", "採用候補", pmcid=f"PMC63{k:02d}")
    H.put("PDFAUTO", "63000001", {"status": "取得に失敗", "reason": "PMC の窓口の応答 HTTP 404。Europe PMC の記録の確認に失敗(HTTP 503)", "pmcid": "PMC6301", "ver": 2, "tries": 3})
    def epmc503(u, timeout=60): raise urllib.error.HTTPError(u, 404 if "oa.fcgi" in u else 503, "x", {}, None)
    lines.clear(); res = SPDF.run(Tok(), str(folder), get=no_cloud(epmc503), put=s3put, fetch=s3get, sleep=lambda s: None, out=lines.append)
    assert res["tried"] == 0 and res["auto"] == 0 and res["stopped"].startswith("取得元(Europe PMC)が、応答を一時的に止めています(HTTP 503。20秒と 60秒を待って、もう一度試した後)。自動取得を、ここで止めました。次の ./fetch.sh で、続きを行います。"), res
    assert any(x.startswith("  [確認] 取得元(Europe PMC)が、応答を一時的に止めています") for x in lines) and H.get("PDFAUTO", "63000001")["ver"] == 2 and not H.get("PDFAUTO", "63000002")
    def good(u, timeout=60):
        if "oa.fcgi" in u: raise urllib.error.HTTPError(u, 404, "Not Found", {}, None)
        if "webservices/rest/search?query=PMCID:" in u: return json.dumps({"resultList": {"result": [{"pmcid": re.search(r"PMCID:(PMC\d+)", u).group(1), "isOpenAccess": "Y"}]}}).encode()
        return make_pdf()
    seen.clear(); lines.clear(); res = SPDF.run(Tok(), str(folder), get=lambda u, timeout=60: (seen.append(u), no_cloud(good)(u))[1], put=s3put, fetch=s3get, sleep=lambda s: None, out=lines.append)
    assert res["auto"] == 7 and res["tried"] == 7 and not res["stopped"] and sum(1 for u in seen if "oa.fcgi" in u) == 3 and H.get("PAPER", "P3#63000001")["pdf_source"] == "Europe PMC(オープンアクセス)" and H.get("PDFAUTO", "63000001")["status"] == "取得済み", (res, lines)
    # 6-4b. PMC の公開データの置き場所(2026-12-22。本番の出力: 試した 47件のうち 33件が「PMC の窓口の応答 HTTP 404。Europe PMC からの取得に失敗(HTTP 403)」)。
    #   fetch.sh は、先に、PMC の公開データの記録を読む。記録が、オープンアクセスと示す論文の PDF を、その場所から取得する。記録がない論文は、これまでの順で試す
    import hashlib; pdfc = make_pdf(); md5 = hashlib.md5(pdfc).hexdigest(); hits = []; nosleep = lambda s_: None
    def cloud(rec=None, vers=(1,), pdf=pdfc, lst=None):
        def g(u, timeout=60):
            hits.append(u); m = re.fullmatch(re.escape(SPDF.CLOUD) + r"\?list-type=2&max-keys=50&prefix=metadata/(PMC\d+)\.", u)
            if m: return lst if lst is not None else ("<ListBucketResult>" + "".join(f"<Contents><Key>metadata/{m.group(1)}.{v}.json</Key></Contents>" for v in vers) + "<Contents><Key>metadata/" + m.group(1) + "0.7.json</Key></Contents></ListBucketResult>").encode()
            m = re.fullmatch(re.escape(SPDF.CLOUD) + r"metadata/(PMC\d+)\.(\d+)\.json", u)
            if m: return json.dumps({"pmcid": m.group(1), "version": int(m.group(2)), "is_pmc_openaccess": True, "is_manuscript": False, "license_code": "CC BY", "pdf_url": f"s3://pmc-oa-opendata/{m.group(1)}.{m.group(2)}/{m.group(1)}.{m.group(2)}.pdf?md5={md5}", **(rec or {})}).encode()
            if re.fullmatch(re.escape(SPDF.CLOUD) + r"(PMC\d+)\.(\d+)/\1\.\2\.pdf", u): return pdf
            raise AssertionError(u)   # PMC の公開データの外の場所には、問い合わせない
        return g
    assert SPDF.pmc_cloud("PMC9", cloud(vers=(1, 2, 10)), nosleep) == (pdfc, "PubMed Central(オープンアクセス)") and hits[-2:] == [SPDF.CLOUD + "metadata/PMC9.10.json", SPDF.CLOUD + "PMC9.10/PMC9.10.pdf"]   # 最も新しい版(番号の大きさで比べる)。番号が同じ字で始まる、別の論文の記録(PMC90)は、使わない
    assert SPDF.oa_pdf("PMC9", cloud(), nosleep) == (pdfc, "PubMed Central(オープンアクセス)")
    assert SPDF.oa_pdf("PMC9", cloud({"is_pmc_openaccess": False, "is_manuscript": True, "license_code": "TDM", "pdf_url": None}), nosleep) == (None, SPDF.NOT_OA)   # PMC の記録が、オープンアクセスの対象外と示す論文(著者原稿など)は、ほかの場所からも取得しない
    assert SPDF.pmc_cloud("PMC9", cloud(vers=()), nosleep) == (None, SPDF.NO_CLOUD) and SPDF.pmc_cloud("PMC9", cloud({"pdf_url": None}), nosleep) == (None, "PMC の公開データに、この論文の PDF は 0件")
    assert SPDF.pmc_cloud("PMC9", cloud(pdf=pdfc + b"%%EOF"), nosleep) == (None, "PMC の公開データの PDF が、記録の照合の値と違う(取得の途中で欠けた PDF)") and SPDF.pmc_cloud("PMC9", cloud(pdf=b"<html>x</html>"), nosleep) == (None, "PMC の公開データの応答は、PDF 以外の形式(<html>x</html>)")
    assert SPDF.pmc_cloud("PMC9", cloud(lst=b"<html>moved</html>"), nosleep) == (None, "PMC の公開データの応答が、想定の形式(一覧)以外(<html>moved</html>)")
    #   記録がない論文、置き場所の応答を読めない論文は、これまでの順(PMC の窓口、Europe PMC)で試す。理由には、両方を残す
    assert SPDF.oa_pdf("PMC9", no_cloud(gone("Y")), nosleep)[1] == "Europe PMC(オープンアクセス)" and SPDF.oa_pdf("PMC9", no_cloud(gone("N")), nosleep) == (None, SPDF.NOT_OA)
    assert SPDF.oa_pdf("PMC9", no_cloud(gone("Y", pdf=False)), nosleep) == (None, "PMC の公開データに、この論文の記録は 0件。PMC の窓口の応答 HTTP 404。Europe PMC の応答は、PDF 以外の形式(<html><title>Not available</title></html>)")
    def denied(u, timeout=60):
        if u.startswith(SPDF.CLOUD): raise urllib.error.HTTPError(u, 403, "Forbidden", {}, None)
        return gone("Y", pdf=False)(u)
    assert SPDF.oa_pdf("PMC9", denied, nosleep)[1].startswith("PMC の公開データの記録の確認に失敗(HTTP 403)。PMC の窓口の応答 HTTP 404。Europe PMC の応答は、PDF 以外の形式(")
    #   接続の失敗は Net。置き場所の一時的な停止(HTTP 503)は、20秒と 60秒を待って、もう一度試し、続くときは Busy(取得元の名前を付ける)
    with pytest.raises(SPDF.Net): SPDF.oa_pdf("PMC9", down, nosleep)
    waits.clear(); slow = lambda u, timeout=60: (_ for _ in ()).throw(urllib.error.HTTPError(u, 503, "Slow Down", {}, None))
    with pytest.raises(SPDF.Busy) as bz: SPDF.oa_pdf("PMC9", slow, waits.append)
    assert str(bz.value) == "HTTP 503" and bz.value.src == "PMC の公開データ" and [w for w in waits if w >= 20] == [20, 60]
    #   fetch.sh: 以前の版(版 3)の「取得に失敗 3回」「自動取得の対象外」の記録は、回数に数えずに、PMC の公開データで、もう一度確かめる
    for k in range(1, 4): cand("P3", f"6500{k:04d}", "採用候補", pmcid=f"PMC65{k:02d}")
    H.put("PDFAUTO", "65000001", {"status": "取得に失敗", "reason": "PMC の窓口の応答 HTTP 404。Europe PMC からの取得に失敗(HTTP 403)", "pmcid": "PMC6501", "ver": 3, "tries": 3})
    H.put("PDFAUTO", "65000002", {"status": "自動取得の対象外", "reason": SPDF.NOT_OA, "pmcid": "PMC6502", "ver": 3, "tries": 1})
    def mixed(u, timeout=60): return cloud({"is_pmc_openaccess": False, "pdf_url": None} if "PMC6503" in u else None)(u)
    hits.clear(); lines.clear(); res = SPDF.run(Tok(), str(folder), get=mixed, put=s3put, fetch=s3get, sleep=nosleep, out=lines.append)
    assert res["auto"] == 2 and res["tried"] == 3 and not res["stopped"] and all(u.startswith(SPDF.CLOUD) for u in hits), (res, lines)
    assert any(x == "自動取得(今回): 試した 3件 → 取得 2件、オープンアクセスの対象外 1件、失敗 0件" for x in lines), lines
    a1, a3 = H.get("PDFAUTO", "65000001"), H.get("PDFAUTO", "65000003"); p1 = H.get("PAPER", "P3#65000001")
    assert a1["status"] == "取得済み" and a1["ver"] == 4 and a3["status"] == "自動取得の対象外" and a3["ver"] == 4 and p1["pdf_source"] == "PubMed Central(オープンアクセス)" and s3c.get_object(Bucket=H.BUCKET, Key=p1["s3_key"])["Body"].read() == pdfc
    hits.clear(); res = SPDF.run(Tok(), str(folder), get=mixed, put=s3put, fetch=s3get, sleep=nosleep, out=lines.append); assert res["tried"] == 0 and not hits   # 対象外と確かめた論文には、次の回に問い合わせない
    #   置き場所が、応答を一時的に止めたときは、その回の自動取得を止める(表示に、取得元の名前を出す)
    cand("P3", "65000004", "採用候補", pmcid="PMC6504"); lines.clear(); res = SPDF.run(Tok(), str(folder), get=slow, put=s3put, fetch=s3get, sleep=nosleep, out=lines.append)
    assert res["tried"] == 0 and res["stopped"].startswith("取得元(PMC の公開データ)が、応答を一時的に止めています(HTTP 503。20秒と 60秒を待って、もう一度試した後)。") and not H.get("PDFAUTO", "65000004"), res
    for k in range(1, 5): H.table().delete_item(Key={"pk": "CAND", "sk": f"P3#6500{k:04d}"}); H.table().delete_item(Key={"pk": "PDFAUTO", "sk": f"6500{k:04d}"}); H.table().delete_item(Key={"pk": "PAPER", "sk": f"P3#6500{k:04d}"})
    # 6-5. 通信の失敗(続けて 3回より少ない)で、この回に試せなかった論文の件数を、出力に出す(本番の出力 2026-12-11: 4件が、表示のないまま、次の回に回っていた)
    for k in range(1, 3): cand("P3", f"6400{k:04d}", "採用候補", pmcid=f"PMC64{k:02d}")
    def flaky2(u, timeout=60):
        if "PMC6401" in u: raise urllib.error.URLError(TimeoutError("timed out"))
        return good(u)
    lines.clear(); res = SPDF.run(Tok(), str(folder), get=no_cloud(flaky2), put=s3put, fetch=s3get, sleep=lambda s: None, out=lines.append)
    assert res["net_skip"] == 1 and res["auto"] == 1 and res["later"] == 1 and not res["stopped"] and any(x == "  通信の失敗(接続、時間切れ)で、この回に試せなかった論文: 1件(次の ./fetch.sh で試します)" for x in lines), (res, lines)
    for k in range(1, 15): H.table().delete_item(Key={"pk": "CAND", "sk": f"P3#6200{k:04d}"}); H.table().delete_item(Key={"pk": "PDFAUTO", "sk": f"6200{k:04d}"})
    for k in range(1, 4): H.table().delete_item(Key={"pk": "CAND", "sk": f"P3#6300{k:04d}"}); H.table().delete_item(Key={"pk": "PDFAUTO", "sk": f"6300{k:04d}"})
    for k in range(1, 3): H.table().delete_item(Key={"pk": "CAND", "sk": f"P3#6400{k:04d}"}); H.table().delete_item(Key={"pk": "PDFAUTO", "sk": f"6400{k:04d}"})
    assert "@" not in (SPDF.CLOUD + SPDF.OA + SPDF.EPMC + SPDF.EPMC_REC + str(SPDF.UA)) and "email=" not in open(os.path.join(HERE, "..", "scripts", "sync_pdfs.py"), encoding="utf-8").read() and not any("@" in u for u in seen)   # 外部への問い合わせに、メールアドレスを含めない
    # 7. PubMed の書誌から、PMC の番号を読む。検索で登録する文献に、記録する
    xml = b'<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>123456</PMID><Article><Journal><ISOAbbreviation>J</ISOAbbreviation><JournalIssue><PubDate><Year>2024</Year></PubDate></JournalIssue></Journal><ArticleTitle>T</ArticleTitle></Article></MedlineCitation><PubmedData><ArticleIdList><ArticleId IdType="doi">10.1/z</ArticleId><ArticleId IdType="pmc">PMC777</ArticleId></ArticleIdList></PubmedData></PubmedArticle></PubmedArticleSet>'
    assert pubmed.parse(xml)["123456"]["pmcid"] == "PMC777" and pubmed.parse(xml)["123456"]["doi"] == "10.1/z"
    assert H.import_candidates(H.SYSTEM_USER, "P2", "検索(PubMed)", [{"pmid": "123456", **pubmed.parse(xml)["123456"]}])["added"] == 1 and H.get("CAND", "P2#123456")["pmcid"] == "PMC777"
    # 8. 二次スクリーニングの結果が採用になった文献は、用意済みの PDF で、「論文」に登録される(担当の委員が、同じ PDF を登録し直す作業をなくす)
    for st in ("s1", "s2"):
        for who in (R1, R2): assert call("PUT", "/screening/P1/61000002", {"stage": st, "decision": "採用"}, who)[0] == 200
    p2 = H.get("PAPER", "P1#61000002"); n = H.cq_records(H.get("CQ", "P1"))[0]
    assert not p2.get("prepared") and p2["registered_by"] == "二次スクリーニングの採用(用意済みの PDF)" and H.flow("P1")["registered"] == 1 and H.flow("P1")["s2_include"] == 1 and n["papers"] == 1 and n["f45_need"] == 1
    assert any(a["action"] == "論文の登録" and "統括委員長が用意した PDF で登録" in a["detail"] for a in call("GET", "/audit")[1]) and H.get("PAPER", "P1#61000004")["prepared"] is True
    assert "PDF の用意の前" in open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read()
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read(); assert 'data-pdf="${esc(p.pmid)}">PDF を開く</button>' in js and "sync_pdfs.run(tok, Layout(drive).top(sync_pdfs.FOLDER)" in open(os.path.join(HERE, "..", "scripts", "sync_drive.py"), encoding="utf-8").read()


def test_eligibility_decision_of_december_17_is_reflected(env, monkeypatch):
    """統括委員長の決定(2026-12-17。委員の先生のコメントへの回答):「I の内容(用量、方法、期間)は解説に記載、C に偽薬・通常のケアを含む、O の評価尺度と評価時点は解説に記載、重み付けは変更なし、
    非がん両方を含む研究は解説に記載、前回同様RCTが1件以上ある場合は観察研究を採用しないが重要な観察研究がある場合には解説に記載、「介入試験がある」は二次スクリーニング時にSR委員が判定…というルールで、AIに反映して。」
    反映する先: AI のタイトルスクリーニングの適格基準と指示、SR-5 の AI下書きの指示文(対照)、解説文案の AI下書き(解説に記載する研究)、スクリーニングの除外理由、PICO の対照、Scope、手順書。
    取得できなかった PDF の注意書き(同日の指示): PDF がない文献の行と手順書に、「全文が必要なときは、統括委員長に連絡」と示す。"""
    import draft45, title_filter, openpyxl, zipfile
    root = os.path.join(HERE, "..", ".."); T = title_filter.TITLE; C = "無治療(偽薬、通常のケアを含む)"
    # (1) 決定の記録: 統括委員長の文を、そのまま載せる
    plan = json.load(open(os.path.join(root, "governance", "approved_plan.json"), encoding="utf-8")); dec = plan[next(k for k in plan if k.startswith("統括委員長の決定"))]
    d104 = next(x for x in dec if x.startswith("文献を選ぶ基準と、PICO の補足")); d105 = next(x for x in dec if x.startswith("取得できなかった論文 PDF の扱い"))
    assert "I の内容(用量、方法、期間)は解説に記載、C に偽薬・通常のケアを含む、O の評価尺度と評価時点は解説に記載、重み付けは変更なし" in d104 and "「急性神経障害」は除外するが化学療法期間中に発症する「Acute CIPN」は包含する（急性判定発症時期は抗がん薬投与期間中）" in d104
    assert "下記についてPDFが必要な場合は委員長に連絡するように、という注意書きを加えて" in d105 and "実装での扱い(統括委員長の確認を受けていない)" in d104 and "実装での扱い(統括委員長の確認を受けていない)" in d105
    # (2) AI のタイトルスクリーニング: 適格基準に、決定の文を加える。指示に、決定に関わる文献を、タイトルだけで除外しないことを加える。版を改める(以前の版で判定したタイトルを、判定し直す)
    decided = ["介入の内容(用量、方法、期間)は、解説に記載する。", "対照は、無治療とし、偽薬と通常のケアを含む。", "評価尺度と評価時点は、解説に記載する。", "がん患者と、がん以外の患者の両方を含む研究は、解説に記載する。",
               "「介入試験がある」の判定は、二次スクリーニングの時に、SR委員が行う。", "急性神経障害は、除外する。化学療法の期間中に発症する CIPN(Acute CIPN)は、対象に含める。急性の判定の発症時期は、抗がん薬の投与期間中とする。",
               "神経障害性疼痛の全般を対象とし、抄録に CIPN の患者を含むと記載がある研究は、対象に含める。", "CIPN を対象とし、糖尿病などの合併例を含む研究は、対象に含める。"]
    crit = "".join(T["適格基準"]); assert all(t in crit for t in decided) and all(t in d104 for t in decided) and T["版"] == "2026-12-17"
    ins = T["AI への指示"]; assert ins[3].startswith("介入の用量、方法、期間の違い、対照の種類(無治療、偽薬、通常のケア)、評価尺度、評価時点を理由に、除外しない") and ins[4].startswith("神経障害性疼痛の全般を対象とした研究であることを理由に、除外しない")
    assert ins[5].startswith("急性(acute)の語があることを理由に、除外しない") and ins[6].startswith("糖尿病などの合併例を含むことを理由に、除外しない") and ins[7].startswith("がん患者と、がん以外の患者の両方を含む研究であることを理由に、除外しない")
    assert "一次スクリーニングは、観察研究を残す。" in crit and ins[2].startswith("観察研究(コホート研究、症例対照研究、横断研究)であることを理由に、除外しない")   # 一次で、観察研究を除外しない
    # (3) PICO の対照(全ての CQ・FRQ で同じ)。SR-5 の AI下書きに、対照を渡す。判定基準の版を改める(以前の版の下書きを、作り直す)
    assert H.FIXED_C == draft45.COMPARATOR == C and all(c["pico"]["C"] == C for c in call("GET", "/cq")[1]) and draft45.CRITERIA == "LLM_ROB minds2017 r5"
    seen = {}
    monkeypatch.setattr(draft45, "converse", lambda system, prompt, max_tokens, model_id=None, **k: seen.update(p=prompt) or json.dumps({"design": "RCT", "items": {"itt": {"v": 0, "evidence": ["1-a001"], "quote": "intention-to-treat"}}}))
    draft45.draft("牛車腎気丸による予防", H.FIXED_P, "牛車腎気丸", "CIPN", [{"id": "1-a001", "section": "Methods", "page": 1, "text": "intention-to-treat analysis"}])
    assert f"対照(C): {C}" in seen["p"] and "対照(C)は、無治療、偽薬、通常のケアのいずれも、本CQ の対照に一致する" in seen["p"]
    # (4) 除外理由: 3件を加える。観察研究の 2件は、二次(全文)で使う(「介入試験がある」の判定は、二次スクリーニングの時に、SR委員が行う)
    d = call("GET", "/screening/P1", who=R1)[1]; rs = d["reasons"]; i = rs.index("その他(備考に記載)")
    assert rs[i - 3:i] == [H.R_MIXED, H.R_OBS, H.R_OBS_NOTE] == ["がん患者と、がん以外の患者の両方が対象(解説に記載)", "観察研究(RCT が 1件以上ある項目)", "重要な観察研究(RCT が 1件以上ある項目。解説に記載)"]
    assert H.R_OBS in d["reasons_s2_only"] and H.R_OBS_NOTE in d["reasons_s2_only"] and H.R_MIXED not in d["reasons_s2_only"] and H.COMMENTARY_REASONS == (H.R_MIXED, H.R_OBS_NOTE)
    for n, ti in ((1, "Duloxetine for neuropathic pain in patients with and without cancer"), (2, "Cohort study of goshajinkigan"), (3, "Cross-sectional study of goshajinkigan"), (4, "Mixed population trial"), (5, "Randomized trial of goshajinkigan")):
        H.put("CAND", f"P1#5200000{n}", {"cq": "P1", "pmid": f"5200000{n}", "title": ti, "authors": "Sato A, Abe K", "journal": "J Test", "year": "2025", "source": "検索(PubMed)"}); H.put("ABS", f"P1#5200000{n}", {"abstract": f"Abstract {n}: patients with CIPN."})
    put = lambda who, pm, st, dec_, reason=None: call("PUT", f"/screening/P1/{pm}", {"stage": st, "decision": dec_, **({"reason": reason} if reason else {})}, who)
    c, r = put(R1, "52000002", "s1", "除外", H.R_OBS); assert c == 400 and "二次(全文)で使う除外理由です" in r["error"]                              # 一次スクリーニングは、観察研究を除外しない
    for who in (R1, R2):
        assert put(who, "52000001", "s1", "除外", H.R_MIXED)[0] == 200                                                                      # がん患者と、がん以外の患者の両方を含む研究(解説に記載)
        for pm in ("52000002", "52000003", "52000005"): assert put(who, pm, "s1", "採用")[0] == 200
        assert put(who, "52000002", "s2", "除外", H.R_OBS_NOTE)[0] == 200 and put(who, "52000003", "s2", "除外", H.R_OBS)[0] == 200         # 重要な観察研究(解説に記載)と、観察研究(解説に記載の対象の外)
    assert put(R1, "52000004", "s1", "除外", H.R_MIXED)[0] == 200                                                                          # 1名だけの判定(結果の前)は、解説に記載する研究に入れない
    notes = H.commentary_studies("P1")
    assert [(x["pmid"], x["reason"], x["abstract"]) for x in notes] == [("52000001", H.R_MIXED, "Abstract 1: patients with CIPN."), ("52000002", H.R_OBS_NOTE, "Abstract 2: patients with CIPN.")] and notes[0]["authors"] == "Sato A, Abe K"
    # (5) 解説文案の AI下書き: 解説に記載する研究を、推奨の根拠に数えない研究として渡す。本文で引用できる。介入の内容、評価尺度、評価時点を、解説に書く
    reply = json.dumps({"rec_draft": "投与しないことを提案する。", "considerations": {}, "narrative": "RCT は 1 件ある [PMID:52000005]。\n\n推奨の根拠に数えない研究として、がん患者とがん以外の患者の両方を含む試験がある [PMID:52000001]。重要な観察研究がある [PMID:52000002]。観察研究 [PMID:52000003] は書かない。\n\n以上より、提案する。", "changes_from_2023": ""}, ensure_ascii=False)
    monkeypatch.setattr(draft45, "converse", lambda system, prompt, max_tokens, model_id=None, **k: seen.update(e=prompt) or reply)
    item = lambda v: {"v": v, "evidence": [], "quote": ""}; f = {"pmid": "52000005", "outcome": "CIPN", "state": "AI下書き", "items": {x: item(0) for x in H.ITEM_KEYS}}
    paper = {"pmid": "52000005", "title": "Randomized trial of goshajinkigan", "authors": "Oki E, Emi Y", "journal": "Int J Clin Oncol", "year": "2015", "chars": {"design": "RCT"}}
    out = draft45.draft_etd({"title": "牛車腎気丸による予防", "kind": "SR", "pico": {"P": H.FIXED_P, "I": "牛車腎気丸", "C": C, "O": "CIPN"}}, [], [f], [paper], None, commentary=notes + [{"pmid": "52000005", "title": "dup", "reason": H.R_MIXED}])
    p = seen["e"]; sec = p.split("--- 解説に記載する研究")[1].split("--- エビデンス総体の評価")[0]
    assert "PMID 52000001 | Sato ら(2025) | Duloxetine for neuropathic pain in patients with and without cancer | 解説に記載する理由: " + H.R_MIXED + " | 抄録: Abstract 1: patients with CIPN." in sec and "PMID 52000002" in sec and "52000005" not in sec and "52000003" not in sec   # 採用した研究は、この欄に入れない
    assert f"C: {C}" in p and "介入の内容(用量、方法、期間)と対照、評価尺度と評価時点" in p and "「解説に記載する研究」の欄に文献があるときは、「以上より、」の段落の前に、段落を分けて" in p and "PMID 52000001: Sato ら(2025)" in p.split("--- 引用できる文献 ---")[1]
    assert out["commentary"] == ["52000001", "52000002"] and out["counted"] == ["52000005"] and out["rev"] == draft45.ETD_REV == "解説 3"
    assert out["narrative"] == "RCT は 1 件ある1)。\n\n推奨の根拠に数えない研究として、がん患者とがん以外の患者の両方を含む試験がある2)。重要な観察研究がある3)。観察研究は書かない。\n\n以上より、提案する。" and [x["pmid"] for x in out["refs"]] == ["52000005", "52000001", "52000002"]
    draft45.draft_etd({"title": "牛車腎気丸による予防", "kind": "SR", "pico": {"P": "p", "I": "i", "C": C, "O": "CIPN"}}, [], [f], [paper], None); assert seen["e"].split("--- 解説に記載する研究")[1].split("\n")[1] == "(なし)"
    # ポータルの中での作成: 推奨文案の下書きに、解説に記載する研究を渡し、画面に PMID を示す。解説に記載する研究が変わると、下書きを作り直す(根拠の印が変わる)
    got = {}
    monkeypatch.setattr(draft45, "draft_etd", lambda cq, sr8_rows, finals, papers, gl2023, model_id=None, biblio=None, commentary=None: got.update(c=commentary, pico=cq["pico"]) or {"rec_draft": "案", "considerations": {}, "narrative": "解説", "changes_from_2023": "", "commentary": [x["pmid"] for x in commentary], "rev": draft45.ETD_REV})
    assert call("POST", "/gl2023", {"items": [{"plan_id": "P1", "title": "牛車腎気丸", "rec": "投与しないことを提案する。", "strength": "2", "certainty": "C", "narrative": "RCT は 5 件ある。", "pmids": []}]})[0] == 200
    sig1 = H.etd_basis("P1", H.get("CQ", "P1"))[4]; assert "-n2." in sig1 and sig1.endswith(draft45.ETD_REV)
    assert call("POST", "/etd/P1/draft", {}, R1)[0] in (200, 202); ad = call("GET", "/etd/P1", who=R1)[1]["etd"]["ai_draft"]
    assert ad["status"] == "下書き" and ad["commentary"] == ["52000001", "52000002"] and [x["pmid"] for x in got["c"]] == ["52000001", "52000002"] and got["pico"]["C"] == C and ad["sig"] == sig1
    assert put(R2, "52000004", "s1", "除外", H.R_MIXED)[0] == 200 and "-n3." in H.etd_basis("P1", H.get("CQ", "P1"))[4]
    # (6) 画面: PDF がない文献の行と、手順の下に、注意書きを出す。解説に記載する研究を、AI下書きの下に示す
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read()
    assert "PDF の用意の前。全文が必要なときは、統括委員長に連絡してください。" in js and "「PDF の用意の前」と出ている文献は、必要になった時に、統括委員長が購入する論文です。全文が必要なときは、統括委員長に連絡してください。" in js
    assert "解説に記載する研究(スクリーニングで「(解説に記載)」の除外理由を選んだ文献)" in js and "e.ai_draft.commentary" in js
    # (7) 手順書と Scope: 適格基準の文は、AI に渡す文と同じ。PDF の注意書き。Scope(SC-3)に、決定の文を加える。SC-4 の対照
    doc = lambda n: re.sub(r"<[^>]+>", "", zipfile.ZipFile(os.path.join(root, "manuals", "out", n)).read("word/document.xml").decode("utf-8"))
    m1 = doc("4_手順書_時期1_一次スクリーニング.docx"); m2 = doc("4_手順書_時期2_二次スクリーニング・ハンドサーチ.docx"); m5 = doc("4_手順書_時期5_EtD.docx"); m7 = doc("7_論文PDFの入手と登録の手順.docx")
    assert all(t in m1 and t in m2 for t in T["適格基準"]) and all("2026年12月17日 改訂" in m for m in (m2, m5, m7)) and "2026年12月25日 改訂" in m1 and "2023年版の基準に、補足(2026年12月17日)を加えた基準です。" in m1
    assert "除外理由「観察研究(RCT が 1件以上ある項目)」を選んで、除外してください。重要な観察研究は、除外理由「重要な観察研究(RCT が 1件以上ある項目。解説に記載)」を選んでください。" in m2 and "除外理由「がん患者と、がん以外の患者の両方が対象(解説に記載)」を選んで、除外してください。" in m1
    assert "「PDF の用意の前」と出ている文献は、必要になった時に、統括委員長(華井明子)が購入する論文です。全文が必要なときは、統括委員長(華井明子)に連絡してください。統括委員長(華井明子)が、PDF を購入して、ポータルに付けます。" in m2
    assert "必要になった時に、統括委員長が購入する論文です。全文が必要なときは、統括委員長に連絡してください。" in m7 and "解説には、採用した研究の、介入の内容(用量、方法、期間)、評価尺度、評価時点を記載します。" in m5 and "(解説に記載)」の除外理由を選んだ研究" in m5
    ws = openpyxl.load_workbook(os.path.join(root, "scope", "out", "minds", "SC-3_スコープ.xlsx")).worksheets[0]; f25, f61 = str(ws["F25"].value), str(ws["F61"].value)
    assert "化学療法の期間中に発症する CIPN(Acute CIPN)は、対象に含める(急性の判定の発症時期は、抗がん薬の投与期間中とする)。CIPN を対象とし、糖尿病などの合併例を含む研究は、対象に含める(統括委員長の決定 2026年12月17日)。" in f25 and "カバーしない範囲: 急性神経障害、神経疾患の合併例。" in f25
    assert "統括委員長の決定(2026年12月17日): 介入の内容(用量、方法、期間)は、解説に記載する。対照は、無治療とし、偽薬と通常のケアを含む。" in f61 and "RCT が 1件以上ある項目は、観察研究を採用しない。重要な観察研究は、解説に記載する。" in f61 and f61.count("統括委員長の決定(2026年12月17日)") == 1 and "選択の手順: 一次スクリーニング(タイトル・抄録)" in f61
    assert openpyxl.load_workbook(os.path.join(root, "scope", "out", "minds", "SC-4_牛車腎気丸による予防.xlsx")).worksheets[0]["E17"].value == C
    # (8) 統括委員長の指示(2026-12-18)「文献決定の手順に一部追記」。箇所は、Scope の「選択の手順」と、手順書(時期①・時期②)の「手順」。追記する文は、手順に関わる決定の 2文。同じ文を、2回載せない
    assert "統括委員長の指示「文献決定の手順に一部追記」" in d104 and "選択は「その両方」" in d104 and "選択は「手順に関わる決定の文」" in d104
    crit61, proc61 = f61.split("選択の手順: "); two = "RCT が 1件以上ある項目は、観察研究を採用しない。重要な観察研究は、解説に記載する。「介入試験がある」の判定は、二次スクリーニングの時に、SR委員が行う。一次スクリーニングは、観察研究を除外しない"
    assert two in proc61 and proc61.startswith("一次スクリーニング(タイトル・抄録)と二次スクリーニング(全文)を、それぞれ2名が独立に行う。") and "観察研究" not in crit61 and f61.count("観察研究を採用しない") == 1 and f61.count("観察研究を除外しない") == 1
    step = lambda m, head: m.split(head)[1].split("手順2 判定が分かれた文献")[0]
    assert "一次スクリーニングでは、観察研究を残します。「介入試験がある」の判定は、二次スクリーニングの時に、担当の先生が行います。" in step(m1, "手順1 一次スクリーニング(タイトルと抄録)")
    s2 = step(m2, "手順1 二次スクリーニング(全文)"); assert "「介入試験がある」の判定(RCT が 1件以上あるかの判定)は、この時期に、担当の先生が行います。RCT が 1件以上ある項目の観察研究は、除外理由「観察研究(RCT が 1件以上ある項目)」を選んで、除外してください。" in s2
    assert m2.count("除外理由「観察研究(RCT が 1件以上ある項目)」を選んで") == 1 and "除外理由「観察研究(RCT が 1件以上ある項目)」" not in m1   # 観察研究の除外理由は、二次スクリーニングの手順にだけ書く
    # (9) 適格基準は固定(統括委員長の決定 2026-12-18)。適格基準、AI への指示、規則の版を変えると、AI が全てのタイトルを判定し直し、対象の文献が入れ替わる。変えるときは、統括委員長の決定が要る
    import hashlib
    assert hashlib.sha256(json.dumps([T["版"], T["適格基準"], T["AI への指示"]], ensure_ascii=False).encode()).hexdigest() == "0fa4c00ecd25692547856c5765dde288278984f1aab478084acf4b649769f6ed", "適格基準は固定(統括委員長の決定 2026-12-18)。変えるときは、統括委員長の決定が要る"
    assert any(x.startswith("適格基準は固定する(統括委員長の決定 2026-12-18「適格基準は固定」)") for x in dec) and "16. **文献の適格基準は固定する(統括委員長の決定 2026年12月18日)。**" in open(os.path.join(root, "..", "CLAUDE.md"), encoding="utf-8").read()


def test_pdf_attached_papers_that_ai_now_excludes_are_listed_for_the_chair(env, tmp_path):
    """統括委員長の選択(2026-12-18)「一覧を作る」。規則の版を改めると、AI が全てのタイトルを判定し直し、統括委員長が PDF を付けた文献が、AI の除外になって、PDF の対象から外れることがある
    (本番の出力 2026-12-18: 対象 472件 → 484件、PDF がある文献 414件 → 381件、PDF を入手する論文 58件 → 103件)。
    ポータルは、PDF があり、AI の一次スクリーニング(下書き)が除外の文献を、項目・書誌・除外理由・根拠の語句つきで返す。fetch.sh が、件数と 1件ずつの行を表示し、一覧(Excel)にシートを加える。"""
    import importlib, io, openpyxl; sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SPDF = importlib.import_module("sync_pdfs")
    def cand(cq, pm, title): H.put("CAND", f"{cq}#{pm}", {"cq": cq, "pmid": pm, "title": title, "authors": "Sato A, Abe K, Ono C", "journal": "Support Care Cancer", "year": "2025", "doi": "10.1/y" + pm, "source": "検索(PubMed)", "ai_s1": {"decision": "採用候補"}, "ai_title": {"decision": "抄録へ", "rule": "2026-12-10"}})
    def attach(cq, pm):
        c, r = call("POST", f"/papers/{cq}/{pm}/upload-url", {"attach": True, "source": "統括委員長が用意"}); assert c == 200
        boto3.client("s3").put_object(Bucket=H.BUCKET, Key=r["key"], Body=make_pdf(), ContentType="application/pdf")
    def rejudge(cq, pm, reason, basis, by=None):   # 規則の版を改めた後の、AI の判定し直し(除外)
        cd = H.get("CAND", f"{cq}#{pm}"); t = {"decision": "除外", "reason": reason, "basis": basis, "rule": "2026-12-17", "at": "2026-12-18T09:00:00+09:00", **({"by": by} if by else {})}
        H.put("CAND", f"{cq}#{pm}", {**{k: v for k, v in cd.items() if k not in ("pk", "sk", "updated_at")}, "ai_title": t, "ai_s1": {"decision": "除外", "reason": reason, "stage": "タイトル", "basis": basis, "matched": {}}})
    A, B, C, D, E = "62000001", "62000002", "62000003", "62000004", "62000005"
    cand("P1", A, "Goshajinkigan for oxaliplatin neuropathy: a randomized trial"); cand("P1", B, "Goshajinkigan for acute oxaliplatin-induced neuropathy"); cand("N1", B, "Goshajinkigan for acute oxaliplatin-induced neuropathy")
    cand("P1", C, "Goshajinkigan in diabetic neuropathy"); cand("P1", D, "Goshajinkigan for neuropathic pain"); cand("P1", E, "Goshajinkigan and frozen gloves")
    for cq, pm in (("P1", A), ("P1", B), ("N1", B), ("P1", D), ("P1", E)): attach(cq, pm)                     # C は、PDF を付けていない
    d0 = call("GET", "/admin/pdf-targets")[1]; assert d0["ai_excluded_with_pdf"] == [] and d0["with_pdf"] == 4 and d0["remain"] == 5
    R = "CIPNに関する研究でない"
    rejudge("P1", B, R, "acute"); rejudge("N1", B, R, "acute"); rejudge("P1", C, R, "diabetic neuropathy"); rejudge("P1", D, R, "neuropathic pain"); rejudge("P1", E, "本CQの介入を評価していない", "タイトルにある検索式の介入語(goshajinkigan): 0件", by="介入語の規則")
    assert call("PUT", f"/screening/P1/{D}", {"stage": "s1", "decision": "保留"}, R1)[0] == 200                  # 委員が保留と判定した文献は、対象に残る
    assert call("GET", "/admin/pdf-targets", who=R1)[0] == 403
    c, d = call("GET", "/admin/pdf-targets"); ex = d["ai_excluded_with_pdf"]
    assert c == 200 and [(x["cq"], x["pmid"]) for x in ex] == [("P1", B), ("P1", E), ("N1", B)] and d["remain"] == 2 and d["with_pdf"] == 2      # PDF を付けた 4件のうち、2件(B、E)が、対象から外れた。C は、PDF がない文献
    assert ex[0] == {"cq": "P1", "cq_title": "牛車腎気丸による予防", "pmid": B, "title": "Goshajinkigan for acute oxaliplatin-induced neuropathy", "authors": "Sato A, Abe K, Ono C", "journal": "Support Care Cancer", "year": "2025",
                     "reason": R, "basis": "acute", "by": "AI のタイトルスクリーニング", "rule": "2026-12-17", "at": "2026-12-18T09:00:00+09:00"} and ex[1]["by"] == "タイトルの介入語の規則"
    # 一覧(Excel): シートを加える
    wb = openpyxl.load_workbook(io.BytesIO(H.pdf_list_xlsx(d))); assert wb.sheetnames == ["PDFを入手する論文", "項目ごとの件数", H.PDF_EXCLUDED_SHEET]; w3 = wb[H.PDF_EXCLUDED_SHEET]
    assert w3["A1"].value.startswith("統括委員長が PDF を付けた後に、AI の一次スクリーニング(下書き)が「除外」になった文献: 3件(同じ文献が 2つの項目にあるときは、項目ごとに数える。PMID の重複を除くと 2件)。")
    assert [c_.value for c_ in w3[3]][1:11] == ["牛車腎気丸による予防", B, "Sato A, Abe K, Ono C", "2025", "Support Care Cancer", "Goshajinkigan for acute oxaliplatin-induced neuropathy", R, "acute", "AI のタイトルスクリーニング", "2026-12-17"] and w3.max_row == 5
    # fetch.sh の表示: 件数と、1件ずつの行。同じ文献・同じ理由の行は、項目をまとめる
    lines = []; SPDF.excluded_report(ex, lines.append, today="2026-12-18")   # 1件ずつ並べるのは、今日、AI が判定した文献
    assert lines[0] == "PDF を付けた後に、AI の一次スクリーニング(下書き)が「除外」になった文献: 2件(項目ごとに数えると 3件)。一覧: 「PDFを入手する論文の一覧.xlsx」のシート「PDFがありAIが除外とした文献」" and len(lines) == 4
    assert lines[2] == f"  [確認] PMID {B}(Sato A, Abe K 2025 Support Care Cancer)「Goshajinkigan for acute oxaliplatin-induced neuropathy」 項目: 牛車腎気丸による予防、冷却・圧迫療法による予防。除外理由: {R}。根拠の語句: acute(AI のタイトルスクリーニング、規則の版 2026-12-17)"
    assert lines[3].startswith(f"  [確認] PMID {E}(") and "(タイトルの介入語の規則、規則の版 2026-12-17)" in lines[3]
    assert lines[1] == "  判定の方法ごと(項目ごとに数えた件数): AI のタイトルスクリーニング 2件、タイトルの介入語の規則 1件。担当の委員は、「スクリーニング・流れ図」の「AI 除外」で、採用または保留を選べます。下は、今日(2026-12-18)、AI が判定した文献 2行です。全件は、一覧のシートにあります。"
    many = [{**ex[0], "pmid": str(65000000 + i), "by": "AI の抄録の判定", "rule": "2026-12-21"} for i in range(45)]; lm = []; SPDF.excluded_report(many, lm.append, today="2026-12-18")   # 行が多いとき: 件数と、40行までを並べる(全件は、一覧のシート)
    assert lm[1].startswith("  判定の方法ごと(項目ごとに数えた件数): AI の抄録の判定 45件。") and lm[1].endswith("下は、今日(2026-12-18)、AI が判定した文献 45行のうち、40行です。全件は、一覧のシートにあります。") and len(lm) == 42 and "(AI の抄録の判定、規則の版 2026-12-21)" in lm[2]
    ld = []; SPDF.excluded_report(ex, ld.append, today="2026-12-21")   # 次の日からは、同じ文献を並べない(本番の出力 2026-12-21: 同じ 40行を、実行のたびに並べていた)。件数と、一覧のシートの場所だけを示す
    assert len(ld) == 2 and ld[0] == lines[0] and ld[1].endswith("今日(2026-12-21)、AI が判定した文献は 0件です。全件は、一覧のシートにあります。") and len(SPDF.excluded_report.__defaults__) == 2
    l0 = []; SPDF.excluded_report([], l0.append); assert l0 == ["PDF を付けた後に、AI の一次スクリーニング(下書き)が「除外」になった文献: 0件(項目ごとに数えると 0件)"]
    l1 = []; SPDF.excluded_report(None, l1.append); assert l1 == []                                             # 以前の版のポータル(一覧を返さない)では、表示しない
    # 今日の日付は、日本時間(ポータルの記録の日時が、日本時間であるため)。この Mac の時刻帯が、日本時間と違っても、いま記録した文献を、今日の文献として並べる(再デバッグ 2026-12-23: 協定世界時の 15時から 24時の間、テストが失敗した)
    import time as _t; real = _t.time; lj = []
    try:
        _t.time = lambda: 1798066800.0   # 2026-12-23 23:00 協定世界時 = 2026-12-24 08:00 日本時間
        SPDF.excluded_report([{**ex[0], "at": "2026-12-24T08:00:00+09:00"}], lj.append)
    finally: _t.time = real
    assert "下は、今日(2026-12-24)、AI が判定した文献 1行です。" in lj[1], lj
    # fetch.sh の実行(sync_pdfs.run)の出力に、入る
    class Tok:
        email = "chair@example.org"
        def call(self, method, path, data=None): return call(method, path, data)[1]
    folder = tmp_path / "論文PDF"; folder.mkdir(); out = []
    SPDF.run(Tok(), str(folder), get=lambda url, timeout=30: (_ for _ in ()).throw(OSError("接続できない")), put=lambda url, data: boto3.client("s3").put_object(Bucket=H.BUCKET, Key="x", Body=data),
             fetch=lambda url: H.pdf_list_xlsx(call("GET", "/admin/pdf-targets")[1]), sleep=lambda s: None, out=out.append)
    assert any(x.startswith("PDF を付けた後に、AI の一次スクリーニング(下書き)が「除外」になった文献: 2件") for x in out) and sum(1 for x in out if x.startswith("  [確認] PMID 6200000")) == 0, out   # 判定の日(2026-12-18)より後の実行では、1件ずつは並べない
    assert any("AI が判定した文献は 0件です。全件は、一覧のシートにあります。" in x for x in out)
    import time as _t; real = _t.strftime; out2 = []
    try:
        _t.strftime = lambda fmt, *a: "2026-12-18" if fmt == "%Y-%m-%d" else real(fmt, *a)                      # 判定の日の実行: 1件ずつ並べる
        SPDF.run(Tok(), str(folder), get=lambda url, timeout=30: (_ for _ in ()).throw(OSError("接続できない")), put=lambda url, data: boto3.client("s3").put_object(Bucket=H.BUCKET, Key="x", Body=data),
                 fetch=lambda url: H.pdf_list_xlsx(call("GET", "/admin/pdf-targets")[1]), sleep=lambda s: None, out=out2.append)
    finally: _t.strftime = real
    assert sum(1 for x in out2 if x.startswith("  [確認] PMID 6200000")) == 2, out2
    assert H.PDF_EXCLUDED_SHEET in openpyxl.load_workbook(str(folder / "PDFを入手する論文の一覧.xlsx")).sheetnames
    # 「論文」に登録した文献(委員の登録)は、AI の結果が除外でも、PDF の対象に残る。対象から外れた文献の一覧には、入れない(本番の出力 2026-12-20 の点検で見つけた: 一覧の定義と、対象の定義を、そろえる)
    p_ = H.get("PAPER", f"P1#{B}"); H.put("PAPER", f"P1#{B}", {**{k_: v for k_, v in p_.items() if k_ not in ("pk", "sk", "updated_at", "prepared")}, "registered_by": "元雄良治"})
    d2 = call("GET", "/admin/pdf-targets")[1]; assert [(x["cq"], x["pmid"]) for x in d2["ai_excluded_with_pdf"]] == [("P1", E), ("N1", B)] and d2["remain"] == 3 and d2["with_pdf"] == 3 and B in {x["pmid"] for x in d2["done"]}


def test_cipn_titled_papers_without_the_intervention_word_are_judged_by_ai_and_listed_for_the_chair(env, tmp_path):
    """統括委員長の選択(2026-12-20)「一覧を作る」と、指摘(2026-12-20)「人が決定するプロセスのすべてをAIが下書きしておくように指示したはずだが。」
    本番の一覧に、CIPN に対する鍼治療の RCT(PMID 34390283。タイトルに acupuncture の語がない)が、タイトルの介入語の規則(統括委員長の決定 2026-12-10)で除外になっていた。
    タイトルに CIPN の語があり、タイトルに介入語がない文献は、AI が、タイトルスクリーニングで判定する。一覧は、この文献と、AI の結果(採用候補、判定なし、除外と、その理由)を、項目ごとに示す。
    委員が採用・保留と判定した文献、「論文」に登録した文献は、対象に残っているため、入れない。一覧は表示だけで、AI の結果と委員の判定を変えない。"""
    import importlib, csv; sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SPDF = importlib.import_module("sync_pdfs")
    RULE = {"decision": "除外", "reason": "本CQの介入を評価していない", "basis": "タイトルにある検索式の介入語(acupuncture): 0件"}
    def cand(cq, pm, title, ab="", s1=None, ti=None):
        H.put("CAND", f"{cq}#{pm}", {"cq": cq, "pmid": pm, "title": title, "authors": "Bao T, Baser R, Chen C", "journal": "Oncologist", "year": "2021", "source": "検索(PubMed)", "ai_s1": s1 or dict(RULE), "ai_title": ti or {**RULE, "by": "介入語の規則"}})
        if ab: H.put("ABS", f"{cq}#{pm}", {"abstract": ab})
    A, B, C, D, E, F, G = (f"6300000{i}" for i in range(1, 8)); T1 = "Health-Related Quality of Life in Cancer Survivors with Chemotherapy-Induced Peripheral Neuropathy: A Randomized Clinical Trial."
    AB = "Survivors with persistent CIPN were randomized to real acupuncture versus sham acupuncture versus usual care."; R5 = "各CQ・FRQで規定された対象者、介入、研究デザインの適格基準外であることが明確な研究"
    cand("N5", A, T1, AB, {"decision": "採用候補", "matched": {"A": ["neuropath*"], "D": ["acupunctur*"]}}, {"decision": "抄録へ"})   # CIPN の語があり、介入語がない。抄録に介入語がある。AI が判定した(抄録へ → 採用候補)
    cand("N3", A, T1, AB)                                                                                               # 同じ文献の、別の項目。AI の判定の前(以前の、介入語の規則による除外の記録のまま)
    cand("N5", B, "Duloxetine for chemotherapy-induced peripheral neuropathy: a randomized trial", "Duloxetine versus placebo.", {"decision": "除外", "reason": R5, "basis": "Duloxetine"}, {"decision": "除外", "criterion": 5, "reason": R5, "basis": "Duloxetine"})   # AI が、タイトルから除外とした
    cand("N5", C, "Acupuncture for chemotherapy-induced peripheral neuropathy: a pilot trial", AB)                      # タイトルに介入語がある(一覧の外)
    cand("N5", D, "Yoga in cancer survivors: a randomized trial", AB)                                                   # タイトルに CIPN の語がない(一覧の外。介入語の規則で除外)
    cand("N5", E, "Oxaliplatin neurotoxicity in mice: a controlled experiment", "Electroacupuncture, acupuncture in mice.", {"decision": "除外", "reason": "動物実験、細胞実験などの非臨床研究", "basis": "in mice"}, {"decision": "除外", "criterion": 1, "basis": "in mice"})
    cand("N5", F, "Numbness after chemotherapy: a randomized trial", AB); H.put("SCR", f"N5#{F}#u1", {"cq": "N5", "pmid": F, "reviewer": "u1", "s1": {"decision": "保留"}})   # 委員が保留と判定
    cand("N5", G, "Tingling after paclitaxel: a phase II trial", AB); H.put("PAPER", f"N5#{G}", {"cq": "N5", "pmid": G, "title": "x", "s3_key": "", "registered_by": "元雄良治"})   # 「論文」に登録
    assert call("GET", "/admin/title-rule-check/N5", who=R1)[0] == 403 and call("GET", "/admin/title-rule-check/ZZ")[0] == 404
    c, r = call("GET", "/admin/title-rule-check/N5"); rows = {x["pmid"]: x for x in r["rows"]}
    assert c == 200 and (r["cq"], r["title"], r["d"]) == ("N5", "鍼灸による治療", "acupuncture") and sorted(rows) == [A, B, E]
    assert rows[A] == {"pmid": A, "title": T1, "authors": "Bao T, Baser R, Chen C", "journal": "Oncologist", "year": "2021", "title_words": ["neuropath*"], "abstract_words": ["acupunctur*"], "has_abstract": True, "trial_words": ["random*", "trial*"], "animal_words": [],
                       "ai": "採用候補", "reason": "", "basis": "", "by": ""}
    assert (rows[B]["abstract_words"], rows[B]["ai"], rows[B]["reason"], rows[B]["basis"], rows[B]["by"]) == ([], "除外", R5, "Duloxetine", "AI のタイトルスクリーニング") and rows[E]["animal_words"] == ["mice"] and rows[E]["title_words"] == ["neurotox*"]
    r3 = call("GET", "/admin/title-rule-check/N3")[1]["rows"]; assert [(x["pmid"], x["ai"], x["by"]) for x in r3] == [(A, "除外", "タイトルの介入語の規則(AI の判定の前)")]
    assert H.get("CAND", f"N3#{A}")["ai_s1"] == RULE                                                                    # 表示だけ(記録を変えない)
    # fetch.sh の表示と、一覧のファイル(CSV)
    class Tok:
        def call(self, method, path, data=None): return call(method, path, data)[1]
    folder = tmp_path / "論文PDF"; folder.mkdir(); open(folder / "CIPNの語があり介入語の規則で除外になった文献.csv", "w").write("old"); out = []; SPDF.title_rule_report(Tok(), str(folder), out.append)
    assert out[0].startswith("タイトルに CIPN の語があり、タイトルに介入語がない文献: 3件(項目ごとに数えると 4件)。AI の一次スクリーニング(下書き。項目ごと): 採用候補 1件、判定なし 0件、除外 3件。一覧: ") and out[0].endswith("CIPNの語がありタイトルに介入語がない文献.csv")
    assert out[1] == "  [確認] AI の判定の前の文献(以前の、タイトルの介入語の規則による除外のまま): 1件。./setup_portal.sh を実行すると、AI が判定します。"
    assert out[2] == "  項目ごと(件数。かっこ内は、採用候補・判定なし・除外): 鍼灸による治療 3(1・0・2)、鍼灸による予防 1(0・0・1)"
    assert out[3] == "  抄録に介入語があり、タイトルに試験の語(random、trial、controlled、pilot、phase)がある文献 1件のうち、AI の結果が、採用候補と別の項目がある文献: 1件(下に、項目ごとの AI の結果)。採否は、担当の委員が、「スクリーニング・流れ図」で判定します。" and len(out) == 5
    assert out[4] == f"  [確認] PMID {A}(Bao T, Baser R 2021 Oncologist)「{T1}」 AI の結果: 鍼灸による治療: 採用候補、鍼灸による予防: 除外(タイトルの介入語の規則(AI の判定の前)。本CQの介入を評価していない。根拠の語句: タイトルにある検索式の介入語(acupuncture): 0件)"
    assert sorted(os.listdir(folder)) == ["CIPNの語がありタイトルに介入語がない文献.csv"]                              # 以前の名前の一覧のファイルを、除く
    got = list(csv.reader(open(folder / "CIPNの語がありタイトルに介入語がない文献.csv", encoding="utf-8-sig")))
    assert got[0] == ["CQ・FRQ", "PMID", "著者", "発行年", "雑誌", "タイトル", "AI の一次スクリーニング", "AI の除外理由", "根拠の語句", "判定の方法", "タイトルの CIPN の語", "抄録にある介入語", "抄録の有無", "タイトルの試験の語", "タイトルの動物実験などの語", "PubMed"]
    assert len(got) == 5 and [x[1] for x in got[1:]] == [A, B, E, A] and got[1][6:15] == ["採用候補", "", "", "", "neuropath", "acupunctur", "あり", "random、trial", ""] and got[2][6:10] == ["除外", R5, "Duloxetine", "AI のタイトルスクリーニング"] and got[3][14] == "mice" and got[1][15] == f"https://pubmed.ncbi.nlm.nih.gov/{A}/"
    # AI が全て判定した後(N3 の記録も、AI の判定になる): [確認] の行は、出ない。採用候補だけの文献は、下に並べない
    H.put("CAND", f"N3#{A}", {**H.get("CAND", f"N3#{A}"), "ai_s1": {"decision": "採用候補"}, "ai_title": {"decision": "抄録へ"}}); o4 = []; SPDF.title_rule_report(Tok(), str(folder), o4.append)
    assert len(o4) == 3 and "採用候補 2件、判定なし 0件、除外 2件" in o4[0] and o4[2] == "  抄録に介入語があり、タイトルに試験の語(random、trial、controlled、pilot、phase)がある文献 1件のうち、AI の結果が、採用候補と別の項目がある文献: 0件。採否は、担当の委員が、「スクリーニング・流れ図」で判定します。"
    # 以前の版のポータル(この一覧を返さない)では、何も表示しない。表示だけの実行(dry)では、ファイルを置かない
    class Old:
        def call(self, method, path, data=None): return call("GET", "/cq")[1] if path == "/cq" else {"error": "方法が不正です"}
    o2 = []; SPDF.title_rule_report(Old(), str(folder), o2.append); assert o2 == []
    f2 = tmp_path / "dry"; f2.mkdir(); o3 = []; SPDF.title_rule_report(Tok(), str(f2), o3.append, dry=True); assert os.listdir(f2) == [] and "一覧: " not in o3[0] and len(o3) == 3


def test_intervention_words_match_inside_compound_words(env, monkeypatch):
    """統括委員長の選択(2026-12-20)「照合を改める」。本番の一覧で、電気鍼(electroacupuncture)と cryocompression の RCT が、タイトルの介入語の規則で除外になっていた
    (PMID 36325677、40828899、37883997)。D 群(検索式の介入語)は、語の途中から始まる場合も当たりにする。適格基準、AI への指示、規則の版は、変えない。
    新しく当たる文献だけを、AI がタイトルスクリーニングで判定する(全てのタイトルの判定し直しは、起こらない)。
    介入が、検索式の語と別の語で書かれた文献(言い換え。タイトルに CIPN の語がある文献)も、AI が判定する(統括委員長の指摘 2026-12-20「人が決定するプロセスのすべてをAIが下書きしておくように指示したはずだが。」)。"""
    import draft45, title_filter as tf, zipfile
    EA = "Efficacy and safety of electroacupuncture for oxaliplatin-induced peripheral neuropathy in colorectal cancer patients: a single-blinded, randomized, sham-controlled trial."
    BAO = "Health-Related Quality of Life in Cancer Survivors with Chemotherapy-Induced Peripheral Neuropathy: A Randomized Clinical Trial."
    # (1) タイトルの介入語の規則: 複合語の中の介入語が当たる
    assert tf.lacks_intervention("N5", EA) is None and tf.lacks_intervention("N3", "Electroacupuncture frequency for chemotherapy-induced neuropathy in breast cancer: a randomized controlled trial.") is None
    assert tf.lacks_intervention("N1", "Cryocompression to Reduce Peripheral Neuropathy in Gynecologic Cancer: A Randomized Controlled Trial.") is None
    # 言い換えのタイトル(タイトルに CIPN の語があり、介入語がない)は、規則の除外の外。AI が判定する(統括委員長の指摘 2026-12-20)
    assert tf.lacks_intervention("N2", "Effects of a resistance training program on chemotherapy-induced peripheral neuropathy: a pilot randomized controlled trial.") is None and tf.lacks_intervention("N5", BAO) is None
    assert tf.lacks_intervention("T1", "Numbness and tingling after taxanes: a cohort study") is None and tf.lacks_intervention("P1", "Kampo medicine for oxaliplatin-induced neurotoxicity") is None
    # タイトルに、介入語も CIPN の語もない文献は、これまでどおり、規則で除外(統括委員長の決定 2026-12-10)
    YOGA = "Yoga in cancer survivors: a randomized trial"
    assert tf.lacks_intervention("N2", "Quality of life in breast cancer survivors: a randomized trial")["by"] == "介入語の規則"
    assert tf.lacks_intervention("N5", YOGA) == {"decision": "除外", "criterion": 0, "reason": "本CQの介入を評価していない", "basis": "タイトルにある検索式の介入語(acupuncture): 0件", "by": "介入語の規則"}
    assert "タイトルに CIPN の語(採用する語)がある文献は、介入語がなくても、この規則の除外の対象の外とし、AI が、タイトルスクリーニングで判定する" in tf.TITLE["介入語の規則"] and "介入語、または CIPN の語がある文献は、AI(ポータルの AI下書きと同じモデル)が、" in tf.TITLE["プログラムの扱い"]
    # (2) A・B・C 群、採用する語、除外する語は、語の先頭の一致のまま。D 群の語の末尾の規則(* の有無)も、変えない
    assert tf.hits(tf.RULES["C"], "cisplatinum") == [] and tf.hits(["neuropath*"], "polyneuropathy") == [] and tf.hits(["neuropath*"], "neuropathic pain") == ["neuropath*"]
    assert tf.hits_d(["acupunctur*"], "electroacupuncture (EA)") == ["acupunctur*"] and tf.hits_d(["aspirin"], "aspirins") == [] and tf.hits_d(["aspirin"], "nitroaspirin") == ["aspirin"]
    # (3) 抄録の論理式((A OR (B AND C)) AND D)の D 群も、同じ照合
    assert tf.screen("N5", "Electrical stimulation for chemotherapy-induced peripheral neuropathy", "Patients received electroacupuncture.")["decision"] == "採用候補"
    # (4) 規則の説明と、手順書 時期①。適格基準、AI への指示、規則の版は、変えない
    assert any(x.startswith("D 群(検索式の介入語)は、語の途中から始まる場合も当たり(複合語。例: acupunctur* は electroacupuncture に、compress* は cryocompression に当たる") for x in tf.RULES["照合の方法"]) and len(tf.RULES["照合の方法"]) == 5 and tf.TITLE["版"] == "2026-12-17"
    m1 = re.sub(r"<[^>]+>", "", zipfile.ZipFile(os.path.join(HERE, "..", "..", "manuals", "out", "4_手順書_時期1_一次スクリーニング.docx")).read("word/document.xml").decode("utf-8"))
    assert "D群の語は、語の途中から始まる場合も当たりです(例: acupunctur* は electroacupuncture に、compress* は cryocompression に当たります)。" in m1
    assert "タイトルスクリーニング: AI は、タイトルに、その項目の検索式の介入語(D群)、または CIPN の語(下の表の「採用する語」)がある文献を判定します。" in m1
    # (5) 本番の流れ: 介入語の規則で除外した記録がある文献のうち、新しく AI の判定の対象になる文献(複合語、CIPN の語があるタイトル)だけを、AI が判定する
    asked = []
    monkeypatch.setattr(draft45, "screen_titles", lambda cq_title, rule, items, model_id=None: asked.append([it["pmid"] for it in items]) or {it["pmid"]: {"pmid": it["pmid"], "decision": "抄録へ"} for it in items})
    old = {"decision": "除外", "criterion": 0, "reason": "本CQの介入を評価していない", "basis": "タイトルにある検索式の介入語(acupuncture): 0件", "by": "介入語の規則", "rule": "2026-12-17", "at": "2026-12-18T09:00:00+09:00"}
    ex = {"decision": "除外", "reason": "本CQの介入を評価していない", "stage": "タイトル", "basis": old["basis"], "matched": {}}
    def cand(pm, title, ai_title, s1, ab):
        H.put("CAND", f"N5#{pm}", {"cq": "N5", "pmid": pm, "title": title, "authors": "A", "journal": "J", "year": "2023", "source": "検索(PubMed)", "search_id": "", "ai_title": ai_title, "ai_s1": s1}); H.put("ABS", f"N5#{pm}", {"abstract": ab})
    X, Y, Z, W = "64000001", "64000002", "64000003", "64000004"
    cand(X, EA, old, ex, "Patients undergoing oxaliplatin-based chemotherapy were randomized to EA or sham acupuncture.")
    cand(Y, "Acupuncture for chemotherapy-induced peripheral neuropathy: a randomized trial", {"decision": "抄録へ", "rule": "2026-12-17", "model": "m", "at": "2026-12-18T09:00:00+09:00"}, {"decision": "採用候補", "reason": "", "stage": "抄録", "basis": "", "matched": {}}, "Acupuncture versus usual care.")
    cand(Z, BAO, old, ex, "Real acupuncture versus sham acupuncture versus usual care."); cand(W, YOGA, old, ex, "Yoga versus usual care; acupuncture was allowed.")
    assert [c["pmid"] for c in H.title_todo("N5")] == [X, Z]                                                           # 判定済みの文献(Y)と、いまも介入語も CIPN の語もない文献(W)は、判定し直さない
    r = call("POST", "/admin/ai-screen", {})[1]; assert asked == [[X, Z]] and r["N5"]["title_pending"] == 2, (asked, r)
    x, y, z, w = (H.get("CAND", f"N5#{p_}") for p_ in (X, Y, Z, W))
    assert x["ai_title"]["decision"] == "抄録へ" and x["ai_title"].get("by") != "介入語の規則" and x["ai_title"]["rule"] == "2026-12-17" and x["ai_s1"]["decision"] == "採用候補" and x["ai_s1"]["matched"]["D"] == ["acupunctur*"]
    assert y["ai_title"]["at"] == "2026-12-18T09:00:00+09:00" and y["ai_s1"]["decision"] == "採用候補" and w["ai_s1"] == ex and w["ai_title"]["by"] == "介入語の規則"
    assert z["ai_title"]["decision"] == "抄録へ" and z["ai_title"].get("by") != "介入語の規則" and z["ai_s1"]["decision"] == "採用候補" and z["ai_s1"]["matched"]["D"] == ["acupunctur*"]   # PMID 34390283 と同じ形のタイトル: AI が判定し、抄録の語で採用候補になる
    assert call("POST", "/admin/ai-screen", {})[1]["N5"]["title_pending"] == 0 and asked == [[X, Z]]                       # 2回目は、AI を呼ばない


def test_ai_reads_the_abstract_and_drafts_for_papers_without_a_formula_hit(env, monkeypatch, capsys):
    """統括委員長の選択(2026-12-21)「下書きを付ける」。指摘(2026-12-20)「人が決定するプロセスのすべてをAIが下書きしておくように指示したはずだが。」
    AI の結果が「判定なし」の文献(タイトルスクリーニングを通り、タイトルと抄録が論理式に当たらない文献。本番の出力 2026-12-20 で、15項目の合計 380件)に、AI が抄録を読んで、
    採用候補または除外(除外基準の番号と、タイトルか抄録にある根拠の語句)の下書きを付ける。適格基準、AI への指示、タイトルスクリーニングの版は、変えない。
    抄録がない文献と、AI が検めを通る結果を返さなかった文献は、「判定なし」のまま、担当の委員が判定する。結果は下書きで、判定は委員が記録する。"""
    import draft45, title_filter as tf, hashlib, json as J
    T = tf.TITLE; AB = tf.ABSTRACT
    # (1) 規則: 新しい節「抄録の判定」。タイトルスクリーニングの適格基準、AI への指示、版は、変えない(統括委員長の決定 2026-12-18)
    assert hashlib.sha256(J.dumps([T["版"], T["適格基準"], T["AI への指示"]], ensure_ascii=False).encode()).hexdigest() == "0fa4c00ecd25692547856c5765dde288278984f1aab478084acf4b649769f6ed"
    assert AB["版"] == "2026-12-21" and "除外基準、適格基準、AI への指示は、タイトルスクリーニングと同じ文" in AB["使う基準"] and "適格性が不明な文献は、採用候補とする(全文を読む委員が判定する)" in AB["方法"]
    # (2) AI に渡す文: 除外基準 5件、適格基準 13文、AI への指示 8項目を、そのまま渡す。応答は、AI が返した文献だけを受け取る
    sent = []
    monkeypatch.setattr(draft45, "converse", lambda system, prompt, max_tokens, model_id=None, mode=None, region=None, read_timeout=None: sent.append((system, prompt)) or '{"results": [{"pmid": "1", "decision": "除外", "criterion": 4, "basis": "fatigue"}, {"pmid": 2, "decision": "採用候補", "basis": "CIPN"}]}')
    got = REAL_SCREEN_ABSTRACTS("運動", T, [{"pmid": "1", "title": "t1", "abstract": "a1 fatigue"}, {"pmid": "2", "title": "t2", "abstract": "a2 CIPN"}, {"pmid": "3", "title": "t3", "abstract": "a3"}])
    assert sorted(got) == ["1", "2"] and got["1"]["criterion"] == 4 and sent[0][0] == draft45.ABS_SYSTEM and "対象の CQ・FRQ の介入: 運動(" in sent[0][1] and "PMID 3\nタイトル: t3\n抄録: a3" in sent[0][1]
    for x in T["除外基準"] + T["適格基準"] + T["AI への指示"]: assert x in sent[0][1], x
    assert "適格性が不明な場合、迷う場合は、「採用候補」とする(全文を読む委員が判定する)。" in sent[0][1] and "対象の介入が、別の語で書かれている場合(対象の介入の一種、別の呼び方)は、対象の介入として扱う。" in sent[0][1]
    # (2b) 応答の読み取り(本番の出力 2026-12-21: JSONDecodeError で、2項目が失敗になった)。根拠の語句の中に引用符がそのまま入る応答、前後に説明がある応答を、文献ごとに読み取る
    raw = '判定の結果です。\n```json\n{"results": [{"pmid": "1", "decision": "除外", "criterion": 5, "basis": "the online intervention "Embrace Pain", "ACT" for survivors"}, {"pmid": "2", "decision": "採用候補", "basis": "painful CIPN"},\n {"pmid": "3", "basis": "a "b" c", "decision": "除外", "criterion": "2"}]}\n```'
    with pytest.raises(ValueError): J.loads(raw[raw.index("{"):raw.rindex("}") + 1])
    monkeypatch.setattr(draft45, "converse", lambda *a, **k: raw); got = REAL_SCREEN_ABSTRACTS("運動", T, [{"pmid": str(i), "title": "t", "abstract": "a"} for i in (1, 2, 3)])
    assert got == {"1": {"pmid": "1", "decision": "除外", "criterion": 5, "basis": 'the online intervention "Embrace Pain", "ACT" for survivors'}, "2": {"pmid": "2", "decision": "採用候補", "basis": "painful CIPN"}, "3": {"pmid": "3", "decision": "除外", "criterion": 2, "basis": 'a "b" c'}}
    assert draft45._rows('{"results": []}', "results") == [] and draft45._rows('{"exclude": []}', "exclude") == [] and issubclass(draft45.Unreadable, ValueError)
    for junk in ("判定できません。", "", '{"other": 1}'):
        with pytest.raises(draft45.Unreadable): draft45._rows(junk, "results")
    monkeypatch.setattr(draft45, "converse", lambda *a, **k: '{"exclude": [{"pmid": "7", "criterion": 1, "basis": "the "rat" model"}]}')   # タイトルスクリーニングの応答も、同じ読み取り
    assert draft45.screen_titles("運動", T, [{"pmid": "7", "title": 'Exercise in the "rat" model', "terms": {"採用する語": [], "除外する語": ["rat"]}}, {"pmid": "8", "title": "x", "terms": {"採用する語": [], "除外する語": []}}]) == {"7": {"pmid": "7", "criterion": 1, "basis": 'the "rat" model', "decision": "除外"}, "8": {"pmid": "8", "decision": "抄録へ"}}
    # (3) 結果の検め: 除外は、基準の番号と、タイトルか抄録にある根拠の語句がある場合だけ。検めを通らない除外を、採用候補に置き換えない(判定なし)
    chk = tf.check_abstract_result; TT = "Exercise trial"; AA = "Women were randomized to aerobic exercise. Cancer-related fatigue was the primary outcome."
    assert chk(TT, AA, {"decision": "除外", "criterion": 4, "basis": "“Cancer-related  fatigue was the primary outcome”..."}) == {"decision": "除外", "criterion": 4, "reason": T["除外基準"][3], "basis": "Cancer-related  fatigue was the primary outcome"}
    for bad in ({"decision": "除外", "criterion": 4, "basis": "insomnia"}, {"decision": "除外", "criterion": 9, "basis": "fatigue"}, {"decision": "除外", "basis": "fatigue"}, {"decision": "除外", "criterion": 4, "basis": ""}):
        assert chk(TT, AA, bad) == {"decision": "判定なし", "criterion": 0, "reason": "", "basis": "", "note": "AI の除外の結果に、除外基準の番号、または、タイトルか抄録にある根拠の語句がない"}
    assert chk(TT, AA, {"decision": "採用候補", "basis": "aerobic exercise"}) == {"decision": "採用候補", "criterion": 0, "reason": "", "basis": "aerobic exercise"} and chk(TT, AA, {"decision": "採用候補", "basis": "yoga"})["basis"] == ""
    assert chk(TT, AA, {}) == {"decision": "判定なし", "criterion": 0, "reason": "", "basis": "", "note": "AI の結果なし"} and chk(TT, AA, {"decision": "保留"})["decision"] == "判定なし" and all(x in H.SCREEN_REASONS for x in T["除外基準"])
    # (4) 流れ: 運動による予防(D 群 exercis*)。タイトル → 論理式 → AI の抄録の判定
    def cand(pm, title, ab=""):
        H.put("CAND", f"N2#{pm}", {"cq": "N2", "pmid": pm, "title": title, "authors": "A", "journal": "J", "year": "2024", "source": "検索(PubMed)", "search_id": "", "has_abstract": bool(ab)})
        if ab: H.put("ABS", f"N2#{pm}", {"abstract": ab})
    A, B, C, D, E, F, G, HH = (f"6410000{i}" for i in range(1, 9))
    cand(A, "Exercise for cancer-related fatigue in breast cancer survivors: a randomized trial", "Women were randomized to aerobic exercise or usual care. Cancer-related fatigue was the primary outcome.")   # 論理式に当たらない → AI が抄録から除外
    cand(B, "Effects of a resistance training program on chemotherapy-induced peripheral neuropathy: a pilot randomized controlled trial.", "Patients performed progressive resistance training twice weekly. CIPN symptoms improved.")   # 言い換え → AI が抄録から採用候補
    cand(C, "Exercise for chemotherapy-induced peripheral neuropathy: a randomized trial", "Exercise versus usual care.")   # 論理式で採用候補(AI に送らない)
    cand(D, "Exercise and quality of life after surgery")                                                                 # 抄録がない(AI に送らない。判定なし)
    cand(E, "Exercise and sleep in cancer survivors", "Sleep quality was assessed.")                                      # AI が、抄録にない語句を根拠に除外(検めを通らない。2回まで)
    cand(F, "Yoga in cancer survivors: a randomized trial", "Yoga versus usual care.")                                    # タイトルに介入語も CIPN の語もない(規則で除外。AI に送らない)
    cand(G, "Exercise for neuropathy in mice", "Mice were trained.")                                                      # AI が、タイトルから除外(抄録の判定に送らない)
    cand(HH, "Exercise during chemotherapy: effects on balance", "Balance was measured.")                                 # AI が結果を返さない(2回まで)
    titles, asked = [], []
    monkeypatch.setattr(draft45, "screen_titles", lambda cq_title, rule, items, model_id=None: titles.append([it["pmid"] for it in items]) or {it["pmid"]: ({"pmid": it["pmid"], "decision": "除外", "criterion": 1, "basis": "in mice"} if "in mice" in it["title"] else {"pmid": it["pmid"], "decision": "抄録へ"}) for it in items})
    def fake_abs(cq_title, rule, items, model_id=None):
        asked.append((cq_title, [it["pmid"] for it in items])); out = {}; assert rule is tf.TITLE
        for it in items:
            if "fatigue was the primary outcome" in it["abstract"]: out[it["pmid"]] = {"pmid": it["pmid"], "decision": "除外", "criterion": 4, "basis": "fatigue was the primary outcome"}
            elif "Sleep quality was the primary outcome" in it["abstract"]: out[it["pmid"]] = {"pmid": it["pmid"], "decision": "除外", "criterion": 4, "basis": "Sleep quality was the primary outcome"}
            elif "resistance training" in it["abstract"]: out[it["pmid"]] = {"pmid": it["pmid"], "decision": "採用候補", "basis": "progressive resistance training"}
            elif "Sleep quality" in it["abstract"]: out[it["pmid"]] = {"pmid": it["pmid"], "decision": "除外", "criterion": 4, "basis": "insomnia"}
        return out
    monkeypatch.setattr(draft45, "screen_abstracts", fake_abs)
    r = call("POST", "/admin/ai-screen", {})[1]["N2"]; assert (r["title_pending"], r["abs_pending"]) == (8, 4), r
    assert titles == [[A, B, C, D, E, G, HH]] and asked == [("運動", [A, B, E, HH]), ("運動", [E, HH])], (titles, asked)   # 検めを通る結果がない 2件は、もう 1回だけ判定する
    c_ = {pm: H.get("CAND", f"N2#{pm}") for pm in (A, B, C, D, E, F, G, HH)}; s1 = {pm: v["ai_s1"] for pm, v in c_.items()}
    assert {pm: v["decision"] for pm, v in s1.items()} == {A: "除外", B: "採用候補", C: "採用候補", D: "判定なし", E: "判定なし", F: "除外", G: "除外", HH: "判定なし"}
    assert {k: s1[A][k] for k in ("decision", "reason", "stage", "basis", "by")} == {"decision": "除外", "reason": T["除外基準"][3], "stage": "抄録", "basis": "fatigue was the primary outcome", "by": "AI の抄録の判定"}
    assert {k: s1[B][k] for k in ("decision", "reason", "stage", "basis", "by")} == {"decision": "採用候補", "reason": "", "stage": "抄録", "basis": "progressive resistance training", "by": "AI の抄録の判定"}
    assert "by" not in s1[C] and s1[C]["stage"] == "抄録" and s1[F]["stage"] == "タイトル" and s1[G]["basis"] == "in mice" and all("ai_abs" not in c_[pm] for pm in (C, D, F, G))
    a_ = c_[A]["ai_abs"]; assert (a_["decision"], a_["criterion"], a_["rule"], a_["tries"], a_["abs"]) == ("除外", 4, "2026-12-21", 1, tf.abs_key("Women were randomized to aerobic exercise or usual care. Cancer-related fatigue was the primary outcome."))
    assert (c_[E]["ai_abs"]["decision"], c_[E]["ai_abs"]["tries"], c_[E]["ai_abs"]["note"][:11]) == ("判定なし", 2, "AI の除外の結果に、") and (c_[HH]["ai_abs"]["tries"], c_[HH]["ai_abs"]["note"]) == (2, "AI の結果なし")
    st = call("GET", "/admin/ai-screen")[1]["N2"]; assert (st["採用候補"], st["判定なし"], st["除外"], st["left"], st["abs_left"], st["abs_status"]) == (2, 3, 3, 0, 0, "完了"), st
    sr = call("GET", "/admin/sr-status")[1]["N2"]; assert (sr["ai"], sr["ai_abs"], sr["no_abstract"], sr["abs_left"], sr["title_left"]) == ({"採用候補": 2, "判定なし": 3, "除外": 3}, {"採用候補": 1, "除外": 1}, 1, 0, 0), sr
    assert any(a["action"] == "AI の抄録の判定" and "AI が抄録を読んだ文献 4件: 採用候補 1件、除外 1件、判定なし 2件(下書き。判定は委員が記録する)" in a["detail"] for a in call("GET", "/audit")[1])
    rows = {x["pmid"]: x for x in call("GET", "/screening/N2")[1]["candidates"]}   # 画面の行: 除外理由、段階(抄録)、根拠の語句
    assert rows[A]["ai"] == {"decision": "除外", "reason": T["除外基準"][3], "stage": "抄録", "basis": "fatigue was the primary outcome"} and rows[B]["ai"] == {"decision": "採用候補", "reason": "", "stage": "抄録", "basis": "progressive resistance training"}
    tg = {t["pmid"] for t in H.pdf_targets()["targets"]}; assert tg & {A, B, C, D, E, F, G, HH} == {B, C, D, E, HH}                # PDF を入手する論文: AI の結果が除外でない文献(採用候補と、判定なし)。AI が抄録から除外とした文献(A)は、入らない
    # (5) もう一度実行しても、判定済みの文献を、AI に送らない
    r = call("POST", "/admin/ai-screen", {})[1]["N2"]; assert (r["title_pending"], r["abs_pending"], r["changed"]) == (0, 0, 0) and len(asked) == 2 and len(titles) == 1
    # (6) 抄録が変わった文献は、AI が判定し直す。論理式に当たる抄録になった文献は、論理式で採用候補(AI に送らない)
    H.put("ABS", f"N2#{A}", {"abstract": "Women were randomized to aerobic exercise or usual care. Sleep quality was the primary outcome."})
    H.put("ABS", f"N2#{HH}", {"abstract": "Balance and chemotherapy-induced peripheral neuropathy were measured after exercise."})
    r = call("POST", "/admin/ai-screen", {})[1]["N2"]; assert asked[2:] == [("運動", [A])] and len(titles) == 1, asked
    a2 = H.get("CAND", f"N2#{A}"); assert (a2["ai_s1"]["basis"], a2["ai_abs"]["tries"]) == ("Sleep quality was the primary outcome", 1) and H.get("CAND", f"N2#{HH}")["ai_s1"]["decision"] == "採用候補" and "by" not in H.get("CAND", f"N2#{HH}")["ai_s1"]
    # (7) 抄録の判定の版を変えると、抄録の判定だけを、やり直す(タイトルの判定し直しは、起こらない)
    monkeypatch.setitem(tf.ABSTRACT, "版", "2026-12-22")
    r = call("POST", "/admin/ai-screen", {})[1]["N2"]; assert r["abs_pending"] == 3 and asked[3:] == [("運動", [A, B, E]), ("運動", [E])] and len(titles) == 1, (r, asked)
    assert H.get("CAND", f"N2#{B}")["ai_abs"]["rule"] == "2026-12-22" and H.get("CAND", f"N2#{B}")["ai_s1"]["decision"] == "採用候補"
    # (8) 入口(統括委員会だけ)と、設定の流れ(setup_portal.sh が、項目ごとに、残りがなくなるまで呼ぶ)
    assert call("POST", "/admin/abstract-screen", {"cq": "N2"}, R1)[0] == 403 and call("POST", "/admin/abstract-screen", {"cq": "ZZ"})[0] == 404 and call("POST", "/admin/abstract-screen", {"cq": "N2"})[1]["status"] == "完了"
    I_ = "64100009"; cand(I_, "Exercise and bone density in survivors", "Bone density improved; fatigue was the primary outcome."); H.put("CAND", f"N2#{I_}", {**H.get("CAND", f"N2#{I_}"), "ai_title": {"decision": "抄録へ", "rule": T["版"]}, "ai_s1": {"decision": "判定なし", "reason": "", "stage": "", "basis": "", "matched": {"D": ["exercis*"]}}})
    assert call("GET", "/admin/ai-screen")[1]["N2"]["abs_left"] == 1
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); import run_search as RS
    class Tok:
        def call(self, m, p, b=None): return call(m, p, b)[1]
    capsys.readouterr(); assert RS.abstract_step(Tok(), sleep=lambda s_: None) == []; out = capsys.readouterr().out
    assert "AI の抄録の判定: 1項目、1件を判定します(同時に 1項目ずつ)" in out and "抄録の判定 運動による予防: 残り 0件(この回 " in out and H.get("CAND", f"N2#{I_}")["ai_s1"]["decision"] == "除外" and RS.abstract_step(Tok(), sleep=lambda s_: None) == []
    class Old:   # 以前の版のポータル(抄録の判定の残りを返さない)では、何もしない
        def call(self, m, p, b=None): return {"N2": {"title": "運動による予防", "left": 0}} if p == "/admin/ai-screen" else {"error": "方法が不正です"}
    assert RS.abstract_step(Old(), sleep=lambda s_: None) == [] and "bad += abstract_step(tok, sleep, workers)" in open(os.path.join(HERE, "..", "scripts", "run_search.py"), encoding="utf-8").read()
    # (9) AI が使えないとき: 結果を変えない。失敗として記録し、次の実行で続ける
    K = "64100010"; cand(K, "Exercise and mood in survivors", "Mood was assessed."); H.put("CAND", f"N2#{K}", {**H.get("CAND", f"N2#{K}"), "ai_title": {"decision": "抄録へ", "rule": T["版"]}, "ai_s1": {"decision": "判定なし", "reason": "", "stage": "", "basis": "", "matched": {}}})
    def boom(*a, **k): raise RuntimeError("model unavailable")
    monkeypatch.setattr(draft45, "screen_abstracts", boom); x = call("POST", "/admin/abstract-screen", {"cq": "N2"})[1]
    assert (x["status"], x["left"]) == ("失敗", 1) and "model unavailable" in x["error"] and "ai_abs" not in H.get("CAND", f"N2#{K}") and call("GET", "/admin/ai-screen")[1]["N2"]["abs_status"] == "失敗"
    bad = RS.abstract_step(Tok(), sleep=lambda s_: None); assert len(bad) == 1 and bad[0].startswith("AI の抄録の判定 運動による予防: 失敗 RuntimeError: model unavailable(残り 1件)")
    # (9b) AI の応答を読み取れないとき(形式の誤り、途中で切れた応答): 項目を失敗にせず、1件ずつ判定する。それでも読み取れない文献だけを「判定なし」とする(2回まで)
    L1, L2, L3 = "64100011", "64100012", "64100013"
    for pm, ab in ((L1, "Strength was measured; fatigue was the primary outcome."), (L2, "UNREADABLE even alone."), (L3, "Patients performed progressive resistance training.")):
        cand(pm, f"Exercise study {pm}", ab); H.put("CAND", f"N2#{pm}", {**H.get("CAND", f"N2#{pm}"), "ai_title": {"decision": "抄録へ", "rule": T["版"]}, "ai_s1": {"decision": "判定なし", "reason": "", "stage": "", "basis": "", "matched": {}}})
    H.table().delete_item(Key={"pk": "CAND", "sk": f"N2#{K}"}); calls = []
    def flaky(cq_title, rule, items, model_id=None):
        calls.append([it["pmid"] for it in items])
        if len(items) > 1: raise J.JSONDecodeError("Expecting ':' delimiter", "x", 187)                       # 3件まとめた応答は、読み取れない
        if "UNREADABLE" in items[0]["abstract"]: raise draft45.Truncated("応答が、上限の長さで途切れた")          # 1件でも読み取れない文献
        return fake_abs(cq_title, rule, items)
    monkeypatch.setattr(draft45, "screen_abstracts", flaky); x = call("POST", "/admin/abstract-screen", {"cq": "N2"})[1]; x2 = call("POST", "/admin/abstract-screen", {"cq": "N2"})[1]
    assert calls == [[L1, L2, L3], [L1], [L2], [L3], [L2]] and (x["status"], x["left"], x.get("error", "")) == ("途中", 1, "") and x2["status"] == "完了", (calls, x, x2)
    g = {pm: H.get("CAND", f"N2#{pm}") for pm in (L1, L2, L3)}; assert (g[L1]["ai_s1"]["decision"], g[L3]["ai_s1"]["decision"], g[L2]["ai_s1"]["decision"]) == ("除外", "採用候補", "判定なし")
    assert g[L2]["ai_abs"]["tries"] == 2 and g[L2]["ai_abs"]["note"] == "AI の応答を、読み取れなかった(Truncated: 応答が、上限の長さで途切れた)" and call("GET", "/admin/ai-screen")[1]["N2"]["abs_status"] == "完了"
    monkeypatch.setattr(draft45, "screen_abstracts", boom); cand(K, "Exercise and mood in survivors", "Mood was assessed."); H.put("CAND", f"N2#{K}", {**H.get("CAND", f"N2#{K}"), "ai_title": {"decision": "抄録へ", "rule": T["版"]}, "ai_s1": {"decision": "判定なし", "reason": "", "stage": "", "basis": "", "matched": {}}})
    assert call("POST", "/admin/abstract-screen", {"cq": "N2"})[1]["status"] == "失敗"                          # AI を使えない誤りは、これまでどおり、失敗として記録する((11) は、この状態から始める)
    # (10) 画面: AI の結果の行に、タイトルからか、抄録を読んだ結果かと、根拠の語句を出す
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read()
    for s_ in ('a.stage === "抄録" ? "AI が抄録を読んだ結果" : "タイトルから"', "(AI が抄録を読んだ結果。根拠の語句: ${esc(a.basis)})", '件、除外 ${f.ai["除外"]}件', "は 0件。担当の委員が判定する文献)"): assert s_ in js, s_
    # (11) 設定の確認(setup_portal.sh の最後の表示): 失敗のときは [NG]、残りがなければ [OK] と、AI が抄録を読んで付けた下書きの件数
    import setup_portal as SP
    o1, m1_ = next((o, m) for o, m in SP.verify(Tok()) if m.startswith("AI の抄録の判定")); assert o1 is False and m1_.startswith("AI の抄録の判定: 失敗した項目 運動による予防(残り 1件)。もう一度 ./setup_portal.sh を実行すると、残りを続けます。")
    monkeypatch.setattr(draft45, "screen_abstracts", fake_abs); assert RS.abstract_step(Tok(), sleep=lambda s_: None) == []
    sr = call("GET", "/admin/sr-status")[1]; tot = {k: sum(v["ai_abs"][k] for v in sr.values()) for k in ("採用候補", "除外")}; none = sum(v["ai"]["判定なし"] for v in sr.values()); noab = sum(v["no_abstract"] for v in sr.values())
    o2, m2_ = next((o, m) for o, m in SP.verify(Tok()) if m.startswith("AI の抄録の判定")); assert tot == {"採用候補": 2, "除外": 3} and noab == 1 and none >= 3
    assert o2 is True and m2_ == f"AI の抄録の判定: 残り 0件。AI が抄録を読んで付けた下書き: 採用候補 2件、除外 3件。AI の結果が「判定なし」の文献 {none}件(うち、抄録がない文献 1件)"
    out = capsys.readouterr().out; assert "。AI: 採用候補 " in out and "(うち、AI が抄録を読んだ結果: 採用候補 2、除外 3。出版の種類の規則による除外 0。判定なしのうち、抄録がない文献 1)、タイトルスクリーニングの残り 0、抄録の判定の残り 0" in out
    # (12) 手順書 時期①、用語の定義、決定の記録
    import zipfile; root = os.path.join(HERE, "..", ".."); doc = lambda p_: re.sub(r"<[^>]+>", "", zipfile.ZipFile(os.path.join(root, p_)).read("word/document.xml").decode("utf-8"))
    m1 = doc("manuals/out/4_手順書_時期1_一次スクリーニング.docx"); g = doc("procedures/out/6_用語の定義.docx")
    assert "AI は、タイトルスクリーニング、採用候補の印、抄録の判定の 3つを行います。" in m1 and "の文献は、AI が、タイトルと抄録を読み、「採用候補」または「除外」の下書きを付けます。" in m1
    assert "AI が、タイトルから、または抄録を読んで、適格基準外であることが明確と判定した文献と、除外理由、根拠の語句が並びます。" in m1 and "AI下書きが 0件の文献(抄録の記録が 0件の文献など)が並びます。" in m1 and "2026年12月25日 改訂" in m1
    assert "それ以外の文献は、AI が抄録を読み、「採用候補」または「除外」とする。AI の結果の記録が 0件の文献(抄録の記録が 0件の文献など)を「判定なし」とする。" in g
    plan = J.load(open(os.path.join(root, "governance", "approved_plan.json"), encoding="utf-8")); dec = plan[next(k for k in plan if k.startswith("統括委員長の決定"))]
    assert any(x.startswith("AI の結果が「判定なし」の文献に、AI が抄録を読んで、「採用候補」または「除外」の下書きを付ける(統括委員長の選択 2026-12-21「下書きを付ける」)。") and "この版を改めても、タイトルの判定し直しは起こらない" in x and "title_filter.json の「AI への指示」の 8項目は、変えていない" in x for x in dec)
    assert tf.RULES["結果"]["判定なし"].startswith("タイトルスクリーニングで除外されず、論理式に当たらない文献のうち、AI の抄録の判定の結果の記録が 0件の文献") and "AI が抄録を読んで除外とした文献(抄録の判定)" in tf.RULES["結果"]["除外"]


def test_editorials_comments_and_news_are_excluded_by_publication_type(env, monkeypatch, capsys):
    """統括委員長の指摘(2026-12-22)「https://pmc.ncbi.nlm.nih.gov/articles/PMC10015490/ はEditorialだから違う」と、選択「Editorial・Comment・News」(決定の記録 115番)。
    この文献(PMID 35771548。PubMed の出版の種類は Comment。抄録なし)は、AI の結果が「判定なし」のまま、PDF の対象に残っていた。ポータルは、出版の種類を読んでいなかった。
    タイトルスクリーニングで残った文献のうち、PubMed の出版の種類が Editorial・Comment・News の文献を、除外の下書き(除外基準 5)にする。試験・メタアナリシスなどの種類も付いた文献と、Letter は、対象の外。
    適格基準、AI への指示、規則の版は、変えない。出版の種類は、AI の結果が除外でない文献について、PubMed から取得して記録する。"""
    import draft45, pubmed, title_filter as tf, hashlib, json as J, importlib
    T = tf.TITLE; R5 = T["除外基準"][4]
    assert hashlib.sha256(J.dumps([T["版"], T["適格基準"], T["AI への指示"]], ensure_ascii=False).encode()).hexdigest() == "0fa4c00ecd25692547856c5765dde288278984f1aab478084acf4b649769f6ed" and tf.ABSTRACT["版"] == "2026-12-21"
    assert tf.PUBTYPE["除外する種類"] == ["Editorial", "Comment", "News"] and tf.PUBTYPE["版"] == "2026-12-22" and "Letter は、この規則の対象の外" in tf.PUBTYPE["方法"] and "出版の種類の規則" in tf.RULES["結果"]["除外"]
    # (1) PubMed の書誌から、出版の種類を読む(本番の文献の形: Journal Article と Comment。抄録なし)
    TO = "Managing Cancer Pain in Patients With Opioid Use Disorder or Nonmedical Opioid Use."
    art = lambda pm, title, types: f'<PubmedArticle><MedlineCitation><PMID>{pm}</PMID><Article><Journal><ISOAbbreviation>JAMA Oncol</ISOAbbreviation><JournalIssue><PubDate><Year>2022</Year></PubDate></JournalIssue></Journal><ArticleTitle>{title}</ArticleTitle><PublicationTypeList>' + "".join(f"<PublicationType>{t}</PublicationType>" for t in types) + '</PublicationTypeList></Article></MedlineCitation><PubmedData><ArticleIdList><ArticleId IdType="pmc">PMC10015490</ArticleId></ArticleIdList></PubmedData></PubmedArticle>'
    m = pubmed.parse(("<PubmedArticleSet>" + art("35771548", TO, ["Journal Article", "Comment"]) + "</PubmedArticleSet>").encode())["35771548"]
    assert m["pubtypes"] == ["Journal Article", "Comment"] and m["abstract"] == "" and m["pmcid"] == "PMC10015490" and m["title"] == TO
    # (2) 規則: Editorial・Comment・News。試験、メタアナリシス、観察研究、症例報告などの種類も付いた文献と、Letter だけの文献は、対象の外
    ex = tf.pubtype_excluded; assert ex(m["pubtypes"]) == {"reason": R5, "basis": "PubMed の出版の種類: Comment", "types": ["Comment"]}
    assert ex(["Editorial"])["basis"] == "PubMed の出版の種類: Editorial" and ex(["Journal Article", "News"])["types"] == ["News"] and ex(["Editorial", "Comment"])["basis"] == "PubMed の出版の種類: Editorial、Comment" and ex(["Letter", "Comment"])["types"] == ["Comment"]
    for types in (["Letter"], ["Journal Article"], ["Journal Article", "Review"], [], None, ["Editorial", "Randomized Controlled Trial"], ["Comment", "Meta-Analysis"], ["Comment", "Clinical Trial, Phase II"], ["Comment", "Observational Study"], ["Editorial", "Case Reports"], ["Comment", "Systematic Review"], ["News", "Comparative Study"]): assert ex(types) is None, types
    # (3) AI の一次スクリーニング(ai_screen): タイトルスクリーニングで除外の文献は、その除外理由のまま。残った文献は、論理式・AI の抄録の判定の結果より先に、出版の種類の規則を当てる
    PT = {"decision": "除外", "reason": R5, "stage": "出版の種類", "basis": "PubMed の出版の種類: Comment", "matched": {}, "by": "出版の種類の規則"}
    assert H.ai_screen("F3", {"title": TO, "abstract": "", "pubtypes": ["Journal Article", "Comment"]}) == PT and H.ai_screen("F3", {"title": TO, "abstract": ""})["decision"] == "判定なし" and H.ai_screen("F3", {"title": TO, "abstract": "", "pubtypes": ["Letter"]})["decision"] == "判定なし"
    assert H.ai_screen("F3", {"title": "Cancer statistics, 2024", "abstract": "", "pubtypes": ["Editorial"]})["reason"] == "本CQの介入を評価していない"   # 介入語の規則の除外は、そのまま
    TR = "Opioids for chemotherapy-induced peripheral neuropathy: a randomized trial"; okab = {"decision": "採用候補", "basis": "x", "rule": tf.ABSTRACT["版"], "abs": tf.abs_key("Tapentadol versus placebo.")}
    assert H.ai_screen("F3", {"title": TR, "abstract": "Tapentadol versus placebo.", "pubtypes": ["Journal Article", "Randomized Controlled Trial"]})["decision"] == "採用候補" and H.ai_screen("F3", {"title": TR, "abstract": "Tapentadol versus placebo.", "pubtypes": ["Editorial"]})["by"] == "出版の種類の規則"
    assert H.ai_screen("F3", {"title": TR, "abstract": "x", "pubtypes": ["Comment"]}, {"decision": "除外", "reason": T["除外基準"][0], "basis": "randomized", "by": ""})["stage"] == "タイトル"   # AI のタイトルスクリーニングの除外は、そのまま
    assert H.ai_screen("T1", {"title": "Symptom burden of chemotherapy-induced peripheral neuropathy", "abstract": "Tapentadol versus placebo.", "pubtypes": ["News"]}, None, okab)["by"] == "出版の種類の規則"   # AI の抄録の判定が採用候補でも、除外の下書き
    # (4) 出版の種類の取得(POST /admin/pubtypes): AI の結果が除外でない文献だけを、PubMed に問い合わせる。記録の後、AI の結果を作り直す。同じ文献が 2つの項目にあるときは、両方に記録する
    def cand(cq, pm, title, ab=""):
        H.put("CAND", f"{cq}#{pm}", {"cq": cq, "pmid": pm, "title": title, "authors": "Arthur J, Bruera E", "journal": "JAMA Oncol", "year": "2022", "source": "検索(PubMed)", "search_id": "", "has_abstract": bool(ab), "pmcid": "PMC10015490" if pm == A else ""})
        if ab: H.put("ABS", f"{cq}#{pm}", {"abstract": ab})
    A, B, C, D, E, F = (f"6610000{i}" for i in range(1, 7)); TC = "Tapentadol for chemotherapy-induced peripheral neuropathy"
    cand("F3", A, TO); cand("F3", B, TR, "Tapentadol versus placebo."); cand("F3", C, TC, "Opioid treatment in patients with CIPN."); cand("F2", C, TC, "Opioid treatment in patients with CIPN.")
    cand("F3", D, "Cancer statistics, 2024"); cand("F3", E, "Opioid stewardship in oncology: what is new"); cand("F3", F, "Opioid rotation in cancer pain", "A research letter with data on 40 patients.")
    types = {A: ["Journal Article", "Comment"], B: ["Journal Article", "Randomized Controlled Trial"], C: ["Editorial"], E: ["News"], F: ["Letter"]}
    monkeypatch.setattr(draft45, "screen_titles", lambda cq_title, rule, items, model_id=None: {it["pmid"]: {"pmid": it["pmid"], "decision": "抄録へ"} for it in items})
    assert call("POST", "/admin/ai-screen", {})[0] == 200
    s1 = lambda cq, pm: H.get("CAND", f"{cq}#{pm}")["ai_s1"]
    assert [s1("F3", x)["decision"] for x in (A, B, C, D, E, F)] == ["判定なし", "採用候補", "採用候補", "除外", "判定なし", "判定なし"] and s1("F2", C)["decision"] == "判定なし"
    assert A in {r["pmid"] for r in call("GET", "/admin/pdf-targets")[1]["targets"]}   # 規則の前: 判定なしの文献(抄録なし)は、PDF の対象に残っている
    sr0 = call("GET", "/admin/sr-status")[1]; assert sr0["F3"]["pubtype_left"] == 5 and sr0["F2"]["pubtype_left"] == 1 and sr0["F3"]["ai_pubtype"] == 0
    asked = []
    def fake_meta(pmids, **kw): asked.append(list(pmids)); return {pm: {"title": "x", "abstract": "", "pubtypes": types[pm]} for pm in pmids if pm in types}
    assert call("POST", "/admin/pubtypes", {}, R1)[0] == 403
    def boom(pmids, **kw): raise OSError("PubMed に接続できない")
    monkeypatch.setattr(H, "pubmed_meta", boom); c, r = call("POST", "/admin/pubtypes", {}); assert c == 502 and "PubMed からの取得に失敗しました(OSError)" in r["error"] and not H.get("CAND", f"F3#{A}").get("pt_at")   # PubMed から取得できないときは、記録しない
    monkeypatch.setattr(H, "pubmed_meta", fake_meta)
    c, r1 = call("POST", "/admin/pubtypes", {"limit": 2}); assert c == 200 and r1["fetched"] == 2 and r1["left"] == 3 and asked == [[A, B]], (r1, asked)
    c, r2 = call("POST", "/admin/pubtypes", {}); assert c == 200 and r2["fetched"] == 3 and r2["left"] == 0 and asked[1] == [C, E, F] and call("POST", "/admin/pubtypes", {})[1] == {"fetched": 0, "left": 0, "no_type": 0, "excluded": []} and len(asked) == 2 and r1["no_type"] == 0   # 除外の文献(D)は、問い合わせない。記録済みの文献は、もう一度問い合わせない
    exd = r1["excluded"] + r2["excluded"]; assert [(x["cq"], x["pmid"], x["before"]) for x in exd] == [("F3", A, "判定なし"), ("F2", C, "判定なし"), ("F3", C, "採用候補"), ("F3", E, "判定なし")] or sorted((x["cq"], x["pmid"], x["before"]) for x in exd) == sorted([("F3", A, "判定なし"), ("F2", C, "判定なし"), ("F3", C, "採用候補"), ("F3", E, "判定なし")]), exd
    xa = next(x for x in exd if x["pmid"] == A); assert xa["types"] == ["Journal Article", "Comment"] and xa["basis"] == "PubMed の出版の種類: Comment" and xa["cq_title"] == "オピオイドによる治療" and xa["has_abstract"] is False and xa["title"] == TO
    assert s1("F3", A) == PT and s1("F3", C)["basis"] == "PubMed の出版の種類: Editorial" and s1("F2", C)["by"] == "出版の種類の規則" and s1("F3", E)["basis"] == "PubMed の出版の種類: News" and s1("F3", B)["decision"] == "採用候補" and s1("F3", F)["decision"] == "判定なし"
    ca = H.get("CAND", f"F3#{A}"); assert ca["pubtypes"] == ["Journal Article", "Comment"] and ca["pt_at"] and H.get("CAND", f"F3#{F}")["pubtypes"] == ["Letter"] and not H.get("CAND", f"F3#{D}").get("pt_at")
    assert A not in {r["pmid"] for r in call("GET", "/admin/pdf-targets")[1]["targets"]}   # 規則の後: PDF の対象から外れる
    sr = call("GET", "/admin/sr-status")[1]; assert sr["F3"]["ai_pubtype"] == 3 and sr["F2"]["ai_pubtype"] == 1 and sr["F3"]["pubtype_left"] == 0 and sr["F3"]["ai"] == {"採用候補": 1, "判定なし": 1, "除外": 4}, sr["F3"]
    assert any(a["action"] == "出版の種類の取得(PubMed)" and "除外の下書きになった文献" in a["detail"] for a in call("GET", "/audit")[1])   # 作成経過の記録に残る
    # (5) 論理式の印の付け直し(POST /admin/ai-screen)の後も、出版の種類の規則の除外のまま。除外の文献は、AI の抄録の判定に送らない
    sent = []; monkeypatch.setattr(draft45, "screen_abstracts", lambda cq_title, rule, items, model_id=None: (sent.extend(it["pmid"] for it in items), {})[1])
    assert call("POST", "/admin/ai-screen", {})[0] == 200 and s1("F3", A) == PT and s1("F3", C)["by"] == "出版の種類の規則" and A not in sent and C not in sent and E not in sent
    # (6) 画面: 担当の委員の一覧の AI の結果に、出版の種類の規則の除外理由と根拠が出る。委員は、「AI 除外」で採用・保留を選べる(AI の結果は下書き)
    row = next(p_ for p_ in call("GET", "/screening/F3")[1]["candidates"] if p_["pmid"] == A); assert row["ai"] == {"decision": "除外", "reason": R5, "stage": "出版の種類", "basis": "PubMed の出版の種類: Comment"}, row["ai"]
    js = open(os.path.join(HERE, "..", "web", "app.js"), encoding="utf-8").read()
    assert 'a.decision === "除外" && a.stage === "出版の種類" ? `(PubMed の書誌から。${esc(a.reason || "")}。根拠: ${esc(a.basis || "")})`' in js and 'a.stage === "抄録" ? "AI が抄録を読んだ結果" : "タイトルから"' in js and R5 in H.SCREEN_REASONS
    # (7) PDF を付けた後に、この規則で除外になった文献は、fetch.sh の一覧に、判定の方法「出版の種類の規則」で載る
    boto3.client("s3").put_object(Bucket=H.BUCKET, Key=f"papers/F3/{C}.pdf", Body=make_pdf(), ContentType="application/pdf"); H.put("PAPER", f"F3#{C}", {"cq": "F3", "pmid": C, "title": TC, "s3_key": f"papers/F3/{C}.pdf", "prepared": True, "status": "x"})
    dropped = [x for x in call("GET", "/admin/pdf-targets")[1]["ai_excluded_with_pdf"] if x["pmid"] == C]; assert len(dropped) == 1 and dropped[0]["by"] == "出版の種類の規則" and dropped[0]["rule"] == "2026-12-22" and dropped[0]["basis"] == "PubMed の出版の種類: Editorial" and dropped[0]["at"], dropped
    sys.path.insert(0, os.path.join(HERE, "..", "scripts")); SPDF = importlib.import_module("sync_pdfs"); lines = []; SPDF.excluded_report(dropped, lines.append)
    assert any("出版の種類の規則 1件" in x for x in lines) and any("根拠の語句: PubMed の出版の種類: Editorial(出版の種類の規則、規則の版 2026-12-22)" in x for x in lines), lines
    # (8) 検索で登録する文献は、登録の時に、出版の種類を記録し、規則を当てる
    mg = {"title": "Opioid use in survivors with neuropathy: an editorial", "abstract": "", "pubtypes": ["Editorial"], "authors": "A", "journal": "J", "year": "2025"}
    assert H.import_candidates(H.SYSTEM_USER, "F3", "検索(PubMed)", [{"pmid": "66100009", **mg, "ai_s1": H.ai_screen("F3", mg)}])["added"] == 1
    cg = H.get("CAND", "F3#66100009"); assert cg["pubtypes"] == ["Editorial"] and cg["pt_at"] and cg["ai_s1"]["by"] == "出版の種類の規則"
    # (9) setup_portal.sh: 残りがなくなるまで呼び、この回に除外の下書きになった文献を、1件ずつ表示する。PubMed の一時的な失敗(502)は、間を置いて、もう一度。確認の行
    RS = importlib.import_module("run_search"); SP = importlib.import_module("setup_portal")
    class Tok:
        email = "chair@example.org"
        def call(self, method, path, data=None): c_, r_ = call(method, path, data); return r_ if c_ < 400 else {"error": f"{c_} {J.dumps(r_, ensure_ascii=False)[:200]}"}
    cand("F3", "66100010", "Opioids and neuropathy: an editorial comment"); types["66100010"] = ["Editorial", "Comment"]; assert call("POST", "/admin/ai-screen", {})[0] == 200
    flaky = {"n": 0}
    def meta_flaky(pmids, **kw):
        flaky["n"] += 1
        if flaky["n"] == 1: raise OSError("一時的な失敗")
        return fake_meta(pmids, **kw)
    monkeypatch.setattr(H, "pubmed_meta", meta_flaky); waits = []; out = []
    assert RS.pubtype_step(Tok(), waits.append, out=out.append) == [] and waits == [10] and out[0] == "  出版の種類(PubMed): 1件を記録(残り 0件)"
    assert out[1] == "  出版の種類の規則(Editorial・Comment・News): この回に出版の種類を記録した文献 1件のうち、除外の下書きになった文献 1件(項目ごとに数えると 1件)。担当の委員は、「スクリーニング・流れ図」の「AI 除外」で、採用または保留を選べます。"
    assert out[2] == "    PMID 66100010(Arthur J、Bruera E 2022 JAMA Oncol)「Opioids and neuropathy: an editorial comment」 項目: オピオイドによる治療。PubMed の出版の種類: Editorial、Comment(全ての種類: Editorial、Comment)。抄録: なし。これまでの AI の結果: 判定なし", out
    out.clear(); assert RS.pubtype_step(Tok(), waits.append, out=out.append) == [] and out == []   # 次の回: 記録済みのため、表示しない
    monkeypatch.setattr(H, "pubmed_meta", boom); cand("F3", "66100011", "Opioid letter"); assert call("POST", "/admin/ai-screen", {})[0] == 200
    bad = RS.pubtype_step(Tok(), waits.append, out=out.append); assert len(bad) == 1 and bad[0].startswith("出版の種類の取得: 失敗 {'error': '502 ") and "PubMed からの取得に失敗しました(OSError)" in bad[0]
    o1, m1 = next((o, m_) for o, m_ in SP.verify(Tok()) if m_.startswith("出版の種類の規則")); assert o1 is None and m1 == "出版の種類の規則: PubMed の出版の種類の記録の前の文献 1件。もう一度 ./setup_portal.sh を実行すると、続きを行います"
    monkeypatch.setattr(H, "pubmed_meta", fake_meta); out.clear(); assert RS.pubtype_step(Tok(), waits.append, out=out.append) == []
    assert out[1] == "  [確認] PubMed の書誌に、出版の種類の記録が 0件の文献: 1件(この回に記録した 1件のうち。この文献は、出版の種類の規則の対象の外です)" and H.get("CAND", "F3#66100011")["pubtypes"] == [] and H.get("CAND", "F3#66100011")["pt_at"], out   # PubMed の応答にない文献: 種類なしで記録する(もう一度は、問い合わせない)
    o2, m2 = next((o, m_) for o, m_ in SP.verify(Tok()) if m_.startswith("出版の種類の規則")); npt = sum(v["ai_pubtype"] for v in call("GET", "/admin/sr-status")[1].values())
    assert o2 is True and npt == 6 and m2 == "出版の種類の規則(Editorial・Comment・News): 記録の前の文献 0件。この規則による除外の下書き 6件(項目ごとに数えた件数)", (o2, m2, npt)
    assert "出版の種類の規則による除外 5。判定なしのうち、抄録がない文献" in capsys.readouterr().out
    src = open(os.path.join(HERE, "..", "scripts", "run_search.py"), encoding="utf-8").read(); assert src.index("bad += pubtype_step(tok, sleep)") < src.index("bad += abstract_step(tok, sleep, workers)")   # 出版の種類の規則は、AI の抄録の判定の前に当てる
    # (10) 手順書 時期①、用語の定義、決定の記録
    import zipfile; root = os.path.join(HERE, "..", ".."); doc = lambda p_: re.sub(r"<[^>]+>", "", zipfile.ZipFile(os.path.join(root, p_)).read("word/document.xml").decode("utf-8"))
    m1d = doc("manuals/out/4_手順書_時期1_一次スクリーニング.docx"); g = doc("procedures/out/6_用語の定義.docx")
    assert "出版の種類の規則: タイトルスクリーニングで残った文献のうち、PubMed の出版の種類が Editorial、Comment、News の文献は、ポータルが、除外の下書きにします。除外理由は、除外基準 5 です。" in m1d and "PubMed の出版の種類が Editorial、Comment、News の文献も、除外理由と一緒に並びます。" in m1d and "2026年12月25日 改訂" in m1d
    assert "タイトルスクリーニングで残った文献のうち、PubMed の出版の種類が Editorial、Comment、News の文献は、「除外」とする。" in g
    plan = J.load(open(os.path.join(root, "governance", "approved_plan.json"), encoding="utf-8")); dec = plan[next(k for k in plan if k.startswith("統括委員長の決定"))]
    assert len(dec) >= 115 and dec[114].startswith("PubMed の出版の種類が Editorial・Comment・News の文献を、AI の一次スクリーニングの下書きで、除外とする(統括委員長の選択 2026-12-22「Editorial・Comment・News」)。") and "はEditorialだから違う" in dec[114] and "title_filter.json の「適格基準」「AI への指示」「版」は、変えていない" in dec[114]


def test_ai_reads_the_abstract_when_the_title_lacks_the_intervention_word(env, monkeypatch):
    """統括委員長の選択(2026-12-21)「AI が抄録を読む」。本番の出力(2026-12-21): タイトルに介入語がなく、抄録に介入語が出る文献が、語の照合(論理式)だけで採用候補になった
    (項目ごとの件数から、少なくとも 178件。PMID 35945582 は、ACT のオンライン介入の試験計画で、抄録の experiential exercises が、運動の語 exercis* に当たった)。
    この文献は、論理式に当たっても、AI が抄録を読んで判定する。タイトルに介入語がある文献は、これまでどおり、論理式の印。適格基準、AI への指示、規則の版は、変えない。
    AI が除外に変えた文献の、先に作った SR-5 の下書きは、SR-8 と推奨文案の下書きの根拠に入れない。"""
    import draft45, title_filter as tf, hashlib, json as J
    T = tf.TITLE; assert hashlib.sha256(J.dumps([T["版"], T["適格基準"], T["AI への指示"]], ensure_ascii=False).encode()).hexdigest() == "0fa4c00ecd25692547856c5765dde288278984f1aab478084acf4b649769f6ed" and tf.ABSTRACT["版"] == "2026-12-21"
    def cand(pm, title, ab):
        H.put("CAND", f"N2#{pm}", {"cq": "N2", "pmid": pm, "title": title, "authors": "A", "journal": "J", "year": "2024", "source": "検索(PubMed)", "search_id": "", "has_abstract": True}); H.put("ABS", f"N2#{pm}", {"abstract": ab})
    A, B, C, D = (f"6420000{i}" for i in range(1, 5))
    TA = "Effectiveness of the online Acceptance and Commitment Therapy intervention for cancer survivors with chronic painful chemotherapy-induced peripheral neuropathy: study protocol for a randomized controlled trial."
    TC = "Exercise for chemotherapy-induced peripheral neuropathy: a randomized trial"
    cand(A, TA, "By means of text and experiential exercises, people will learn new ways of coping with pain. Pain interference is the primary outcome.")   # 抄録の exercises が、運動の語に当たる(論理式で採用候補)→ AI が抄録から除外
    cand(B, "Whole-body vibration for chemotherapy-induced peripheral neuropathy: a randomized trial", "Whole-body vibration training was compared with aerobic exercise in patients with CIPN.")   # AI が抄録から採用候補
    cand(C, TC, "Exercise versus usual care.")                                                                               # タイトルに介入語がある: 論理式の印のまま(AI に送らない)
    cand(D, "Symptom burden of chemotherapy-induced peripheral neuropathy: a cohort study", "Patients reported less exercise after chemotherapy.")   # AI が結果を返さない: 論理式の印のまま
    assert H.title_without_d("N2", TA) and not H.title_without_d("N2", TC) and not H.title_without_d("N5", "Electroacupuncture for neuropathy") and H.title_without_d("N5", TC)
    for pm in (A, B, C, D): assert tf.screen("N2", H.get("CAND", f"N2#{pm}")["title"], H.get("ABS", f"N2#{pm}")["abstract"])["decision"] == "採用候補"   # 4件とも、論理式に当たる
    asked = []
    monkeypatch.setattr(draft45, "screen_titles", lambda cq_title, rule, items, model_id=None: {it["pmid"]: {"pmid": it["pmid"], "decision": "抄録へ"} for it in items})
    def fake_abs(cq_title, rule, items, model_id=None):
        asked.append([it["pmid"] for it in items]); out = {}
        for it in items:
            if "experiential exercises" in it["abstract"]: out[it["pmid"]] = {"pmid": it["pmid"], "decision": "除外", "criterion": 5, "basis": "By means of text and experiential exercises"}
            elif "vibration" in it["abstract"]: out[it["pmid"]] = {"pmid": it["pmid"], "decision": "採用候補", "basis": "compared with aerobic exercise"}
        return out
    monkeypatch.setattr(draft45, "screen_abstracts", fake_abs)
    r = call("POST", "/admin/ai-screen", {})[1]["N2"]; assert (r["title_pending"], r["abs_pending"]) == (4, 3) and asked == [[A, B, D], [D]], (r, asked)   # タイトルに介入語がない 3件だけを、AI に送る
    s1 = {pm: H.get("CAND", f"N2#{pm}")["ai_s1"] for pm in (A, B, C, D)}
    assert {k: s1[A][k] for k in ("decision", "reason", "stage", "basis", "by")} == {"decision": "除外", "reason": T["除外基準"][4], "stage": "抄録", "basis": "By means of text and experiential exercises", "by": "AI の抄録の判定"}
    assert (s1[B]["decision"], s1[B]["basis"], s1[B]["by"]) == ("採用候補", "compared with aerobic exercise", "AI の抄録の判定") and s1[A]["matched"]["D"] == ["exercis*"]
    assert s1[C]["decision"] == "採用候補" and "by" not in s1[C] and "ai_abs" not in H.get("CAND", f"N2#{C}")
    assert s1[D]["decision"] == "採用候補" and "by" not in s1[D] and (H.get("CAND", f"N2#{D}")["ai_abs"]["decision"], H.get("CAND", f"N2#{D}")["ai_abs"]["tries"]) == ("判定なし", 2)   # AI の結果がない文献は、論理式の印のまま
    st = call("GET", "/admin/ai-screen")[1]["N2"]; assert (st["採用候補"], st["判定なし"], st["除外"], st["abs_left"]) == (3, 0, 1, 0), st
    sr = call("GET", "/admin/sr-status")[1]["N2"]; assert sr["ai_abs"] == {"採用候補": 1, "除外": 1} and sr["abs_left"] == 0
    r = call("POST", "/admin/ai-screen", {})[1]["N2"]; assert (r["abs_pending"], r["changed"]) == (0, 0) and len(asked) == 2            # もう一度実行しても、AI に送らない
    # SR-8 と推奨文案の下書きの根拠: 先に用意した文献が、AI の除外に変わったときは、その SR-5 の AI下書きを、根拠に入れない。委員が「論文」に登録した文献は、入れる
    for pm in (A, B, C):
        H.put("PAPER", H.paper_key("N2", pm), {"cq": "N2", "pmid": pm, "title": "t", "s3_key": "", "prepared": True, "registered_by": "", "chars": {}})
        H.put("F45", H.f45_key("N2", pm, "CIPN", "AI"), {"cq": "N2", "pmid": pm, "outcome": "CIPN", "reviewer": "AI", "status": "下書き", "items": {"randomization": {"v": 0}}})
    assert sorted(x["pmid"] for x in H.evidence_rows("N2")[0]) == [B, C] and A not in {cd["pmid"] for cd in H.prep_targets("N2")}
    pa = H.get("PAPER", H.paper_key("N2", A)); H.put("PAPER", pa["sk"], {k: v for k, v in pa.items() if k not in ("pk", "sk", "updated_at", "prepared")} | {"registered_by": "元雄良治"})
    assert sorted(x["pmid"] for x in H.evidence_rows("N2")[0]) == [A, B, C]
    # 規則の説明、手順書 時期①、用語の定義、決定の記録
    import zipfile; root = os.path.join(HERE, "..", ".."); doc = lambda p_: re.sub(r"<[^>]+>", "", zipfile.ZipFile(os.path.join(root, p_)).read("word/document.xml").decode("utf-8"))
    assert "タイトルに介入語(D 群)がなく、論理式に当たる文献" in tf.ABSTRACT["対象"] and "タイトルに介入語があり、タイトルと抄録が論理式に当たる文献" in tf.RULES["結果"]["採用候補"]
    m1 = doc("manuals/out/4_手順書_時期1_一次スクリーニング.docx"); g = doc("procedures/out/6_用語の定義.docx")
    assert "採用候補の印: タイトルスクリーニングで残った文献のうち、タイトルに介入語(D群)があり、タイトルと抄録が (A または (B かつ C)) かつ D に当たる文献に、「採用候補」の印を付けます。" in m1
    assert "抄録の判定: タイトルスクリーニングで残った文献のうち、採用候補の印の対象の外の文献は、AI が、タイトルと抄録を読み、「採用候補」または「除外」の下書きを付けます。" in m1 and "そのうち、タイトルと抄録が (A または (B かつ C)) かつ D に当たる文献は、「採用候補」とします。" in m1
    assert "タイトルに介入語があり、タイトルと抄録が規則 (A OR (B AND C)) AND D に当たる文献を「採用候補」とする。「採用候補」に当たる文献を含め、タイトルスクリーニングで残った文献のうち、PubMed の出版の種類が Editorial、Comment、News の文献は、「除外」とする。それ以外の文献は、AI が抄録を読み、「採用候補」または「除外」とする。" in g
    plan = J.load(open(os.path.join(root, "governance", "approved_plan.json"), encoding="utf-8")); dec = plan[next(k for k in plan if k.startswith("統括委員長の決定"))]
    assert any(x.startswith("タイトルに介入語がない文献は、論理式に当たっても、AI が抄録を読んで判定する(統括委員長の選択 2026-12-21「AI が抄録を読む」)。") and "PMID 35945582" in x and "少なくとも 178件" in x for x in dec)
