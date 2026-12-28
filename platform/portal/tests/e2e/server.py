"""画面の通し確認のための、手元のポータル。API(handler.py)と画面(web/)を、1つのサーバーで動かす。
  python3 platform/portal/tests/e2e/server.py [ポート]        既定のポートは 8001。止めるときは Ctrl+C
本番(AWS)には、接続しない。データベースと、ファイルの保管場所は、moto の模擬(このプロセスの中だけ。止めると消える)。
AI(Bedrock)と PubMed は、呼ばない(決まった応答を返す)。メールは、送らない。
利用者の切り替え(ログインの代わり): http://localhost:<ポート>/__as/<名前>   名前は、下の ACCOUNTS の左の語。
役割は、本番と同じく、その利用者のアカウントを登録した委員の記録の役割から決まる(本番では、Cognito のグループが、委員の記録の役割に合わせてある)。
用意するデータ(seed)は、通し確認の台本(walk_*.js)が使う文献と記録。氏名と担当は、企画書の機械可読版(approved_plan.json)から作る。
このファイルと台本は、リポジトリに置く(統括委員長の選択 2026-12-28「作り直す」。以前の台本は、リポジトリの外にあり、作業環境の入れ替わりで失われた)。"""
import base64, json, os, re, sys, threading, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__)); TESTS = os.path.dirname(HERE); WEB = os.path.join(TESTS, "..", "web"); ROOT = os.path.abspath(os.path.join(TESTS, "..", ".."))   # ROOT: platform
sys.path.insert(0, TESTS)
import test_api as T   # noqa: E402   環境変数(模擬の認証情報、テーブル名)を設定し、handler を読み込む
import boto3           # noqa: E402
from moto import mock_aws   # noqa: E402

H = T.H
PORT = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 8001
ORIGIN = f"http://localhost:{PORT}"
# 名前: (メールアドレス, アカウントを登録する委員の氏名。None は、登録の前(初回のログイン))
ACCOUNTS = {
    "chair": ("chair@example.org", "華井明子"),      # 統括委員会
    "sr1": ("motoo@example.org", "元雄良治"),        # SR委員(牛車腎気丸による予防)、総論 K
    "sr2": ("kikuchi@example.org", "菊池健"),        # SR委員(牛車腎気丸による予防)
    "lead": ("lead@example.org", "中川夏樹"),        # SR委員長、作成グループ
    "g1": ("g1@example.org", "古川孝広"),            # 作成グループ(投票者)、総論 I-2
    "g2": ("g2@example.org", "松岡宏"),              # 作成グループ(投票者)
    "g3": ("g3@example.org", "内藤陽一"),            # 作成グループ(投票者)
    "writer": ("writer@example.org", "船坂知華子"),  # 総論の執筆者(総論 H)
    "suzuki": ("suzuki-m@example.org", "鈴木雅雄"),  # SR委員(鍼灸による予防)、総論 K
    "sr3": ("oiwa@example.org", "大岩彩乃"),         # SR委員(運動による治療)。総論の担当は 0件
    "new": ("new@example.org", None),                # 初回のログイン(委員の一覧から、氏名を選ぶ)
    "pre": ("pre@example.org", None),                # アカウントの作成の前(統括委員会が、メールアドレスをあらかじめ登録する相手)。/__as/pre を開いた時に、アカウントを作成した扱いになる
}
EXISTING = {v[0] for k, v in ACCOUNTS.items() if k != "pre"}   # 作成済みのアカウントのメールアドレス(本番の Cognito の利用者に当たる)
BOOT_ADMIN = ACCOUNTS["chair"][0]   # 最初の設定の統括委員会(委員の記録への登録の前でも、統括委員会の役割を持つ。本番の最初の設定と同じ)


def groups_of(email):
    """このアカウントの役割(本番の Cognito のグループに当たる)。アカウントを登録した委員の記録の役割。登録の前は、なし。"""
    m = H.people().get(T.uid_of(email))
    if m: return list(m.get("roles") or [])
    return ["統括委員会"] if email == BOOT_ADMIN else []


def token(email):
    """画面が持つログインの印(署名のない、手元だけの形)。画面は、期限(exp)だけを読む。サーバーは、メールアドレスだけを読む。"""
    b = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return b({"alg": "none"}) + "." + b({"email": email, "sub": T.uid_of(email), "exp": 4102444800}) + ".x"


def api(method, path, body=None, who="chair"):
    """サーバーの中から、API を呼ぶ(データの用意に使う)。戻り値: (状態, 応答)"""
    email = ACCOUNTS[who][0]
    return T.call(method, path, body, dict(email=email, groups=tuple(groups_of(email))))


# ---------- AI と PubMed の代わり(決まった応答) ----------
BIB = {}   # PMID → 書誌(PubMed の代わり)


def fake_env():
    import draft45 as D
    its = lambda v: {k: {"v": v, "evidence": [], "quote": ""} for k in H.ITEM_KEYS}
    H.pubmed_meta = lambda pmids, **kw: {p: BIB[p] for p in pmids if p in BIB}
    H.account_uid = lambda email: T.uid_of(email) if email in EXISTING else ""
    D.extract_info = lambda cq_title, population, intervention, paras, model_id=None: {"chars": {k: ("RCT" if k == "design" else "") for k in D.INFO_KEYS}, "src": {}}
    D.screen_titles = lambda cq_title, rule, items, model_id=None, mode=None, region=None: {}
    D.screen_abstracts = lambda cq_title, rule, items, model_id=None, mode=None, region=None: {}
    D.draft = lambda cq_title, population, intervention, outcome, paras, model_id=None, comparator=None: {"items": its(-1), "design": "RCT", "counts": {}, "effect": {}, "numbers": {}, "study": {}}
    D.draft_sr8 = lambda c_, o_, rows, papers, cert, model_id=None: D.normalize_sr8({"rob": -1, "certainty": "C"}, cert)
    D.draft_etd = lambda cq, sr8_rows, finals, papers, gl2023, model_id=None, biblio=None, commentary=None: {"rec_draft": "(通し確認用の下書き)牛車腎気丸を投与しないことを提案する。", "considerations": {}, "narrative": "", "changes_from_2023": ""}
    # 関数が自分自身を呼ぶ処理(AI下書きの用意など): その場で実行する
    real = boto3.client

    class Lam:
        def invoke(self, FunctionName=None, InvocationType=None, Payload=b"{}", **kw):
            try: H.handler(json.loads(Payload))
            except Exception as e: print("task failed:", type(e).__name__, e, flush=True)
            return {"StatusCode": 202}
    boto3.client = lambda name, *a, **k: Lam() if name == "lambda" else real(name, *a, **k)
    H.FUNCTION = "local"


# ---------- データの用意 ----------
def mid(name): return T.mid(name)


def cand(cq, pmid, title, ai, abstract="", **kw):
    """スクリーニングの対象の文献 1件(データベース検索の文献)。ai: AI の一次スクリーニングの結果(下書き)"""
    H.put("CAND", f"{cq}#{pmid}", {"cq": cq, "pmid": pmid, "title": title, "authors": kw.pop("authors", "Kono T, Sato M"), "journal": kw.pop("journal", "J Clin Oncol"), "year": kw.pop("year", "2024"),
                                  "source": "検索(PubMed)", "ai_s1": ai, **kw})
    if abstract: H.put("ABS", f"{cq}#{pmid}", {"abstract": abstract})
    BIB[pmid] = {"title": title, "authors": "Kono T, Sato M", "journal": "J Clin Oncol", "year": "2024", "doi": f"10.1000/e2e.{pmid}", "pmcid": "", "abstract": abstract, "pubtypes": ["Journal Article"]}


def seed():
    """通し確認の台本が使うデータ。牛車腎気丸による予防(P1。担当: 元雄良治・菊池健)に、文献 6件を置く。"""
    c, r = api("POST", "/admin/seed"); assert c == 200, r
    for key, (email, name) in ACCOUNTS.items():   # 委員の記録に、アカウントを登録する(権限は、委員の記録の内容。企画書から作った内容のまま)
        if not name: continue
        c, r = api("POST", "/users", {"id": mid(name), "email": email}); assert c == 200, (key, r)
    c, r = api("PUT", "/cq/P1", {"outcomes": ["CIPN"]}, "lead"); assert c == 200, r
    AB = "BACKGROUND: Goshajinkigan (GJG) may prevent oxaliplatin-induced peripheral neuropathy. METHODS: Randomized, double-blind, placebo-controlled trial of 182 colorectal cancer patients. RESULTS: Grade 2 or higher neuropathy occurred in 50.6% (GJG) and 31.2% (placebo)."
    yes = {"decision": "採用候補", "reason": "", "stage": "論理式", "by": "採用候補の印の規則", "matched": {"A": ["neuropathy"], "D": ["goshajinkigan"]}}
    no_title = {"decision": "除外", "reason": "本CQの介入を評価していない", "stage": "タイトル", "basis": "タイトルに、この項目の検索式の介入語がない", "by": "介入語の規則"}
    no_abs = {"decision": "除外", "reason": "各CQ・FRQで規定された対象者、介入、研究デザインの適格基準外であることが明確な研究", "stage": "抄録", "basis": "a narrative review of Kampo medicines", "by": "AI の抄録の判定"}
    cand("P1", "71000001", "Goshajinkigan for prevention of oxaliplatin-induced peripheral neuropathy: a randomized, double-blind, placebo-controlled trial", yes, AB)
    cand("P1", "71000002", "Goshajinkigan and oxaliplatin neurotoxicity in colorectal cancer: a phase II randomized study", yes, AB.replace("182", "89"))
    cand("P1", "71000003", "Prevention of paclitaxel-induced neuropathy with goshajinkigan: an open-label randomized trial", yes, AB.replace("oxaliplatin", "paclitaxel"))
    cand("P1", "71000004", "Quality of life in colorectal cancer survivors: a cohort study", no_title, "We followed 500 survivors for 5 years.")
    cand("P1", "71000005", "Kampo medicines for chemotherapy-induced peripheral neuropathy: a narrative review of goshajinkigan", no_abs, "This narrative review summarizes Kampo medicines.")
    cand("P1", "71000006", "Goshajinkigan in clinical practice: an editorial", {"decision": "除外", "reason": "各CQ・FRQで規定された対象者、介入、研究デザインの適格基準外であることが明確な研究", "stage": "出版の種類", "basis": "PubMed の出版の種類: Editorial", "by": "出版の種類の規則", "matched": {}},
         "", pubtypes=["Editorial"], pt_at=H.now())
    docs = load_documents()
    print(f"seed: 委員の記録 {len(H.query('MEMBER'))}件、アカウント {sum(1 for v in ACCOUNTS.values() if v[1])}件、P1 の文献 {len(H.query('CAND', 'P1#'))}件、手順書・Scope {docs[0]}件、2023年版の総論 {docs[1]}件、2023年版の CQ の記述 {docs[2]}件", flush=True)


def before_december_25():
    """委員の記録と項目の担当を、本番の、2026-12-24 までの版で作った内容にする(辞退・担当の交代・担当の追加・氏名の表記の反映の前。反映した指示の印 orders は、ない)。
    この後に、統括委員会が「初期データの作成」を押すと(本番では setup_portal.sh)、設定が、企画書の機械可読版の指示を、委員の記録に反映する。walk_admin.js が使う。"""
    rec = lambda n: next(m for m in H.query("MEMBER") if m.get("name") == n)
    H.put("MEMBER", "M901", {"id": "M901", "origin": H.name_key("松坂和正"), "name": "松坂和正", "accounts": [], "roles": ["SR委員"], "cqs": ["F2"], "soron": []})
    for n, cqs in (("荒尾晴惠", ["N2", "N4"]), ("山本瀬奈", ["N2", "N4"]), ("華井明子", [])):
        m = rec(n); m["cqs"] = cqs; m.pop("orders", None); H.put("MEMBER", m["sk"], m)
    m = rec("鈴木雅雄"); m.update({"roles": ["SR委員"], "soron": []}); m.pop("orders", None); H.put("MEMBER", m["sk"], m)
    m = rec("渡邊大地"); m["name"] = "渡" + "辺大地"; H.put("MEMBER", m["sk"], m)   # 以前の字体
    for n in ("街勝憲", "藤川直美"): H.table().delete_item(Key={"pk": "MEMBER", "sk": rec(n)["sk"]})
    for i, old in (("F2", ["松岡宏", "松坂"]), ("N2", ["荒尾", "山本", "鈴木克喜"]), ("N4", ["荒尾", "山本", "大岩"]), ("T3", ["渡" + "辺", "釆野"])): c = H.get("CQ", i); c["assignees"] = old; H.put("CQ", i, c)
    k = H.get("SORON", "K"); k["author"] = "元雄"; H.put("SORON", "K", k)
    return {"members": len(H.query("MEMBER"))}


GUIDE_PARTNER = "partner@example.org"   # 図解の手順書・動画で、相手の担当の委員として使う見本のアカウント


def guide_samples(cq):
    """図解の手順書・動画(platform/manuals/visual)のための、見本の文献 4件を、指定した項目に置く。タイトル、著者、雑誌、抄録は、見本の文(実在の論文と別)。
    AI の一次スクリーニングの下書きは、採用候補 2件、除外 2件(タイトルから 1件、抄録を読んだ結果 1件)。"""
    ab = lambda n: f"Sample abstract {n} (見本の抄録). This randomized controlled trial compared a combination therapy with usual care in patients with chemotherapy-induced peripheral neuropathy."
    yes = {"decision": "採用候補", "reason": "", "stage": "論理式", "by": "採用候補の印の規則", "matched": {}}
    no_t = {"decision": "除外", "reason": "本CQの介入を評価していない", "stage": "タイトル", "basis": "タイトルに、この項目の検索式の介入語がない", "by": "介入語の規則"}
    no_a = {"decision": "除外", "reason": "研究デザインが対象外(総説・症例報告など)", "stage": "抄録", "basis": "This narrative review summarizes", "by": "AI の抄録の判定"}
    rows = [("90000001", "[見本 1] Combination therapy for chemotherapy-induced peripheral neuropathy: a randomized controlled trial", yes, ab(1)),
            ("90000002", "[見本 2] Combination therapy versus usual care for chemotherapy-induced peripheral neuropathy: a pilot randomized study", yes, ab(2)),
            ("90000003", "[見本 3] Quality of life after chemotherapy: a cohort study", no_t, "Sample abstract 3 (見本の抄録). We followed patients after chemotherapy."),
            ("90000004", "[見本 4] Combination therapy for chemotherapy-induced peripheral neuropathy: a narrative review", no_a, "Sample abstract 4 (見本の抄録). This narrative review summarizes combination therapy.")]
    for pm, title, ai, abstract in rows: cand(cq, pm, title, ai, abstract, authors="Sample A, Sample B", journal="Sample Journal", has_abstract=True, meta_fetched=H.now())   # has_abstract: 行に「抄録」が出る
    return {"cq": cq, "added": len(rows)}


def guide_partner(cq, partner):
    """図解の手順書・動画のための、相手の担当の委員(partner。氏名)の一次の判定を記録する。見本 2 は、判定が分かれる文献にする(相手は採用)。"""
    EXISTING.add(GUIDE_PARTNER)
    if T.uid_of(GUIDE_PARTNER) not in H.people():
        c, r = api("POST", "/users", {"id": mid(partner), "email": GUIDE_PARTNER}); assert c == 200, r
    who = dict(email=GUIDE_PARTNER, groups=tuple(groups_of(GUIDE_PARTNER))); out = []
    for pm, dec, reason in (("90000001", "採用", ""), ("90000002", "採用", ""), ("90000003", "除外", "本CQの介入を評価していない"), ("90000004", "除外", "研究デザインが対象外(総説・症例報告など)")):
        c, r = T.call("PUT", f"/screening/{cq}/{pm}", {"stage": "s1", "decision": dec, "reason": reason}, who); out.append(c)
    return {"partner": partner, "status": out}


def load_documents():
    """手順書・Scope、2023年版の総論(本文と依頼書)、2023年版の CQ の記述を、ポータルに置く(setup_portal.sh が行う登録と同じ呼び出し)。戻り値: 置いた件数"""
    import glob
    sys.path.insert(0, os.path.join(TESTS, "..", "scripts"))
    key = lambda url: urllib.parse.unquote(urllib.parse.urlparse(url).path.lstrip("/")); s3c = boto3.client("s3"); n = 0
    files = sorted(glob.glob(os.path.join(ROOT, "manuals", "out", "*.docx"))) + sorted(glob.glob(os.path.join(ROOT, "procedures", "out", "*用語の定義*.docx"))) + sorted(glob.glob(os.path.join(ROOT, "scope", "out", "minds", "SC-*.xlsx")))
    for f in files:
        c, r = api("POST", "/docs/upload-url", {"filename": os.path.basename(f)})
        if c == 200 and r.get("url"): s3c.put_object(Bucket=H.BUCKET, Key=key(r["url"]), Body=open(f, "rb").read()); n += 1
    units = json.load(open(os.path.join(ROOT, "data", "gl2023", "units.json"), encoding="utf-8")); plan = json.load(open(os.path.join(ROOT, "governance", "approved_plan.json"), encoding="utf-8"))["総論"]
    os.environ.setdefault("JASCC_OUTPUTS", os.path.join(HERE, "outputs_local.json"))   # 設定のスクリプト(admin_user)が読む接続先。手元では、使わない値
    import import_soron2023 as IS
    items, data = [], {}
    for u in units:
        if u["key"] not in plan: continue
        d = glob.glob(os.path.join(ROOT, "soron", "out", f"総論{u['key']}_*.docx")); items.append({"key": u["key"], "title": u["title"], "paragraphs": IS.unit_paragraphs(u), "filename": os.path.basename(d[0]) if d else ""})
        if d: data[u["key"]] = open(d[0], "rb").read()
    for k, v in plan.items():
        if any(it["key"] == k for it in items): continue
        d = glob.glob(os.path.join(ROOT, "soron", "out", f"総論{k}_*.docx")); items.append({"key": k, "title": v.rpartition(":")[0], "paragraphs": [], "filename": os.path.basename(d[0]) if d else ""})
        if d: data[k] = open(d[0], "rb").read()
    c, r = api("POST", "/gl2023/soron", {"items": items}); assert c == 200, r
    for it, url in zip(items, r["upload_urls"]):
        if url: s3c.put_object(Bucket=H.BUCKET, Key=key(url), Body=data[it["key"]])
    c, r2 = api("POST", "/gl2023", {"items": json.load(open(os.path.join(ROOT, "data", "gl2023", "etd_2023.json"), encoding="utf-8"))}); assert c == 200, r2
    return n, r.get("imported", 0), r2.get("imported", 0)


# ---------- サーバー ----------
S3_URL = re.compile(r"https://(?:" + re.escape(H.BUCKET) + r"\.s3[^/\"\\]*\.amazonaws\.com|s3[^/\"\\]*\.amazonaws\.com/" + re.escape(H.BUCKET) + r")/")
TYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".ico": "image/x-icon", ".png": "image/png", ".svg": "image/svg+xml"}
API_LOG = []   # (方法, 経路, 状態, 利用者)。台本が、画面の操作の後の呼び出しを確かめるために読む(GET /__log)


class App(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a): pass

    def send(self, code, body, ctype="application/json; charset=utf-8", headers=None):
        data = body if isinstance(body, bytes) else str(body).encode("utf-8")
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(data))); self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(data)

    def who(self):
        """この呼び出しの利用者のメールアドレス(画面が送る、ログインの印から)。"""
        t = (self.headers.get("Authorization") or "").replace("Bearer ", "")
        try: return json.loads(base64.urlsafe_b64decode(t.split(".")[1] + "==")).get("email", "")
        except Exception: return ""

    def handle_any(self, method):
        u = urllib.parse.urlsplit(self.path); path = urllib.parse.unquote(u.path); n = int(self.headers.get("Content-Length") or 0); raw = self.rfile.read(n) if n else b""
        if path.startswith("/__as/"):   # 利用者の切り替え(ログインの代わり)
            key = path.split("/")[2]
            if key not in ACCOUNTS: return self.send(404, "利用者の名前は: " + "、".join(ACCOUNTS), "text/plain; charset=utf-8")
            EXISTING.add(ACCOUNTS[key][0])
            to = "/" + ("#" + u.query if u.query else "")
            return self.send(200, f"<!doctype html><meta charset=utf-8><script>sessionStorage.clear();sessionStorage.setItem('id_token',{json.dumps(token(ACCOUNTS[key][0]))});location.replace({json.dumps(to)});</script>", TYPES[".html"])
        if path == "/__log": return self.send(200, json.dumps(API_LOG[-200:], ensure_ascii=False))
        if path == "/__setup/before_december_25" and method == "POST":
            with T._ONE: return self.send(200, json.dumps(before_december_25(), ensure_ascii=False))
        if path in ("/__setup/guide_samples", "/__setup/guide_partner") and method == "POST":   # 図解の手順書・動画の用意(platform/manuals/visual/capture.js)
            q = dict(urllib.parse.parse_qsl(u.query))
            with T._ONE: return self.send(200, json.dumps(guide_samples(q.get("cq", "")) if path.endswith("samples") else guide_partner(q.get("cq", ""), q.get("partner", "")), ensure_ascii=False))
        if path == "/__sample.pdf":   # 通し確認で登録する論文 PDF(文字の入った 1頁。本物の論文ではない)
            return self.send(200, T.make_pdf(["Abstract", "Background. We tested goshajinkigan for oxaliplatin induced peripheral neuropathy in colorectal cancer patients.", "Methods",
                "Randomization was performed centrally using a computer generated sequence.", "Patients and outcome assessors were blinded to the allocation with a matching placebo.",
                "Analyses followed the intention to treat principle including all randomized patients.", "Results",
                "Of 182 randomized patients, 3 in the goshajinkigan arm and 4 in the placebo arm were lost to follow up.", "Grade 2 or higher neuropathy occurred in 45 of 89 versus 29 of 93 patients.", "Discussion", "Goshajinkigan did not prevent neuropathy."]), "application/pdf")
        if path.startswith("/__s3/"):   # ファイルの保管場所(S3 の代わり)。画面が、署名付きの場所として受け取る
            key = path[len("/__s3/"):]; q = dict(urllib.parse.parse_qsl(u.query)); s3c = boto3.client("s3")
            with T._ONE:
                if method == "PUT":
                    s3c.put_object(Bucket=H.BUCKET, Key=key, Body=raw, ContentType=self.headers.get("Content-Type") or "application/octet-stream"); return self.send(200, b"", "text/plain")
                try: o = s3c.get_object(Bucket=H.BUCKET, Key=key, **({"VersionId": q["versionId"]} if q.get("versionId") else {}))
                except Exception: return self.send(404, "ファイルは 0件です", "text/plain; charset=utf-8")
                return self.send(200, o["Body"].read(), o.get("ContentType") or "application/octet-stream", {"Content-Disposition": "inline"})
        if method == "GET" and path == "/config.js":
            return self.send(200, "window.PORTAL_CONFIG=" + json.dumps({"region": "local", "userPoolId": "local", "clientId": "local", "domain": "local", "apiUrl": ORIGIN}) + ";", TYPES[".js"])
        if method == "GET":
            f = os.path.normpath(os.path.join(WEB, "index.html" if path == "/" else path.lstrip("/")))
            if f.startswith(os.path.normpath(WEB)) and os.path.isfile(f): return self.send(200, open(f, "rb").read(), TYPES.get(os.path.splitext(f)[1], "application/octet-stream"))
        if method == "OPTIONS": return self.send(204, b"", "text/plain")
        email = self.who()
        ev = {"requestContext": {"http": {"method": method}, "authorizer": {"jwt": {"claims": {"email": email, "email_verified": "true", "cognito:groups": "[" + " ".join(groups_of(email)) + "]", "sub": T.uid_of(email)} if email else {}}}},
              "rawPath": path, "queryStringParameters": dict(urllib.parse.parse_qsl(u.query)), "body": raw.decode("utf-8") if raw else None}
        with T._ONE:
            try: r = H.handler(ev)
            except Exception as e:
                import traceback; traceback.print_exc(); r = {"statusCode": 500, "body": json.dumps({"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False)}
        API_LOG.append([method, path + ("?" + u.query if u.query else ""), r.get("statusCode", 200), email])
        body = S3_URL.sub(ORIGIN + "/__s3/", r.get("body") or "")
        self.send(r.get("statusCode", 200), body)

    def do_GET(self): self.handle_any("GET")
    def do_POST(self): self.handle_any("POST")
    def do_PUT(self): self.handle_any("PUT")
    def do_DELETE(self): self.handle_any("DELETE")
    def do_PATCH(self): self.handle_any("PATCH")
    def do_OPTIONS(self): self.handle_any("OPTIONS")


def start():
    m = mock_aws(); m.start()
    boto3.resource("dynamodb").create_table(TableName=H.TABLE, KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
                                            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "S"}], BillingMode="PAY_PER_REQUEST")
    s3c = boto3.client("s3"); s3c.create_bucket(Bucket=H.BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-northeast-1"})
    s3c.put_bucket_versioning(Bucket=H.BUCKET, VersioningConfiguration={"Status": "Enabled"})
    H._ddb = None
    fake_env(); seed()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), App); srv.daemon_threads = True
    print(f"READY {ORIGIN}  (利用者の切り替え: {ORIGIN}/__as/<{'|'.join(ACCOUNTS)}>)", flush=True)
    try: srv.serve_forever()
    except KeyboardInterrupt: pass


if __name__ == "__main__":
    start()
