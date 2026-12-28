"""GL作成ポータルの API(AWS Lambda)。API Gateway(HTTP API)の JWT 認可(Cognito)を通った要求だけが届く。
CIPN診療ガイドライン2023年版の作成手順(Minds)を踏襲する。判断は委員が行い、この API は記録・集計・下書きの生成だけを行う。

DynamoDB 1テーブル(pk, sk):
  USER/<email>                利用者(氏名、役割)。名簿・COIはGoogleフォーム・ドライブで管理し、ここには置かない
  CQ/<id>                     SR項目11・FRQ項目4(企画書)。PICO、アウトカム一覧、段階
  PAPER/<cq>#<pmid>           登録した論文。PDFは S3(papers/<cq>/<pmid>.pdf)、本文の段落は S3(text/<cq>/<pmid>.json)。研究特性
  F45/<cq>#<pmid>#<outcome>#<評価者>   SR-5。評価者= 委員の氏名 / "AI"(下書き) / "確定"(照合の結果)
  SR8/<cq>#<outcome>          SR-8(エビデンス総体)
  ETD/<cq>                    EtD(2023年版の体裁: 推奨文、強さ、確実性、4つの考慮事項、投票)
  GL2023/<cq>                 2023年版の記述(推奨文・解説・投票。build_etd.py の etd_2023.json を取り込む)
  SORON/<key>                 総論A〜N(企画書)
  SEARCH/<cq>#<id>            検索の記録(データベース、検索日、検索者、検索期間、検索式、件数)
  SEARCHREF/<cq>              検索の参考資料(2023年版の検索過程、検索式の案)。検索の記録には数えない
  CAND/<cq>#<pmid>            スクリーニングの対象の文献(出典、タイトル、抄録)。協議の結論(final)
  SCR/<cq>#<pmid>#<担当>      担当委員ごとの判定(一次・二次の可否、除外理由、全文の状態、変更の履歴)
  ABS/<cq>#<pmid>             抄録(一覧を軽くするため、文献の記録と分ける)
  SCRIMP/<cq>#<id>            対象の取り込みの記録(追加した PMID、登録済みのため重複として除いた PMID)
  SCRMETA/<cq>                流れ図の件数の保存(rev: 記録の変更の回数。flow_rev が rev と同じなら、保存した件数は最新)
  MEMBER/<番号>               委員の記録(表示用の氏名、役割、変更できる CQ・FRQ、変更できる総論、設定したメールアドレス、登録したアカウントの UID)
  VOTE/ALL#<回>               電子投票の回(全ての項目を 1回で。項目ごとの推奨文案と投票者の固定、状態、集計)  VOTECOI/<委員の番号>  COI の確認(確認の印、投票から除く項目、理由)
  VOTED/ALL#<回>#<委員の番号> 投票済みの記録(選択は持たない)  BALLOT/<cq>#<回>#<乱数>  票(委員の番号・時刻を持たない。無記名)
  AUDIT/<時刻>#<id>           作成経過の記録。追記のみ
  PHASE/current               現在の段階
  AIMODEL/current             AI の下書きに使う Bedrock のモデル(実際に呼んで確かめたもの。ai_model_select が記録する)と、呼び出しの形
"""
import base64, contextlib, datetime, functools, json, os, re, time, unicodedata, uuid
import boto3
import meta   # 定量的統合(メタアナリシス)の自動計算
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

TABLE = os.environ.get("TABLE_NAME", "jascc-gl-portal")
BUCKET = os.environ.get("PAPERS_BUCKET", "")
USER_POOL = os.environ.get("USER_POOL_ID", "")
FUNCTION = os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "")
SITE_URL = os.environ.get("SITE_URL", "")   # ポータルの画面のアドレス(統括委員長が送るメールの、本文の案に載せる)
HERE = os.path.dirname(os.path.abspath(__file__))
_ddb = None

ROLE_ADMIN = {"統括委員会", "事務局"}
ROLE_LEAD = ROLE_ADMIN | {"SR委員長"}
ROLE_GROUP = {"統括委員会", "作成グループ"}  # 推奨作成(EtD・投票)
GROUPS = ["統括委員会", "SR委員長", "作成グループ", "SR委員", "総説執筆者", "外部評価委員"]   # 選べる役割。「事務局」は、人の役割ではない(統括委員長が操作する Claude Code)。以前に付けた利用者のために、権限の判定(ROLE_ADMIN)には残す
ROLE_LABEL = {"総説執筆者": "総論の執筆者"}   # 役割の表示用の名称(作成経過の記録の文、画面)。記録とログインの役割の名前は、変えない(統括委員長の指示 2026-12-08 の表記の統一)
FIXED_P = "がん化学療法を受ける患者"; FIXED_C = "無治療(偽薬、通常のケアを含む)"   # 統括委員長の決定: P と C は全 CQ で同じ。I は CQ の介入。O は CIPN。C は、偽薬と通常のケアを含む(統括委員長の決定 2026-12-17)


def intervention_of(title):
    """項目の名称(「〜による予防」「〜による治療」。統括委員長の指示 2026-12-07)から、介入の名称を取り出す(例: 運動による予防 → 運動)。"""
    return re.sub(r"による(予防|治療)$", "", str(title or ""))


def pico_of(c):
    """PICO。P・C は固定、I は CQ の介入(項目の名称の、「による予防」「による治療」の前の部分)、O は CIPN(登録されたアウトカム)。"""
    return {"P": FIXED_P, "I": intervention_of(c.get("title", "")), "C": FIXED_C, "O": "、".join(c.get("outcomes") or [DEFAULT_OUTCOME])}


DEFAULT_OUTCOME = "CIPN"  # 統括委員長の決定(2026-11-16): 今回の改訂では、全CQ・FRQのアウトカムを CIPN とする
# 作業の時期(統括委員長の決定 2026-12-07): 6つ。画面は全て出したまま、ホームに、項目ごとに、いま行う作業(残りがある最初の時期の作業)を 1つだけ示す
PERIODS = [("1", "一次スクリーニング"), ("2", "二次スクリーニング・ハンドサーチ"), ("3", "論文の登録・研究特性・SR-5"), ("4", "SR-8"), ("5", "EtD"), ("6", "推奨の投票")]
PERIOD_MARK = dict(zip("123456", "①②③④⑤⑥"))
CQ_STAGES = ["CQ確定", "検索", "スクリーニング", "論文登録", "SR-5", "SR-8", "EtD"]  # 表示は記録された件数だけ。推測の状態は出さない
SORON_STATES = ["提出前", "提出済み", "完了"]  # 記録に基づく状態だけ。執筆者が「提出」を押すと「提出済み」になり、その後も修正版を提出できる。「完了」は統括委員会(統括委員長の決定 2026-12-10)


def soron_norm(s):
    """総論の記録。2026-12-10 より前の状態(4種)を、いまの状態に読み替える: 執筆者が提出した原稿があれば「提出済み」、なければ「提出前」。"""
    if s and s.get("status") not in SORON_STATES:
        s["status"] = "提出済み" if s.get("file") and s.get("file_by") != "共有ドライブで編集" else "提出前"
    return s
PHASES = ["STEP 1 Scope・体制", "STEP 2 検索・スクリーニング", "STEP 3 システマティックレビュー実施中", "STEP 4 推奨作成", "STEP 5 解説・総論執筆", "STEP 6 外部評価・パブリックコメント", "STEP 7 公開"]
ITEM_KEYS = ["randomization", "concealment", "blinding_participants", "blinding_assessors", "itt", "incomplete_outcome", "selective_reporting", "early_stopping", "other_bias", "bias_summary",
             "ind_population", "ind_intervention", "ind_comparator", "ind_outcome", "ind_summary"]
ITEM_JA = ["ランダム化", "コンシールメント", "盲検化(参加者・医療提供者)", "盲検化(アウトカム評価者)", "ITT", "アウトカム不完全報告", "選択的アウトカム報告", "早期試験中止", "その他のバイアス", "バイアスリスク まとめ",
           "非直接性 対象", "非直接性 介入", "非直接性 対照", "非直接性 アウトカム", "非直接性 まとめ"]
CHEMO_CLASSES = ["白金製剤", "タキサン系", "ビンカアルカロイド", "ボルテゾミブ等", "混在", "不明"]  # 用語の定義(6区分)
SR8_KEYS = ["rob", "inconsistency", "imprecision", "indirectness", "publication_bias", "upgrade", "certainty"]
SR8_JA = ["バイアスリスク", "非一貫性", "不精確性", "非直接性", "その他(出版バイアス)", "上昇要因", "エビデンスの確実性(A〜D)"]
ETD_CONSIDERATIONS = [("benefit_harm", "益と害のバランス"), ("certainty", "エビデンスの確実性"), ("values", "患者の価値観・希望"), ("cost", "コスト・資源")]
STRENGTH = ["1 強く推奨", "2 弱く推奨", "3 推奨なし", "4 行わないことを弱く推奨", "5 行わないことを強く推奨"]  # 用語の定義
CERT = ["A(強)", "B(中)", "C(弱)", "D(非常に弱い)"]  # 用語の定義


def table():
    global _ddb
    if _ddb is None:
        _ddb = boto3.resource("dynamodb").Table(TABLE)
    return _ddb


def s3():
    from botocore.config import Config
    return boto3.client("s3", config=Config(signature_version="s3v4"))


def now():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).isoformat(timespec="seconds")


def new_id():
    return f"{int(time.time() * 1000):013d}-{uuid.uuid4().hex[:6]}"


def resp(code, body):
    return {"statusCode": code, "headers": {"Content-Type": "application/json; charset=utf-8"}, "body": json.dumps(body, ensure_ascii=False, default=_dec)}


def _dec(o):
    import decimal
    if isinstance(o, decimal.Decimal):
        return int(o) if o == int(o) else float(o)
    return str(o)


def _py(o):
    """DynamoDB が受け付けない float を Decimal に変える"""
    import decimal
    if isinstance(o, float): return decimal.Decimal(str(o))
    if isinstance(o, dict): return {k: _py(v) for k, v in o.items()}
    if isinstance(o, list): return [_py(v) for v in o]
    return o


class Forbidden(Exception):
    pass


# ---------- 利用者 ----------
# アカウントの識別は、UID(Cognito が、アカウントごとに発行する、変わらない識別子。ログインの証明書の sub)で行う。
# 委員(人)の識別は、委員の記録(MEMBER。キーは、委員の記録の番号)で行う。1人の委員の記録に、複数のアカウントを登録できる(1人が 2つのメールアドレスを使う場合、秘書が対応する場合。統括委員長の指示 2026-12-05)。
# 1つのアカウントを登録できる委員の記録は、1件。氏名は、表示のためのデータであり、人の識別にも、権限の判定にも使わない。メールアドレスは、連絡のためのデータであり、権限の判定に使わない。
# 権限は、委員の記録で決まる: roles(役割)、cqs(記録を変更できる CQ・FRQ の ID)、soron(原稿を変更できる総論のキー)。
# 委員の記録は、アカウントより先に作る(企画書の名簿の委員ごとに 1件。内容は、統括委員会が「利用者」の画面で変える)。
# アカウントの登録: 初回のログインで、委員の一覧から氏名を選ぶと、その場で、その委員の記録に、アカウントの UID を登録する。申請と承認の操作は、置かない。統括委員長が、後から「利用者」の画面で確認する。
# 作業の記録(スクリーニングの判定、SR-5、SR-8 の承認、研究特性の承認、投票)の人のキーは、委員の記録の番号(pid)。同じ委員の 2つのアカウントは、同じ人として扱う(2名の独立した判定、1人 1票を保つため)。
# 操作したアカウントの UID とメールアドレスは、作成経過の記録に残す。
def caller(event):
    claims = (((event.get("requestContext") or {}).get("authorizer") or {}).get("jwt") or {}).get("claims") or {}
    groups = claims.get("cognito:groups") or []
    if isinstance(groups, str):
        groups = [g for g in re.split(r"[\s,\[\]]+", groups) if g]
    raw = str(claims.get("email") or ""); email = raw.lower(); uid = str(claims.get("sub") or "")   # raw: アカウントのメールアドレスの表記のまま(Cognito への問い合わせに使う。大文字・小文字を区別するため)
    none = {"email": "", "groups": [], "name": "", "uid": uid, "pid": uid, "cqs": [], "soron": []}
    if not uid: return none                                                                   # UID のないログインは、認めない
    # メールアドレスが本人のものと確認されていないログインは、認めない(他人のメールアドレスを名乗れないようにする)
    if str(claims.get("email_verified", "")).lower() != "true": return {**none, "unverified": bool(email)}
    u = people().get(uid)                                                                     # 委員の記録は、登録された UID で引く(メールアドレス・氏名では引かない)
    if get("REVOKED", uid): groups = []                                                       # 削除された利用者は、ログインの有効期限の内でも、役割を持たない
    # 氏名は、表示用。統括委員長が承認した記録の氏名を使う。本人が変えられるログインの属性の氏名は、記録がない統括委員会の利用者(最初の設定)に限って、表示に使う
    name = roster_name((u or {}).get("name") or (claims.get("name") if set(groups) & ROLE_ADMIN else "") or "")
    # pid: 作業の記録の、人のキー。アカウントを登録した委員の記録の番号。登録がないアカウント(最初の設定の統括委員会)は、UID
    return {"email": email, "email_raw": raw, "groups": groups, "name": name, "uid": uid, "pid": u["sk"] if u else uid, "cqs": list((u or {}).get("cqs") or []), "soron": list((u or {}).get("soron") or [])}


def accounts(m):
    """委員の記録に登録されたアカウント: [{"uid", "email", "account", "registered_at", "registered_by"}]。以前の版の記録(アカウントが 1つ。uid の欄)も、同じ形で返す。"""
    if m.get("accounts") is not None: return [dict(a) for a in m["accounts"]]
    return [{"uid": m["uid"], "email": m.get("email", ""), "account": m.get("account") or m.get("email", ""), "registered_at": m.get("registered_at", ""), "registered_by": m.get("registered_by", "")}] if m.get("uid") else []


def people(ms=None):
    """アカウントの UID → 委員の記録(登録された全てのアカウント)"""
    return {a["uid"]: m for m in (query("MEMBER") if ms is None else ms) for a in accounts(m)}


def labels(keys, snap=None, pp=None):
    """記録の中の人のキー(委員の記録の番号)を、表示用の氏名にする: キー → 氏名。氏名は、委員の記録の氏名。委員の記録がないキーは、記録に残した氏名(snap)。
    同じ氏名の人が 2人いるときは、2人目から番号を付けて区別する(表示が 1人に見えないように)。以前の版が保存したキー(アカウントの UID、氏名)は、UID は委員の氏名に、氏名はそのまま表示する。"""
    if pp is None: ms = query("MEMBER"); pp = {**people(ms), **{m["sk"]: m for m in ms}}
    snap = snap or {}; out = {}; used = {}
    for k in sorted(keys):
        n = (pp.get(k) or {}).get("name") or snap.get(k) or (k if k not in pp else "氏名の登録なし")
        used[n] = used.get(n, 0) + 1; out[k] = n if used[n] == 1 else f"{n}({used[n]})"
    return out


def require(user, roles):
    if not (set(user["groups"]) & roles):
        raise Forbidden("この操作は、" + "・".join(sorted(set(roles) - {"事務局"})) + " に限ります")


# ---------- DynamoDB ----------
def query(pk, prefix=None):
    items, kw = [], {}
    cond = Key("pk").eq(pk) & Key("sk").begins_with(prefix) if prefix else Key("pk").eq(pk)
    while True:
        r = table().query(KeyConditionExpression=cond, **kw)
        items += r.get("Items", [])
        if "LastEvaluatedKey" not in r:
            return items
        kw = {"ExclusiveStartKey": r["LastEvaluatedKey"]}


def get(pk, sk):
    return table().get_item(Key={"pk": pk, "sk": sk}).get("Item")


def put(pk, sk, item):
    item = dict(item); item.update({"pk": pk, "sk": sk, "updated_at": now()})
    table().put_item(Item=_py(item)); return item


DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def cq_name(cqid):
    c = table().get_item(Key={"pk": "CQ", "sk": cqid}).get("Item")
    return (c or {}).get("title", cqid)


AUDIT_SRC = ""   # この呼び出しの出どころ。"設定": 統括委員長の Mac の設定(setup_portal.sh・fetch.sh)。"自動": ポータルの裏の処理(AI の下書き、お知らせの一覧の作成)。空: 画面からの操作。handler が、呼び出しごとに決める


def audit(user, action, target, detail=""):
    """作成経過の記録。追記のみ。CQ の内部コード(P1 など)は、利用者に意味がないため、CQ・FRQ の名称で記録する。"""
    m = re.match(r"^([A-Z]\d+)(?= / |$)", str(target))
    if m: target = cq_name(m.group(1)) + str(target)[m.end():]
    sk = f"{datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='microseconds')}#{uuid.uuid4().hex[:6]}"
    extra = {}
    if user.get("via"):   # 代行: 統括委員会が、委員の代わりに登録した(Word・Excel の取り込み)。操作した人を actor に、内容を記録された委員を for_member に残す
        extra = {"for_member": user.get("pid", ""), "for_name": user.get("name", "")}; detail = f"代行: {user.get('name', '')} の内容を、{user['via'].get('name') or user['via'].get('email', '')} が登録。" + str(detail); user = user["via"]
    table().put_item(Item={"pk": "AUDIT", "sk": sk, "at": now(), "actor": user.get("name") or user.get("email", ""), "email": user.get("email", ""), "uid": user.get("uid", ""), "member": user.get("pid", "") if user.get("pid") != user.get("uid") else "", "action": action, "target": target, "detail": detail[:1000], **({"src": AUDIT_SRC} if AUDIT_SRC else {}), **extra},
                     ConditionExpression="attribute_not_exists(pk)")


# 作成経過の記録の区分(統括委員長の指摘 2026-12-11「作成経過の記録はながすぎない？」)。画面と、Minds書類の「作成経過」のシートで使う。記録そのものは、変えない(追記のみ)
#   work  委員の作業と決定: 委員が行った判定・承認・提出・投票・登録・協議の結論と、統括委員会の決定の操作
#   other そのほかの記録: 設定(setup_portal.sh・fetch.sh)による登録、AI の下書きの作成、PDF の用意と閲覧、ファイルの出力、お知らせの送信の記録、共有ドライブへの転送
AUDIT_OTHER = {"初期データの作成", "企画書に合わせて更新", "委員の記録の作成", "アカウントの登録の移行", "手順書の登録", "除いた文書の削除", "2023年版総論の取り込み", "2023年版の記述の取り込み", "検索の参考資料の登録", "AI のモデルの記録",
               "検索の実行", "AI のタイトルスクリーニング", "タイトル・抄録の取得(PubMed)", "書類の用意(AI下書き)", "SR-5の下書きを作成", "SR-5の下書きに失敗", "SR-8下書きを作成", "EtD下書きを作成", "EtD下書きに失敗", "論文情報を抽出", "論文情報の抽出に失敗", "本文の抽出",
               "PDF の添付", "PDFの閲覧", "PDF を入手する論文の一覧の作成", "共有ドライブへの転送", "Google Drive のリンクの登録", "総論の原稿の取得", "取り込み用のファイルの出力", "Minds書類の出力", "Minds様式ごとの出力", "ガイドライン草案の出力", "文献選択の別添の出力",
               "お知らせの送信の記録", "送信元の登録の削除", "メールの通知", "メールの通知の設定", "メールの通知の確認"}
AUDIT_WORK = {"SR のやり直し", "総論の原稿の更新(共有ドライブでの編集を反映)", "Scope の更新(Google Drive での編集を反映)", "ガイドライン Update 版の更新(共有ドライブでの編集を反映)"}   # 設定のスクリプトが記録するが、内容は、統括委員長の決定、または委員が共有ドライブで行った編集
AUDIT_GROUP_JA = {"work": "委員の作業と決定", "other": "そのほかの記録"}
AUDIT_PAGE = 100        # 画面の 1ページの件数
AUDIT_LIST_MAX = 2000   # 以前の形(一覧)で返す件数の上限(新しい順)。関数が 1回に返せる量(6MB)の内に収める


def audit_group(a):
    """作成経過の記録 1件の区分(work / other)"""
    act = a.get("action", "")
    if act in AUDIT_WORK: return "work"
    if a.get("src") or act in AUDIT_OTHER: return "other"
    if act == "スクリーニング対象の取り込み" and str(a.get("detail", "")).startswith("出典 検索(PubMed)"): return "other"   # 出どころの記録がない、以前の記録: 設定の検索による取り込み
    return "work"


def audit_page(rows, qs):
    """作成経過の記録の 1ページ分(新しい順)。view: work / other / all。q: 探す語(日時、操作者、操作、対象、内容に含む語)。offset: 先頭の位置。
    戻り値: {view, q, offset, limit, total(この区分と語に合う件数), counts(区分ごとの件数。語に合う記録の中で), rows}"""
    view = qs.get("view") if qs.get("view") in ("work", "other", "all") else "work"; word = str(qs.get("q", "")).strip()[:100]
    try: off = max(0, int(qs.get("offset") or 0))
    except ValueError: off = 0
    if word: rows = [a for a in rows if any(word in str(a.get(k, "")) for k in ("at", "actor", "action", "target", "detail"))]
    grp = [audit_group(a) for a in rows]; sel = [(a, g_) for a, g_ in zip(rows, grp) if view == "all" or g_ == view]
    return {"view": view, "q": word, "offset": off, "limit": AUDIT_PAGE, "total": len(sel), "counts": {"work": grp.count("work"), "other": grp.count("other"), "all": len(rows)},
            "rows": [{**{k: a.get(k, "") for k in ("at", "actor", "action", "target", "detail")}, "group": AUDIT_GROUP_JA[g_]} for a, g_ in sel[off:off + AUDIT_PAGE]]}


# ---------- 初期データ(企画書) ----------
def strip(s):
    return re.sub(r"\(.*?\)", "", s).strip()


PLAN_VERSION = "企画書 Ver1.2 2026-10-26"


def plan_items(plan=None):
    """企画書の SR項目と FRQ項目(企画書の順)。各項目に frq(FRQ かどうか)を付ける。FRQ かどうかは、企画書のどちらの表にあるかで決まる(内部コードの先頭の文字では決めない)。"""
    plan = plan or json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8"))
    return [dict(it, frq=False) for it in plan["SR項目"]] + [dict(it, frq=True) for it in plan["FRQ項目"]]


@functools.lru_cache(maxsize=1)
def plan_order():
    return {it["id"]: i for i, it in enumerate(plan_items())}


def in_plan_order(cqs):
    """CQ・FRQ を、企画書の順に並べる(予防 → 治療 → FRQ)。"""
    o = plan_order(); return sorted(cqs, key=lambda c: (o.get(c["id"], len(o)), c["id"]))


def seed(user):
    """企画書の項目(CQ・FRQ、総論)を登録する。登録済みの項目は、名称・担当・区分を企画書に合わせる(PICO・アウトカム・記録は変えない)。何度実行してもよい。"""
    plan = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8"))
    n = 0; changed = []
    for it in plan_items(plan):
        want = {"kind": "FRQ" if it["frq"] else "SR", "category": it.get("区分") or ("FRQ" + (f"(監修:{it['監修']})" if it.get("監修") else "")), "title": it["名称"], "assignees": it["担当"], "open_call": int(it.get("公募") or 0), "dirs": it["dir"],
                "old_titles": it.get("旧名称") or [], "approved": f"統括委員長承認済み({PLAN_VERSION})"}
        c = get("CQ", it["id"])
        if not c:
            put("CQ", it["id"], {"id": it["id"], **want, "pico": {"P": "", "I": intervention_of(it["名称"]), "C": "", "O": DEFAULT_OUTCOME}, "outcomes": [DEFAULT_OUTCOME], "note": ""}); n += 1; continue
        diff = {k: v for k, v in want.items() if c.get(k, [] if k == "old_titles" else 0 if k == "open_call" else None) != v}   # DynamoDB の数(Decimal)は、整数と比べられる
        if diff:
            was = "、".join(f"{ja} {c.get(k)} → {diff[k]}" for k, ja in (("title", "名称"), ("assignees", "担当"), ("kind", "種別")) if k in diff)
            if "category" in diff: was = "、".join(x for x in (was, f"区分 {c.get('category')} → {diff['category']}") if x)
            c.update(diff); put("CQ", it["id"], c)
            if was or "open_call" in diff: changed.append(it["名称"])   # 名称・担当・CQ か FRQ か・区分(監修)・公募の枠が変わった項目(基準の版の表記だけの更新は、数えない)
            if was: audit(user, "企画書に合わせて更新", it["名称"], was)
    for k, v in plan["総論"].items():
        title, _, author = v.rpartition(":"); s_ = get("SORON", k)
        if not s_:
            put("SORON", k, {"key": k, "label": k.replace("_", "-"), "title": title, "author": author, "status": "提出前", "due": "", "note": ""}); n += 1
        elif (s_.get("title"), s_.get("author")) != (title, author):
            audit(user, "企画書に合わせて更新", f"総論{s_['label']}", f"タイトル {s_.get('title')} → {title}、担当 {s_.get('author')} → {author}")
            s_.update({"title": title, "author": author}); put("SORON", k, s_); changed.append(f"総論{s_['label']}")
    if not get("PHASE", "current"):
        put("PHASE", "current", {"phase": PHASES[2]}); n += 1  # CQ・FRQは承認済み。SRの実施中
    if n: audit(user, "初期データの作成", PLAN_VERSION, f"{n}件")
    made = seed_members(user)   # 委員の記録(企画書の名簿の委員ごとに 1件。まだない委員だけ)
    gone = apply_withdrawals(user)   # 辞退の反映(委員の記録から、辞退した範囲の権限を除く)
    added = apply_additions(user)    # 担当の追加の反映(統括委員長の指示による追加)
    replaced = apply_replacements(user)   # 担当の交代の反映(外れた委員の記録から、その担当を除く)
    renamed = sync_member_names(user)   # 委員の記録の氏名を、名簿の表記にする(字体だけが違う氏名)
    return {"created": n, "updated": changed, "members": made, **({"withdrawn": gone} if gone else {}), **({"added": added} if added else {}), **({"replaced": replaced} if replaced else {}), **({"renamed": renamed} if renamed else {})}


# ---------- 集計 ----------
def cq_records(cq):
    """1つの CQ について記録を読み、件数にする。推測はしない。
    戻り値: (counts, units)。units: (PMID, アウトカム) → {"submitted": [提出した評価者], "final": 確定の記録の有無}"""
    cqid = cq["id"]; outs = cq.get("outcomes") or []
    papers = member_papers(query("PAPER", f"{cqid}#"))   # 委員が登録した論文(AI 採用候補として先に用意しただけの文献は、SR-5 の対象に数えない)
    reg = {p["pmid"] for p in papers}
    units = {}
    for r in query("F45", f"{cqid}#"):
        base, reviewer = r["sk"].rsplit("#", 1); _, pmid, outcome = base.split("#", 2)
        if pmid not in reg and reviewer == "AI": continue   # 先に用意した文献の AI下書きだけの記録
        u = units.setdefault((pmid, outcome), {"submitted": [], "final": False})
        if reviewer == "確定": u["final"] = True
        elif reviewer != "AI" and r.get("submitted"): u["submitted"].append(reviewer)
    wait = sorted(({"pmid": pm, "outcome": o, "submitted": sorted(u["submitted"])} for (pm, o), u in units.items() if len(u["submitted"]) >= 2 and not u["final"]), key=lambda w: (w["pmid"], w["outcome"]))
    etd = etd_get(cqid)
    counts = {"outcomes": len(outs), "papers": len(papers), "extracted": sum(1 for p in papers if str(p.get("status", "")).startswith("本文抽出済")),
              "f45_need": len(papers) * len(outs), "f45_submitted": sum(len(u["submitted"]) for u in units.values()), "f45_fixed": sum(1 for u in units.values() if u["final"]),
              "f45_wait": wait, "sr8": sum(1 for r in query("SR8", f"{cqid}#") if r.get("certainty")),
              "etd_status": (etd.get("status", "下書き") if etd else ""), "etd_agreement": ((etd.get("vote") or {}).get("agreement") if etd else None), "flow": flow_cached(cqid)}
    return counts, units, papers


def stage_text(n):
    """件数(cq_records)を、段階ごとの文字にする。"""
    f = n["flow"]
    return {"CQ確定": "承認済み(統括委員長)",
            "検索": f"{f['searches']}件(検索結果の合計 {f['db_hits']}件)" if f["searches"] else "記録なし",
            "スクリーニング": (f"対象 {f['cands']}件。一次 結果あり {f['s1_target'] - f['s1_open']}/{f['s1_target']}、二次 結果あり {f['s2_target'] - f['s2_open']}/{f['s2_target']}(採用 {f['s2_include']}件)" if f["cands"] else "記録なし"),
            "論文登録": f"{n['papers']}件(本文抽出済 {n['extracted']}件)" if n["papers"] else "記録なし",
            "SR-5": (f"確定 {n['f45_fixed']}/{n['f45_need']}(提出 {n['f45_submitted']})" if n["f45_need"] else ("アウトカムの登録 0件" if n["papers"] else "記録なし")),
            "SR-8": (f"確実性 記入 {n['sr8']}/{n['outcomes']}" if n["outcomes"] else "記録なし"),
            "EtD": n["etd_status"] or "記録なし"}


def stage_auto(cq):
    """記録された件数から、各段階の状態を文字で返す。推測はしない。"""
    return stage_text(cq_records(cq)[0])


def progress(st):
    """確定したSR-5の割合(記録がなければ None)。"""
    m = re.match(r"確定 (\d+)/(\d+)", st.get("SR-5", ""))
    return round(100 * int(m.group(1)) / int(m.group(2))) if m and int(m.group(2)) else None


def dashboard(user):
    """進捗ボード。記録された件数、自分の作業、承認(確定)の記録がない件を返す。SR の流れと総説の流れは、役割で分ける。"""
    g = set(user["groups"]); name = user["name"]; me = user["pid"]; lead = bool(g & ROLE_LEAD)
    sr_view = bool(g & (ROLE_LEAD | {"SR委員", "作成グループ"})); soron_view = bool(g & (ROLE_ADMIN | {"総説執筆者"}))
    out_cq, todo, approvals, my_work, now_ = [], [], [], [], []
    rounds = vote_rounds() if (sr_view or g & ROLE_GROUP) else []; live = rounds[-1] if rounds and rounds[-1]["status"] == "受付中" else None
    decided = {it["cq"] for r in rounds for it in r["items"] if (it.get("result") or {}).get("passed") or (it.get("result") or {}).get("final_none")}   # 投票で、推奨の強さが決まった CQ
    for c in (in_plan_order(query("CQ")) if sr_view else []):
        n, units, papers = cq_records(c); st = stage_text(n); mine = is_assignee(user, c)
        wait = n.pop("f45_wait"); n["f45_wait"] = len(wait)
        f = n["flow"]; cid = c["id"]; frq = c.get("kind") == "FRQ"; o1 = o2 = kc = kc2 = ks = ks2 = 0
        # 時期ごとの、この項目の残り(記録から数える)。いまの時期は、残りがある最初の時期
        rem = {"1": f["s1_open"] + f["s1_conflict"], "2": f["s2_open"] + f["s2_conflict"], "3": max(0, f["s2_include"] - f["registered"]) + max(0, n["f45_need"] - n["f45_fixed"]),
               "4": max(0, n["outcomes"] - n["sr8"]), "5": 0 if n["etd_status"] in (ETD_SUBMITTED, "確定") else 1, "6": 0 if n["etd_status"] == "確定" else 1}
        cur = next((k for k, _ in PERIODS if rem[k]), "")
        out_cq.append({**c, "stages": st, "progress": progress(st), "counts": n, "mine": mine, "now": cur, "remain": rem.get(cur, 0)})
        if mine:
            cands, recs = screen_data(c["id"])
            for cd in cands:
                rs = recs.get(cd["pmid"], []); mine_done = lambda st: any(r["reviewer"] == me and (r.get(st) or {}).get("decision") for r in rs)
                r1 = stage_result(cd, rs, "s1")
                if not cd.get("direct") and not r1["decision"] and not mine_done("s1"): o1 += 1
                if to_s2(cd, r1) and not stage_result(cd, rs, "s2")["decision"] and not mine_done("s2"): o2 += 1
            my_work.append({"cq": c["id"], "title": c["title"], "s1_open": o1, "s2_open": o2, "papers": len(papers), "f45_need": n["f45_need"], "f45_submitted_mine": 0,
                            "sr8_open": (n["outcomes"] - n["sr8"]) if n["f45_fixed"] else 0, "sr8": n["sr8"], "outcomes": n["outcomes"], "searches": n["flow"]["searches"], "etd_status": n["etd_status"]})
            for p in papers:
                for o in c.get("outcomes") or []:
                    if me not in units.get((p["pmid"], o), {}).get("submitted", []):
                        todo.append({"cq": c["id"], "pmid": p["pmid"], "title": p.get("title", ""), "outcome": o})
                    else: my_work[-1]["f45_submitted_mine"] += 1
        if lead or mine:
            for w in wait:
                approvals.append({"kind": "SR-5の照合・確定", "target": f"{c['title']} PMID {w['pmid']} / {w['outcome']}", "record": "2名が提出済(" + "・".join(labels(w["submitted"]).values()) + ")。確定の記録なし",
                                  "approver": "評価した2名、またはSR委員長", "can": lead or me in w["submitted"], "page": "f45", "q": {"cq": c["id"], "pmid": w["pmid"], "outcome": w["outcome"]}})
        if mine:
            k = kc = sum(1 for p in papers if me not in (p.get("chars_ok") or {}) and not p.get("chars_agreed_by"))   # 2名の承認が一致した論文は、残りの担当に求めない(担当が 3名の CQ)
            if k: approvals.append({"kind": "研究特性の承認", "target": c["title"], "count": k, "record": "", "approver": "担当の委員が、それぞれ", "can": True, "page": "papers", "q": {"cq": c["id"]}})
            k = kc2 = sum(1 for p in papers if len(p.get("chars_ok") or {}) >= 2 and not p.get("chars_agreed_by"))
            if k: approvals.append({"kind": "研究特性の不一致", "target": c["title"], "count": k, "record": "", "approver": "担当の委員", "can": True, "page": "papers", "q": {"cq": c["id"]}})
            fo = {r["outcome"] for r in query("F45", f"{c['id']}#") if r["sk"].endswith("#確定")}; oks = query("SR8OK", f"{c['id']}#")
            k = ks = sum(1 for o in fo if not any(r["outcome"] == o and r["by"] == me for r in oks) and not get("SR8", f"{c['id']}#{o}"))
            if k: approvals.append({"kind": "SR-8 の承認", "target": c["title"], "count": k, "record": "", "approver": "担当の委員が、それぞれ", "can": True, "page": "sr8", "q": {"cq": c["id"]}})
            k = ks2 = sum(1 for o in fo if len([r for r in oks if r["outcome"] == o]) >= 2 and not get("SR8", f"{c['id']}#{o}"))
            if k: approvals.append({"kind": "SR-8 の不一致", "target": c["title"], "count": k, "record": "", "approver": "担当の委員", "can": True, "page": "sr8", "q": {"cq": c["id"]}})
        nc = n["flow"]["s1_conflict"] + n["flow"]["s2_conflict"]
        if nc and (lead or mine):
            approvals.append({"kind": "スクリーニングの協議の結論", "target": f"{c['title']}", "record": f"2名の判定が不一致の文献 {nc}件(一次 {n['flow']['s1_conflict']}件、二次 {n['flow']['s2_conflict']}件)。協議の結論の記録なし",
                              "approver": "担当の委員 2名の協議と、第三者の意見(SR委員長への報告)", "can": True, "page": "screening", "q": {"cq": c["id"], "show": "conflict"}})
        # いま行う作業: この利用者の作業を、時期ごとに数え、残りがある最初の時期の作業だけを返す
        mineit = {k: [] for k, _ in PERIODS}
        def add(k, label, cnt, page, q=None):
            if cnt and cnt > 0: mineit[k].append({"label": label, "n": int(cnt), "page": page, "q": {"cq": cid, **(q or {})}})
        if mine: add("1", "判定する文献", o1, "screening", {"show": "my1"}); add("2", "判定する文献", o2, "screening", {"show": "my2"})
        if mine or lead: add("1", "判定が分かれた文献", f["s1_conflict"], "screening", {"show": "conflict"}); add("2", "判定が分かれた文献", f["s2_conflict"], "screening", {"show": "conflict"})
        if mine:
            add("3", "PDF を登録する採用文献", f["s2_include"] - f["registered"], "papers"); add("3", "研究特性の承認", kc, "papers"); add("3", "研究特性の不一致", kc2, "papers")
            add("3", "SR-5 を提出する文献", n["f45_need"] - my_work[-1]["f45_submitted_mine"], "f45")
        if mine or lead:
            ws = [w for w in wait if lead or me in w["submitted"]]
            if ws: add("3", "SR-5 の照合・確定", len(ws), "f45", {"pmid": ws[0]["pmid"], "outcome": ws[0]["outcome"]})
        if mine: add("4", "SR-8 の承認", ks, "sr8"); add("4", "SR-8 の不一致", ks2, "sr8")
        if mine and cur == "5": add("5", "EtD の提出", 1, "etd")   # 原稿を書く委員は、その項目の担当(企画書「2.執筆担当」)
        if "統括委員会" in g and cur == "6" and (frq or cid in decided): add("6", "EtD・推奨の確定", 1, "etd")
        up = next((k for k, _ in PERIODS if mineit[k]), "")
        if up: now_.append({"cq": cid, "title": c["title"], "period": up, "items": mineit[up]})
        if n["etd_status"] == ETD_SUBMITTED:
            approvals.append({"kind": "EtD・推奨の確定", "target": f"{c['title']}", "record": f"状態 {ETD_SUBMITTED}。" + (f"投票 合意率 {n['etd_agreement']}%" if n["etd_agreement"] is not None else "投票の記録なし"),
                              "approver": "統括委員会", "can": "統括委員会" in g, "page": "etd", "q": {"cq": c["id"]}})
    my_votes = []
    if g & (ROLE_GROUP | ROLE_ADMIN):
        r = live
        if r and me in r["voters"] and not get("VOTED", f"ALL#{r['round']}#{me}"):
            my_votes.append({"round": int(r["round"]), "deadline": r.get("deadline", ""), "items": sum(1 for it in r["items"] if me in it["eligible"])})
            now_.insert(0, {"cq": "", "title": "全ての CQ", "period": "6", "items": [{"label": f"第{int(r['round'])}回の投票" + (f"(締切 {r['deadline']})" if r.get("deadline") else ""), "n": my_votes[0]["items"], "unit": "項目", "page": "vote", "q": {}}]})
    if g & ROLE_ADMIN and sr_view:   # 投票の運営(統括委員会): 受付中は終了と集計、全ての CQ の EtD が提出済みなら開始
        tgt = [x for x in out_cq if x.get("kind") != "FRQ"]
        if live: now_.insert(0, {"cq": "", "title": "全ての CQ", "period": "6", "items": [{"label": f"第{int(live['round'])}回の投票の終了と集計(投票済み {len(query('VOTED', 'ALL#' + str(live['round']) + '#'))} / {len(live['voters'])}名)", "page": "vote", "q": {}}]})
        elif tgt and all(x["counts"]["etd_status"] in (ETD_SUBMITTED, "確定") for x in tgt if x["id"] not in decided) and any(x["id"] not in decided for x in tgt) and vote_next(rounds, tgt)[0]:
            now_.insert(0, {"cq": "", "title": "全ての CQ", "period": "6", "items": [{"label": "投票の開始(対象の CQ の EtD が、全て提出済み)", "page": "vote", "q": {}}]})
    soron = sorted((soron_norm(s) for s in query("SORON")), key=lambda s: s["key"]) if soron_view else []
    my_soron = [s for s in soron if is_author(user, s)]
    for s in soron:
        if s.get("status") == "提出済み" and (g & ROLE_ADMIN or is_author(user, s)):
            approvals.append({"kind": "総論の査読・完了", "target": f"総論{s['label']} {s['title']}", "record": "状態 提出済み。" + (f"原稿 {s['file']}" if s.get("file") else "原稿の記録なし"),
                              "approver": "統括委員会", "can": bool(g & ROLE_ADMIN), "page": "soron", "q": {}})
    notices = consult_notices(user) if sr_view else []   # 協議の依頼(スクリーニング、研究特性、SR-5、SR-8 で、2名の内容・判定が違う。統括委員長の決定 2026-12-10)
    return {"user": user, "notices": notices, **({"mail_wait": mail_waiting()} if set(user["groups"]) & ROLE_ADMIN else {}), "now": now_, "periods": [{"no": k, "mark": PERIOD_MARK[k], "name": v} for k, v in PERIODS], "my_work": my_work, "cq": out_cq, "my_cq": [{"id": c["id"], "title": c["title"], "progress": c["progress"]} for c in out_cq if c["mine"]],
            "my_votes": my_votes, "my_f45_todo": todo[:50], "my_f45_todo_count": len(todo), "approvals": approvals[:200], "approvals_count": len(approvals),
            "my_soron": [{"key": s["key"], "label": s["label"], "title": s["title"], "status": s["status"]} for s in my_soron],
            "soron_summary": {st: sum(1 for s in soron if s.get("status") == st) for st in SORON_STATES}}


# ---------- ルーティング ----------
def handler(event, context=None):
    global AUDIT_SRC
    AUDIT_SRC = "自動" if event.get("task") else "設定" if event.get("source") == "mac" else ""   # 作成経過の記録に残す、この呼び出しの出どころ(画面からの呼び出しは、source を指定できない)
    if event.get("task") == "draft45":  # 非同期の下書き(自分自身を invoke)
        return run_draft45(event)
    if event.get("task") == "draft_etd":
        return run_draft_etd(event)
    if event.get("task") == "run_search":
        return run_search(event)
    if event.get("task") == "title_screen":   # 以前の版が送った、続きの呼び出し。1回分だけ進めて終わる(自分自身を呼ばない)
        title_round(event.get("cq", ""), event.get("user") or {"name": "system", "email": ""}); return {"ok": True}
    if event.get("task") == "draft_sr8":
        return run_draft_sr8(event)
    if event.get("task") == "extract_info":   # 論文情報(研究特性)の抽出(委員が「抽出し直す」を押したとき)
        return run_extract_info(event)
    if event.get("task") == "notify":   # お知らせの一覧の作成(1時間ごとに、AWS が呼ぶ。メールは、送らない)
        return notify_round()
    if event.get("task") == "prepare":   # 委員の操作の後の、書類の用意(AI下書き)。この呼び出しの中で、1回分ずつ繰り返す(自分自身を呼ばない)
        return run_prepare(event, context)
    method = (event.get("requestContext") or {}).get("http", {}).get("method") or event.get("httpMethod", "GET")
    path = event.get("rawPath") or event.get("path") or "/"
    path, _, q = path.partition("?")
    qs = dict(event.get("queryStringParameters") or {}) or {k: v for k, v in __import__("urllib.parse", fromlist=["x"]).parse_qsl(q)}
    body = {}
    if event.get("body"):
        try:
            body = json.loads(event["body"])
        except Exception:
            return resp(400, {"error": "JSON の形式で送信してください"})
    if not isinstance(body, dict): return resp(400, {"error": "入力の形式が違います"})   # 本文は、JSON のオブジェクトに限る(配列・数・文字列は受け付けない)
    if qs: body["_query"] = qs
    try:
        user = caller(event)
        if not user["email"]:
            return resp(401, {"error": "メールアドレスの確認の後に、利用できます。統括委員長に連絡してください" if user.get("unverified") else "ログインが必要です"})
        return route(method, [p for p in path.split("/") if p], body, user)
    except Forbidden as e:
        return resp(403, {"error": str(e)})
    except KeyError as e:
        return resp(400, {"error": f"入力に必要な項目: {e}"})
    except Exception:   # 想定していない誤り。経路と例外は、関数のログ(CloudWatch)に残す。画面には、内部の情報を返さない
        import traceback
        print("UNHANDLED", method, path, traceback.format_exc())
        return resp(500, {"error": "処理が途中で止まりました。入力した内容を確認してください。続くときは、行った操作を、統括委員長に連絡してください"})


# ---------- 協議の依頼と、お知らせの送信 ----------
# 統括委員長の決定(2026-12-11。「メールをClaudeが送るのは信用ならない」): ポータルは、メールを送らない(送信の処理と、AWS の送信の権限を、持たない)。統括委員長が、自分のメールソフトから送る。
# ポータルは、1時間ごとに、委員ごとの「知らせる内容」(前回の送信の記録の後に加わった項目)を集計し、統括委員会の画面「お知らせの送信」に、相手・宛先・件名・本文を出す。
# 統括委員長は、「メールを作る」を押して、自分のメールソフトで送り、「送信済みにする」を押す(送信の記録)。知らせる場面は、決定(2026-12-10)のとおり: 協議が要る全ての場面
# (スクリーニングの不一致、研究特性、SR-5、SR-8 で、2名の内容・判定が違うとき、その 2名)、投票の開始(投票者)、作業の対象の追加(その委員の「いま行う作業」に、新しい作業が出たとき)。
# 宛先は、委員の記録に登録されたアカウントのメールアドレス(アカウントの登録がある委員だけを、一覧に出す)。画面には、協議の依頼を、赤い枠で出す。
CONSULT_LABELS = ("判定が分かれた文献", "研究特性の不一致", "SR-5 の照合・確定", "SR-8 の不一致")   # 「いま行う作業」の行のうち、協議の依頼として別に知らせるもの
SYSTEM_USER = {"name": "ポータル(自動)", "email": "", "uid": "", "pid": "system", "groups": [], "cqs": [], "soron": []}


def consult_notices(user):
    """協議の依頼: この委員が判定・承認した文献・アウトカムのうち、相手の委員と、判定・内容が違うもの。記録から数える。
    戻り値: [{key, kind, cq, title, cnt(件数), with(相手の氏名), text(画面とメールに出す文), page, q, at}]"""
    me = user["pid"]; out = []; ms = query("MEMBER"); pp = {**people(ms), **{m["sk"]: m for m in ms}}
    names = lambda ids: sorted(labels(ids, pp=pp).values()); ja = lambda ns: "・".join(ns) or "相手の委員"
    f45n = {}
    for n_ in query("NOTICE", f"{me}#"): f45n.setdefault(n_.get("cq", ""), []).append(n_)
    for cid in list(dict.fromkeys(list(user.get("cqs") or []) + sorted(f45n))):
        c = get("CQ", cid)
        if not c: continue
        title = c["title"]
        if cid in (user.get("cqs") or []):
            cands, recs = screen_data(cid); cf = {"s1": [0, set()], "s2": [0, set()]}
            for cd in cands:
                rs = recs.get(cd["pmid"])
                if not rs: continue
                for st in ("s1", "s2"):
                    judges = {r["reviewer"] for r in rs if (r.get(st) or {}).get("decision")}
                    if me in judges and stage_result(cd, rs, st).get("state") == "不一致": cf[st][0] += 1; cf[st][1] |= judges - {me}
            for st, sja in (("s1", "一次スクリーニング"), ("s2", "二次スクリーニング")):
                k, others = cf[st]
                if k: out.append({"key": f"scr|{cid}|{st}", "kind": "スクリーニングの協議の依頼", "cq": cid, "title": title, "cnt": k, "n": k, "with": names(others), "page": "screening", "q": {"cq": cid, "show": "conflict"},
                                  "text": f"{title} {sja}: {ja(names(others))} と、判定が分かれた文献が {k}件あります。2名で協議し、SR委員長の意見を聞いて、「不一致」の一覧で「協議の結論を記録する」を押してください。"})
            ps = [p for p in query("PAPER", f"{cid}#") if me in (p.get("chars_ok") or {}) and len(p.get("chars_ok") or {}) >= 2 and not p.get("chars_agreed_by")]
            if ps:
                others = {k for p in ps for k in p["chars_ok"]} - {me}
                out.append({"key": f"info|{cid}", "kind": "研究特性の協議の依頼", "cq": cid, "title": title, "cnt": len(ps), "n": len(ps), "with": names(others), "page": "papers", "q": {"cq": cid},
                            "text": f"{title} 研究特性: {ja(names(others))} と、内容が違う文献が {len(ps)}件あります。2名で協議し、「論文」の行の「研究特性を編集」で、同じ内容で承認し直してください。"})
            oks = {}
            for r in query("SR8OK", f"{cid}#"): oks.setdefault(r["outcome"], set()).add(r["by"])
            os_ = [o for o, by in oks.items() if me in by and len(by) >= 2 and not get("SR8", f"{cid}#{o}")]
            if os_:
                others = {k for o in os_ for k in oks[o]} - {me}
                out.append({"key": f"sr8|{cid}", "kind": "SR-8 の協議の依頼", "cq": cid, "title": title, "cnt": len(os_), "n": len(os_), "with": names(others), "page": "sr8", "q": {"cq": cid},
                            "text": f"{title} SR-8: {ja(names(others))} と、内容が違うアウトカムが {len(os_)}件あります。2名で協議し、「SR-8 エビデンス総体」で、同じ内容で承認し直してください。"})
        for n_ in sorted(f45n.get(cid, []), key=lambda x: x.get("at", "")):
            w = list(n_.get("with") or [])
            out.append({"key": f"f45|{cid}|{n_['pmid']}|{n_['outcome']}", "kind": "SR-5 の協議の依頼", "cq": cid, "title": title, "cnt": 1, "n": int(n_.get("n") or 0), "with": w, "pmid": n_["pmid"], "outcome": n_["outcome"], "at": n_.get("at", ""),
                        "page": "f45", "q": {"cq": cid, "pmid": n_["pmid"], "outcome": n_["outcome"]},
                        "text": f"{title} PMID {n_['pmid']} / {n_['outcome']}: {ja(w)} と、内容が違う欄が {int(n_.get('n') or 0)}件あります。2名で協議し、「照合の結果を確定する」を押してください。"})
    return out


def member_user(m):
    """委員の記録から、その委員の利用者の情報(画面からの要求と同じ形)を作る。お知らせの一覧の、委員ごとの集計に使う。"""
    return {"email": "", "email_raw": "", "groups": list(m.get("roles") or []), "name": roster_name(m.get("name", "")), "uid": "", "pid": m["sk"], "cqs": list(m.get("cqs") or []), "soron": list(m.get("soron") or [])}


def mail_items(d):
    """ホームの内容(dashboard の戻り値)から、統括委員長がメールで知らせる項目を作る。戻り値: [(キー, 件数, 節, 文)]。節: 協議 / 投票 / 作業"""
    out = [(n_["key"], int(n_["cnt"]), "協議", f"{n_['kind']}: {n_['text']}") for n_ in d.get("notices") or []]
    for v in d.get("my_votes") or []:
        out.append((f"vote|{v['round']}", 1, "投票", f"第{v['round']}回の推奨の投票が始まりました(対象 {v['items']}項目" + (f"、締切 {v['deadline']}" if v.get("deadline") else "") + ")。メニューの「推奨の投票」で、全ての項目を選び、「投票する」を押してください。"))
    for row in d.get("now") or []:
        for it in row.get("items") or []:
            lab = it["label"]
            if lab in CONSULT_LABELS or re.match(r"第\d+回の投票", lab): continue   # 協議の依頼と投票は、上の節で知らせる。投票の終了と集計(統括委員会)は、投票のたびに件数が変わるため、知らせない
            cnt = int(it.get("n") or 1); unit = it.get("unit", "件")
            out.append((f"task|{row['cq']}|{row['period']}|{lab}", cnt, "作業", f"{row['title']} {PERIOD_MARK.get(row['period'], '')} {dict(PERIODS).get(row['period'], '')}: {lab}" + (f" {cnt}{unit}" if "n" in it else "")))
    return out


def mail_text(name, new, site):
    """統括委員長が送るメールの、件名と本文の案。new: mail_items のうち、前回の送信の記録の後に加わった項目。"""
    sec = {k: [line for _, _, s, line in new if s == k] for k in ("協議", "投票", "作業")}
    subject = "【CIPN GL2028 作成ポータル】ご対応の依頼(" + "、".join(f"{ja} {len(sec[k])}件" for k, ja in (("協議", "協議の依頼"), ("投票", "投票"), ("作業", "新しい作業")) if sec[k]) + ")"
    L = [f"{name} 先生", "", "がん薬物療法に伴う末梢神経障害診療ガイドライン2028年版 GL作成ポータルからのお知らせです。", "前回のお知らせの後に加わった、ご対応の依頼は、次のとおりです。", ""]
    for k, head in (("協議", "■ 協議の依頼(2名の内容・判定が違うもの)"), ("投票", "■ 推奨の投票"), ("作業", "■ 新しい作業(ホームの「いま行う作業」)")):
        if sec[k]: L += [head] + [f"・{x}" for x in sec[k]] + [""]
    L += ([f"ポータル: {site}"] if site else []) + ["ログインすると、ホームの上部に、同じ内容が出ます(協議の依頼は、赤い枠)。「開く」を押すと、その作業の画面に移ります。", "",
          "このメールは、統括委員長が、ポータルの記録をもとに送っています。", "ご質問は、このメールへの返信で、統括委員長に連絡してください。"]
    return subject, "\n".join(L)


def mail_to(m):
    """委員の記録に登録されたアカウントのメールアドレス(統括委員長が送るメールの宛先)。"""
    return [a.get("account") or a.get("email", "") for a in accounts(m) if a.get("account") or a.get("email")]


def notify_round(only=None):
    """お知らせの一覧を、1回分作る(1時間ごとに、AWS が呼ぶ。統括委員会の画面「お知らせの送信」の「一覧を作り直す」と、setup_portal.sh からも呼べる)。メールは、送らない。
    委員ごとに、ホームの内容を集計し、前回の送信の記録の後に加わった項目(キーが新しい、または件数が増えた項目)があるとき、件名と本文の案を、委員ごとの記録(MAILSTATE の pending)に置く。
    比較の基準(MAILSTATE の items。項目のキー → 件数)は、統括委員会が「送信済みにする」を押したときに、その案の集計の内容に変わる。
    戻り値: {status, members(アカウントの登録がある委員), waiting(知らせる相手), failed, errors, at}"""
    try:   # 2つの実行(1時間ごとの実行と、画面・setup_portal.sh からの実行)が重なったときは、後の実行を止める(同じ記録を、2つの実行が書き換えないため)。印は、15分で無効になる
        table().put_item(Item={"pk": "CONFIG", "sk": "mail_lock", "until": int(time.time()) + 900}, ConditionExpression="attribute_not_exists(pk) OR #u < :now", ExpressionAttributeNames={"#u": "until"}, ExpressionAttributeValues={":now": int(time.time())})
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException": raise
        return {"status": "実行中", "members": 0, "waiting": 0, "failed": 0, "errors": []}
    try:
        with screen_memo(): return notify_members(only)   # 1回分の中では、同じ項目の文献を 1回だけ読む
    finally: table().delete_item(Key={"pk": "CONFIG", "sk": "mail_lock"})


def notify_members(only=None):
    waiting, failed, errors, n = 0, 0, [], 0
    for m in sorted(query("MEMBER"), key=lambda m: m["sk"]):
        if not mail_to(m) or not m.get("roles") or (only and m["sk"] not in only): continue
        n += 1
        try: items = mail_items(dashboard(member_user(m)))
        except Exception as e: failed += 1; errors.append(f"{m.get('name', '')}: 集計に失敗 {type(e).__name__}"); continue
        st = get("MAILSTATE", m["sk"]) or {}; old = {k: int(v) for k, v in (st.get("items") or {}).items()}; cur = {k: c for k, c, _, _ in items}
        keep = {k: v for k, v in st.items() if k not in ("pk", "sk", "updated_at", "pending", "last_error", "last_error_at")}
        new = [it for it in items if it[1] > old.get(it[0], 0)]
        if not new:   # 加わった項目がない(作業が済んだ、協議の結論が記録された)。案を除き、減った件数を、次の比較の基準にする
            if cur != old or st.get("pending"): put("MAILSTATE", m["sk"], {**keep, "items": cur})
            continue
        waiting += 1; subject, text = mail_text(roster_name(m.get("name", "")), new, SITE_URL); p = st.get("pending") or {}
        if (p.get("subject"), p.get("text")) == (subject, text):   # 同じ内容の案は、作った日時を変えない(画面の表示と、「送信済みにする」の照合に使う)。集計の内容だけを、新しくする
            if {k: int(v) for k, v in (p.get("cur") or {}).items()} != cur: put("MAILSTATE", m["sk"], {**keep, "items": old, "pending": {**p, "cur": cur}})
            continue
        put("MAILSTATE", m["sk"], {**keep, "items": old, "pending": {"subject": subject, "text": text, "n": len(new), "cur": cur, "at": now()}})
    out = {"status": "完了", "members": n, "waiting": waiting, "failed": failed, "errors": errors[:20], "at": now()}
    put("CONFIG", "mail_last", out); return out


def mail_waiting():
    """知らせる相手の人数(件名と本文の案がある委員。記録から数える)。統括委員会のホームと、メニューに出す。"""
    return sum(1 for s in query("MAILSTATE") if s.get("pending"))


def mail_admin(method, parts, body, user):
    # GET  /admin/mail                 お知らせの一覧(委員ごとの宛先、件名と本文の案、直近の送信の記録)と、直近の集計の結果(統括委員会)
    # POST /admin/mail/run             一覧を、1回分作り直す(1時間ごとの実行と同じ。本番では、裏で実行し、{"status": "開始"} を返す)
    # POST /admin/mail/sent            {"member": 委員の記録の番号, "at": 画面に出ていた案の日時}  統括委員会が、自分のメールソフトで送った後に、送信の記録を残す
    # POST /admin/mail/sender-removed  以前の版(ポータルが送る方式)の、送信元の設定の記録を除く(setup_portal.sh が、AWS の送信元の登録を除いた後に呼ぶ)
    require(user, ROLE_ADMIN); sub = parts[2] if len(parts) > 2 else ""
    if method == "POST" and sub == "run":   # 本番では、裏で実行する(委員の人数分の集計が、画面からの要求の時間の上限 29秒を超えるため)。結果は、GET /admin/mail の last に出る
        if FUNCTION: boto3.client("lambda").invoke(FunctionName=FUNCTION, InvocationType="Event", Payload=json.dumps({"task": "notify"}).encode()); return resp(202, {"status": "開始"})
        return resp(200, notify_round())
    if method == "POST" and sub == "sent":
        m = get("MEMBER", str(body.get("member", ""))); st = get("MAILSTATE", m["sk"]) if m else None; p = (st or {}).get("pending")
        if not m: return resp(404, {"error": "該当する委員の記録は 0件です"})
        if not p or p.get("at") != body.get("at"): return resp(409, {"error": "この委員へのお知らせの内容が、表示の後に変わりました。一覧を読み直して、内容を確かめてください"})
        name = roster_name(m.get("name", ""))
        put("MAILSTATE", m["sk"], {"items": p.get("cur") or {}, "last_mail_at": now(), "last_subject": p["subject"], "last_n": int(p.get("n") or 0), "last_by": user["name"], "mails": int(st.get("mails") or 0) + 1})
        audit(user, "お知らせの送信の記録", name, f"{p['subject']}。宛先 {len(mail_to(m))}件"); return resp(200, {"ok": True, "name": name})
    if method == "POST" and sub == "sender-removed":
        old = get("CONFIG", "mail")
        if old: table().delete_item(Key={"pk": "CONFIG", "sk": "mail"}); audit(user, "送信元の登録の削除", "ポータルが送る方式の設定", "ポータルは、メールを送らない。統括委員長が、自分のメールソフトから送る")
        return resp(200, {"removed": bool(old)})
    if method != "GET" or sub: return resp(404, {"error": "該当する記録は 0件です"})   # 以前の版の操作(送信元の設定、確認のメール)は、ない
    ms = [m for m in sorted(query("MEMBER"), key=lambda m: m["sk"]) if m.get("roles")]; sts = {s["sk"]: s for s in query("MAILSTATE")}; rows = []
    for m in ms:
        st = sts.get(m["sk"]) or {}; p = st.get("pending") or None
        rows.append({"id": m["sk"], "name": roster_name(m.get("name", "")), "to": mail_to(m), "pending": {k: p.get(k) for k in ("subject", "text", "n", "at")} if p else None,
                     "last_mail_at": st.get("last_mail_at", ""), "last_subject": st.get("last_subject", ""), "last_n": int(st.get("last_n") or 0), "last_by": st.get("last_by", ""), "mails": int(st.get("mails") or 0)})
    return resp(200, {"site": SITE_URL, "old_sender": (get("CONFIG", "mail") or {}).get("from", ""), "last": {k: v for k, v in (get("CONFIG", "mail_last") or {}).items() if k not in ("pk", "sk")},
                      "with_account": sum(1 for m in ms if mail_to(m)), "members": len(ms), "waiting": sum(1 for r in rows if r["pending"]), "rows": rows})


AUDIT_ADMIN_ONLY = {"利用申請", "利用申請の承認", "利用申請の却下", "委員の記録の作成", "委員の記録の変更", "委員の記録の変更と招待", "アカウントの登録", "アカウントの登録(統括委員会の操作)", "メールアドレスをあらかじめ登録", "あらかじめ登録したメールアドレスを除いた", "アカウントの登録と招待", "アカウントの登録を除いた", "アカウントの登録の移行", "利用者の登録", "利用者の登録と招待", "利用者の削除", "投票除外の登録", "COI の確認の登録", "辞退の反映", "担当の交代の反映", "担当の追加の反映", "委員の記録の氏名の表記"}   # 氏名・所属・メールアドレス・COI を含む記録
# 担当の変更を含む「企画書に合わせて更新」の行(変更の前後の、担当の氏名を含む)も、統括委員会だけが閲覧できる(統括委員長の指示 2026-12-25「ポータルには出ないよね」。辞退した委員の氏名が、委員に見える区分に出ないようにする)
assignee_change = lambda a: a.get("action") == "企画書に合わせて更新" and "担当 " in str(a.get("detail", "")) and "総論" not in str(a.get("target", ""))
SORON_ONLY = {"me", "meta", "dashboard", "notices", "soron", "audit", "docs", "access", "update"}  # 総説執筆者だけの利用者が使える範囲(SRの流れとは分離)
SR_ONLY = {"me", "meta", "dashboard", "notices", "cq", "papers", "f45", "sr8", "etd", "gl2023", "screening", "search", "audit", "export", "docs", "access", "update", "import"}


def route(method, parts, body, user):
    head = parts[0] if parts else ""
    g = set(user["groups"])
    if not g and head not in ("me", "access"):
        raise Forbidden("このアカウントは、委員の記録への登録の前です。ログインし直し、委員の一覧から氏名を選んで、登録してください")
    if g and g <= {"総説執筆者", "外部評価委員"} and head not in SORON_ONLY:
        raise Forbidden("総論の流れの画面だけを利用できます")
    if g and g <= {"SR委員"} and head not in SR_ONLY:
        raise Forbidden("SRの流れの画面だけを利用できます")
    if head == "me":
        return resp(200, user)
    if head == "meta":
        return resp(200, {"stages": CQ_STAGES, "soron_states": SORON_STATES, "phases": PHASES, "groups": GROUPS, "item_keys": ITEM_KEYS, "item_ja": ITEM_JA,
                          "chemo_classes": CHEMO_CLASSES, "names": plan_names(), "sr8_keys": SR8_KEYS, "sr8_ja": SR8_JA, "etd_considerations": ETD_CONSIDERATIONS, "strength": STRENGTH, "cert": CERT, "periods": [{"no": k, "mark": PERIOD_MARK[k], "name": v} for k, v in PERIODS]})
    if head == "dashboard":
        with screen_memo(): return resp(200, dashboard(user))
    if head == "notices":   # GET /notices  協議の依頼(この委員の分)。メニューの赤い件数の表示に使う。統括委員会には、知らせる相手の人数も返す
        return resp(200, {"notices": consult_notices(user), **({"mail_wait": mail_waiting()} if g & ROLE_ADMIN else {})})
    if head == "admin" and parts[1:2] == ["mail"]:
        return mail_admin(method, parts, body, user)
    if head == "admin" and parts[1:2] in (["pdf-targets"], ["pdf-results"], ["pdf-list"]):
        return pdf_admin(method, parts, body, user)
    if head == "admin" and parts[1:2] == ["title-rule-check"] and method == "GET":
        # GET /admin/title-rule-check/<CQ>  タイトルに CIPN の語があり、タイトルに介入語がない文献と、AI の一次スクリーニングの結果(統括委員会。fetch.sh が、項目ごとに呼ぶ)
        require(user, ROLE_ADMIN); c_ = get("CQ", parts[2]) if len(parts) > 2 else None
        if not c_: return resp(404, {"error": "CQ・FRQ の記録は 0件です"})
        return resp(200, title_rule_check(c_))
    if head == "admin" and parts[1:2] == ["seed"] and method == "POST":
        require(user, ROLE_ADMIN); return resp(200, seed(user))
    if head == "admin" and parts[1:2] == ["migrate-users"] and method == "POST":
        # POST /admin/migrate-users  委員の記録を、企画書の名簿から作り、以前の版の利用者の記録を、委員の記録へのアカウントの登録に移す(setup_portal.sh が呼ぶ。何度実行してもよい)
        require(user, ROLE_ADMIN); return resp(200, migrate_users(user))
    if head == "admin" and parts[1:2] == ["redo-sr"]:
        # POST /admin/redo-sr {"version": "...", "old_queries": [検索計画の式]}  SR のやり直し(版ごとに 1回)  GET: 現在の版
        require(user, ROLE_ADMIN); return resp(200, redo_sr(user, body.get("version"), body.get("old_queries")) if method == "POST" else (get("SRMETA", "version") or {}))
    if head == "admin" and parts[1:2] == ["ai-model"]:
        # POST /admin/ai-model {"candidates": [モデル ID]} または {"discover": true}(候補を、ポータルの側で AWS の一覧から作る)  候補を順に、実際に呼んで確かめ、最初に応答したものを、AI の下書きに使うモデルとして記録する  GET: 記録
        require(user, ROLE_ADMIN); return resp(200, ai_model_select(user, body.get("candidates"), bool(body.get("discover"))) if method == "POST" else (get("AIMODEL", "current") or {}))
    if head == "admin" and parts[1:2] == ["sr-status"] and method == "GET":
        require(user, ROLE_ADMIN); return resp(200, sr_status())   # 検索と文献の登録の確認(記録された件数)
    if head == "admin" and parts[1:2] == ["title-screen"] and method == "POST":
        # POST /admin/title-screen {"cq": "P1"}  タイトルスクリーニング(AI)を、1回分だけ進める(残りがなくなるまで、setup_portal.sh が繰り返し呼ぶ)
        require(user, ROLE_ADMIN)
        if not get("CQ", str(body.get("cq") or "")): return resp(404, {"error": "該当する記録は 0件です"})
        return resp(200, title_round(str(body["cq"]), user))
    if head == "admin" and parts[1:2] == ["abstract-screen"] and method == "POST":
        # POST /admin/abstract-screen {"cq": "P1"}  AI の抄録の判定を、1回分だけ進める(タイトルスクリーニングの後。残りがなくなるまで、setup_portal.sh が繰り返し呼ぶ)
        require(user, ROLE_ADMIN)
        if not get("CQ", str(body.get("cq") or "")): return resp(404, {"error": "該当する記録は 0件です"})
        return resp(200, abs_round(str(body["cq"]), user))
    if head == "admin" and parts[1:2] == ["pubtypes"] and method == "POST":
        # POST /admin/pubtypes {"limit": 400}  除外でない文献の、PubMed の出版の種類を取得して記録し、出版の種類の規則を当てる(残りがなくなるまで、setup_portal.sh が繰り返し呼ぶ)
        require(user, ROLE_ADMIN); r = pubtype_round(user, int(body.get("limit") or PT_BATCH))
        return resp(502 if r.get("error") else 200, r)
    if head == "admin" and parts[1:2] == ["prepare"] and method == "POST":
        # POST /admin/prepare {"cq": "P1"}  AI 採用候補の書類(「論文」への登録、抄録からの SR-5 の AI下書き)の用意を、1回分だけ進める(残りがなくなるまで、setup_portal.sh が繰り返し呼ぶ)
        require(user, ROLE_ADMIN)
        if not get("CQ", str(body.get("cq") or "")): return resp(404, {"error": "該当する記録は 0件です"})
        cqid = str(body["cq"]); owner = "setup-" + new_id(); t0 = time.time()
        if not prep_lock(cqid, owner):   # 委員の操作の後の、自動の用意が進行中: この回は進めない(呼び出した側が、間を置いて、もう一度呼ぶ)
            return resp(200, {**{k: v for k, v in (get("PREP", cqid) or {}).items() if k not in ("pk", "sk")}, "cq": cqid, "status": "途中", "wait": True, "phase": "", "left": max(1, int((get("PREP", cqid) or {}).get("left") or 0)), "error": "", "transient": False})
        try: r = prepare_round(cqid, user)
        finally: prep_unlock(cqid, owner)
        if r.get("status") == "完了" and float((get("PREPKICK", cqid) or {}).get("t") or 0) > t0: start_prepare(cqid, user)   # この回の間に、委員の操作があった: その分を、続けて用意する
        return resp(200, r)
    if head == "admin" and parts[1:2] == ["ai-screen"]:
        require(user, ROLE_ADMIN); return resp(200, ai_screen_all(user) if method == "POST" else ai_screen_status())
    if head == "phase":
        if method == "PUT":
            require(user, ROLE_ADMIN)
            if body["phase"] not in PHASES: return resp(400, {"error": "段階の値が不正です"})
            put("PHASE", "current", {"phase": body["phase"]}); audit(user, "段階の変更", "全体", body["phase"]); return resp(200, {"ok": True})
        return resp(200, get("PHASE", "current") or {})
    if head == "users":
        return users(method, parts, body, user)
    if head == "cq":
        return cq(method, parts, body, user)
    if head == "papers":
        return papers(method, parts, body, user)
    if head == "import":
        return imports(method, parts, body, user)
    if head == "f45":
        return f45(method, parts, body, user)
    if head == "sr8":
        return sr8(method, parts, body, user)
    if head == "etd":
        return etd(method, parts, body, user)
    if head == "gl2023" and parts[1:2] == ["soron"]:
        return gl2023_soron(method, parts, body, user)
    if head == "gl2023":
        return gl2023(method, parts, body, user)
    if head == "export":
        return export(method, parts, body, user)
    if head == "soron":
        return soron(method, parts, body, user)
    if head == "docs":
        return docs(method, parts, body, user)
    if head == "access":
        return access(method, parts, body, user)
    if head == "vote":
        if not (g & (ROLE_GROUP | ROLE_ADMIN)): raise Forbidden("推奨の投票は、統括委員会・作成グループに限ります")
        return vote(method, parts, body, user)
    if head == "update":
        return update(method, parts, body, user)
    if head == "sync" and parts[1:2] == ["state"]:
        # GET・PUT /sync/state : 共有ドライブの Update 版ごとの、最後に転送した内容の要約値(どちらが変わったかを判定する)
        require(user, ROLE_ADMIN)
        if method == "GET": return resp(200, {x["sk"]: x.get("digest", "") for x in query("SYNCSTATE")})
        for k, v in (body.get("items") or {}).items(): put("SYNCSTATE", str(k), {"digest": str(v)})
        return resp(200, {"ok": True})
    if head == "sync":
        # POST /sync/log : 統括委員長の Mac が、ポータル → 共有ドライブへ転送した内容を、作成経過の記録に残す(転送の内容を後で確認できるようにする)
        require(user, ROLE_ADMIN)
        if method != "POST": return resp(405, {"error": "方法が不正です"})
        audit(user, "共有ドライブへの転送", "ポータル → 共有ドライブ", f"転送 {int(body.get('copied', 0))}件、変更なしで飛ばした {int(body.get('skipped', 0))}件。" + str(body.get("detail", ""))[:800]); return resp(200, {"ok": True})
    if head == "screening":
        return screening(method, parts, body, user)
    if head == "search":
        return search(method, parts, body, user)
    if head == "audit":
        # GET /audit?view=work|other|all&q=<語>&offset=<位置>   画面用: 区分ごとに、新しい順に 100件ずつ(audit_page)
        # GET /audit                                             以前の形: 一覧(新しい順に AUDIT_LIST_MAX 件まで)
        rows = sorted(query("AUDIT"), key=lambda a: a["sk"], reverse=True); qs = body.get("_query") or {}
        if not (g & ROLE_ADMIN):   # 統括委員会以外には、メールアドレスと、利用者の管理・投票除外(COI)の記録を返さない
            rows = [{k: ("(氏名の登録なし)" if k == "actor" and "@" in str(v) else v) for k, v in a.items() if k != "email"} for a in rows if a.get("action") not in AUDIT_ADMIN_ONLY and not assignee_change(a)]
        return resp(200, audit_page(rows, qs) if "view" in qs else rows[:AUDIT_LIST_MAX])
    return resp(404, {"error": "該当する記録は 0件です"})


# ---------- 委員の記録(権限の設定)と、アカウントの登録 ----------
def account_uid(email):
    """このメールアドレスのアカウントの UID(Cognito の sub)。アカウントがなければ、空。"""
    if not USER_POOL or not email: return ""
    idp = boto3.client("cognito-idp")
    try: u = idp.admin_get_user(UserPoolId=USER_POOL, Username=email)
    except idp.exceptions.UserNotFoundException: return ""
    return next((x["Value"] for x in u.get("UserAttributes", []) if x["Name"] == "sub"), "")


def grants(body, old=None):
    """権限の設定の入力: 役割、記録を変更できる CQ・FRQ、原稿を変更できる総論。入力にない項目は、以前の設定のままにする。存在しない CQ・総論は、受け付けない。戻り値: (roles, cqs, soron, 存在しない項目)"""
    old = old or {}; order = plan_order()
    roles = [g for g in body["roles"] if g in GROUPS] if "roles" in body else list(old.get("roles") or [])
    cqs = [str(x) for x in body["cqs"]] if "cqs" in body else list(old.get("cqs") or [])
    soron = [str(x) for x in body["soron"]] if "soron" in body else list(old.get("soron") or [])
    bad = [x for x in cqs if not get("CQ", x)] + [x for x in soron if not get("SORON", x)]
    return roles, sorted(set(cqs), key=lambda x: (order.get(x, len(order)), x)), sorted(set(soron)), bad


def grant_text(roles, cqs, soron):
    return "役割: " + ("・".join(ROLE_LABEL.get(r, r) for r in roles) or "なし") + "。変更できる CQ・FRQ: " + ("、".join(cq_name(x) for x in cqs) or "なし") + "。変更できる総論: " + ("、".join(soron) or "なし")


def member(mid):
    """委員の記録(番号で引く)。番号が空のとき、記録がないときは、None。"""
    mid = str(mid or ""); return get("MEMBER", mid) if mid else None


def member_view(m):
    return {"id": m["sk"], "name": m.get("name", ""), "roles": list(m.get("roles") or []), "cqs": list(m.get("cqs") or []), "soron": list(m.get("soron") or []),
            "accounts": [{k: a.get(k, "") for k in ("uid", "email", "registered_at", "registered_by")} for a in accounts(m)],
            "pre": [{k: a.get(k, "") for k in ("email", "at", "by")} for a in (m.get("pre") or [])],   # pre: 統括委員会が、あらかじめ登録したメールアドレス(アカウントの作成の前)
            **({"withdrawn": True} if m.get("withdrawn") else {})}   # 辞退した委員の記録(アカウントの登録があるため、残した記録)


def save_member(m, acc):
    """委員の記録を保存する(アカウントの一覧 acc を付ける。以前の版の、アカウントが 1つだけの欄は、消す)。"""
    return put("MEMBER", m["sk"], {**{k: v for k, v in m.items() if k not in ("pk", "sk", "updated_at", "uid", "email", "account", "registered_at", "registered_by")}, "accounts": acc})


def register(m, uid, email, by, account=""):
    """委員の記録に、アカウントの UID を登録する。戻り値: 登録できない理由(登録したときは、空)。1件の委員の記録に、複数のアカウントを登録できる。1つのアカウントを登録できる委員の記録は、1件。
    by: 登録の経緯(後から確認するための記録。「本人の選択」、または、登録の操作をした人)。account: アカウントのメールアドレスの表記のまま(Cognito は、大文字・小文字を区別する。Cognito への問い合わせに使う)。"""
    other = people().get(uid)
    if other and other["sk"] != m["sk"]: return f"このアカウントは、{other.get('name', '')} の記録に登録済みです。先に、その登録を除いてください"
    if not m.get("roles"): return f"{m.get('name', '')} の記録は、役割の設定の前です。統括委員長に連絡してください"
    acc = accounts(m)
    if not any(a["uid"] == uid for a in acc): acc.append({"uid": uid, "email": email, "account": account or email, "registered_at": now(), "registered_by": by})
    m.update(save_member(m, acc)); table().delete_item(Key={"pk": "REVOKED", "sk": uid}); return ""


def sync_roles(m, roles=None):
    """この委員の記録に登録された全てのアカウントの、Cognito のグループ(役割)を、記録の役割に合わせる。戻り値: 合わせたか(誤りのときは、誤りの種類)。"""
    out = False
    for a in accounts(m):
        try: out = grant(a.get("account") or a.get("email", ""), m.get("roles") or [] if roles is None else roles)
        except Exception as e: out = f"{type(e).__name__}"
    return out


def users(method, parts, body, user):
    # GET    /users              委員の記録の一覧(統括委員会)。登録されたアカウント(メールアドレス、登録の日時、経緯)を含む(後から確認する)
    # POST   /users              委員の記録を変える {id, name, roles, cqs, soron}。権限は、ここに設定した内容だけで決まる
    #                            email を付けたときは、そのメールアドレスのアカウントを、この委員の記録に登録する(統括委員会の操作による登録)。アカウントが作成済みのときは、その場で登録する。
    #                            作成の前のときは、メールアドレスを、あらかじめ登録する(pre)。本人が、そのメールアドレスで Sign up を済ませると、初回のログインで、この委員の記録に登録される(氏名の選択は、ない。統括委員長の指示 2026-12-11)
    # DELETE /users/<id>/pre/<メールアドレス>   あらかじめ登録したメールアドレスを除く
    # DELETE /users/<id>/<uid>   この委員の記録から、そのアカウントの登録を除き、役割を止める(委員の記録は残る)。除いたアカウントは、本人の選択では、登録し直せない
    require(user, ROLE_ADMIN)   # 委員の記録の一覧(氏名・メールアドレス・役割)は、統括委員会だけが見る
    if method == "GET":
        return resp(200, [member_view(m) for m in sorted(query("MEMBER"), key=lambda m: m["sk"])])
    if method in ("POST", "PUT"):
        m = member(body.get("id"))
        if not m: return resp(404, {"error": "該当する委員の記録は 0件です"})
        if "name" in body:
            if not roster_name(body["name"]): return resp(400, {"error": "氏名が必要です"})
            m["name"] = roster_name(body["name"])
        roles, cqs, soron, bad = grants(body, m)
        if bad: return resp(400, {"error": "CQ・FRQ・総論の一覧にある番号を指定してください。一覧の外の番号: " + "、".join(bad)})
        m.update({"roles": roles, "cqs": cqs, "soron": soron}); email = str(body.get("email") or "").strip().lower(); added = pre = False
        if email:   # 統括委員会の操作による登録: そのメールアドレスのアカウントの UID を、Cognito から得る
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email): return resp(400, {"error": "メールアドレスの形式で入力してください"})
            uid = account_uid(email)
            if not uid:   # アカウントの作成の前: メールアドレスを、あらかじめ登録する(統括委員長の指示 2026-12-11)。本人が、このメールアドレスで Sign up を済ませると、初回のログインで、この委員の記録に登録される
                if not roles: return resp(409, {"error": f"{m.get('name', '')} の記録は、役割の設定の前です。役割を選んでから、保存してください"})
                other = next((x for x in query("MEMBER") if x["sk"] != m["sk"] and any(a.get("email") == email for a in (x.get("pre") or []))), None)
                if other: return resp(409, {"error": f"このメールアドレスは、{other.get('name', '')} の記録に、あらかじめ登録されています。先に、その登録を除いてください"})
                pre = added = not any(a.get("email") == email for a in (m.get("pre") or []))
                if pre: m["pre"] = list(m.get("pre") or []) + [{"email": email, "at": now(), "by": user["name"] or user["email"]}]
                m.update(save_member(m, accounts(m)))
            else:   # アカウントは、作成済み: その場で、この委員の記録に登録する(あらかじめ登録した記録があれば、除く)
                if m.get("pre"): m["pre"] = [a for a in m["pre"] if a.get("email") != email]
                added = not any(a["uid"] == uid for a in accounts(m)); err = register(m, uid, email, user["name"] or user["email"])
                if err: return resp(409, {"error": err})
        else: m.update(save_member(m, accounts(m)))
        synced = sync_roles(m)                                                                      # Cognito のグループ(役割)を、記録に合わせる
        audit(user, "メールアドレスをあらかじめ登録" if pre else "アカウントの登録(統括委員会の操作)" if added else "委員の記録の変更", m["name"], (f"{email} を登録。" if added else "") + grant_text(roles, cqs, soron))
        return resp(200, {**member_view(m), "synced": synced, "pre_added": pre})
    if method == "DELETE" and len(parts) > 3 and parts[2] == "pre":   # DELETE /users/<id>/pre/<メールアドレス>  あらかじめ登録したメールアドレスを除く
        m = member(parts[1]); email = __import__("urllib.parse", fromlist=["x"]).unquote(str(parts[3])).strip().lower()
        if not m or not any(a.get("email") == email for a in (m.get("pre") or [])): return resp(404, {"error": "該当する記録は 0件です"})
        m["pre"] = [a for a in m["pre"] if a.get("email") != email]; m.update(save_member(m, accounts(m)))
        audit(user, "あらかじめ登録したメールアドレスを除いた", m.get("name", ""), email); return resp(200, {"ok": True})
    if method == "DELETE" and len(parts) > 2:
        m = member(parts[1]); a = next((x for x in accounts(m) if x["uid"] == parts[2]), None) if m else None
        if not a: return resp(404, {"error": "そのアカウントは、この委員の記録に登録したアカウントの外です"})
        m.update(save_member(m, [x for x in accounts(m) if x["uid"] != a["uid"]]))
        put("REVOKED", a["uid"], {"uid": a["uid"], "email": a.get("email", ""), "name": m.get("name", ""), "at": now(), "by": user["name"] or user["email"]})   # 役割を、直ちに止める(ログインの有効期限を待たない)。本人の選択での登録し直しも、受け付けない
        try: revoked = grant(a.get("account") or a.get("email", ""), [])                            # Cognito のグループからも外す
        except Exception as e: revoked = f"{type(e).__name__}"
        audit(user, "アカウントの登録を除いた", m.get("name", ""), f"{a.get('email', '')}。役割の停止: {revoked}"); return resp(200, {"ok": True, "revoked": revoked})
    return resp(405, {"error": "方法が不正です"})


# ---------- アカウントの登録(初回のログインで、氏名を選ぶ) ----------
# 委員は、ポータルの「Sign up」からアカウントを作り(メールの確認コード)、ログインする。初回のログインで、委員の一覧から氏名を選ぶと、その場で、その委員の記録に登録される。
# 申請と承認の操作は、ない(統括委員長の指示 2026-12-05)。統括委員長が、後から「利用者」の画面で、登録されたアカウント(メールアドレス、日時)を確認し、誤った登録を除く。
# 統括委員会の役割がある委員の記録は、一覧に出さない(本人の選択で、統括委員会の権限を得られないようにする。統括委員会が、「利用者」の画面で登録する)。
# 氏名の表記。企画書の名簿と、空白の有無・字体(例: 邊 と 辺、惠 と 恵)だけが違う氏名は、企画書の表記にそろえる(表示と、候補のため)。
VARIANT = str.maketrans({"邊": "辺", "邉": "辺", "惠": "恵", "髙": "高", "﨑": "崎", "嵜": "崎", "濵": "浜", "濱": "浜", "齋": "斉", "齊": "斉", "斎": "斉", "澤": "沢", "廣": "広", "國": "国", "德": "徳", "眞": "真",
                         "瀨": "瀬", "櫻": "桜", "嶋": "島", "嶌": "島", "冨": "富", "𠮷": "吉", "繩": "縄", "聰": "聡", "繪": "絵", "采": "釆", "靜": "静", "榮": "栄", "條": "条", "彌": "弥", "曾": "曽", "增": "増", "藏": "蔵",
                         "禮": "礼", "龍": "竜", "寬": "寛"})
bare = lambda x: re.sub(r"[\s　]", "", re.sub(r"[((].*?[))]", "", str(x)))          # 空白と、(委員長)などの注記を除いた氏名
name_key = lambda x: unicodedata.normalize("NFKC", bare(x)).translate(VARIANT)      # 字体の違いをそろえた、照合用の氏名


@functools.lru_cache(maxsize=1)
def roster():
    """企画書の名簿: 照合用の氏名 → 企画書の表記"""
    plan = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8"))
    return {name_key(m): bare(m) for lst in plan.get("体制", {}).values() for m in lst}


def roster_name(name):
    """空白を除いた氏名。企画書の名簿に、字体だけが違う同じ氏名があれば、企画書の表記にする。名簿にない氏名は、入力のまま。"""
    n = re.sub(r"[\s　]+", "", str(name or ""))
    return roster().get(name_key(n), n) if n else ""


def roster_roles(name):
    plan = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8"))
    norm = name_key
    n = norm(name)
    if not n: return []
    roles = []
    add = lambda r: roles.append(r) if r not in roles else None
    for key, role in (("統括委員会", "統括委員会"), ("診療ガイドライン作成グループ委員", "作成グループ"), ("SRチーム委員(仮案)", "SR委員"), ("外部評価委員(仮)", "外部評価委員")):
        for m in plan.get("体制", {}).get(key, []):
            if norm(m) == n:
                add(role)
                if role == "SR委員" and "委員長" in m: add("SR委員長")
    # 総論の執筆者(企画書は姓だけの表記が多い): 名簿の氏名(フルネーム)に一致し、その姓が執筆者の表記で始まる場合だけ、候補にする(同姓の別人を候補にしない)
    authors = {x for v in plan["総論"].values() for x in re.split("[・]", v.rpartition(":")[2]) if x}
    if any(norm(m) == n and any(n.startswith(norm(x)) for x in authors) for lst in plan.get("体制", {}).values() for m in lst): add("総説執筆者")
    return roles


def member_plan(name):
    """企画書の体制・担当表・総論の執筆者の表から、この氏名の委員の記録の内容(役割、変更できる CQ・FRQ、変更できる総論)を作る。"""
    g = roster_grants(name); order = plan_order()
    return {"roles": roster_roles(name), "cqs": sorted(g["cqs"], key=lambda x: (order.get(x, len(order)), x)), "soron": sorted(g["soron"])}


WITHDRAWN_KEY = "辞退(統括委員長の指示。名簿と担当表から外した委員)"
order_id = lambda kind, w, key: f"{kind}:{w.get('指示の日', '')}:{'・'.join(w.get(key) or [])}"   # 1つの指示の印(委員の記録の orders に残す。同じ指示を、2回は反映しない)


def apply_withdrawals(user):
    """辞退の反映(統括委員長の指示 2026-12-25「荒尾先生がSR辞退、松坂先生辞退」)。企画書の機械可読版の「辞退」の一覧に従い、委員の記録から、辞退した範囲の権限を除く。
    権限は、委員の記録の内容で決まるため、担当表を改めるだけでは、辞退した委員の権限が残る。委員の記録を、プログラムが変えるのは、この反映に限る。
    範囲「全て」: アカウントの登録がない記録は、除く(あらかじめ登録したメールアドレスも、一緒に除く)。アカウントの登録がある記録は、役割・CQ・FRQ・総論を空にして役割を止め、辞退の印を付けて残す(初回のログインの委員の一覧に出さない)。
    そのほかの範囲: 「外した担当」の CQ・FRQ を、委員の記録の「変更できる CQ・FRQ」から除く。ほかの内容(統括委員会が画面で変えた内容)は、変えない。
    1つの指示は、1回だけ反映する(委員の記録の orders に、反映した指示の印を残す。反映の後に、統括委員会が画面で変えた内容は、次の設定でも残る)。何度実行してもよい。戻り値: 行った内容の一覧。"""
    plan = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8")); ms = query("MEMBER"); out = []
    for w in plan.get(WITHDRAWN_KEY) or []:
        m = next((x for x in ms if x.get("origin") == name_key(w["氏名"])), None)
        if not m: continue
        name = m.get("name", "")
        if w.get("範囲") == "全て":
            if not accounts(m):   # アカウントの登録がない記録(あらかじめ登録したメールアドレスも、記録と一緒に除く)
                table().delete_item(Key={"pk": "MEMBER", "sk": m["sk"]}); out.append(f"{name}: 委員の記録を除いた")
                audit(user, "辞退の反映", name, f"委員の記録 {m['sk']} を除いた(アカウントの登録 0件。統括委員長の指示 {w.get('指示の日', '')})")
            elif m.get("roles") or m.get("cqs") or m.get("soron") or m.get("pre") or not m.get("withdrawn"):
                was = grant_text(m.get("roles") or [], m.get("cqs") or [], m.get("soron") or [])
                m.update({"roles": [], "cqs": [], "soron": [], "pre": [], "withdrawn": w.get("指示の日") or True}); m.update(save_member(m, accounts(m))); synced = sync_roles(m, [])
                out.append(f"{name}: 役割を止めた(アカウントの登録 {len(accounts(m))}件があるため、委員の記録は残した)")
                audit(user, "辞退の反映", name, f"役割・CQ・FRQ・総論を空にした(以前: {was})。役割の停止: {synced}。統括委員長の指示 {w.get('指示の日', '')}")
        else:
            oid = order_id("辞退", w, "外した担当")
            if oid in (m.get("orders") or []): continue   # この指示は、反映済み(その後に、統括委員会が画面で変えた内容を、残す)
            drop = [c for c in w.get("外した担当") or [] if c in (m.get("cqs") or [])]
            m["orders"] = list(m.get("orders") or []) + [oid]; m["cqs"] = [c for c in m.get("cqs") or [] if c not in drop]; m.update(save_member(m, accounts(m)))
            if drop:
                out.append(f"{name}: 変更できる CQ・FRQ から {'・'.join(drop)} を除いた")
                audit(user, "辞退の反映", name, f"変更できる CQ・FRQ から {'・'.join(drop)} を除いた(統括委員長の指示 {w.get('指示の日', '')})。" + grant_text(m.get("roles") or [], m["cqs"], m.get("soron") or []))
    return out


ADDED_KEY = "担当の追加(統括委員長の指示。委員の記録に加える担当)"
REPLACED_KEY = "担当の交代(統括委員長の指示。委員の記録から外す担当)"


def apply_replacements(user):
    """担当の交代の反映(統括委員長の指示 2026-12-25「運動による治療の山本瀬奈の代わりに街勝憲、…NSAIDs…の華井の代わりに藤川直美」)。
    企画書の機械可読版の「担当の交代」の一覧に従い、外れた委員の記録の「変更できる CQ・FRQ」から、その担当を除く(新しい担当の委員の記録は、名簿から作る: seed_members)。
    ほかの内容は、変えない。1つの指示は、1回だけ反映する(orders)。何度実行してもよい。戻り値: 行った内容の一覧。"""
    plan = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8")); ms = query("MEMBER"); out = []
    for w in plan.get(REPLACED_KEY) or []:
        m = next((x for x in ms if x.get("origin") == name_key(w["氏名"])), None); oid = order_id("交代", w, "外した担当")
        if not m or oid in (m.get("orders") or []): continue
        drop = [c for c in w.get("外した担当") or [] if c in (m.get("cqs") or [])]
        m["orders"] = list(m.get("orders") or []) + [oid]; m["cqs"] = [c for c in m.get("cqs") or [] if c not in drop]; m.update(save_member(m, accounts(m)))
        if not drop: continue
        out.append(f"{m.get('name', '')}: 変更できる CQ・FRQ から {'・'.join(drop)} を除いた")
        audit(user, "担当の交代の反映", m.get("name", ""), f"変更できる CQ・FRQ から {'・'.join(drop)} を除いた(交代した委員 {w.get('交代した委員', '')}。統括委員長の指示 {w.get('指示の日', '')})。" + grant_text(m.get("roles") or [], m["cqs"], m.get("soron") or []))
    return out


def apply_additions(user):
    """担当の追加の反映(統括委員長の指示 2026-12-25「さしあたりNSAIDsは華井明子を入れておいて」、2026-12-28「鈴木雅雄先生にも総説鍼灸の分担執筆をお願いできそうなので権限追加付与を」)。
    企画書の機械可読版の「担当の追加」の一覧に従い、その委員の記録の「変更できる CQ・FRQ」「変更できる総論」「役割」に、加えた内容を入れる。
    ほかの内容(統括委員会が画面で変えた内容)は、変えない。1つの指示は、1回だけ反映する(orders)。何度実行してもよい。戻り値: 行った内容の一覧。"""
    plan = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8")); ms = query("MEMBER"); out = []; order = plan_order()
    for w in plan.get(ADDED_KEY) or []:
        m = next((x for x in ms if x.get("origin") == name_key(w["氏名"])), None)
        oid = order_id("追加", {**w, "_all": list(w.get("加えた担当") or []) + ["総論" + k for k in w.get("加えた総論") or []]}, "_all")   # CQ・FRQ だけの指示の印は、以前の版と同じ形
        if not m or oid in (m.get("orders") or []): continue   # この指示は、反映済み(その後に、統括委員会が画面で変えた内容を、残す)
        add = [c for c in w.get("加えた担当") or [] if c not in (m.get("cqs") or [])]; sor = [k for k in w.get("加えた総論") or [] if k not in (m.get("soron") or [])]
        roles = [r for r in w.get("加えた役割") or [] if r not in (m.get("roles") or [])]
        m["orders"] = list(m.get("orders") or []) + [oid]; m["cqs"] = sorted(list(m.get("cqs") or []) + add, key=lambda x: (order.get(x, len(order)), x))
        m["soron"] = sorted(list(m.get("soron") or []) + sor); m["roles"] = list(m.get("roles") or []) + roles; m.update(save_member(m, accounts(m)))
        if not (add or sor or roles): continue
        synced = sync_roles(m) if roles else None   # 役割を加えたとき: 登録済みのアカウントの役割(Cognito のグループ)を、記録に合わせる
        what = "、".join(x for x in ((f"変更できる CQ・FRQ に {'・'.join(add)} を加えた" if add else ""), (f"変更できる総論に {'・'.join(k.replace('_', '-') for k in sor)} を加えた" if sor else ""), (f"役割に {'・'.join(ROLE_LABEL.get(r, r) for r in roles)} を加えた" if roles else "")) if x)
        out.append(f"{m.get('name', '')}: {what}")
        audit(user, "担当の追加の反映", m.get("name", ""), f"{what}(統括委員長の指示 {w.get('指示の日', '')})。" + grant_text(m.get("roles") or [], m["cqs"], m.get("soron") or []) + (f"。役割の反映: {synced}" if roles else ""))
    return out


def sync_member_names(user):
    """委員の記録の氏名のうち、名簿の氏名と字体だけが違う氏名を、名簿の表記にする(統括委員長の指示 2026-12-25「渡邊大地で」)。氏名は、表示用であり、人の識別にも、権限の判定にも使わない。
    名簿にない委員の記録と、字体の違いのほかに違いがある氏名は、変えない。戻り値: 行った内容の一覧。"""
    ros = roster(); out = []
    for m in query("MEMBER"):
        want = ros.get(m.get("origin")); cur = m.get("name", "")
        if not want or cur == want or name_key(cur) != m.get("origin"): continue
        m["name"] = want; m.update(save_member(m, accounts(m))); out.append(f"{cur} → {want}")
        audit(user, "委員の記録の氏名の表記", want, f"{cur} → {want}(名簿の表記に合わせた)")
    return out


def seed_members(user):
    """企画書の名簿の委員ごとに、委員の記録を 1件作る(まだない委員だけ)。内容は、企画書から作る(member_plan)。すでにある記録は、変えない(統括委員会が「利用者」の画面で変えた内容を残す)。
    origin は、作る元にした名簿の氏名(照合用)。同じ委員の記録を 2件作らないために使う。戻り値: 作った記録の氏名。"""
    ms = query("MEMBER"); have = {m.get("origin") for m in ms}; n = max([int(m["sk"][1:]) for m in ms if m["sk"][1:].isdigit()] or [0]); made = []
    for key, name in roster().items():
        if key in have: continue
        n += 1; put("MEMBER", f"M{n:03d}", {"id": f"M{n:03d}", "origin": key, "name": name, "accounts": [], **member_plan(name)}); made.append(name)
    if made: audit(user, "委員の記録の作成", PLAN_VERSION, f"{len(made)}名(企画書の名簿から)")
    return made


def migrate_users(user):
    """委員の記録を作り(seed_members)、以前の版の利用者の記録(USER。キーは、メールアドレス、または UID)を、委員の記録へのアカウントの登録に移す。何度実行してもよい。
    以前の記録の氏名(統括委員長が承認した氏名)が、企画書の名簿の 1人と同じとき、その委員の記録に、アカウントの UID を登録する。以前の記録に設定があった役割・CQ・FRQ・総論は、その設定を残す。
    アカウントがない、名簿に氏名がない、そのアカウントが別の委員の記録に登録済み、のどれかの記録は、移さずに残す(戻り値の left。権限にはならない)。
    戻り値の differs は、内容が企画書と異なる委員の記録の氏名、unlisted は、企画書の名簿にない委員の記録の氏名(変更はしない。確認のために返す)。"""
    made = seed_members(user); ms = query("MEMBER"); by_origin = {m.get("origin"): m for m in ms}; bound = {uid: m["sk"] for uid, m in people(ms).items()}; moved, left = [], []
    for u in query("USER"):
        email = u.get("email") or (u["sk"] if "@" in u["sk"] else ""); uid = account_uid(u["sk"]) if "@" in u["sk"] else u["sk"]; m = by_origin.get(name_key(u.get("name", "")))
        why = "アカウントがない" if not uid else "企画書の名簿に氏名がない" if not m else "別の委員の記録に登録済み" if bound.get(uid, m["sk"]) != m["sk"] else ""
        if why: left.append(f"{u.get('name') or '氏名なし'}({email or u['sk']}。{why})"); continue
        if uid not in bound:
            for k in ("roles", "cqs", "soron"):
                if u.get(k): m[k] = list(u[k])
            if register(m, uid, email.lower(), "以前の版の利用者の記録", email): left.append(f"{u.get('name') or '氏名なし'}({email or u['sk']}。役割の設定がない)"); continue
            bound[uid] = m["sk"]; moved.append(m["name"]); sync_roles(m)
        table().delete_item(Key={"pk": "USER", "sk": u["sk"]})
    for a in query("REVOKED"):   # 役割の停止の記録: キーがメールアドレスの記録を、UID をキーにした記録にする
        if "@" not in a["sk"]: continue
        uid = account_uid(a["sk"])
        if not uid: continue
        if not get("REVOKED", uid): put("REVOKED", uid, {**{k: v for k, v in a.items() if k not in ("pk", "sk", "updated_at")}, "uid": uid, "email": a.get("email") or a["sk"]})
        table().delete_item(Key={"pk": "REVOKED", "sk": a["sk"]})
    if moved: audit(user, "アカウントの登録の移行", "委員の記録", f"以前の版の利用者の記録から、アカウントを登録した {len(moved)}名。移していない記録 {len(left)}件")
    ms = sorted(query("MEMBER"), key=lambda m: m["sk"]); ros = roster(); same = lambda m: all(list(m.get(k) or []) == v for k, v in member_plan(ros[m["origin"]]).items())
    return {"made": made, "members": len(ms), "registered": sum(1 for m in ms if accounts(m)), "accounts": sum(len(accounts(m)) for m in ms), "moved": moved, "left": left,
            "differs": [m.get("name", "") for m in ms if m.get("origin") in ros and not same(m)], "unlisted": [m.get("name", "") for m in ms if m.get("origin") not in ros]}


def roster_grants(name):
    """企画書の担当表・総論の執筆者の表から、この氏名の委員の担当(CQ・FRQ の ID、総論のキー)を返す。委員の記録を作るとき(seed_members)の内容に使う。
    権限は、委員の記録の内容で決まる(この関数の結果では決まらない)。表記が名簿の 1人だけを指すときに限り、その委員の担当にする。"""
    n = name_key(name); plan = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8"))
    if not n: return {"cqs": [], "soron": []}
    return {"cqs": [it["id"] for it in plan_items(plan) if any(roster_member(x) == n for x in it["担当"])],
            "soron": [k for k, v in plan["総論"].items() if any(roster_member(x) == n for x in re.split("[・]", v.rpartition(":")[2]) if x)]}


def grant(email, roles):
    """Cognito のグループを、役割に合わせる(利用者のアカウントは、本人が作成済み)"""
    if not USER_POOL: return False
    idp = boto3.client("cognito-idp")
    current = {g["GroupName"] for g in idp.admin_list_groups_for_user(Username=email, UserPoolId=USER_POOL).get("Groups", [])}
    for g in set(roles) - current: idp.admin_add_user_to_group(UserPoolId=USER_POOL, Username=email, GroupName=g)
    for g in current - set(roles): idp.admin_remove_user_from_group(UserPoolId=USER_POOL, Username=email, GroupName=g)
    return True


def access(method, parts, body, user):
    # POST /access/register {member}   ログインしたアカウントを、委員の記録に登録する(画面が、役割のないログインのときに呼ぶ)。申請と承認の操作は、ない。
    #   このアカウントの UID が、すでに委員の記録に登録されているとき: 登録済みと答える(ログインし直すと、役割が付く)
    #   member(委員の記録の番号)があるとき: その委員の記録に、このアカウントの UID を登録する(その場で登録する。統括委員長が、後から確認する)
    #   member がないとき: 選べる委員の一覧(番号と氏名だけ。役割・担当・メールアドレスは返さない)を返す
    #   統括委員会が登録を除いたアカウントは、登録しない(一覧も返さない)
    if not (method == "POST" and parts[1:] == ["register"]): return resp(404, {"error": "該当する記録は 0件です"})
    me = user["uid"]; ms = query("MEMBER"); m = people(ms).get(me)
    if not m:
        if get("REVOKED", me): return resp(200, {"registered": False, "revoked": True, "email": user["email"]})
        # 統括委員会が、あらかじめ登録したメールアドレスのアカウント: その委員の記録に、その場で登録する(氏名の選択は、ない。統括委員会の委員も同じ。統括委員長の指示 2026-12-11)。
        # このログインのメールアドレスは、本人のものと確認済み(caller が、確認の前のログインを認めない)。登録の後、あらかじめ登録した記録を除く
        m = next((x for x in ms if user["email"] and any(a.get("email") == user["email"] for a in (x.get("pre") or []))), None)
        if m:
            p = next(a for a in m["pre"] if a.get("email") == user["email"]); err = register(m, me, user["email"], f"{p.get('by', '')} が、あらかじめ登録したメールアドレス", user.get("email_raw") or "")
            if err: return resp(409, {"error": err})
            m["pre"] = [a for a in (m.get("pre") or []) if a.get("email") != user["email"]]; m.update(save_member(m, accounts(m)))
            audit({"name": m.get("name", ""), "email": user["email"], "uid": me, "pid": m["sk"]}, "アカウントの登録", m.get("name", ""), f"{user['email']} を、{p.get('by', '')} があらかじめ登録したメールアドレスとして登録。" + grant_text(m["roles"], m.get("cqs") or [], m.get("soron") or []))
    if not m:
        open_ = [x for x in ms if "統括委員会" not in (x.get("roles") or []) and not x.get("withdrawn")]   # 統括委員会の役割がある委員の記録は、本人の選択では登録できない。辞退した委員の記録は、一覧に出さない
        mid = str(body.get("member") or "")
        if not mid: return resp(200, {"registered": False, "email": user["email"], "members": [{"id": x["sk"], "name": x.get("name", "")} for x in sorted(open_, key=lambda x: x["sk"])]})
        m = next((x for x in open_ if x["sk"] == mid), None)
        if not m: return resp(400, {"error": "委員の一覧から、氏名を選んでください"})
        err = register(m, me, user["email"], "本人の選択", user.get("email_raw") or "")
        if err: return resp(409, {"error": err})
        audit({"name": m.get("name", ""), "email": user["email"], "uid": me, "pid": m["sk"]}, "アカウントの登録", m.get("name", ""), f"{user['email']} が、委員の一覧から {m.get('name', '')} を選んで登録。" + grant_text(m["roles"], m.get("cqs") or [], m.get("soron") or []))
    try: granted = grant(user.get("email_raw") or user["email"], m.get("roles") or [])              # Cognito のグループ(役割)を、記録に合わせる
    except Exception as e: granted = f"{type(e).__name__}"
    return resp(200, {"registered": True, "name": m.get("name", ""), "granted": granted})


# ---------- 電子投票(推奨の強さ)。全ての CQ を、1回の投票で行う(統括委員長の指示 2026-12-07) ----------
# 対象: 推奨を作る項目(CQ。企画書の SR項目)。FRQ は、推奨を作らない(統括委員長の決定 2026-12-03)ため、投票の対象に入れない。
# 開始: 統括委員会が、全ての CQ の EtD の提出(推奨文案の記入、状態「提出済み」)と、委員の COI を確認してから、開始する。
# 投票者: 統括委員会が COI を確認した、統括委員会・作成グループの委員(アカウントの登録がある委員)。項目ごとに、その項目の SR担当と、COI の確認で「投票から除く項目」に入れた委員を、除く(回の開始時に固定する)。患者代表は含めない。
# 1人 1回(回ごと)。投票できる全ての項目を、1回で投票する。無記名: 「誰が投票したか」(VOTED)と「何に投票したか」(BALLOT)を、結び付かない形で別に記録する。回が終了するまで、集計を誰にも返さない。
# 成立(項目ごと): 参加した委員(1〜5 のどれかに投票した委員。棄権した委員は、参加に数えない: 統括委員長の決定 2026-12-10)が投票者の 75% 以上、かつ、最多の選択肢が、棄権を除いた票の 80% 以上(前回Scope。棄権を分母から除く: 統括委員長の指示 2026-12-07)。最大 3回。3回目も成立に至らない項目は「推奨なし」。
VOTE_CHOICES = ["1", "2", "3", "4", "5", "棄権"]
VOTE_MAX_ROUNDS = 3
VOTE_MIN_VOTERS = 3     # 1つの項目の投票者の下限(開始の条件)
ETD_SUBMITTED = "提出済み"   # EtD を提出した状態(「EtD・推奨」の画面の「提出」。CQ は、投票可能になる。統括委員長の決定 2026-12-10)。2026-12-10 より前の記録の「協議中」は、「提出済み」として読む
ETD_STATES = ("下書き", ETD_SUBMITTED, "確定")


def vote_tally(choices, n):
    """1つの項目の集計。choices: その項目の票(選択)の一覧。n: その項目の投票者の人数。参加した委員は、1〜5 のどれかに投票した委員(棄権した委員は、参加に数えない)。一致の割合の分母も、棄権を除いた票の数。"""
    counts = [sum(1 for c in choices if c == str(i)) for i in range(1, 6)]; abst = sum(1 for c in choices if c == "棄権"); valid = len(choices) - abst; part = valid
    top = max(counts); leaders = [i + 1 for i, v in enumerate(counts) if v == top and top]
    passed = bool(n and part * 100 >= 75 * n and valid and top * 100 >= 80 * valid and len(leaders) == 1)
    return {"counts": counts, "abstain": abst, "participants": part, "ballots": len(choices), "valid": valid, "eligible": n, "participation_pct": round(100 * part / n, 1) if n else 0,
            "agreement_pct": round(100 * top / valid, 1) if valid else 0, "passed": passed, "strength": leaders[0] if passed else None}


def vote_rounds():
    return sorted(query("VOTE", "ALL#"), key=lambda r: int(r["round"]))


def vote_next(rounds, cqs):
    """次の回の番号と、対象の項目。第1回は全ての項目。第2回からは、前の回で成立に至らなかった項目。受付中の回があるとき、回数の上限に達したときは、(None, [])。"""
    if rounds and rounds[-1]["status"] == "受付中": return None, []
    n = int(rounds[-1]["round"]) + 1 if rounds else 1
    if n > VOTE_MAX_ROUNDS: return None, []
    if not rounds: return n, list(cqs)
    left = {it["cq"] for it in rounds[-1]["items"] if not (it.get("result") or {}).get("passed")}
    return n, [c for c in cqs if c["id"] in left]


def vote_members():
    """投票権のある役割(統括委員会・作成グループ)の委員の記録"""
    return sorted((m for m in query("MEMBER") if set(m.get("roles") or []) & ROLE_GROUP), key=lambda m: m["sk"])


def coi_records():
    """COI の確認の記録: 委員の記録の番号 → {"confirmed", "exclude": [投票から除く項目], "reason", "at", "by"}"""
    return {r["sk"]: r for r in query("VOTECOI")}


def vote_pool(c, ms, coi):
    """1つの項目の、投票者と、除く委員(委員の記録の番号)。投票者は、COI の確認が済み、アカウントの登録がある委員。その項目の SR担当と、COI の確認で除く委員を、除く。"""
    voters, sr_ex, coi_ex = [], [], []
    for m in ms:
        k = m["sk"]; r = coi.get(k) or {}
        if not accounts(m) or not r.get("confirmed"): continue
        if is_assignee(m, c): sr_ex.append(k)
        elif c["id"] in (r.get("exclude") or []): coi_ex.append(k)
        else: voters.append(k)
    return sorted(voters), sr_ex, coi_ex


def etd_rows(cqs):
    """項目ごとの、EtD の記録(推奨文案の記入の有無、解説の字数、状態)。submitted: 推奨文案の記入があり、状態が「提出済み」または「確定」。"""
    out = []
    for c in cqs:
        e = etd_get(c["id"]) or {}; rec = str(e.get("rec_draft", "")).strip(); st = e.get("status") or "下書き"
        cert = e.get("certainty") or "、".join(f"{r.get('outcome')} {r.get('certainty')}" for r in query("SR8", f"{c['id']}#") if r.get("certainty"))
        out.append({"cq": c["id"], "title": c["title"], "rec": rec, "narrative": len(str(e.get("narrative", "")).strip()), "status": st, "certainty": cert, "submitted": bool(rec) and st in (ETD_SUBMITTED, "確定")})
    return out


def vote_blockers(rows, pools):
    """投票の開始の前に済ませる事項(画面の表示と、開始の判定に使う)。空なら、開始できる。"""
    out = []
    wait = [r["title"] for r in rows if not r["submitted"]]
    if wait: out.append(f"担当の委員が EtD を提出する CQ が {len(wait)}件あります({'、'.join(wait)})。担当の委員が、「EtD・推奨」で推奨文案を記入し、「提出」を押すと、投票可能になります")
    few = [r["title"] for r in rows if len(pools[r["cq"]][0]) < VOTE_MIN_VOTERS]
    if few: out.append(f"投票者が {VOTE_MIN_VOTERS - 1}名以下の項目が {len(few)}件あります({'、'.join(few)})。COI の確認と、アカウントの登録を確かめてください")
    return out


def vote(method, parts, body, user):
    # GET  /vote          状態(回、自分の投票の可否と済み、終了した回の集計)。統括委員会には、EtD の提出の記録、COI の確認、これから投票する委員
    # PUT  /vote/coi      COI の確認の登録(統括委員会)
    # POST /vote/open     回の開始(統括委員会)。全ての CQ を、1回で(第2回からは、成立に至らなかった CQ)
    # POST /vote/cast     投票(投票者本人。投票できる全ての項目を、1回で。投票の後は、内容が確定する)
    # POST /vote/close    回の終了と集計(統括委員会)
    from botocore.exceptions import ClientError
    admin = bool(set(user["groups"]) & ROLE_ADMIN); me = user["pid"]; act = parts[1] if len(parts) > 1 else ""   # 投票者のキーは、委員の記録の番号(1人 1回。同じ委員の 2つのアカウントは、同じ人)
    cqs = [c for c in in_plan_order(query("CQ")) if c.get("kind") != "FRQ"]   # 投票の対象は、推奨を作る項目(CQ)。FRQ は、推奨を作らない
    rounds = vote_rounds(); cur = rounds[-1] if rounds else None; live = cur if cur and cur["status"] == "受付中" else None
    if method == "GET":
        out = []
        for r in rounds:
            done = r["status"] == "終了"
            out.append({"round": int(r["round"]), "status": r["status"], "opened_at": r["opened_at"], "deadline": r.get("deadline", ""), "closed_at": r.get("closed_at", ""), "voters": len(r["voters"]), "voted": len(query("VOTED", f"ALL#{r['round']}#")),
                        "items": [{"cq": it["cq"], "title": it["title"], "rec": it.get("rec", ""), "certainty": it.get("certainty", ""), "eligible": len(it["eligible"]), "sr_excluded": len(it["sr_excluded"]), "coi_excluded": len(it["coi_excluded"]),
                                   "result": it.get("result") if done else None} for it in r["items"]]})
        voter = bool(live and me in live["voters"])
        mine = {"voter": voter, "round_open": int(live["round"]) if live else None, "voted": bool(voter and get("VOTED", f"ALL#{live['round']}#{me}")),
                "items": [{"cq": it["cq"], "can": me in it["eligible"], "why": "SR担当" if me in it["sr_excluded"] else "COI" if me in it["coi_excluded"] else ""} for it in live["items"]] if voter else []}
        d = {"strength_labels": STRENGTH, "choices": VOTE_CHOICES, "max_rounds": VOTE_MAX_ROUNDS, "min_voters": VOTE_MIN_VOTERS, "submitted": ETD_SUBMITTED, "targets": len(cqs), "rounds": out, "me": mine}
        if admin:
            ms = vote_members(); coi = coi_records(); name_of = labels([m["sk"] for m in ms]); n, items = vote_next(rounds, cqs); rows = etd_rows(cqs); title = {c["id"]: c["title"] for c in cqs}
            pools = {c["id"]: vote_pool(c, ms, coi) for c in cqs}; nxt = {c["id"] for c in items}; last = {}
            for r in rounds:
                for it in r["items"]:
                    if it.get("result"): last[it["cq"]] = {"round": int(r["round"]), "passed": it["result"]["passed"], "strength": it["result"].get("strength"), "final_none": bool(it["result"].get("final_none"))}
            d["admin"] = {"next_round": n, "etd": [{**{k: v for k, v in r.items() if k != "rec"}, "rec": bool(r["rec"]), "next": r["cq"] in nxt, "voters": len(pools[r["cq"]][0]), "last": last.get(r["cq"])} for r in rows],
                          "blockers": vote_blockers([r for r in rows if r["cq"] in nxt], pools) if n else [],
                          "members": [{"id": m["sk"], "name": name_of[m["sk"]], "roles": sorted(set(m.get("roles") or []) & ROLE_GROUP), "accounts": len(accounts(m)), "sr": [title[x] for x in (m.get("cqs") or []) if x in title],
                                       "confirmed": bool((coi.get(m["sk"]) or {}).get("confirmed")), "exclude": list((coi.get(m["sk"]) or {}).get("exclude") or []), "reason": (coi.get(m["sk"]) or {}).get("reason", ""),
                                       "at": (coi.get(m["sk"]) or {}).get("at", "")} for m in ms],
                          "not_voted": [name_of.get(k, k) for k in live["voters"] if not get("VOTED", f"ALL#{live['round']}#{k}")] if live else []}
        return resp(200, d)
    if method == "PUT" and act == "coi":
        require(user, ROLE_ADMIN)
        if live: return resp(409, {"error": "投票の受付中です。COI の確認は、回の終了の後に変更できます"})
        ms = {m["sk"]: m for m in vote_members()}; ids = {c["id"]: c["title"] for c in cqs}; old = coi_records(); name_of = labels(list(ms)); new = {}
        for it in body.get("items") or []:
            k = str(it.get("id", "")); ex = sorted({str(x) for x in it.get("exclude") or []}); rs = str(it.get("reason", "")).strip()[:300]
            if k not in ms: return resp(400, {"error": "COI の確認は、統括委員会・作成グループの委員について登録します"})
            if any(x not in ids for x in ex): return resp(400, {"error": "投票から除く項目は、項目の一覧から選んでください"})
            if ex and not rs: return resp(400, {"error": f"{name_of[k]}: 投票から除く項目があるときは、理由を入力してください"})
            new[k] = {"confirmed": bool(it.get("confirmed")), "exclude": ex, "reason": rs}
        changed = [k for k, v in new.items() if v != {f: (old.get(k) or {}).get(f, d0) for f, d0 in (("confirmed", False), ("exclude", []), ("reason", ""))}]
        for k in changed: put("VOTECOI", k, {**new[k], "at": now(), "by": user["name"] or me})
        if changed:
            audit(user, "COI の確認の登録", "推奨の投票", "、".join(name_of[k] + ("(確認済み" if new[k]["confirmed"] else "(確認の印なし") + (f"。投票から除く項目: {'・'.join(ids[x] for x in new[k]['exclude'])}。理由: {new[k]['reason']}" if new[k]["exclude"] else "") + ")" for k in changed))
        return resp(200, {"changed": len(changed), "confirmed": sum(1 for r in coi_records().values() if r.get("confirmed"))})
    if method == "POST" and act == "open":
        require(user, ROLE_ADMIN)
        if live: return resp(409, {"error": "受付中の回があります。終了してから、次の回を開始します"})
        n, items = vote_next(rounds, cqs)
        if not n: return resp(409, {"error": f"投票は最大 {VOTE_MAX_ROUNDS}回です。第{VOTE_MAX_ROUNDS}回で成立に至らなかった項目は、「推奨なし」です"})
        if not items: return resp(409, {"error": "全ての CQ の推奨の強さが、成立しています"})
        ms = vote_members(); coi = coi_records(); rows = etd_rows(items); pools = {c["id"]: vote_pool(c, ms, coi) for c in items}
        blk = vote_blockers(rows, pools)
        if blk: return resp(409, {"error": "。".join(blk)})
        if not body.get("etd_checked"): return resp(400, {"error": "対象の全ての CQ の、提出済みの EtD を確認し、確認の欄に印を付けてから、開始します"})
        dl = str(body.get("deadline", "")).strip()
        if dl and not re.match(r"^\d{4}-\d{2}-\d{2}$", dl): return resp(400, {"error": "締切は 年-月-日 で入力してください"})
        snap = [{"cq": r["cq"], "title": r["title"], "rec": r["rec"], "certainty": r["certainty"], "eligible": pools[r["cq"]][0], "sr_excluded": pools[r["cq"]][1], "coi_excluded": pools[r["cq"]][2]} for r in rows]
        voters = sorted({k for it in snap for k in it["eligible"]})
        put("VOTE", f"ALL#{n}", {"round": n, "status": "受付中", "opened_at": now(), "opened_by": user["name"] or me, "deadline": dl, "voters": voters, "items": snap})
        audit(user, "投票の開始", "推奨の投票", f"第{n}回。{len(snap)}項目。投票者 {len(voters)}名。対象の CQ の、提出済みの EtD を確認済み。締切 {dl or '指定なし'}")
        return resp(200, {"round": n, "items": len(snap), "voters": len(voters)})
    if method == "POST" and act == "cast":
        if not live: return resp(409, {"error": "投票の受付は、終了しています。画面を読み込み直してください"})
        n = int(live["round"])
        if int(body.get("round", 0)) != n: return resp(409, {"error": "回が変わりました。画面を読み込み直してください"})
        if me not in live["voters"]: raise Forbidden("この回の投票者は、統括委員会が COI を確認した、統括委員会・作成グループの委員です")
        mine = [it["cq"] for it in live["items"] if me in it["eligible"]]; ch = body.get("choices")
        if not isinstance(ch, dict) or set(ch) != set(mine): return resp(400, {"error": f"投票できる全ての項目({len(mine)}項目)を選んでから、投票してください"})
        if any(str(v) not in VOTE_CHOICES for v in ch.values()): return resp(400, {"error": "選択肢は、1〜5 と棄権です"})
        # 1回の書き込みで、全てを記録する(途中までの記録を残さない)。「誰が投票したか」と票は、別の記録。票は、委員の番号・時刻を持たない(無記名)
        tx = [{"ConditionCheck": {"TableName": TABLE, "Key": {"pk": "VOTE", "sk": live["sk"]}, "ConditionExpression": "#s = :open", "ExpressionAttributeNames": {"#s": "status"}, "ExpressionAttributeValues": {":open": "受付中"}}},
              {"Put": {"TableName": TABLE, "Item": {"pk": "VOTED", "sk": f"ALL#{n}#{me}", "member": me, "at": now()}, "ConditionExpression": "attribute_not_exists(pk)"}}]
        tx += [{"Put": {"TableName": TABLE, "Item": {"pk": "BALLOT", "sk": f"{k}#{n}#{uuid.uuid4().hex}", "choice": str(ch[k])}}} for k in mine]
        try: table().meta.client.transact_write_items(TransactItems=tx)
        except ClientError as e:
            if e.response["Error"]["Code"] != "TransactionCanceledException": raise
            if get("VOTED", f"ALL#{n}#{me}"): return resp(409, {"error": "すでに投票済みです(投票は 1回で、投票の後は内容が確定します)"})
            if (get("VOTE", live["sk"]) or {}).get("status") != "受付中": return resp(409, {"error": "投票の受付は、終了しています。画面を読み込み直してください"})
            raise
        audit(user, "投票", "推奨の投票", f"第{n}回に、{len(mine)}項目を投票した(選択は、委員の記録と別に、票として保存する)"); return resp(200, {"ok": True, "items": len(mine)})
    if method == "POST" and act == "close":
        require(user, ROLE_ADMIN)
        tgt = live or (cur if cur and any(not it.get("result") for it in cur["items"]) else None)   # 終了の途中で止まった回は、もう一度、集計する
        if not tgt: return resp(409, {"error": "受付中の回は 0件です"})
        n = int(tgt["round"]); last = n >= VOTE_MAX_ROUNDS
        tgt.update({"status": "終了", "closed_at": tgt.get("closed_at") or now(), "closed_by": tgt.get("closed_by") or user["name"] or me}); put("VOTE", tgt["sk"], tgt)   # 先に受付を終える(この後の投票は、記録されない)
        for it in tgt["items"]:
            res = vote_tally([b["choice"] for b in query("BALLOT", f"{it['cq']}#{n}#")], len(it["eligible"])); res["final_none"] = (not res["passed"]) and last; it["result"] = res
            e = etd_get(it["cq"]) or {"cq": it["cq"], "considerations": {}, "status": "下書き"}
            top = max(res["counts"])
            e["vote"] = {"round": n, "counts": res["counts"], "denominator": res["valid"], "participants": res["participants"], "eligible": res["eligible"], "abstain": res["abstain"], "coi_excluded": len(it["coi_excluded"]), "sr_excluded": len(it["sr_excluded"]),
                         "agreement": round(100 * top / res["valid"]) if res["valid"] else None, "date": tgt["closed_at"][:10], "note": "電子投票(ポータル)。参加と、一致の割合の分母は、棄権を除いた票の数"}
            if res["passed"]: e["strength"] = STRENGTH[res["strength"] - 1]
            elif res["final_none"]: e["strength"] = STRENGTH[2]
            if e.get("status") in (None, "下書き"): e["status"] = ETD_SUBMITTED
            put("ETD", it["cq"], e)
        put("VOTE", tgt["sk"], tgt)
        ok = sum(1 for it in tgt["items"] if it["result"]["passed"]); none = sum(1 for it in tgt["items"] if it["result"]["final_none"]); rest = len(tgt["items"]) - ok - none
        audit(user, "投票の終了", "推奨の投票", f"第{n}回。{len(tgt['items'])}項目のうち、成立 {ok}項目" + (f"、次の回の対象 {rest}項目" if rest else "") + (f"、推奨なし({VOTE_MAX_ROUNDS}回とも不成立) {none}項目" if none else "")
              + "。" + "、".join(f"{it['title']}: 投票 {it['result']['participants']}/{it['result']['eligible']}名、最多の選択肢 {it['result']['agreement_pct']}%" for it in tgt["items"]))
        return resp(200, {"round": n, "passed": ok, "next": rest, "final_none": none, "items": [{"cq": it["cq"], "title": it["title"], **it["result"]} for it in tgt["items"]]})
    return resp(405, {"error": "方法が不正です"})


def roster_member(notation):
    """企画書の担当表・総論の執筆者の表記(姓、または氏名)が指す、名簿の 1人(照合用の氏名)。名簿の中に、その表記で始まる氏名が 1人だけのときに限る。
    0人、または 2人以上のときは、空を返す(誰も、担当として扱わない)。同じ姓の別の人や、名簿にない人を、担当として扱わないため。"""
    k = name_key(notation); hit = [n for n in roster() if n.startswith(k)] if k else []
    return hit[0] if len(hit) == 1 else ""


def plan_names():
    """企画書の担当表・監修・総論の執筆者の表記(姓。同じ姓の人がいるときだけ氏名) → 名簿の氏名。画面と出力で、人の名前を、名簿の氏名にそろえて表示するために使う
    (統括委員長の指摘 2026-12-09:「一人だけ苗字のみの表記になってたり、変な表記揺れ」)。表示用であり、人の識別にも、権限の判定にも使わない。名簿の 1人を指す表記だけを入れる。"""
    plan = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8")); r = roster(); out = {}
    nots = [a_ for it in plan_items(plan) for a_ in it["担当"]] + [it["監修"] for it in plan_items(plan) if it.get("監修")] + re.findall(r"監修:(.+?)\)", " ".join(str(it.get("区分") or "") for it in plan_items(plan)))
    nots += [x for v in plan["総論"].values() for x in re.split("[・]", v.rpartition(":")[2]) if x]
    for x in nots:
        k = roster_member(x)
        if k: out[x] = r[k]
    return out


def full_names(notations):
    """表記の一覧を、名簿の氏名にする(名簿の 1人を指す表記だけ。ほかは、そのまま)。"""
    m = plan_names(); return [m.get(x, x) for x in notations]


def shown_category(cat):
    """区分の表記「…(監修:古川)」の監修を、名簿の氏名にする(表示用)。"""
    m = plan_names(); return re.sub(r"監修:(.+?)\)", lambda x: "監修:" + m.get(x.group(1), x.group(1)) + ")", str(cat or ""))


def is_assignee(user, c):
    """この CQ・FRQ の記録を変更できる利用者か。その人の UID を登録した委員の記録(MEMBER)の cqs に、この項目の ID があるとき。
    氏名と、企画書の担当表の表記(c["assignees"]。表示用)は、判定に使わない。"""
    return bool(c) and c.get("id") in (user.get("cqs") or [])


def is_author(user, s_):
    """この総論の原稿を変更できる利用者か。その人の UID を登録した委員の記録の soron に、この総論のキーがあるとき。氏名と、企画書の執筆者の表記(表示用)は、判定に使わない。"""
    return bool(s_) and s_.get("key") in (user.get("soron") or [])


def cq(method, parts, body, user):
    if method == "GET":
        if len(parts) > 1:
            c = get("CQ", parts[1])
            if not c: return resp(404, {"error": "該当する記録は 0件です"})
            st = stage_auto(c); return resp(200, {**c, "pico": pico_of(c), "stages": st, "progress": progress(st)})
        out = []
        for c in in_plan_order(query("CQ")):
            c.pop("stages", None); c.pop("approved", None); st = stage_auto(c)
            out.append({**c, "pico": pico_of(c), "stages": st, "progress": progress(st)})
        return resp(200, out)
    if method == "PUT" and len(parts) > 1:
        c = get("CQ", parts[1])
        if not c: return resp(404, {"error": "該当する記録は 0件です"})
        if not is_assignee(user, c): require(user, ROLE_LEAD)
        ch = []
        if "outcomes" in body: c["outcomes"] = [str(o).strip() for o in body["outcomes"] if str(o).strip()]; ch.append("アウトカム: " + "、".join(c["outcomes"]))
        if "note" in body: c["note"] = str(body["note"]); ch.append("備考")
        put("CQ", c["id"], c); audit(user, "CQの更新", c["id"], "、".join(ch)); st = stage_auto(c); return resp(200, {**c, "stages": st, "progress": progress(st)})
    return resp(405, {"error": "方法が不正です"})


# ---------- 論文(PDF登録・本文) ----------
def disp(user):
    """記録に残す、操作した人の表示用の氏名。氏名の登録がないアカウント(最初の設定の統括委員会)は、役割の名で表示する(メールアドレスを、ほかの委員の画面に出さない)。"""
    return user.get("name") or next((g for g in ("統括委員会", "SR委員長") if g in (user.get("groups") or [])), "") or "氏名の登録なし"


def paper_key(cqid, pmid):
    return f"{cqid}#{pmid}"


def request_draft(user, cqid, pmid, outcome):
    """SR-5 の下書き(Claude)を、非同期で依頼する。"""
    old = get("F45", f45_key(cqid, pmid, outcome, "AI")) or {}; prev = old if old.get("status") == "下書き" else old.get("prev")   # 作り直しに失敗したときに戻すため、以前の下書きを残す
    put("F45", f45_key(cqid, pmid, outcome, "AI"), {"cq": cqid, "pmid": pmid, "outcome": outcome, "reviewer": "AI", "status": "作成中", "requested_by": user["name"], "at": now(),
                                                    **({"prev": {k: v for k, v in prev.items() if k not in ("pk", "sk", "prev")}} if prev else {})})
    ev = {"task": "draft45", "cq": cqid, "pmid": pmid, "outcome": outcome, "user": user}
    if FUNCTION: boto3.client("lambda").invoke(FunctionName=FUNCTION, InvocationType="Event", Payload=json.dumps(ev, ensure_ascii=False).encode())
    else: run_draft45(ev)


def auto_drafts(cqid, pmid):
    """本文を抽出したとき、まだ下書きがないアウトカムの SR-5 の下書きを、自動で依頼する(委員が下書きを待たずに、確認から始められるようにする)。Lambda 上だけで行う。"""
    if not FUNCTION: return
    c = get("CQ", cqid) or {}
    for o in c.get("outcomes") or []:
        a = get("F45", f45_key(cqid, pmid, o, "AI"))
        if not a or a.get("basis") == "抄録": request_draft({"name": "自動(本文の抽出後)", "email": ""}, cqid, pmid, o)   # 抄録から作った下書きは、本文から作り直す


def save_text(user, cqid, pmid, p, pages, source, drafts=True):
    from extract_text import paragraphs, quality
    paras = paragraphs(pmid, pages); status = quality(pages, paras)
    if source != "pypdf": status = status.replace("本文抽出済", f"本文抽出済({source})")
    text_key = f"text/{cqid}/{pmid}.json"
    s3().put_object(Bucket=BUCKET, Key=text_key, Body=json.dumps({"pmid": pmid, "pages": len(pages), "source": source, "paragraphs": paras}, ensure_ascii=False).encode(), ContentType="application/json")
    secs = {s: sum(1 for x in paras if x["section"] == s) for s in ("abstract", "methods", "results", "discussion", "other")}
    p.update({"text_key": text_key, "status": status, "pages": len(pages), "n_paragraphs": len(paras), "sections": secs, "text_source": source}); put("PAPER", p["sk"], p)
    audit(user, "本文の抽出", f"{cqid} / PMID {pmid}", f"{source}: {len(pages)}ページ、{len(paras)}段落(Method {secs['methods']}、Result {secs['results']})。{status}")
    if status.startswith("本文抽出済") and drafts: auto_drafts(cqid, pmid)
    return resp(200, {"pages": len(pages), "paragraphs": len(paras), "sections": secs, "status": status})


def papers(method, parts, body, user):
    # GET /papers/<cq>                      一覧
    # POST /papers/<cq>/<pmid>/upload-url   PDF置き場(署名付きURL)。登録も行う
    # POST /papers/<cq>/<pmid>/extract      PDFから段落を抽出して保存
    # GET /papers/<cq>/<pmid>/text          段落(ID付き)
    # GET /papers/<cq>/<pmid>/pdf-url       PDF閲覧(署名付きURL)
    # PUT /papers/<cq>/<pmid>               研究特性・タイトル
    if method == "GET" and len(parts) == 2:
        cands = {x["pmid"]: x for x in query("CAND", f"{parts[1]}#")}   # スクリーニングの記録から、著者・雑誌・発行年を添える(SR-4 の引用文献の列)
        out = []; sr5 = {}; ai = {}; ai_st = {}
        for r in query("F45", f"{parts[1]}#"):
            base, reviewer = r["sk"].rsplit("#", 1); pm_ = base.split("#", 2)[1]; u = sr5.setdefault(pm_, {"submitted": [], "final": False})
            if reviewer == "確定": u["final"] = True
            elif reviewer == "AI":   # 研究特性の AI下書き(SR-5 の下書きが、論文の本文から読み取った内容)
                d_ = r if (r.get("study") or r.get("design")) else (r.get("prev") or {})   # 作り直しの間は、以前の下書きの内容を表示する
                if d_.get("study") or d_.get("design"): ai[pm_] = {k: ("" if v is None else str(v)) for k, v in {"design": d_.get("design"), **{k: (d_.get("study") or {}).get(k) for k in CHAR_KEYS if k != "design"}}.items()}
                ai_st.setdefault(pm_, []).append((r.get("status", ""), str(r.get("error", ""))[:120]))
            elif r.get("submitted") and reviewer not in u["submitted"]: u["submitted"].append(reviewer)
        rows = sorted(query("PAPER", f"{parts[1]}#"), key=lambda p: p["pmid"])
        fill_biblio(rows, cands)
        pdfs = pdf_keys(parts[1]); recs = {}; going = prep_going(parts[1])
        for r in query("SCR", f"{parts[1]}#"): recs.setdefault(r["pmid"], []).append(r)
        for p in rows:
            cd = cands.get(p["pmid"]) or {}; rs = recs.get(p["pmid"], [])
            scr = {"ai": (cd.get("ai_s1") or {}).get("decision", ""), "s1": stage_result(cd, rs, "s1")["decision"] if cd else "", "s2": stage_result(cd, rs, "s2")["decision"] if cd else ""}   # スクリーニングの記録(AI の下書き、一次・二次の結果)
            # AI下書き(研究特性と SR-5)の状態: あり / 作成中 / 作成できず / 作成前 / 抄録なし / 除外(スクリーニングで除外した文献には、作らない)
            sts = ai_st.get(p["pmid"], []); info = p.get("info") or {}; ch_ai, src = info_chars(p, ai.get(p["pmid"]))
            bad = info.get("error") if info.get("status") == "失敗" else next((e for s_, e in sts if s_ == "失敗"), None)
            ai_state = ("あり" if ch_ai else "作成中" if info.get("status") == "抽出中" or any(s_ == "作成中" for s_, _ in sts) else "作成できず" if bad is not None else "除外" if "除外" in (scr["s1"], scr["s2"])
                        else "抄録なし" if not p.get("text_key") and (cd.get("meta_fetched") or p.get("abs_tried")) and not cd.get("has_abstract") and not p.get("has_abstract") else "作成中" if going else "作成前")
            out.append({**paper_view(p, user, ch_ai), "chars_src": src, "chars_cand": ai_cand(p, ai.get(p["pmid"])), "info_from": info.get("from", "") if ch_ai and info.get("status") == "抽出済" else ("SR-5 の下書き" if ch_ai else ""), "info_basis": info.get("basis", "") if ch_ai else "",
                        "ai_state": ai_state, "ai_error": str(bad or "")[:200], "has_text": bool(p.get("text_key")), "title": p.get("title") or cd.get("title", ""), **{k: cd.get(k) or p.get(k, "") for k in ("authors", "journal", "year")},
                        "has_pdf": bool(p.get("s3_key")) and (p.get("s3_key") in pdfs if pdfs is not None else True), "prepared": bool(p.get("prepared")), "screen": scr, "sr5": {**sr5.get(p["pmid"], {"submitted": [], "final": False}), "ai": "下書き" if any(s_ == "下書き" for s_, _ in sts) else "作成中" if any(s_ == "作成中" for s_, _ in sts) else "失敗" if any(s_ == "失敗" for s_, _ in sts) else "",
                                                                          "ai_error": next((e for s_, e in sts if s_ == "失敗"), "")}})   # sr5.ai: SR-5 の AI下書きの状態(研究特性の状態 ai_state とは別)
        return resp(200, out)
    if method == "GET" and len(parts) == 3 and parts[2] == "adopted":
        # GET /papers/<cq>/adopted  二次スクリーニングの結果が「採用」で、「論文」への登録前の文献(書誌付き)と、記録の件数。「論文」の画面が、スクリーニングの記録を表示するために使う
        if not get("CQ", parts[1]): return resp(404, {"error": "該当する記録は 0件です"})
        cs, recs = screen_data(parts[1]); L = classify(cs, recs); allp = query("PAPER", f"{parts[1]}#"); have = {p["pmid"] for p in allp}; reg = {p["pmid"] for p in member_papers(allp)}
        return resp(200, {"unregistered": [{"pmid": cd["pmid"], **{k: cd.get(k, "") for k in ("title", "authors", "journal", "year")}, "by": r2.get("by", "")} for cd, _, r2 in L["s2_include"] if cd["pmid"] not in have],   # 表に行がない文献(行がある文献は、その行に出す)
                          "counts": {"s1_target": len(L["s1_target"]), "s2_target": len(L["s2_target"]), "s2_include": len(L["s2_include"]), "registered": sum(1 for cd, _, _ in L["s2_include"] if cd["pmid"] in reg), "papers": len(reg),
                                     "prepared": len(have - reg), "ai_include": sum(1 for cd in cs if (cd.get("ai_s1") or {}).get("decision") == "採用候補")},
                          "prep": {"resumed": poke_prepare(parts[1], user), **prep_progress(parts[1])}})   # 書類の用意(AI下書き)の状態: 進行中か、最後に終わった時刻。残りがあれば、続きを始める
    if len(parts) < 3: return resp(400, {"error": "CQ と PMID が必要です"})
    cqid, pmid = parts[1], re.sub(r"\D", "", parts[2])
    c = get("CQ", cqid)
    if not c or not pmid: return resp(404, {"error": "CQ または PMID が不正です"})
    sub = parts[3] if len(parts) > 3 else ""
    p = get("PAPER", paper_key(cqid, pmid))
    if method == "GET" and sub == "text":
        if not p or not p.get("text_key"): return resp(404, {"error": "本文は、PDF の登録と抽出の後に表示します"})
        return resp(200, json.loads(s3().get_object(Bucket=BUCKET, Key=p["text_key"])["Body"].read()))
    if method == "GET" and sub == "pdf-url":
        if not p or not p.get("s3_key"): return resp(404, {"error": "PDF は、「論文」の画面での登録の後に開けます"})
        url = s3().generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": p["s3_key"], "ResponseContentType": "application/pdf", "ResponseContentDisposition": "inline"}, ExpiresIn=900)
        audit(user, "PDFの閲覧", f"{cqid} / PMID {pmid}"); return resp(200, {"url": url})
    if not (is_assignee(user, c) or set(user["groups"]) & ROLE_LEAD): raise Forbidden("この CQ の担当の委員、SR委員長、統括委員会に限ります")
    if method == "POST" and sub == "prepare":
        # POST /papers/<cq>/0/prepare  この CQ の、AI下書きがない文献の下書きの用意を、裏で始める(「論文」の画面の「AI下書きを作る」)
        for r in query("F45", f"{cqid}#"):   # 下書きを作れなかった記録は、もう一度試みる(試みた回数を、0 に戻す)
            if r["sk"].rsplit("#", 1)[1] == "AI" and r.get("status") == "失敗" and int(r.get("prep_tries") or 0): put("F45", r["sk"], {**{k: v for k, v in r.items() if k not in ("pk", "sk", "updated_at")}, "prep_tries": 0})
        for p_ in query("PAPER", f"{cqid}#"):   # 論文情報を読み取れなかった記録も、もう一度試みる
            if (p_.get("info") or {}).get("status") == "失敗" and int(p_["info"].get("tries") or 0): p_["info"] = {**p_["info"], "tries": 0}; put("PAPER", p_["sk"], p_)
        st = kick_prepare(cqid, user, "「論文」の画面から"); audit(user, "書類の用意(AI下書き)を依頼", cqid); return resp(202, {"prep": st})
    if method == "POST" and sub == "upload-url" and body.get("attach"):
        # PDF の添付(統括委員長が、まとめて用意する PDF。fetch.sh が呼ぶ): 文献に PDF を付ける。「論文」への登録の状態は、変えない(スクリーニングの途中の文献は、時期③の対象に数えないまま)
        require(user, ROLE_ADMIN); key = f"papers/{cqid}/{pmid}.pdf"; cd = get("CAND", f"{cqid}#{pmid}")
        if not p:
            if not cd: return resp(404, {"error": "PDF は、この項目のスクリーニングの対象、または「論文」に登録した文献に付けられます"})
            p = put("PAPER", paper_key(cqid, pmid), {"cq": cqid, "pmid": pmid, "title": cd.get("title", ""), "s3_key": key, "status": "先に用意(PDF の添付)", "prepared": True, "registered_by": "", "chars": {}, "pdf_by": disp(user), "pdf_at": now(), "pdf_source": str(body.get("source", ""))[:60]})
        else: p.update({"s3_key": key, "pdf_by": disp(user), "pdf_at": now(), "pdf_source": str(body.get("source", ""))[:60]}); put("PAPER", p["sk"], p)
        bump(cqid); audit(user, "PDF の添付", f"{cqid} / PMID {pmid}", str(body.get("source", ""))[:60])
        register_adopted(cqid, pmid, user)   # 二次スクリーニングの結果が採用の文献は、この PDF で「論文」に登録する
        return resp(200, {"url": s3().generate_presigned_url("put_object", Params={"Bucket": BUCKET, "Key": key, "ContentType": "application/pdf"}, ExpiresIn=900), "key": key, "attached": True})
    if method == "POST" and sub == "upload-url":
        key = f"papers/{cqid}/{pmid}.pdf"
        if not p:
            p = {"cq": cqid, "pmid": pmid, "title": str(body.get("title", "")), "s3_key": key, "status": "登録", "registered_by": disp(user), "chars": {}, "sk": paper_key(cqid, pmid)}
            fill_biblio([p], {x["pmid"]: x for x in [get("CAND", f"{cqid}#{pmid}")] if x}, save=False)   # スクリーニングの候補にない PMID は、PubMed から、タイトル・著者・雑誌・発行年を取る
            p = put("PAPER", p.pop("sk"), p)
            bump(cqid); audit(user, "論文の登録", f"{cqid} / PMID {pmid}", body.get("title", "")); kick_prepare(cqid, user, f"論文の登録 PMID {pmid}")   # 抄録から、研究特性と SR-5 の AI下書きを用意する(PDF の本文を抽出すると、本文から作り直す)
        elif p.get("prepared") or not p.get("s3_key"):   # 先に用意してあった文献(AI 採用候補)を、委員が登録する
            p.pop("prepared", None); p.update({"s3_key": key, "registered_by": disp(user)})
            if body.get("title") and not p.get("title"): p["title"] = str(body["title"])
            put("PAPER", p["sk"], p); bump(cqid); audit(user, "論文の登録", f"{cqid} / PMID {pmid}", "先に用意してあった文献(AI 採用候補)を登録")
        url = s3().generate_presigned_url("put_object", Params={"Bucket": BUCKET, "Key": key, "ContentType": "application/pdf"}, ExpiresIn=900)
        return resp(200, {"url": url, "key": key})
    if method == "POST" and sub == "extract":
        if not p: return resp(404, {"error": "この文献は、「論文」への登録の後に開けます"})
        from extract_text import pdf_pages
        data = s3().get_object(Bucket=BUCKET, Key=p["s3_key"])["Body"].read()
        cd_ = get("CAND", f"{cqid}#{pmid}")   # PDF を付けただけの文献(スクリーニングの途中で、書類を先に用意する対象の外)は、本文を保存し、AI下書きは作らない(対象になったときに、本文から作る)
        return save_text(user, cqid, pmid, p, pdf_pages(data), "pypdf", drafts=not p.get("prepared") or not cd_ or is_target(cd_, query("SCR", f"{cqid}#{pmid}#")))
    if method == "PUT" and sub == "text":
        # PUT /papers/<cq>/<pmid>/text  画像PDFを Mac で OCR した本文(pages: [{page, text}])を保存する
        if not p: return resp(404, {"error": "この文献は、「論文」への登録の後に開けます"})
        pages = [(int(x.get("page", i + 1)), str(x.get("text", ""))) for i, x in enumerate(body.get("pages") or []) if isinstance(x, dict)]
        if not pages: return resp(400, {"error": "pages が必要です"})
        return save_text(user, cqid, pmid, p, pages, str(body.get("source") or "OCR"))
    if method == "PUT" and not sub:
        if not p: return resp(404, {"error": "この文献は、「論文」への登録の後に開けます"})
        if "title" in body: p["title"] = str(body["title"])
        if "chars" in body:
            ch = {k: str(body["chars"].get(k, "")) for k in ("design", "cancer", "chemo_drugs", "chemo_class", "n_total", "n_int", "intervention_detail", "comparator_detail", "followup")}
            if ch["chemo_class"] and ch["chemo_class"] not in CHEMO_CLASSES: return resp(400, {"error": "化学療法の分類は " + "/".join(CHEMO_CLASSES)})
            who_name = disp(user)   # 氏名の登録がない統括委員会(最初の設定)は、役割の名で表示する
            if not any(ch.values()): return resp(400, {"error": "全ての欄が空です。論文と照らして、欄を入力してください"})   # 空の内容を、承認・修正として記録しない
            if ch["design"] and ch["design"] not in DESIGN_JA: return resp(400, {"error": "研究デザインは、選択肢から選んでください"})   # 委員が決める欄は、選択肢に限る(AI が返した語は、候補として表示するだけ)
            if body.get("mode") == "draft":
                # 下書きの修正(担当の委員の主業務。統括委員長の指示 2026-12-07): AI の候補を、論文と照らして直す。直した内容は、表に、下書きとして出る(承認は、別に行う)
                p["chars_draft"] = {"chars": ch, "by": user["pid"], "by_name": who_name, "at": now()}
                put("PAPER", p["sk"], p); audit(user, "研究特性の下書きの修正", f"{cqid} / PMID {pmid}", "、".join(f"{k}={v}" for k, v in ch.items() if v)[:300])
                kick_prepare(cqid, user, f"研究特性の下書きの修正 PMID {pmid}"); return resp(200, paper_view(p, user, info_chars(p)[0]))
            # AI が下書きし、担当の委員が、相手の内容を見ずに、それぞれ承認する。2名の承認が一致した内容が、研究特性になる
            if not (is_assignee(user, c) or set(user["groups"]) & ROLE_LEAD): raise Forbidden("この CQ の担当の委員に限ります")
            ok = dict(p.get("chars_ok") or {}); ok[user["pid"]] = {"chars": ch, "at": now(), "name": who_name}; p["chars_ok"] = ok   # 承認した人のキーは、委員の記録の番号(氏名は表示用)
            same, who = agreed({n: v["chars"] for n, v in ok.items()})
            for k in ("chars", "chars_agreed_by", "chars_agreed_names", "chars_by", "chars_at", "chars_checked_by", "chars_checked_at"): p.pop(k, None)
            if same: nm = labels(who, {k: v.get("name", "") for k, v in ok.items()}); who = sorted(who, key=lambda k: nm[k]); p["chars"] = same; p["chars_agreed_by"] = who; p["chars_agreed_names"] = [nm[k] for k in who]
        put("PAPER", p["sk"], p)
        if "chars" in body: audit(user, "研究特性の承認", f"{cqid} / PMID {pmid}", "2名の承認が一致(" + "・".join(p["chars_agreed_names"]) + ")" if p.get("chars_agreed_by") else f"承認 {len(p.get('chars_ok') or {})}名")
        return resp(200, paper_view(p, user, info_chars(p)[0]))
    if method == "POST" and sub == "reextract":
        # POST /papers/<cq>/<pmid>/reextract  論文情報(研究特性)を、論文の段落(PDF の本文。なければ抄録)から、AI で読み取り直す(非同期)
        if not p: return resp(404, {"error": "この文献は、「論文」への登録の後に開けます"})
        if not p.get("text_key"): return resp(409, {"error": "本文と抄録の登録は 0件です。PDF を登録してください"})
        old = p.get("info") or {}; p["info"] = {"status": "抽出中", "at": now(), "requested_by": disp(user), **({"prev": {k: v for k, v in old.items() if k != "prev"}} if old.get("status") == "抽出済" else {})}
        put("PAPER", p["sk"], p); audit(user, "論文情報の抽出を依頼", f"{cqid} / PMID {pmid}")
        ev = {"task": "extract_info", "cq": cqid, "pmid": pmid, "drop_draft": bool(p.get("chars_draft")), "user": {"name": user.get("name", ""), "email": user.get("email", ""), "uid": user.get("uid", ""), "groups": list(user.get("groups", []))}}
        if FUNCTION: boto3.client("lambda").invoke(FunctionName=FUNCTION, InvocationType="Event", Payload=json.dumps(ev, ensure_ascii=False).encode())
        else: run_extract_info(ev)
        return resp(202, {"status": "抽出中"})
    if method == "DELETE" and not sub:
        return unregister_paper(user, cqid, c, pmid, p)
    return resp(405, {"error": "方法が不正です"})


def unregister_paper(user, cqid, c, pmid, p):
    """「論文」への登録の取り消し(誤って登録した文献。統括委員長の指示 2026-12-06)。担当の委員、SR委員長、統括委員会が行う。
    除くもの: 登録の記録(登録者、PDF の置き場)、PDF、PDF から取り出した本文、その本文から作った AI下書き(研究特性、SR-5)、研究特性の承認。
    スクリーニングで、先に用意する文献(AI 採用候補、一次の結果が採用・保留、二次の結果が採用、一次を経ずに追加)に当たる文献は、行を残し、抄録から、下書きを用意し直す。当たらない文献は、行ごと除く。
    取り消せない場合: 確定した SR-5 がある文献。ほかの委員の記録(SR-5 の評価、研究特性の承認)がある文献は、SR委員長・統括委員会だけが取り消せる。"""
    if not p or p.get("prepared"): return resp(404, {"error": "この文献は、「論文」への登録の前です"})
    lead = bool(set(user["groups"]) & ROLE_LEAD); me = user["pid"]
    recs = [r for r in query("F45", f"{cqid}#{pmid}#")]; kind = lambda r: r["sk"].rsplit("#", 1)[1]
    if any(kind(r) == "確定" for r in recs): return resp(409, {"error": "確定した SR-5 がある文献は、登録を保ちます。取り消すときは、統括委員長に連絡してください"})
    others = {kind(r) for r in recs if kind(r) not in ("AI", "確定", me)} | {k for k in (p.get("chars_ok") or {}) if k != me}
    if others and not lead: return resp(409, {"error": "ほかの委員の記録(SR-5 の評価、研究特性の承認)がある文献です。SR委員長に連絡してください"})
    cd = get("CAND", f"{cqid}#{pmid}"); keep = bool(cd) and is_target(cd, query("SCR", f"{cqid}#{pmid}#"))
    for key in [k for k in (p.get("s3_key"), p.get("text_key")) if k]:   # PDF と、本文(置き場は、版を残す設定)
        try: s3().delete_object(Bucket=BUCKET, Key=key)
        except Exception as ex: print("unregister_paper:", key, type(ex).__name__, str(ex)[:200])
    with table().batch_writer() as bw:
        for r in recs: bw.delete_item(Key={"pk": "F45", "sk": r["sk"]})   # AI下書きと、この文献の評価の記録(確定した記録は、ない)
        if not keep and not cd: bw.delete_item(Key={"pk": "ABS", "sk": f"{cqid}#{pmid}"})
    if keep:   # 行を残す: 先に用意した状態に戻す(抄録から、下書きを用意し直す)
        np = {"cq": cqid, "pmid": pmid, "title": p.get("title") or cd.get("title", ""), "s3_key": "", "status": "先に用意(AI 採用候補)" if (cd.get("ai_s1") or {}).get("decision") == "採用候補" else "先に用意(委員の採用・追加)", "prepared": True, "registered_by": "", "chars": {},
              **{k: p[k] for k in ("authors", "journal", "year", "biblio_tried") if p.get(k)}}
        put("PAPER", p["sk"], np)
    else: table().delete_item(Key={"pk": "PAPER", "sk": p["sk"]})
    bump(cqid); audit(user, "論文の登録の取り消し", f"{cqid} / PMID {pmid}", ("行を残し、抄録から下書きを用意し直す" if keep else "行を除いた") + f"。登録者: {p.get('registered_by', '')}。除いた記録: PDF {'あり' if p.get('s3_key') else 'なし'}、SR-5 の記録 {len(recs)}件、研究特性の承認 {len(p.get('chars_ok') or {})}件")
    return resp(200, {"ok": True, "kept": keep, "prep": kick_prepare(cqid, user, f"論文の登録の取り消し PMID {pmid}")})


def info_chars(p, f45=None):
    """「論文」の表に出す、研究特性の下書き: (欄 → 値, 欄 → {"evidence", "quote"})。なければ (None, {})。
    順に、委員が直した下書き(chars_draft)、論文の記録の論文情報(info。SR-5 の下書きが読み取った内容、または専用の抽出の結果)、SR-5 の AI下書きの study(f45。以前の版の記録)。"""
    d = p.get("chars_draft") or {}; info = p.get("info") or {}; src = (info.get("src") or (info.get("prev") or {}).get("src") or {})
    if any((d.get("chars") or {}).values()): return {k: str(d["chars"].get(k, "") or "") for k in CHAR_KEYS}, src
    ch = info.get("chars") if info.get("status") == "抽出済" else (info.get("prev") or {}).get("chars")   # 抽出し直しの間は、以前の内容
    if any((ch or {}).values()): return {k: str(ch.get(k, "") or "") for k in CHAR_KEYS}, src
    if any((f45 or {}).values()): return {k: str(f45.get(k, "") or "") for k in CHAR_KEYS}, {}
    return None, {}


def ai_cand(p, f45=None):
    """AI の候補(AI が読み取った研究特性。語は、AI が返したまま): 欄 → 値。なければ None。委員が直した下書き(chars_draft)は、含めない(画面で、AI の候補として、欄の下に示す)。"""
    info = p.get("info") or {}; ch = info.get("chars") if info.get("status") == "抽出済" else (info.get("prev") or {}).get("chars")
    if any((ch or {}).values()): return {k: str(ch.get(k, "") or "") for k in CHAR_KEYS}
    return {k: str(f45.get(k, "") or "") for k in CHAR_KEYS} if any((f45 or {}).values()) else None


def info_from_draft(rec, from_abs, model):
    """SR-5 の AI下書き(rec)が読み取った研究特性(design と study)を、論文の記録に置く形にする。全ての欄が空のときは None(専用の抽出を行う)。
    値は、AI が返した語のまま(選択肢でない語を、プログラムが選択肢に置き換えない。AI は候補を示し、委員が決める)。"""
    import draft45
    ch = {"design": "" if rec.get("design") in (None, "null") else str(rec.get("design")).strip(), **{k: ("" if (rec.get("study") or {}).get(k) in (None, "null") else str((rec.get("study") or {}).get(k)).strip()) for k in CHAR_KEYS if k != "design"}}
    if not any(v for k, v in ch.items() if k != "design"): return None   # 研究デザインだけでは、読み取れたことにしない
    return {"status": "抽出済", "chars": ch, "src": {}, "from": "SR-5 の下書き", "basis": "抄録" if from_abs else "本文", "model": model, "at": now(), "rev": draft45.INFO_REV}


def store_info(p, rec, from_abs):
    """SR-5 の AI下書き(rec)が読み取った研究特性を、論文の記録の論文情報(info)に置く。専用の抽出の結果(同じ本文から読み取ったもの)は、置き換えない。"""
    if not p: return
    new = info_from_draft(rec, from_abs, rec.get("model", "")); info = p.get("info") or {}
    if not new or (info.get("status") == "抽出済" and info.get("from") != "SR-5 の下書き" and info.get("basis") == new["basis"] and any((info.get("chars") or {}).values())): return
    p["info"] = new; put("PAPER", p["sk"], p)


def info_jobs(cqid, write=False):
    """論文情報(研究特性)がまだない文献のうち、専用の抽出で読み取る文献: [論文の記録]。SR-5 の AI下書きに研究特性があれば、それを論文の記録に写す(write=True のとき。AI は呼ばない)。
    対象は、書類を先に用意する文献で、本文(抄録の段落を含む)がある文献。試みる回数の上限に達した文献は、入れない。"""
    import draft45
    targets = {cd["pmid"] for cd in prep_targets(cqid)}; ai = {}; busy = set()
    for r in query("F45", f"{cqid}#"):
        if r["sk"].rsplit("#", 1)[1] != "AI": continue
        if r.get("status") == "下書き": ai.setdefault(r.get("pmid"), r)
        elif r.get("status") == "作成中": busy.add(r.get("pmid"))
    out = []
    for p in query("PAPER", f"{cqid}#"):
        info = p.get("info") or {}
        if p["pmid"] not in targets or not p.get("text_key") or p["pmid"] in busy or info.get("status") == "抽出中" or any(((p.get("chars_draft") or {}).get("chars") or {}).values()): continue
        if info.get("status") == "抽出済" and any((info.get("chars") or {}).values()) and not (info.get("from") == "論文情報の抽出" and info.get("rev") != draft45.INFO_REV): continue   # 以前の版の抽出の結果は、読み取り直す
        a = ai.get(p["pmid"]); rec = info_from_draft(a, a.get("basis") == "抄録", a.get("model", "")) if a else None
        if rec:
            if write: p["info"] = rec; put("PAPER", p["sk"], p)
            continue
        if info.get("status") == "失敗" and int(info.get("tries") or 0) >= PREP_TRIES and info.get("rev") == draft45.INFO_REV: continue
        out.append(p)
    return out


def paper_paragraphs(p):
    """論文の段落(PDF から取り出した本文の Method・Result。PDF の登録の前は、抄録の段落)と、抄録からか。本文がなければ ([], False)。"""
    if not p or not p.get("text_key"): return [], False
    text = json.loads(s3().get_object(Bucket=BUCKET, Key=p["text_key"])["Body"].read()); from_abs = str(text.get("source", "")).startswith("抄録")
    if from_abs: return text["paragraphs"], True
    from extract_text import relevant
    return relevant(text["paragraphs"]), False


def extract_info_record(cqid, c, p, draft45):
    """論文の段落から、研究特性を、専用の抽出で読み取り、論文の記録に置く形で返す(保存はしない)。"""
    paras, from_abs = paper_paragraphs(p)
    if not paras: raise ValueError("本文と抄録の登録は 0件です(画像の PDF は、文字の抽出の対象外です)")
    P_ = pico_of(c); out = draft45.extract_info(c["title"], P_["P"], P_["I"], paras)
    return {"status": "抽出済", **out, "from": "論文情報の抽出", "basis": "抄録" if from_abs else "本文", "model": draft45.model_id(), "at": now(), "rev": draft45.INFO_REV, "paragraphs_used": len(paras)}


def run_extract_info(ev):
    """論文情報(研究特性)の抽出(委員が「抽出し直す」を押したとき。非同期)。失敗したときは、以前の内容に戻し、理由を記録する。"""
    cqid, pmid, user = ev["cq"], ev["pmid"], ev.get("user") or {"name": "system", "email": ""}
    p = get("PAPER", paper_key(cqid, pmid)); c = get("CQ", cqid)
    if not p or not c: return {"ok": False}
    prev = (p.get("info") or {}).get("prev")
    try:
        p["info"] = extract_info_record(cqid, c, p, ai_module())
        if ev.get("drop_draft"): p.pop("chars_draft", None)   # 直した下書きを、読み取り直した内容(AI の候補)で置き換える(画面で、確かめてから行う)
        put("PAPER", p["sk"], p); audit(user, "論文情報を抽出", f"{cqid} / PMID {pmid}", f"{p['info']['basis']}から。" + "、".join(f"{k}={v}" for k, v in p["info"]["chars"].items() if v)[:300])
        kick_prepare(cqid, user, f"論文情報の抽出 PMID {pmid}"); return {"ok": True}
    except Exception as ex:
        err = f"{type(ex).__name__}: {ex}"[:300]
        p["info"] = {**prev, "redo_error": err, "redo_at": now()} if prev else {"status": "失敗", "error": err, "at": now(), "rev": __import__("draft45").INFO_REV, "tries": PREP_TRIES}
        put("PAPER", p["sk"], p); audit(user, "論文情報の抽出に失敗", f"{cqid} / PMID {pmid}", err + ("(以前の内容を残した)" if prev else "")); return {"ok": False}


# ---------- SR-5 ----------
def f45_key(cqid, pmid, outcome, reviewer):
    return f"{cqid}#{pmid}#{outcome}#{reviewer}"


def f45_sheet(cqid, outcome, user):
    """SR-5 の評価シート(Minds の様式【SR-5 評価シート 介入研究】: 1つのアウトカムについて、全ての研究を行に並べる。統括委員長の指摘 2026-12-07)。
    研究ごとに、AI下書き、自分の評価、確定の記録を返す。相手の評価は返さない(担当の委員が、それぞれ承認する)。
    対象: 「論文」の表の文献のうち、委員の結果が除外でない文献。stage3: 時期③の対象(二次スクリーニングで採用の文献と、登録した論文)。それ以外は、AI 採用候補として先に用意した文献。"""
    c = get("CQ", cqid)
    if not c: return resp(404, {"error": "該当する CQ は 0件です"})
    outs = c.get("outcomes") or []; outcome = outcome or (outs[0] if outs else "")
    if outcome not in outs: return resp(400, {"error": "この CQ に登録したアウトカムを指定してください"})
    cands, recs = screen_data(cqid); bib = {cd["pmid"]: cd for cd in cands}
    res = lambda cd, st_: stage_result(cd, recs.get(cd["pmid"], []), st_)["decision"] if cd else ""
    by = {}
    for r in query("F45", f"{cqid}#"):
        base, reviewer = r["sk"].rsplit("#", 1); _, pm, o = base.split("#", 2)
        if o == outcome: by.setdefault(pm, {})[reviewer] = r
    lead = bool(set(user["groups"]) & ROLE_LEAD); me = user["pid"]; first = __import__("draft45").first_author; rows = []
    for p in sorted(query("PAPER", f"{cqid}#"), key=lambda p_: p_["pmid"]):
        pm = p["pmid"]; cd = bib.get(pm) or {}; f = by.get(pm, {}); s1, s2 = res(cd, "s1"), res(cd, "s2")
        subs = [k for k, r in f.items() if k not in ("AI", "確定") and r.get("submitted")]
        if "除外" in (s1, s2) and "確定" not in f and not subs: continue   # 委員の結果が除外の文献は、評価の対象に入れない(SR-8 の根拠と同じ)
        a = f.get("AI") or {}; ai = a if a.get("status") == "下書き" and a.get("items") else None
        ch = p.get("chars") if any((p.get("chars") or {}).values()) else (info_chars(p, {"design": a.get("design") or "", **{k: ("" if v is None else str(v)) for k, v in (a.get("study") or {}).items()}} if a else None)[0] or {})
        au = p.get("authors") or cd.get("authors", ""); yr = str(p.get("year") or cd.get("year", "") or "")
        rows.append({"pmid": pm, "code": " ".join(x for x in (first(au), yr) if x), "title": p.get("title") or cd.get("title", ""), "design": ch.get("design", ""),
                     "stage3": (not p.get("prepared")) or s2 == "採用", "screen": {"ai": (cd.get("ai_s1") or {}).get("decision", ""), "s1": s1, "s2": s2}, "basis": a.get("basis", "") if ai else "",
                     "ai": {"items": ai["items"], "counts": ai.get("counts") or {}, "effect": ai.get("effect") or {}, "instrument": (ai.get("study") or {}).get("instrument") or ""} if ai else None,
                     "ai_status": a.get("status", ""), "ai_error": str(a.get("error", ""))[:120], "mine": f.get(me), "final": f.get("確定"),
                     "submitted": len(subs), "submitted_me": me in subs, "reconcile": len(subs) >= 2 and "確定" not in f})
    plan = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8"))
    return resp(200, {"cq": cqid, "title": c["title"], "guideline": plan["タイトル"], "outcome": outcome, "outcomes": outs, "pico": pico_of(c), "rows": rows, "item_keys": ITEM_KEYS, "item_ja": ITEM_JA,
                      "can_edit": is_assignee(user, c) or lead, "lead": lead})


def f45(method, parts, body, user):
    # GET  /f45/<cq>?outcome=<outcome>           評価シート(1つのアウトカムの、全ての研究。AI下書き、自分の評価、確定)
    # GET  /f45/<cq>/<pmid>/<outcome>            自分の評価、AI下書き、照合(2名が提出済みのときだけ相手の評価と確定欄)
    # PUT  /f45/<cq>/<pmid>/<outcome>            自分の評価の保存(submitted=true で提出)
    # PUT  /f45/<cq>/<pmid>/<outcome>/final      照合の確定(提出済みの2名、またはSR委員長以上)
    # POST /f45/<cq>/<pmid>/<outcome>/draft      AI下書きの作成(本文抽出済みの論文に限る。非同期)
    if method == "GET" and len(parts) == 2: return f45_sheet(parts[1], (body.get("_query") or {}).get("outcome", ""), user)
    if len(parts) < 4: return resp(400, {"error": "CQ、PMID、アウトカムが必要です"})
    cqid, pmid, outcome = parts[1], parts[2], parts[3]
    sub = parts[4] if len(parts) > 4 else ""
    c = get("CQ", cqid); p = get("PAPER", paper_key(cqid, pmid))
    if not c or not p: return resp(404, {"error": "該当する CQ または論文は 0件です"})
    if outcome not in (c.get("outcomes") or []): return resp(400, {"error": "この CQ に登録したアウトカムを指定してください"})
    recs = {r["sk"].rsplit("#", 1)[1]: r for r in query("F45", f"{cqid}#{pmid}#{outcome}#")}
    reviewers = [k for k in recs if k not in ("AI", "確定")]
    nm = labels(reviewers, {k: recs[k].get("reviewer_name", "") for k in reviewers}) if reviewers else {}   # 評価者(UID)の、表示用の氏名
    reviewers = sorted(reviewers, key=lambda k: nm[k]); submitted = [k for k in reviewers if recs[k].get("submitted")]   # 表示の順は、氏名の順
    lead = bool(set(user["groups"]) & ROLE_LEAD); me = user["pid"]
    if method == "GET":
        mine = recs.get(me)
        both = len(submitted) >= 2
        others = {nm[k]: v for k, v in recs.items() if k not in ("AI", "確定", me)} if (both or lead) else {}
        return resp(200, {"mine": mine, "ai": recs.get("AI"), "final": recs.get("確定"), "others": others, "reviewers": [nm[k] for k in reviewers], "submitted": [nm[k] for k in submitted], "submitted_me": me in submitted, "reconcile_open": both,
                          "paper": p, "item_keys": ITEM_KEYS, "item_ja": ITEM_JA})
    if method == "PUT" and not sub:
        if not user["name"]: return resp(400, {"error": "氏名の登録の前です。統括委員長に連絡してください"})
        if not (is_assignee(user, c) or lead): raise Forbidden("この CQ の担当の委員に限ります")
        mine = recs.get(me) or {}
        if mine.get("submitted") and not lead and body.get("submitted") is not False:
            return resp(409, {"error": "提出済みです。変更は照合で行います"})
        items = norm_items(body.get("items") or {})
        rec = {"cq": cqid, "pmid": pmid, "outcome": outcome, "reviewer": me, "reviewer_name": user["name"], "items": items, "counts": body.get("counts") or {}, "effect": body.get("effect") or {},
               "instrument": str(body.get("instrument", "")), "note": str(body.get("note", "")), "submitted": bool(body.get("submitted")), "submitted_at": now() if body.get("submitted") else ""}
        put("F45", f45_key(cqid, pmid, outcome, me), rec)
        audit(user, "SR-5の" + ("提出" if rec["submitted"] else "保存"), f"{cqid} / PMID {pmid} / {outcome}", summarize_items(items))
        recs[me] = rec; subs = {k: r for k, r in recs.items() if k not in ("AI", "確定") and r.get("submitted")}
        if rec["submitted"] and len(subs) >= 2 and "確定" not in recs:
            core = lambda r: {"items": {k: (r["items"].get(k) or {}).get("v") for k in ITEM_KEYS}, "counts": {k: str((r.get("counts") or {}).get(k) or "") for k in ("ctrl_num", "ctrl_den", "int_num", "int_den")},
                              "effect": {k: str((r.get("effect") or {}).get(k) or "") for k in ("measure", "value", "ci_low", "ci_high")}}
            same, who = agreed({k: core(r) for k, r in subs.items()})
            if same:   # 2名の承認が一致: 確定の記録を作る
                nm2 = labels(who, {k: subs[k].get("reviewer_name", "") for k in who}); who = sorted(who, key=lambda k: nm2[k]); base = subs[who[0]]; names = [nm2[k] for k in who]
                put("F45", f45_key(cqid, pmid, outcome, "確定"), {"cq": cqid, "pmid": pmid, "outcome": outcome, "reviewer": "確定", "items": base["items"], "counts": base.get("counts") or {}, "effect": base.get("effect") or {},
                                                                 "instrument": base.get("instrument", ""), "note": "", "fixed_by": "2名の承認が一致", "based_on": who, "based_on_names": names})
                audit(user, "SR-5の確定(2名の承認が一致)", f"{cqid} / PMID {pmid} / {outcome}", "・".join(names)); kick_prepare(cqid, user, f"SR-5 の確定 PMID {pmid}"); rec = {**rec, "final": True}
                notice_clear("f45", cqid, pmid, outcome, list(subs))
            else:   # 2名の内容が違う: 2名のホームに、協議の依頼の通知を出す(統括委員長の決定 2026-12-10)
                flat = lambda r: {f"{g}.{k}": v for g, d_ in core(r).items() for k, v in d_.items()}; fs_ = [flat(r) for r in subs.values()]
                nd = sum(1 for k in fs_[0] if len({str(f.get(k)) for f in fs_}) > 1); nm2 = labels(list(subs), {k: subs[k].get("reviewer_name", "") for k in subs})
                for k in subs:
                    put("NOTICE", f"{k}#f45#{cqid}#{pmid}#{outcome}", {"to": k, "kind": "SR-5 の協議の依頼", "cq": cqid, "pmid": pmid, "outcome": outcome, "with": [nm2[x] for x in subs if x != k], "n": nd, "at": now()})
                audit(user, "SR-5の協議の依頼(2名の内容が違う)", f"{cqid} / PMID {pmid} / {outcome}", f"{'・'.join(sorted(nm2.values()))} のホームに表示する。統括委員長が、メールで知らせる。違う欄 {nd}件"); rec = {**rec, "reconcile": True, "diff": nd}
        return resp(200, rec)
    if method == "PUT" and sub == "final":
        if not (lead or (me in submitted and len(submitted) >= 2)): raise Forbidden("照合の確定は、2名独立の評価を提出した評価者、またはSR委員長以上に限ります")
        if len(submitted) < 2 and not lead: return resp(409, {"error": "2名独立の評価の提出が必要です"})
        items = norm_items(body.get("items") or {})
        rec = {"cq": cqid, "pmid": pmid, "outcome": outcome, "reviewer": "確定", "items": items, "counts": body.get("counts") or {}, "effect": body.get("effect") or {}, "instrument": str(body.get("instrument", "")),
               "note": str(body.get("note", "")), "fixed_by": user["name"], "fixed_by_member": me, "fixed_by_uid": user["uid"], "based_on": submitted, "based_on_names": [nm[k] for k in submitted]}
        put("F45", f45_key(cqid, pmid, outcome, "確定"), rec); audit(user, "SR-5の確定(照合)", f"{cqid} / PMID {pmid} / {outcome}", summarize_items(items)); kick_prepare(cqid, user, f"SR-5 の確定 PMID {pmid}"); notice_clear("f45", cqid, pmid, outcome, submitted); return resp(200, rec)
    if method == "POST" and sub == "draft":
        if not (is_assignee(user, c) or lead): raise Forbidden("この CQ の担当の委員に限ります")
        if not p.get("text_key"): return resp(409, {"error": "本文の登録は 0件です。「論文」で PDF を登録してください"})   # 本文は、PDF から抽出した本文、または抄録(先に用意した文献)
        request_draft(user, cqid, pmid, outcome)
        audit(user, "SR-5の下書きを依頼", f"{cqid} / PMID {pmid} / {outcome}"); return resp(202, {"status": "作成中"})
    return resp(405, {"error": "方法が不正です"})


def notice_clear(kind, cqid, pmid, outcome, members):
    """協議の依頼の通知を、消す(確定したとき)。"""
    for k in members:
        if get("NOTICE", f"{k}#{kind}#{cqid}#{pmid}#{outcome}"): table().delete_item(Key={"pk": "NOTICE", "sk": f"{k}#{kind}#{cqid}#{pmid}#{outcome}"})


def norm_items(items):
    out = {}
    for k in ITEM_KEYS:
        it = items.get(k) or {}
        v = it.get("v") if isinstance(it, dict) else it
        if isinstance(v, str) and v.strip() in ("0", "-1", "-2"): v = int(v)
        if v not in (0, -1, -2): v = None
        if k in ("blinding_participants", "blinding_assessors") and v == -2: v = -1  # 統括委員長の決定
        out[k] = {"v": v, "evidence": [str(e) for e in (it.get("evidence") or [])][:10] if isinstance(it, dict) else [], "quote": str(it.get("quote", ""))[:400] if isinstance(it, dict) else ""}
    return out


def summarize_items(items):
    return " ".join(f"{ja}={items[k]['v'] if items[k]['v'] is not None else '—'}" for k, ja in zip(ITEM_KEYS, ITEM_JA))


def run_draft45(ev):
    cqid, pmid, outcome, user = ev["cq"], ev["pmid"], ev["outcome"], ev.get("user") or {"name": "system", "email": ""}
    key = f45_key(cqid, pmid, outcome, "AI")
    try:
        c = get("CQ", cqid); p = get("PAPER", paper_key(cqid, pmid))
        from extract_text import relevant
        draft45 = ai_module()
        text = json.loads(s3().get_object(Bucket=BUCKET, Key=p["text_key"])["Body"].read()); from_abs = str(text.get("source", "")).startswith("抄録")
        paras = text["paragraphs"] if from_abs else relevant(text["paragraphs"])
        if not paras: return resp(400, {"error": "画像の PDF です。文字を選択できる PDF を登録すると、AI下書きを作成できます"})
        out = draft45.draft(c["title"], pico_of(c)["P"], pico_of(c)["I"], outcome, paras, comparator=pico_of(c)["C"])
        rec = draft_record(cqid, pmid, outcome, out, paras, draft45.model_id(), from_abs)
        put("F45", key, rec); audit(user, "SR-5の下書きを作成", f"{cqid} / PMID {pmid} / {outcome}", f"段落 {len(paras)}件を根拠に。" + summarize_items(out["items"]))
        store_info(p, rec, from_abs)
        kick_prepare(cqid, user, f"SR-5 の下書き PMID {pmid}")   # 続けて、SR-8 と推奨文案の下書きを作り直す
        return {"ok": True}
    except Exception as e:
        prev = (get("F45", key) or {}).get("prev")
        if prev: put("F45", key, {**prev, "redo_error": f"{type(e).__name__}: {e}"[:500], "redo_at": now()})   # 作り直しに失敗: 以前の下書きに戻す
        else: put("F45", key, {"cq": cqid, "pmid": pmid, "outcome": outcome, "reviewer": "AI", "status": "失敗", "error": str(e)[:500]})
        audit(user, "SR-5の下書きに失敗", f"{cqid} / PMID {pmid} / {outcome}", str(e)[:300] + ("(以前の下書きを残した)" if prev else "")); return {"ok": False}


# ---------- SR-8 ----------
def sr8(method, parts, body, user):
    # GET /sr8/<cq>              アウトカムごとの SR-8 と、確定済みSR-5の集計(研究数、分類別)
    # PUT /sr8/<cq>/<outcome>    SRチーム(担当委員・SR委員長)が記入
    if len(parts) < 2: return resp(400, {"error": "CQ が必要です"})
    cqid = parts[1]; c = get("CQ", cqid)
    if not c: return resp(404, {"error": "該当する記録は 0件です"})
    if method == "GET":
        evid, papers = evidence_rows(cqid)   # 確定した SR-5。確定の前の文献は、AI下書き(state で区別する)
        rows = {r["sk"]: r for r in query("SR8", f"{cqid}#")}   # キーは「CQ#アウトカム」
        out = []; pp = people()
        for o in c.get("outcomes") or []:
            fs = [f for f in evid if f["outcome"] == o]
            by_class = {}
            for f in fs:
                cls = (papers.get(f["pmid"], {}).get("chars") or {}).get("chemo_class") or "不明"
                by_class.setdefault(cls, []).append({"pmid": f["pmid"], "bias_summary": ((f.get("items") or {}).get("bias_summary") or {}).get("v"), "ind_summary": ((f.get("items") or {}).get("ind_summary") or {}).get("v"), "effect": f.get("effect"), "counts": f.get("counts"), "state": f["state"],
                                                     "items": {k: ((f.get("items") or {}).get(k) or {}).get("v") for k in ITEM_KEYS}, "design": (papers.get(f["pmid"], {}).get("chars") or {}).get("design") or ""})   # 画面の「各研究の評価」の表(SR-5 の全項目)
            def tot(k):
                t = 0
                for f in fs:
                    try: t += int(float((f.get("counts") or {}).get(k) or 0))
                    except (TypeError, ValueError): pass
                return t
            dc = {}
            for f in fs: d_ = ((papers.get(f["pmid"], {}).get("chars") or {}).get("design") or "デザイン不明"); d_ = DESIGN_JA.get(d_, d_); dc[d_] = dc.get(d_, 0) + 1
            oks = {r["by"]: r for r in query("SR8OK", f"{cqid}#{o}#")}; me = user["pid"]; show = bool(set(user["groups"]) & ROLE_LEAD) or me in oks
            mrows = lambda xs: [{"pmid": f["pmid"], "design": (papers.get(f["pmid"], {}).get("chars") or {}).get("design") or "", "counts": f.get("counts")} for f in xs]
            cls_of = lambda f: (papers.get(f["pmid"], {}).get("chars") or {}).get("chemo_class") or "不明"
            pooled = meta.pool(mrows(fs)); classes = sorted({cls_of(f) for f in fs})   # 定量的統合の自動計算(下書き。委員が、確かめ、直し、消せる。統括委員長の決定 2026-12-10)
            pooled["by_class"] = [{"class": k, **{x: v for x, v in meta.pool(mrows([f for f in fs if cls_of(f) == k])).items() if x in ("ok", "reason", "fields", "label", "k")}} for k in classes] if len(classes) > 1 else []
            nm = labels(oks, {k: r.get("by_name", "") for k, r in oks.items()}, pp) if oks else {}   # 承認した人(UID)の、表示用の氏名
            out.append({"outcome": o, "n_studies": sum(1 for f in fs if f["state"] == "確定"), "n_drafts": sum(1 for f in fs if f["state"] == "AI下書き"), "by_chemo_class": by_class, "sr8": rows.get(f"{cqid}#{o}"), "ai": get("SR8AI", f"{cqid}#{o}"), "mine": oks.get(me), "tmp": get("SR8TMP", f"{cqid}#{o}#{me}"), "meta": pooled, "approved_by": sorted(nm.values()),
                        "others": {nm[n]: r for n, r in oks.items() if n != me} if show else {}, "state": "一致" if rows.get(f"{cqid}#{o}") else ("不一致" if len(oks) >= 2 else ""),
                        "sums": {k: tot(k) for k in ("ctrl_den", "ctrl_num", "int_den", "int_num")}, "design_n": "、".join(f"{k} {v}件" for k, v in dc.items())})   # 記録の単純な合計
        return resp(200, {"cq": cqid, "outcomes": out, "sr8_keys": SR8_KEYS, "sr8_ja": SR8_JA})
    if method == "POST" and parts[3:4] == ["draft"]:
        # POST /sr8/<cq>/<outcome>/draft  AI下書きの作成(確定した SR-5 を根拠にする。非同期)
        if not (is_assignee(user, c) or set(user["groups"]) & ROLE_LEAD): raise Forbidden("SRチーム(担当の委員・SR委員長)に限ります")
        if not evidence_rows(cqid, parts[2])[0]: return resp(409, {"error": "根拠にする SR-5(確定した記録、または AI下書き)は 0件です"})
        request_sr8_draft(user, cqid, parts[2], force=True); return resp(202, {"status": "作成中"})
    if method == "PUT" and len(parts) > 2:
        # AI が下書きし、担当の委員が、相手の内容を見ずに、それぞれ承認する。2名の承認(判定と数値)が一致した内容が、SR-8 になる
        o = parts[2]
        if o not in (c.get("outcomes") or []): return resp(400, {"error": "この CQ に登録したアウトカムを指定してください"})
        if not (is_assignee(user, c) or set(user["groups"]) & ROLE_LEAD): raise Forbidden("SRチーム(担当の委員・SR委員長)に限ります")
        if not user["name"]: return resp(400, {"error": "氏名の登録の前です。統括委員長に連絡してください"})
        me = user["pid"]; rec = {"cq": cqid, "outcome": o, "by": me, "by_name": user["name"]}   # 承認した人のキーは、委員の記録の番号(氏名は表示用)
        for k in ("rob", "inconsistency", "imprecision", "indirectness", "publication_bias"):
            v = body.get(k); rec[k] = int(v) if str(v) in ("0", "-1", "-2") else None
        rec["upgrade"] = int(body["upgrade"]) if str(body.get("upgrade")) in ("0", "1", "2") else None
        rec["certainty"] = body.get("certainty") if body.get("certainty") in CERT else ""
        rec["strata"] = str(body.get("strata", "")); rec["effect_summary"] = str(body.get("effect_summary", "")); rec["note"] = str(body.get("note", ""))
        # SR-8(絶対効果指標の結果を記入する場合)の列。統合値・信頼区間・絶対効果は、ポータルが SR-5 の分母・分子から自動で計算して入力欄に入れ(meta.pool。統括委員長の決定 2026-12-10)、担当の委員が、直す、消す
        for k in ("design_n", "eff_type", "eff_val", "eff_ci", "abs_val", "abs_ci"): rec[k] = str(body.get(k, ""))[:200]
        for k in ("ctrl_den", "ctrl_num", "int_den", "int_num"):
            v = str(body.get(k, "")).strip()
            if v and not v.isdigit(): return resp(400, {"error": "分母・分子は、0 以上の整数で入力してください"})
            rec[k] = int(v) if v else None
        imp = str(body.get("importance", "")).strip()
        if imp and imp not in [str(i) for i in range(1, 10)]: return resp(400, {"error": "重要性は 1〜9 です"})
        rec["importance"] = int(imp) if imp else None
        if body.get("draft"):   # 一時保存: 承認の前の、自分の内容を残す(2名の承認の照合には、入らない。全ての数値を下書き保存できる: 統括委員長の決定 2026-12-10)
            if get("SR8OK", f"{cqid}#{o}#{me}"): return resp(409, {"error": "このアウトカムは、承認済みです。直すときは、値を直して「承認する」を押してください"})
            rec["at"] = now(); put("SR8TMP", f"{cqid}#{o}#{me}", rec); audit(user, "SR-8の一時保存", f"{cqid} / {o}", f"確実性 {rec['certainty'] or '—'}"); return resp(200, {**rec, "draft": True})
        rec["at"] = now(); put("SR8OK", f"{cqid}#{o}#{me}", rec)
        if get("SR8TMP", f"{cqid}#{o}#{me}"): table().delete_item(Key={"pk": "SR8TMP", "sk": f"{cqid}#{o}#{me}"})
        oks = {r["by"]: r for r in query("SR8OK", f"{cqid}#{o}#")}; same, who = agreed({n: {k: r.get(k) for k in SR8_AGREE} for n, r in oks.items()})
        nm = labels(who, {k: oks[k].get("by_name", "") for k in who}) if who else {}; who = sorted(who, key=lambda k: nm[k]); names = [nm[k] for k in who]
        if same: put("SR8", f"{cqid}#{o}", {**{k: v for k, v in oks[who[-1] if me not in who else me].items() if k not in ("pk", "sk", "updated_at", "by_name")}, "by": "・".join(names), "agreed_by": who, "agreed_names": names})
        elif get("SR8", f"{cqid}#{o}"): table().delete_item(Key={"pk": "SR8", "sk": f"{cqid}#{o}"})
        audit(user, "SR-8の承認", f"{cqid} / {o}", f"確実性 {rec['certainty'] or '—'}。" + ("2名の承認が一致(" + "・".join(names) + ")" if same else f"承認 {len(oks)}名"))
        if same: kick_prepare(cqid, user, f"SR-8 の承認が一致 {o}")   # 推奨文案の下書きを、2名の承認が一致した SR-8 から作り直す
        return resp(200, {**rec, "agreed_by": names})
    return resp(405, {"error": "方法が不正です"})


# ---------- EtD(2023年版の体裁) ----------
ETD_FIELD_JA = (("rec_draft", "推奨文案"), ("strength", "推奨の強さ"), ("certainty", "エビデンスの確実性"), ("scope_note", "適用範囲・変更点"), ("considerations", "考慮事項"), ("narrative", "解説"), ("status", "状態"))
ETD_FIELDS = tuple(k for k, _ in ETD_FIELD_JA)


def etd_get(cqid):
    """EtD の記録。2026-12-10 より前の状態「協議中」は、「提出済み」として返す。"""
    e = get("ETD" + "", cqid)
    if e and e.get("status") == "協議中": e["status"] = ETD_SUBMITTED
    return e


def etd_snapshot(e):
    """EtD の記録のうち、委員が書く欄の内容(保存した版として残す内容)"""
    cons = e.get("considerations") or {}
    return {"rec_draft": str(e.get("rec_draft") or ""), "strength": str(e.get("strength") or ""), "certainty": str(e.get("certainty") or ""), "scope_note": str(e.get("scope_note") or ""), "narrative": str(e.get("narrative") or ""),
            "considerations": {k: {"text": str((cons.get(k) or {}).get("text", "")), "evidence": [str(x) for x in (cons.get(k) or {}).get("evidence", [])]} for k, _ in ETD_CONSIDERATIONS}, "status": str(e.get("status") or "下書き")}


def etd(method, parts, body, user):
    if len(parts) < 2: return resp(400, {"error": "CQ が必要です"})
    cqid = parts[1]; c = get("CQ", cqid)
    if not c: return resp(404, {"error": "該当する記録は 0件です"})
    if method == "GET" and parts[2:3] == ["history"]:   # GET /etd/<cq>/history/<版>  保存した版の内容
        h = get("ETDH", f"{cqid}#{int(parts[3]):05d}") if len(parts) > 3 and str(parts[3]).isdigit() else None
        return resp(200, {k: h.get(k) for k in ("rev", "name", "at", "via", "changed") + ETD_FIELDS}) if h else resp(404, {"error": "この版の記録は 0件です。画面を読み込み直してください"})
    if method == "GET":
        e = etd_get(cqid) or {"cq": cqid, "rec_draft": "", "strength": "", "certainty": "", "scope_note": "", "considerations": {k: {"text": "", "evidence": []} for k, _ in ETD_CONSIDERATIONS}, "vote": {}, "status": "下書き"}
        sr = {r["outcome"]: r for r in query("SR8", f"{cqid}#")}
        hist = [{k: h.get(k) for k in ("rev", "name", "at", "via", "changed", "status")} for h in sorted(query("ETDH", f"{cqid}#"), key=lambda h: h["sk"], reverse=True)[:50]]   # 保存の記録(新しい順)
        return resp(200, {"etd": e, "gl2023": get("GL2023", cqid), "sr8": sr, "considerations": ETD_CONSIDERATIONS, "strength": STRENGTH, "cert": CERT, "history": hist})
    if method == "POST" and parts[2:3] == ["draft"]:
        if not is_assignee(user, c): require(user, ROLE_GROUP | ROLE_LEAD)
        if not any(etd_basis(cqid, c)[:2]) and not get("GL2023", cqid): return resp(409, {"error": "根拠にする記録(SR-8、SR-5、2023年版の記述)は 0件です"})
        e = etd_get(cqid) or {"cq": cqid, "considerations": {}, "vote": {}, "status": "下書き"}
        e["ai_draft"] = {"status": "作成中", "requested_by": user["name"], "at": now()}; put("ETD", cqid, e)
        ev = {"task": "draft_etd", "cq": cqid, "user": user}
        if FUNCTION: boto3.client("lambda").invoke(FunctionName=FUNCTION, InvocationType="Event", Payload=json.dumps(ev, ensure_ascii=False).encode())
        else: run_draft_etd(ev)
        audit(user, "EtD下書きを依頼", cqid); return resp(202, {"status": "作成中"})
    if method == "PUT":
        if not is_assignee(user, c): require(user, ROLE_GROUP | ROLE_LEAD)   # 項目の原稿を書く委員は、その項目の担当(企画書「2.執筆担当」。統括委員長の指摘 2026-12-07:「未定の担当は存在しないはず」)
        e = etd_get(cqid) or {"cq": cqid, "considerations": {}, "vote": {}}
        e.setdefault("status", "下書き")
        if e.get("status") == "確定": require(user, {"統括委員会"})   # 確定した記録を変えるのは、統括委員会
        if "rev" in body and str(body["rev"]) != str(int(e.get("rev", 0))):   # 画面(または取り込みのファイル)を開いた後に、ほかの委員が保存した: 記録を置き換えずに、保存された版を返す(項目の原稿は、担当の委員が共同で書く。統括委員長の指示 2026-12-10)
            return resp(409, {"error": f"{e.get('saved_name') or 'ほかの委員'} が、{str(e.get('saved_at', ''))[:16].replace('T', ' ')} に保存した版(第{int(e.get('rev', 0))}版)があります。その版を確かめてから、保存してください",
                              "conflict": {**{k: e.get(k) for k in ETD_FIELDS}, "rev": int(e.get("rev", 0)), "name": e.get("saved_name", ""), "at": e.get("saved_at", "")}})
        before = etd_snapshot(e)
        for k in ("rec_draft", "scope_note", "narrative"):
            if k in body: e[k] = str(body[k])
        if "strength" in body and not e.get("vote"): e["strength"] = body["strength"] if body["strength"] in STRENGTH else ""   # 投票の後は、推奨の強さは投票の結果で決まる
        if "certainty" in body: e["certainty"] = body["certainty"] if body["certainty"] in CERT else ""
        if "considerations" in body:
            e["considerations"] = {k: {"text": str((body["considerations"].get(k) or {}).get("text", "")), "evidence": [str(x) for x in (body["considerations"].get(k) or {}).get("evidence", [])][:30]} for k, _ in ETD_CONSIDERATIONS}
        if body.get("vote"): return resp(400, {"error": "投票は、「推奨の投票」の画面で行います(票数は、ポータルが集計します)"})
        st_new = ETD_SUBMITTED if body.get("status") == "協議中" else body.get("status")
        if st_new in ETD_STATES:
            if st_new == "確定": require(user, {"統括委員会"})
            if st_new == ETD_SUBMITTED and not str(e.get("rec_draft") or "").strip(): return resp(400, {"error": f"{'記載' if c.get('kind') == 'FRQ' else '推奨文案'}を記入してから、「提出」を押してください"})
            if not (st_new == "下書き" and e.get("status") in (ETD_SUBMITTED, "確定") and "統括委員会" not in set(user["groups"])): e["status"] = st_new   # 提出の後の保存は、提出済みのまま(提出の後も、修正できる)。提出の前に戻すのは、統括委員会
        after = etd_snapshot(e); changed = [ja for k, ja in ETD_FIELD_JA if before[k] != after[k]]
        if changed:   # 内容が変わった保存ごとに、版の番号を進め、その版の内容を残す(保存した委員と日時を、画面の「保存の記録」に出す)
            via = (user.get("via") or {}).get("name", "")
            e.update({"rev": int(e.get("rev", 0)) + 1, "saved_by": user["pid"], "saved_name": user["name"], "saved_at": now(), "saved_via": via})
            put("ETDH", f"{cqid}#{e['rev']:05d}", {**after, "cq": cqid, "rev": e["rev"], "by": user["pid"], "name": user["name"], "at": e["saved_at"], "via": via, "changed": changed})
        put("ETD", cqid, e)
        audit(user, "EtDの更新", cqid, f"状態 {e.get('status', '下書き')}" + (f"、第{e['rev']}版、変更: {'・'.join(changed)}" if changed else "") + (f"、投票 第{e['vote']['round']}回 合意率 {e['vote']['agreement']}%" if e.get("vote") else "")); return resp(200, e)
    return resp(405, {"error": "方法が不正です"})


def gl2023(method, parts, body, user):
    """2023年版の記述(build_etd.py の etd_2023.json)。統括委員会が取り込む。CQ ごとに、推奨文・強さ・確実性・解説・投票を置く"""
    if method == "GET":
        return resp(200, sorted(query("GL2023"), key=lambda g: g["sk"])) if len(parts) < 2 else resp(200, get("GL2023", parts[1]) or {})
    if method == "POST":
        require(user, ROLE_ADMIN)
        items = body if isinstance(body, list) else body.get("items")
        if not isinstance(items, list): return resp(400, {"error": "etd_2023.json の配列が必要です"})
        plan = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8"))
        dir2id = {d: it["id"] for it in plan["SR項目"] + plan["FRQ項目"] for d in it["dir"]}  # 2023年版の作業フォルダ名 → 企画書の項目ID
        merged = {}
        for n_, it in enumerate(items, 1):
            cqid = it.get("plan_id") or it.get("cq") or dir2id.get(it.get("dir", "")) or f"CQ{n_:02d}"
            m = merged.setdefault(cqid, {"cq": cqid, "title": it.get("title", ""), "dir": it.get("dir", ""), "rec": "", "strength": "", "certainty": "", "votes": None, "recs": [], "paragraphs": []})
            m["recs"].append({"rec": it.get("rec", ""), "strength": it.get("strength", ""), "certainty": it.get("certainty", ""), "votes": it.get("votes"), "stem": it.get("stem", ""),
                              "pmids": [str(x) for x in it.get("pmids") or []]})   # pmids: 2023年版の解説が引用した文献(解説文案の下書きで、引用できる文献に入れる)
            m["rec"] = "\n".join(r["rec"] for r in m["recs"]); m["strength"] = "・".join(r["strength"] for r in m["recs"]); m["certainty"] = "・".join(r["certainty"] for r in m["recs"]); m["votes"] = m["recs"][0]["votes"]
            base = len(m["paragraphs"])
            m["paragraphs"] += [{"id": f"GL2023-{cqid}-p{base + i + 1:03d}", "text": s} for i, s in enumerate(x for x in re.split(r"(?<=。)\s*", it.get("narrative") or "") if x.strip())]
        n = 0
        for cqid, m in merged.items():
            put("GL2023", cqid, m); n += 1
        stale = [g["sk"] for g in query("GL2023") if g["sk"] not in merged and g["sk"] not in set(dir2id.values())]  # 企画書の項目IDでない古い記録(以前の取り込み)を消す
        for sk in stale: table().delete_item(Key={"pk": "GL2023", "sk": sk})
        audit(user, "2023年版の記述の取り込み", "全CQ", f"{n}件" + (f"、古い記録 {len(stale)}件を削除" if stale else "")); return resp(200, {"imported": n, "removed": stale})
    return resp(405, {"error": "方法が不正です"})


def gl2023_soron(method, parts, body, user):
    """2023年版の総論の本文(段落ID付き)。統括委員会が取り込む(scripts/import_soron2023.py)。docx の置き場(署名付きURL)も返す"""
    if method == "GET":
        return resp(200, sorted(query("GL2023S"), key=lambda g: g["sk"]))
    if method == "POST":
        require(user, ROLE_ADMIN)
        items = body.get("items") or []
        urls = []
        for it in items:
            key = str(it.get("key", "")).strip()
            if not key or not isinstance(it.get("paragraphs"), list): urls.append(None); continue
            paras = [{"id": str(p.get("id")), "text": str(p.get("text", ""))[:4000], **({"kind": p["kind"]} if p.get("kind") in ("fig", "sign", "ref") else {}),   # kind: 表・図、署名、文献。head: この段落の前の見出し
                      **({"head": [str(h)[:200] for h in p["head"][:6]]} if isinstance(p.get("head"), list) and p["head"] else {})} for p in it["paragraphs"] if isinstance(p, dict) and p.get("id")]
            rec = {"key": key, "title": str(it.get("title", "")), "paragraphs": paras}
            if it.get("filename") and BUCKET:
                safe = re.sub(r"[^\w.\-一-龥ぁ-んァ-ン・、（）()．.]", "_", it["filename"])[:80]   # 題の中の「・」を残す(「_」に変えると、共有ドライブのファイルを、生成した版と照合できない。2026-12-10 の fetch.sh の出力で確認)
                rec["docx_key"] = f"soron2023/{key}/{safe}"
                urls.append(s3().generate_presigned_url("put_object", Params={"Bucket": BUCKET, "Key": rec["docx_key"]}, ExpiresIn=900))
            else:
                urls.append(None)
            put("GL2023S", key, rec)
        keys = {str(it.get("key", "")).strip() for it in items}
        stale = [g["sk"] for g in query("GL2023S") if g["sk"] not in keys] if len(keys) >= 10 else []   # 全体の取り込みのときだけ、一覧にない古い記録を消す
        for sk in stale: table().delete_item(Key={"pk": "GL2023S", "sk": sk})
        audit(user, "2023年版総論の取り込み", "総論", f"{len(items)}件" + (f"、古い記録 {len(stale)}件を削除({'・'.join(stale)})" if stale else "")); return resp(200, {"imported": len(items), "removed": stale, "upload_urls": urls})
    return resp(405, {"error": "方法が不正です"})


def request_sr8_draft(user, cqid, outcome, force=False):
    """SR-8 の AI下書きを、非同期で依頼する。SR-5 が確定するたびに作り直す(確定した SR-5 だけを根拠にする)。"""
    if not (FUNCTION or force): return
    put("SR8AI", f"{cqid}#{outcome}", {"cq": cqid, "outcome": outcome, "status": "作成中", "requested_by": user.get("name", ""), "at": now()})
    ev = {"task": "draft_sr8", "cq": cqid, "outcome": outcome, "user": {"name": user.get("name", ""), "email": user.get("email", ""), "groups": list(user.get("groups", []))}}
    if FUNCTION: boto3.client("lambda").invoke(FunctionName=FUNCTION, InvocationType="Event", Payload=json.dumps(ev, ensure_ascii=False).encode())
    else: run_draft_sr8(ev)


def evidence_rows(cqid, outcome=None):
    """SR-8 と推奨文案の根拠にする、個別研究の評価(SR-5)。文献・アウトカムごとに、確定した記録があれば確定、なければ AI下書き(state: 確定 / AI下書き)。
    委員の結果が除外の文献の AI下書きと、先に用意した後に、書類を用意する対象の外になった文献(AI の結果が除外に変わった文献など)の AI下書きは、入れない。戻り値: (評価の一覧, PMID → 論文の記録(研究特性は、2名の承認が一致した内容。なければ AI下書きの内容))
    (統括委員長の指示 2026-12-03:「SR5関係なく自動で最後まで提案を」。SR-5 の確定を待たずに、SR-8 と推奨文案を下書きする)"""
    cands, recs = screen_data(cqid); res = lambda cd, st_: stage_result(cd, recs.get(cd["pmid"], []), st_)["decision"]
    excluded = {cd["pmid"] for cd in cands if "除外" in (res(cd, "s1"), res(cd, "s2"))}
    papers = {p["pmid"]: p for p in query("PAPER", f"{cqid}#")}; fin = {}; ai = {}
    # 先に用意した文献(委員の登録の前)が、書類を用意する対象の外になったとき(AI の結果が除外・判定なしに変わり、委員の採用・保留の結果もない)は、その AI下書きを、根拠に入れない
    # (2026-12-21: AI が抄録を読んで除外とした文献の、以前に作った SR-5 の下書きが、SR-8 と推奨文案の下書きの根拠に残らないようにする)
    excluded |= {cd["pmid"] for cd in cands if (papers.get(cd["pmid"]) or {}).get("prepared") and not is_target(cd, recs.get(cd["pmid"], []))}
    for r in query("F45", f"{cqid}#"):
        base, reviewer = r["sk"].rsplit("#", 1); _, pm, o = base.split("#", 2)
        if outcome and o != outcome: continue
        if reviewer == "確定": fin[(pm, o)] = r
        elif reviewer == "AI" and r.get("status") == "下書き" and r.get("items"): ai[(pm, o)] = r
    rows = [{**(fin.get(k) or ai[k]), "state": "確定" if k in fin else "AI下書き"} for k in sorted(set(fin) | set(ai)) if k in fin or (k[0] in papers and k[0] not in excluded)]
    view = {}; bib = {cd["pmid"]: cd for cd in cands}
    for r in rows:
        p = dict(papers.get(r["pmid"]) or {"pmid": r["pmid"]}); a = ai.get((r["pmid"], r["outcome"])) or next((v for k, v in ai.items() if k[0] == r["pmid"]), None)
        for k in ("authors", "journal", "year"): p[k] = p.get(k) or (bib.get(r["pmid"]) or {}).get(k, "")   # 書誌(解説文案の「Oki ら」と、引用文献の表記に使う)
        p["title"] = p.get("title") or (bib.get(r["pmid"]) or {}).get("title", "")
        if not any((p.get("chars") or {}).values()):   # 2名の承認が一致した研究特性がないとき: 下書き(直した下書き、論文情報、SR-5 の下書きの study の順)
            ch, _ = info_chars(p, {"design": a.get("design") or "", **{k: ("" if v is None else str(v)) for k, v in (a.get("study") or {}).items()}} if a else None)
            if ch: p["chars"] = ch
        view[r["pmid"]] = p
    return rows, view


def ev_sig(rows):
    """根拠の記録の印(どの記録を根拠にしたか)。根拠が変わったときだけ、下書きを作り直すために使う。"""
    import hashlib
    return hashlib.sha1("|".join(f"{r.get('pmid', '')}:{r.get('outcome', '')}:{r.get('state', '')}:{r.get('updated_at', '')}" for r in rows).encode()).hexdigest()[:16]


SR8_REV = "s2"   # SR-8 の AI下書きの作り方の版(s2: 理由の文に、内部の ID と記録の状態を書かない)。変えると、作り直す
sr8_sig = lambda rows: ev_sig(rows) + "-" + SR8_REV


def make_sr8_draft(cqid, c, o, draft45, rows=None, view=None):
    """SR-8 の AI下書きの記録を作る(保存はしない)。根拠は、確定した SR-5。確定の前の文献は、SR-5 の AI下書き。"""
    if rows is None: rows, view = evidence_rows(cqid, o)
    rows = [r for r in rows if r["outcome"] == o]
    if not rows: raise ValueError("根拠にする SR-5(確定した記録、または AI下書き)は 0件です")
    out = draft45.draft_sr8(c, o, rows, list(view.values()), CERT)
    return {"cq": cqid, "outcome": o, "status": "下書き", **out, "model": draft45.model_id(), "at": now(), "based_on": sorted(r["pmid"] for r in rows),
            "finals": sum(1 for r in rows if r["state"] == "確定"), "drafts": sum(1 for r in rows if r["state"] == "AI下書き"), "sig": sr8_sig(rows)}


def refs_text(ad):
    """推奨文案の AI下書きの、引用文献の一覧(本文の番号 1)、2)… に対応する。PMID を付ける)。なければ、空。"""
    rs = ad.get("refs") or []
    return ("\n\n【引用文献】\n" + "\n".join(f"{r['n']}) {(r.get('cite') + ' ') if r.get('cite') else ''}PMID {r['pmid']}" for r in rs)) if rs else ""


def etd_basis(cqid, c):
    """推奨文案の下書きの根拠: SR-8(2名の承認が一致した内容。なければ AI下書き)、SR-5(evidence_rows)、2023年版の記述。戻り値: (SR-8 の一覧, SR-5 の一覧, 論文, 2023年版, 根拠の印)"""
    rows, view = evidence_rows(cqid); ok = {r["outcome"]: r for r in query("SR8", f"{cqid}#")}; sr8 = []
    for o in c.get("outcomes") or []:
        a = get("SR8AI", f"{cqid}#{o}") or {}
        if ok.get(o): sr8.append({**ok[o], "state": "確定"})
        elif a.get("status") == "下書き": sr8.append({**a, "state": "AI下書き"})
    gl = get("GL2023", cqid)
    notes = [cd["pmid"] for cd, _ in commentary_marks(cqid)]   # 解説に記載する研究が変わったときも、下書きを作り直す
    return sr8, rows, view, gl, ev_sig(sr8 + rows) + (f"-g{len((gl or {}).get('paragraphs') or [])}" if gl else "") + (f"-n{len(notes)}.{sum(int(x) for x in notes) % 9973}" if notes else "") + "-" + __import__("draft45").ETD_REV


def commentary_marks(cqid):
    """解説に記載する研究の、PMID と除外理由(推奨の根拠に数えない。統括委員長の決定 2026-12-17): スクリーニングの結果(二次。なければ一次)が除外で、除外理由が「(解説に記載)」の付いた理由の文献。"""
    cands, recs = screen_data(cqid); out = []
    for cd in cands:
        rs = recs.get(cd["pmid"], []); r = next((x for x in (stage_result(cd, rs, "s2"), stage_result(cd, rs, "s1")) if x.get("decision")), {})
        if r.get("decision") == "除外" and r.get("reason") in COMMENTARY_REASONS: out.append((cd, r["reason"]))
    return out


def commentary_studies(cqid):
    """解説に記載する研究(commentary_marks)に、書誌と抄録を付ける。戻り値: [{pmid, title, authors, journal, year, reason, abstract}]。解説文案の AI下書きに渡す。"""
    return [{**{k: str(cd.get(k) or "") for k in ("pmid", "title", "authors", "journal", "year")}, "reason": why, "abstract": str((get("ABS", f"{cqid}#{cd['pmid']}") or {}).get("abstract") or "")}
            for cd, why in commentary_marks(cqid)]


def make_etd_draft(cqid, c, draft45, basis=None):
    """EtD(推奨文案、考慮事項、解説文案)の AI下書きを作る(保存はしない)。SR-8・SR-5 が委員の確定の前でも、AI下書きを根拠にして作る。"""
    sr8, rows, view, gl, sig = basis or etd_basis(cqid, c)
    if not (sr8 or rows or gl): raise ValueError("根拠にする記録(SR-8、SR-5、2023年版の記述)は 0件です")
    refs23 = [x for r in (gl or {}).get("recs") or [] for x in r.get("pmids") or []]; bib = {}
    if refs23:   # 2023年版が引用した文献の書誌(引用文献の表記と、「Oki ら」の照合に使う)。PubMed から取れないときは、PMID だけで進める
        try: bib = {k: {x: v.get(x, "") for x in ("authors", "journal", "year", "title")} for k, v in pubmed_meta([x for x in refs23 if x not in view]).items()}
        except Exception as ex: print("make_etd_draft: pubmed_meta", type(ex).__name__, str(ex)[:200])
    out = draft45.draft_etd({**c, "pico": pico_of(c)}, sr8, rows, list(view.values()), gl, biblio=bib, commentary=commentary_studies(cqid))
    return {**out, "status": "下書き", "model": draft45.model_id(), "at": now(), "sig": sig,
            "based_on": {"sr8": len(sr8), "sr8_drafts": sum(1 for r in sr8 if r["state"] == "AI下書き"), "f45_final": sum(1 for r in rows if r["state"] == "確定"), "f45_drafts": sum(1 for r in rows if r["state"] == "AI下書き"), "gl2023": bool(gl)}}


def run_draft_sr8(ev):
    cqid, o, user = ev["cq"], ev["outcome"], ev.get("user") or {"name": "system", "email": ""}
    try:
        rec = make_sr8_draft(cqid, get("CQ", cqid), o, ai_module()); put("SR8AI", f"{cqid}#{o}", rec)
        audit(user, "SR-8下書きを作成", f"{cqid} / {o}", f"確定した SR-5 {rec['finals']}件、SR-5 の AI下書き {rec['drafts']}件を根拠に"); return {"ok": True}
    except Exception as ex:
        put("SR8AI", f"{cqid}#{o}", {"cq": cqid, "outcome": o, "status": "失敗", "error": str(ex)[:500], "at": now()}); return {"ok": False}


def run_draft_etd(ev):
    cqid, user = ev["cq"], ev.get("user") or {"name": "system", "email": ""}
    e = etd_get(cqid) or {"cq": cqid, "considerations": {}, "vote": {}, "status": "下書き"}
    try:
        e["ai_draft"] = make_etd_draft(cqid, get("CQ", cqid), ai_module()); b = e["ai_draft"]["based_on"]
        put("ETD", cqid, e); audit(user, "EtD下書きを作成", cqid, f"SR-8 {b['sr8']}件(うち AI下書き {b['sr8_drafts']}件)、SR-5 確定 {b['f45_final']}件・AI下書き {b['f45_drafts']}件を根拠に"); return {"ok": True}
    except Exception as ex:
        e["ai_draft"] = {"status": "失敗", "error": str(ex)[:500], "at": now()}; put("ETD", cqid, e)
        audit(user, "EtD下書きに失敗", cqid, str(ex)[:300]); return {"ok": False}


def screening_book(cqid, c):
    """文献選択の別添(xlsx のバイト列)と、枠ごとの件数"""
    import export_minds
    d = screening_lists(cqid); return export_minds.build_screening(c, d, now()), {k: len(v) for k, v in d["lists"].items()}


def minds_book(cqid, c):
    """Minds書類(xlsx のバイト列)"""
    import export_minds
    c = {**c, "pico": pico_of(c)}
    papers = query("PAPER", f"{cqid}#"); f45s = query("F45", f"{cqid}#"); finals = [r for r in f45s if r["sk"].endswith("#確定")]
    drafts = [r for r in f45s if r["sk"].endswith("#AI") and r.get("status") == "下書き"]   # 確定の前の文献は、AI下書きを載せる(先に用意した書類。状態の列で区別する)
    aud = [{**a, "group": audit_group(a)} for a in sorted(query("AUDIT"), key=lambda a: a["sk"]) if str(a.get("target", "")).startswith(c["title"])]   # 区分を付ける。シートには、委員の作業と決定の行と、そのほかの記録の件数を出す
    cands, recs = screen_data(cqid); rows = []
    for cd in cands:
        rs = recs.get(cd["pmid"], []); fin = cd.get("final") or {}
        who = lambda st: who_decisions(rs, st, fin)
        rows.append({"pmid": cd["pmid"], "title": cd.get("title", ""), "citation": ". ".join(x for x in (cd.get("authors"), cd.get("journal"), cd.get("year")) if x), "source": cd.get("source", ""), "added_why": cd.get("added_why", ""),
                     "s1": {"decision": "一次を経ない"} if cd.get("direct") else stage_result(cd, rs, "s1"), "s2": stage_result(cd, rs, "s2"), "s1_reviewers": who("s1"), "s2_reviewers": who("s2"),
                     "why": " / ".join(f"{STAGE_JA[st]}: {fin[st].get('why', '')}({fin[st].get('by', '')})。第三者の意見({fin[st].get('opinion_by', '')}): {fin[st].get('opinion', '')}" for st in ("s1", "s2") if fin.get(st))})
    scr = {"searches": sorted(query("SEARCH", f"{cqid}#"), key=lambda r: r.get("date", "")), "flow": flow(cqid, cands, recs), "rows": rows}
    sr8_ok = query("SR8", f"{cqid}#"); have = {r.get("outcome") for r in sr8_ok}
    sr8_ai = [r for r in query("SR8AI", f"{cqid}#") if r.get("status") == "下書き" and r.get("outcome") not in have]   # 2名の承認の前のアウトカムは、SR-8 の AI下書きを載せる
    shown = {**c, "assignees": full_names(c.get("assignees") or []), "category": shown_category(c.get("category", ""))}   # 担当と監修は、名簿の氏名で出す(表示用)
    return export_minds.build(shown, papers, finals, sr8_ok, etd_get(cqid), get("GL2023", cqid), aud, screening=scr, drafts=drafts, sr8_drafts=sr8_ai)


# Minds 様式ごとの出力(共有ドライブの 新規ガイドライン作成/Chap4_SR/SR_n、Chap6_推奨 に、CQ ごとのファイルとして置く)
# 書式は、Minds の公式テンプレート(minds_forms/ の白紙)。記入は minds_forms.py(統括委員長の指示 2026-12-02: 書類を、テンプレートに沿って先に用意し、委員が確認・修正する)
ISSUES = {"予防": "CIPNの予防(薬物療法および非薬物療法)", "治療": "CIPNの治療(薬物療法および非薬物療法)"}   # 重要臨床課題(Scope SC-3 の (8))


def form_data(cqid, c):
    """公式テンプレートに記入する内容(minds_forms.build の入力)。ポータルの記録だけから作る。委員の確定・承認の前の欄は、AI下書き(state で区別する)。
    記録がない欄は、空にする。統合値と絶対効果は、委員が記入した値だけ(ポータルは計算しない)。"""
    import minds_forms as M
    cands, recs = screen_data(cqid); L = classify(cands, recs); evid, view = evidence_rows(cqid); papers = {p["pmid"]: p for p in query("PAPER", f"{cqid}#")}
    searches = sorted(query("SEARCH", f"{cqid}#"), key=lambda r: (r.get("date", ""), r.get("id", "")))
    for cd in cands:   # 研究コード(筆頭著者 発行年)のため、論文の記録に書誌がないときは、スクリーニングの文献の書誌を使う
        if cd["pmid"] in view: view[cd["pmid"]] = {**view[cd["pmid"]], **{k: cd[k] for k in ("authors", "authors_all", "title", "journal", "year") if cd.get(k) and not view[cd["pmid"]].get(k)}}
    text = f"{c.get('category', '')}{c['title']}"; ctx = "予防" if "予防" in text else ("治療" if "治療" in text else "")
    cq = {"id": cqid, "title": c["title"], "kind": c.get("kind", ""), "pico": pico_of(c), "outcomes": c.get("outcomes") or [], "context": ctx, "issue": ISSUES.get(ctx, "")}
    # SR-2: 左の列は一次スクリーニングを経た文献、右の列は一次を経ずに加えた文献
    via = [r for r in L["s2_target"] if not r[0].get("direct")]; direct = [r for r in L["s2_target"] if r[0].get("direct")]; done = lambda rows: sum(1 for r in rows if r[2]["decision"] in ("採用", "除外"))
    def reasons(rows):
        out = {}
        for _, _, r2 in rows:
            if r2["decision"] == "除外": out[r2.get("reason") or "理由の記録なし"] = out.get(r2.get("reason") or "理由の記録なし", 0) + 1
        return out
    src = {}
    for cd, _, _ in L["other"]: src[cd.get("source") or "出典の記録なし"] = src.get(cd.get("source") or "出典の記録なし", 0) + 1
    f = {**flow(cqid, cands, recs), "s2_from_s1": len(via), "s2_done_s1": done(via), "s2_done_direct": done(direct), "reasons_s1": reasons(via), "reasons_direct": reasons(direct), "other_sources": src}
    # SR-3・SR-4: 二次スクリーニングの対象の文献と、AI 採用候補(委員の判定前)の文献
    s2 = {cd["pmid"] for cd, _, _ in L["s2_target"]}; outs_of = {}
    for r in evid: outs_of.setdefault(r["pmid"], []).append(r["outcome"])
    ai_open = [(cd, r1, r2) for cd, r1, r2 in L["all"] if cd["pmid"] not in s2 and (cd.get("ai_s1") or {}).get("decision") == "採用候補" and r1["decision"] != "除外"]   # AI 採用候補で、委員の一次の結果の記録がない文献
    def row3(cd, r1, r2, ai):
        p = view.get(cd["pmid"]) or papers.get(cd["pmid"]) or {}; ch = p.get("chars") or {}; agreed = bool((papers.get(cd["pmid"]) or {}).get("chars_agreed_by"))
        com = ["AI 採用候補(委員の判定前)"] if ai else [f"二次: {r2['decision']}({r2.get('by', '')})" if r2["decision"] else f"二次の結果の記録なし(判定 {r2['n']}名)"]
        if cd.get("direct"): com.append(f"一次を経ずに追加({cd.get('source', '')})")
        if any(ch.values()) and not agreed: com.append("研究特性は、" + ("AI下書き" if not any(((papers.get(cd["pmid"]) or {}).get("chars") or {}).values()) else "委員の入力") + "(2名の承認前)")
        n = ch.get("n_total"); o = "、".join(dict.fromkeys(outs_of.get(cd["pmid"], [])))
        return {"cite": M.cite(cd), "design": ch.get("design", ""), "P": "、".join(str(x) for x in (ch.get("cancer"), ch.get("chemo_drugs") or ch.get("chemo_class"), f"{n}名" if n not in (None, "") else "") if x),
                "I": ch.get("intervention_detail", ""), "C": ch.get("comparator_detail", ""), "O": o + (f"({ch['followup']})" if o and ch.get("followup") else ""),
                "exclude": f"除外: {r2.get('reason') or '理由の記録なし'}" if r2["decision"] == "除外" else "", "comment": "。".join(com)}
    sr3 = [row3(*r, False) for r in L["s2_target"]] + [row3(*r, True) for r in ai_open]
    ref = lambda cd, mark="": {"label": M.code(cd) + mark, "cite": M.cite(cd)}
    ai_wait = [r for r in L["all"] if (r[0].get("ai_s1") or {}).get("decision") == "採用候補" and r[1]["decision"] != "除外" and r[2]["decision"] not in ("採用", "除外")]   # AI 採用候補で、委員の採否の結果がまだない文献
    sr4 = {"adopted": [ref(cd) for cd, _, _ in L["s2_include"]] + [ref(cd, "\nAI 採用候補(委員の判定前)") for cd, _, _ in ai_wait], "rejected": [ref(cd) for cd, _, _ in L["s2_exclude"]], "others": []}
    # SR-8: 2名の承認が一致した内容。なければ AI下書き。どちらもなければ、SR-5 の記録の件数と人数だけ
    ok = {r["outcome"]: r for r in query("SR8", f"{cqid}#")}; sr8 = []
    for o in cq["outcomes"]:
        fs = [r for r in evid if r["outcome"] == o]; a = get("SR8AI", f"{cqid}#{o}") or {}
        r = {**ok[o], "state": "確定"} if ok.get(o) else ({**a, "state": "AI下書き"} if a.get("status") == "下書き" else {"outcome": o, "state": ""})
        if not fs and not r["state"]: continue
        dc = {}
        for x in fs: k = ((view.get(x["pmid"]) or {}).get("chars") or {}).get("design") or "デザインの記録なし"; dc[k] = dc.get(k, 0) + 1
        r["k"] = len(fs); r["design_n"] = r.get("design_n") or "、".join(f"{k}／{n}" for k, n in dc.items())
        if all(r.get(k) in (None, "") for k in ("ctrl_den", "ctrl_num", "int_den", "int_num")) and fs:   # 人数の記入がないときは、SR-5 の記録の合計(画面の「記録の合計」と同じ。単純な合計)
            def tot(k):
                vals = [(x.get("counts") or {}).get(k) for x in fs]
                try: return sum(int(float(v)) for v in vals) if all(v not in (None, "") for v in vals) else None
                except (TypeError, ValueError): return None
            sums = {k: tot(k) for k in ("ctrl_den", "ctrl_num", "int_den", "int_num")}
            if all(v is not None for v in sums.values()): r.update(sums); r["sums_note"] = "SR-5 の記録の単純な合計"
        sr8.append(r)
    # 推奨(RC-1、RC-4)、FRQ(SR-15): 委員会の記入。なければ AI下書き
    e = etd_get(cqid) or {}; ad = e.get("ai_draft") or {}; ad = ad if ad.get("status") == "下書き" else {}; b = ad.get("based_on") or {}; cons = {}
    for k, _ in ETD_CONSIDERATIONS:
        t = ((e.get("considerations") or {}).get(k) or {}).get("text") or ""; a = ((ad.get("considerations") or {}).get(k) or {}).get("text") or ""
        cons[k] = t or (f"{a}\n(AI下書き。委員会の確認前)" if a else "")
    rec = e.get("rec_draft") or ""
    etd = {"rec": rec or ad.get("rec_draft", ""), "rec_state": f"委員会の案。状態: {e.get('status') or '下書き'}" if rec else ("AI下書き。委員会の確認前" if ad.get("rec_draft") else ""), "cons": cons,
           "narrative": e.get("narrative") or (ad.get("narrative", "") + refs_text(ad) + "\n(AI下書き。委員会の確認前)" if ad.get("narrative") else ""),
           "decided": "、".join(f"{ja}: {e[k]}" for k, ja in (("strength", "推奨の強さ"), ("certainty", "エビデンスの確実性")) if e.get(k)) + ("(委員会の記録)" if e.get("strength") or e.get("certainty") else "")}
    # SR-11: 記録の件数と、SR-8 の内容
    rep = [f"{cqid} {c['title']}"]
    if searches: rep.append("検索: " + "、".join(f"{s_.get('database', '')} {s_.get('hits', '')}件({s_.get('date', '')})" for s_ in searches) + "。")
    if f["cands"]: rep.append(f"文献選択(2名の判定の一致、または協議の結論): 一次スクリーニングの対象 {f['s1_target']}件、二次スクリーニングの対象 {f['s2_target']}件、採用 {f['s2_include']}件。" + (f"AI 採用候補で、委員の採否の結果の記録の前の文献 {len(ai_wait)}件。" if ai_wait else ""))
    for r in sr8:
        st = {"確定": "2名の承認が一致", "AI下書き": "AI下書き。委員の承認前"}.get(r["state"], "SR-8 の記録なし"); fs = [x for x in evid if x["outcome"] == r["outcome"]]
        rep.append(f"アウトカム {r['outcome']}: 研究 {len(fs)}件(SR-5 確定 {sum(1 for x in fs if x['state'] == '確定')}件、AI下書き {sum(1 for x in fs if x['state'] == 'AI下書き')}件)。" + (f"エビデンスの強さ {r['certainty']}。" if r.get("certainty") else "") + f"({st})"
                   + "".join(f"\n{ja}: {r[k]}" for k, ja in (("effect_summary", "効果の要約"), ("strata", "化学療法の分類ごとの結論")) if r.get(k)))
    # RC-5: 推奨文案と投票の記録
    proc = []
    if ad: proc.append(f"推奨文案の AI下書き: {str(ad.get('at', ''))[:10]} 作成。根拠: SR-8 {b.get('sr8', 0)}件(うち AI下書き {b.get('sr8_drafts', 0)}件)、SR-5 確定 {b.get('f45_final', 0)}件・AI下書き {b.get('f45_drafts', 0)}件" + ("、2023年版の記述" if b.get("gl2023") else "") + "。")
    proc.append(f"委員会の推奨文案: 記録あり(状態 {e.get('status') or '下書き'})。" if rec else "委員会の推奨文案: 記録なし。"); v = e.get("vote") or {}
    proc.append(f"投票: 第{v.get('round', '')}回 {v.get('date', '')} 分布 {v.get('counts', '')} 棄権 {v.get('abstain', 0)} 分母 {v.get('denominator', '')}(棄権を除く) 合意率 {v.get('agreement', '')}% 投票除外 COI{v.get('coi_excluded', '')} SR{v.get('sr_excluded', '')}。" if v else "投票の記録: なし。")
    plan = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8"))
    return {"title": plan["タイトル"], "cq": cq, "searches": searches, "flow": f, "sr3": sr3, "sr4": sr4, "item_keys": ITEM_KEYS, "evid": evid, "papers": view, "sr8": sr8, "etd": etd, "report": "\n".join(rep), "process": "\n".join(proc)}


def form_books(cqid, c):
    """様式ごとのブック: [{form, folder, name, old_names, sheets, data}]"""
    import minds_forms
    safe = lambda t: re.sub(r'[\\/:*?"<>|\n\r]', "_", t)[:60]; nm = safe(c["title"]); olds = [safe(o) for o in c.get("old_titles") or []]   # olds: 名称が変わった項目の、以前のファイル名
    was = {"chap6_RC_1": "chap6_EtD"}   # 以前の出力(EtD・推奨)のファイルは、RC-1 に置き換える(共有ドライブに、以前の名前のファイルを残さない)
    return [{**fb, "name": f"{fb['prefix']}_{nm}.xlsx", "old_names": [f"{fb['prefix']}_{o}.xlsx" for o in olds] + ([f"{was[fb['prefix']]}_{x}.xlsx" for x in [nm] + olds] if fb["prefix"] in was else [])} for fb in minds_forms.build(form_data(cqid, c))]


def export(method, parts, body, user):
    """GET /export/<cq> : ポータルの記録から Minds 書類(xlsx)を作り、S3 に置いて署名付きURLを返す"""
    if method != "GET" or len(parts) < 2: return resp(405, {"error": "方法が不正です"})
    log = (lambda *a, **k: None) if (body.get("_query") or {}).get("sync") == "1" else audit
    if parts[1] == "guideline":
        # GET /export/guideline : ガイドラインの草案(Word)。作成方法、CQ ごとの推奨・解説・文献、FRQ、総論の一覧を、ポータルの記録から組み立てる
        import guideline, viewer
        plan = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8")); items = plan_items(plan); data = {it["id"]: cq_data(it["id"]) for it in items}
        soron_ = sorted(query("SORON"), key=lambda s_: s_["sk"]); units = {}
        read = lambda k: viewer.docx_view(s3().get_object(Bucket=BUCKET, Key=k)["Body"].read())
        for s_ in soron_:   # 総論: 提出された原稿(Word)の本文。なければ、2023年版の本文
            try:
                if str(s_.get("file", "")).lower().endswith(".docx"): units[f"soron/{s_['key']}"] = guideline.from_view(read(f"soron/{s_['key']}/{s_['file']}"), body_only=True)
                else: units[f"soron/{s_['key']}"] = [("p", p_["text"]) for p_ in (get("GL2023S", s_["key"]) or {}).get("paragraphs") or []]
            except Exception: units[f"soron/{s_['key']}"] = [("p", "原稿の読み取りに失敗: " + str(s_.get("file", "")))]
        for it in items:    # CQ・FRQ: 共有ドライブで編集された Update 版の本文。なければ、ポータルの記録
            u = get("UPD", f"cq/{it['id']}") or {}
            if u.get("key"):
                try: units[f"cq/{it['id']}"] = [b_ for b_ in guideline.from_view(read(u["key"])) if b_ not in [("label", f"{guideline.cat(it)}: {n_}") for n_ in [it["名称"]] + (it.get("旧名称") or [])] and b_ != ("p", plan["タイトル"])]
                except Exception: pass
        doc = guideline.build(plan["タイトル"], items, data, soron_, units)
        key = "exports/guideline/ガイドライン草案.docx"; url = ""
        if BUCKET:
            s3().put_object(Bucket=BUCKET, Key=key, Body=doc, ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
            url = s3().generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": key, "ResponseContentDisposition": "attachment; filename*=UTF-8''guideline_draft.docx"}, ExpiresIn=900)
        log(user, "ガイドライン草案の出力", "全 CQ・FRQ", key); return resp(200, {"url": url, "key": key, "bytes": len(doc)})
    cqid = parts[1]; c = get("CQ", cqid)
    if not c: return resp(404, {"error": "該当する記録は 0件です"})   # 共有ドライブへの転送(sync_drive.py)の出力は、作成経過に記録しない(Minds書類の作成経過のシートが、出力のたびに変わらないように。転送は /sync/log に記録する)
    if parts[2:3] == ["screening"]:
        # GET /export/<cq>/screening : 文献選択の別添(検索の記録、流れ図の件数、枠ごとの文献の一覧: PMID・タイトル・著者)
        data, counts = screening_book(cqid, c)
        key = f"exports/{cqid}/文献選択の別添_{cqid}_{now()[:19].replace(':', '')}.xlsx"; url = ""
        if BUCKET:
            s3().put_object(Bucket=BUCKET, Key=key, Body=data, ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            url = s3().generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": key, "ResponseContentDisposition": f"attachment; filename*=UTF-8''Screening_{cqid}.xlsx"}, ExpiresIn=900)
        log(user, "文献選択の別添の出力", cqid, key); return resp(200, {"url": url, "key": key, "bytes": len(data), "counts": counts})
    if parts[2:3] == ["forms"]:
        # GET /export/<cq>/forms : Minds 様式ごと(SR-1・2・3・4・5・8・9・11・12、CQ は RC-1・4・5、FRQ は SR-15)のブック。書式は公式テンプレート。共有ドライブの様式番号のフォルダへ置くため
        out = []
        for fb in form_books(cqid, c):
            key = f"exports/{cqid}/forms/{fb['name']}"; url = ""
            if BUCKET:
                s3().put_object(Bucket=BUCKET, Key=key, Body=fb["data"], ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                url = s3().generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": key}, ExpiresIn=900)
            out.append({"form": fb["form"], "folder": fb["folder"], "name": fb["name"], "old_names": fb["old_names"], "sheets": fb["sheets"], "bytes": len(fb["data"]), "url": url})
        log(user, "Minds様式ごとの出力", cqid, ", ".join(x["form"] for x in out)); return resp(200, {"forms": out})
    data = minds_book(cqid, c)
    key = f"exports/{cqid}/Minds書類_{cqid}_{now()[:19].replace(':', '')}.xlsx"
    if BUCKET:
        s3().put_object(Bucket=BUCKET, Key=key, Body=data, ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        url = s3().generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": key, "ResponseContentDisposition": f"attachment; filename*=UTF-8''Minds_{cqid}.xlsx"}, ExpiresIn=900)
    else:
        url = ""
    log(user, "Minds書類の出力", cqid, key); return resp(200, {"url": url, "key": key, "sheets": ["CQ", "検索の記録", "文献選択の流れ図", "スクリーニング", "研究特性", "SR-5", "SR-8", "SoF表", "EtD・推奨", "作成経過"], "bytes": len(data)})


# ---------- 総説(総論A〜N)。SRの流れとは独立した流れ ----------
SORON_FLOW = SORON_STATES


def soron(method, parts, body, user):
    # GET  /soron                           一覧(状態、期限、最新原稿、査読)
    # PUT  /soron/<key>                     執筆者: 状態・期限・備考。統括委員会: 査読コメント、確定
    # POST /soron/<key>/upload-url          原稿(docx/pdf)の置き場。版を重ねる(S3 の版管理)
    # GET  /soron/<key>/files               原稿の版一覧
    # GET  /soron/<key>/download-url?v=     原稿の取得
    if method == "GET" and len(parts) == 1:
        return resp(200, sorted((soron_norm(s) for s in query("SORON")), key=lambda s: s["key"]))
    if len(parts) < 2: return resp(400, {"error": "項目が必要です"})
    s = soron_norm(get("SORON", parts[1]))
    if not s: return resp(404, {"error": "該当する記録は 0件です"})
    sub = parts[2] if len(parts) > 2 else ""
    own = is_author(user, s)
    admin = bool(set(user["groups"]) & ROLE_ADMIN)
    if not (own or admin): raise Forbidden("この総論の執筆者、統括委員会に限ります")
    if method == "GET" and sub == "gl2023":
        g = get("GL2023S", s["key"])
        if not g: return resp(200, {})
        if g.get("docx_key") and BUCKET:
            g["docx_url"] = s3().generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": g["docx_key"]}, ExpiresIn=900)
        return resp(200, g)
    if method == "GET" and sub == "files":
        if not BUCKET: return resp(200, [])
        vs = s3().list_object_versions(Bucket=BUCKET, Prefix=f"soron/{s['key']}/").get("Versions", [])
        return resp(200, sorted([{"key": v["Key"].split("/")[-1], "version": v["VersionId"], "at": v["LastModified"].isoformat(), "size": v["Size"], "latest": v["IsLatest"]} for v in vs], key=lambda x: x["at"], reverse=True))
    if method == "GET" and sub == "download-url":
        # ?v=<版ID> で、過去の版を取得する(省略すると最新)。ファイル名は ?name= で指定できる(版の一覧 /files の key)
        qs = body.get("_query") or {}; name = qs.get("name") or s.get("file") or ""
        if not name: return resp(404, {"error": "原稿の登録は 0件です"})
        prm = {"Bucket": BUCKET, "Key": f"soron/{s['key']}/{re.sub(r'[/]', '_', name)}"}
        if qs.get("v"): prm["VersionId"] = qs["v"]
        url = s3().generate_presigned_url("get_object", Params=prm, ExpiresIn=900)
        audit(user, "総論の原稿の取得", f"総論{s['label']}", name + (f"(版 {qs['v'][:8]})" if qs.get("v") else "")); return resp(200, {"url": url})
    if method == "POST" and sub == "upload-url":
        name = re.sub(r"[^\w.\-一-龥ぁ-んァ-ン・、（）()]", "_", body.get("filename") or "原稿.docx")[:80]
        key = f"soron/{s['key']}/{name}"
        url = s3().generate_presigned_url("put_object", Params={"Bucket": BUCKET, "Key": key, "ContentType": body.get("content_type") or "application/octet-stream"}, ExpiresIn=900)
        if s.get("status") == "完了" and not admin: return resp(409, {"error": "この総論は、完了しています。修正版の提出は、統括委員長に連絡してください"})
        s["file"] = name; s["file_at"] = now(); s["file_by"] = user["name"] or user["email"]
        if s.get("status") != "完了": s["status"] = "提出済み"; s["submitted_at"] = s["file_at"]; s["submitted_by"] = s["file_by"]   # 「提出」で、提出済みになる。提出の後も、修正版を提出できる
        put("SORON", s["key"], s); audit(user, "総論の原稿の提出", f"総論{s['label']}", f"{name}。状態 {s['status']}"); return resp(200, {"url": url, "key": key, "status": s["status"]})
    if method == "PUT" and not sub:
        ch = []
        if body.get("submit"):   # 共有ドライブで編集した版(fetch.sh がポータルに反映した最新の原稿)を、そのまま提出する
            if not s.get("file"): return resp(400, {"error": "原稿のファイルを選んで、「提出」を押してください"})
            if s.get("status") == "完了" and not admin: return resp(409, {"error": "この総論は、完了しています。修正版の提出は、統括委員長に連絡してください"})
            if s.get("status") != "完了": ch.append(f"提出: {s['file']}(状態: {s.get('status')}→提出済み)"); s["status"] = "提出済み"; s["submitted_at"] = now(); s["submitted_by"] = user["name"] or user["email"]
        if "status" in body and body["status"] in SORON_FLOW and body["status"] != s.get("status"):
            require(user, {"統括委員会"})   # 状態を選んで変えるのは、統括委員会(執筆者は、「提出」で提出済みにする)
            ch.append(f"状態: {s.get('status')}→{body['status']}"); s["status"] = body["status"]
        for k, ja in (("due", "期限"), ("note", "備考")):
            if k in body: s[k] = str(body[k]); ch.append(ja)
        if "review" in body:
            require(user, ROLE_ADMIN); s["review"] = str(body["review"]); s["review_by"] = user["name"]; s["review_at"] = now(); ch.append("査読コメント")
        put("SORON", s["key"], s); audit(user, "総論の更新", f"総論{s['label']}", "、".join(ch)); return resp(200, s)
    return resp(405, {"error": "方法が不正です"})

# ---------- Update 版(ガイドラインの本文の作業用の Word。共有ドライブで委員が編集し、fetch.sh がポータルに反映する) ----------
fname = lambda t: re.sub(r"[^\w一-龥ぁ-んァ-ン・()、]", "_", str(t))   # ファイル名に使える文字にする


def cq_data(i):
    return {"etd": etd_get(i), "gl2023": get("GL2023", i), "papers": sorted(member_papers(query("PAPER", f"{i}#")), key=lambda p: p["pmid"]), "cands": {x["pmid"]: x for x in query("CAND", f"{i}#")},
            "searches": sorted(query("SEARCH", f"{i}#"), key=lambda r: (r.get("date", ""), r["sk"])), "flow": flow_cached(i)}


def update_units(user, only=None):
    """Update 版の一覧。総論: 提出された原稿(なければ、依頼書 = 2023年版の全文)。CQ・FRQ: 共有ドライブで編集された版(なければ、ポータルの記録と 2023年版の記述から作る)。"""
    import guideline
    g = set(user["groups"]); admin = bool(g & ROLE_ADMIN); plan = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8")); out = []
    link = {x["sk"]: x.get("url", "") for x in query("DOCLINK")}; url = lambda key: s3().generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": key}, ExpiresIn=900) if BUCKET else ""
    for s_ in (sorted(query("SORON"), key=lambda x: x["key"]) if (admin or "総説執筆者" in g) else []):
        own = is_author(user, s_)
        unit = f"soron/{s_['key']}"
        if not (admin or own) or (only and unit != only): continue
        g23 = get("GL2023S", s_["key"]) or {}; name = "総論" + s_["label"] + "_" + fname(s_["title"]) + "_Update版.docx"
        key = f"soron/{s_['key']}/{s_['file']}" if str(s_.get("file", "")).lower().endswith(".docx") else g23.get("docx_key")
        out.append({"unit": unit, "kind": "総論", "name": name, "title": f"総論{s_['label']} {s_['title']}", "key": key or "", "url": url(key) if key else "", "source": "原稿" if s_.get("file") else ("依頼書(2023年版の全文)" if key else ""),
                    "by": s_.get("file_by", ""), "at": (s_.get("file_at") or "")[:10], "legacy": os.path.basename(g23.get("docx_key") or ""), "drive": link.get(name, ""), "stem": "総論" + s_["label"] + "_", "old_names": []})
    for it in (plan_items(plan) if g & (ROLE_LEAD | {"SR委員", "作成グループ"}) else []):
        unit = f"cq/{it['id']}"
        if only and unit != only: continue
        name = "推奨_" + fname(it["名称"]) + "_Update版.docx"; u = get("UPD", unit) or {}; key = u.get("key")
        if not key and BUCKET:   # 編集された版がない: ポータルの記録から作る
            key = f"exports/update/{it['id']}.docx"; s3().put_object(Bucket=BUCKET, Key=key, Body=guideline.build_cq(plan["タイトル"], it, cq_data(it["id"])), ContentType=DOCX_TYPE)
        out.append({"unit": unit, "kind": "CQ・FRQ", "name": name, "title": it["名称"], "key": key or "", "url": url(key) if key else "", "source": "共有ドライブで編集" if u.get("key") else "ポータルの記録から作成",
                    "by": u.get("by", ""), "at": (u.get("at") or "")[:10], "legacy": "", "drive": link.get(name, ""), "stem": "", "old_names": ["推奨_" + fname(o) + "_Update版.docx" for o in it.get("旧名称") or []]})
    return out


def update(method, parts, body, user):
    # GET  /update                          Update 版の一覧(取得用の署名付きURL)
    # GET  /update/view?unit=soron/A        画面に表示する構造
    # POST /update/<種類>/<ID>/upload-url   共有ドライブで編集された版を置く(scripts/sync_drive.py)。総論は、原稿の新しい版になる
    q_ = body.get("_query") or {}
    if method == "GET" and parts[1:2] == ["view"]:
        us = update_units(user, q_.get("unit", "")); d = us[0] if us else None
        if not d or not d["key"]: return resp(404, {"error": "該当する文書は 0件です"})
        import viewer
        try: v = viewer.docx_view(s3().get_object(Bucket=BUCKET, Key=d["key"])["Body"].read())
        except Exception: return resp(422, {"error": "この文書は、ダウンロードして開いてください(画面の表示の対象外の形式です)", "url": d["url"]})
        return resp(200, {**{k: d[k] for k in ("unit", "name", "title", "url", "drive", "source", "by", "at")}, "target": d["kind"], **v})
    if method == "GET": return resp(200, [{k: v for k, v in d.items() if k != "key"} for d in update_units(user)])
    if method == "POST" and len(parts) == 4 and parts[3] == "upload-url":
        require(user, ROLE_ADMIN); kind, key = parts[1], parts[2]
        if kind == "soron":
            s_ = soron_norm(get("SORON", key))
            if not s_: return resp(404, {"error": "該当する記録は 0件です"})
            name = f"総論{s_['label']}_Update版.docx"; k = f"soron/{key}/{name}"
            s_["file"] = name; s_["file_at"] = now(); s_["file_by"] = "共有ドライブで編集"   # 状態は、変えない(提出は、執筆者が「提出」を押したとき)
            put("SORON", key, s_); audit(user, "総論の原稿の更新(共有ドライブでの編集を反映)", f"総論{s_['label']}", name)
        elif kind == "cq" and get("CQ", key):
            k = f"update/cq/{key}/Update版.docx"; put("UPD", f"cq/{key}", {"key": k, "at": now(), "by": "共有ドライブで編集"}); audit(user, "ガイドライン Update 版の更新(共有ドライブでの編集を反映)", key, k)
        else: return resp(404, {"error": "該当する記録は 0件です"})
        return resp(200, {"url": s3().generate_presigned_url("put_object", Params={"Bucket": BUCKET, "Key": k, "ContentType": DOCX_TYPE}, ExpiresIn=900), "key": k})
    return resp(405, {"error": "方法が不正です"})


# ---------- 手順書(委員がポータルから受け取る。個別に送らない) ----------
# (ファイル名に含む語, 対象, 閲覧できる役割。None は全員)
# 手順書は、作業の時期ごとの文書(統括委員長の決定 2026-12-07)。一覧は、時期の順に並べる
SR_READ = {"統括委員会", "事務局", "SR委員長", "SR委員", "作成グループ"}
SR_ASSIGNED = "SR の担当がある委員"   # 役割の名前ではない。委員の記録の「変更できる CQ・FRQ」が 1件以上の委員を表す印(docs() が、手順書の一覧の判定に加える)
DOCS = [("操作マニュアル", "全委員", None), ("手順書_時期1", "SR委員", SR_READ), ("手順書_時期2", "SR委員", SR_READ), ("SR委員長の業務手順", "SR委員長", ROLE_LEAD),
        ("論文PDFの入手", "SR委員", {"統括委員会", "事務局", "SR委員長", "SR委員", SR_ASSIGNED}),   # SR の担当がある委員(役割が 作成グループ の担当の委員を含む)にも表示する(統括委員長の選択 2026-12-28)
        ("手順書_時期3", "SR委員", SR_READ), ("手順書_時期4", "SR委員", SR_READ),
        ("手順書_時期5", "SR委員", SR_READ), ("手順書_時期6", "作成グループ", {"統括委員会", "事務局", "作成グループ"}),
        ("総論の執筆者の手順書", "総論の執筆者", {"統括委員会", "事務局", "総説執筆者"}), ("用語の定義", "全委員", None)]
DOC_RETIRED = ["2_統括委員会の検討事項.docx", "2_統括委員会へのお願い_スケジュールとアプリの精査.docx"]   # 除いた文書(統括委員長の決定 2026-12-10: 決定を待つ事項を、全て決定した。一覧の文書は、置かない)
DOC_OLD_NAMES = {"手順書_時期1": ["4_SR委員の手順書.docx"],
                 "総論の執筆者の手順書": ["5_総説執筆者の手順書.docx"], "論文PDFの入手": ["6_論文PDFの入手と配置の手順.docx"]}   # 名前を変えた文書の、以前のファイル名(共有ドライブのファイルを、新しい名前に変えるため)


def doc_list(g, kind, show_missing):
    """文書の一覧。kind=scope: Scope だけ / all: 全て / 省略: 手順書だけ。g は利用者の役割。"""
    if not BUCKET: return []
    rec = {x["sk"]: x for x in query("DOCLINK")}; out = []   # Google Drive 上の URL と、Drive で編集済みの印
    def row(o, target):
        name = o["Key"].split("/", 1)[1]
        return {"name": name, "target": target, "updated": o["LastModified"].isoformat()[:10], "key": o["Key"], "drive": rec.get(name, {}).get("url", ""), "edited": bool(rec.get(name, {}).get("edited")), "available": True,
                "url": s3().generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": o["Key"]}, ExpiresIn=900)}
    miss = lambda name, target: {"name": name, "target": target, "updated": "", "url": "", "drive": "", "available": False}
    if kind in ("scope", "all"):
        sc = s3().list_objects_v2(Bucket=BUCKET, Prefix="scope/").get("Contents", [])
        plan = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8"))
        for pre, olds in [(p_, []) for p_ in ("SC-1", "SC-2", "SC-3")] + [(f"SC-4_{it['名称']}", [f"SC-4_{o}.xlsx" for o in it.get("旧名称") or []]) for it in plan_items(plan)]:
            o = next((x for x in sc if x["Key"].split("/", 1)[1].startswith(pre)), None)
            if o: out.append({**row(o, "Scope"), "old_names": olds})   # old_names: 名称が変わった項目の、以前のファイル名
            elif show_missing: out.append(miss(pre, "Scope"))
        if kind == "scope": return out
    olds = {n for v in DOC_OLD_NAMES.values() for n in v} | set(DOC_RETIRED)   # 以前の名前のファイル、除いた文書が残っていても、一覧に出さない
    objs = [x for x in s3().list_objects_v2(Bucket=BUCKET, Prefix="docs/").get("Contents", []) if x["Key"].split("/", 1)[1] not in olds]
    for k, target, roles in DOCS:
        if roles is not None and not (g & roles): continue
        o = next((x for x in objs if k in x["Key"]), None)
        if o: out.append({**row(o, target), "old_names": DOC_OLD_NAMES.get(k, [])})
        elif show_missing: out.append(miss(k, target))
    return out


def docs(method, parts, body, user):
    # GET  /docs               自分の役割で閲覧できる手順書の一覧(取得用の署名付きURL)
    # GET  /docs/view?name=    文書を、画面に表示する構造で返す
    # PUT  /docs/links         Google Drive 上の URL を登録する(scripts/sync_drive.py)
    # POST /docs/upload-url    統括委員会が手順書を置く(scripts/upload_docs.py)
    g = set(user["groups"])
    if method == "POST" and parts[1:2] == ["retire"]:
        # POST /docs/retire   除いた文書(DOC_RETIRED)を、ポータルの保存場所から除く(scripts/upload_docs.py)
        require(user, ROLE_ADMIN); gone = []
        for name in DOC_RETIRED:
            if BUCKET and s3().list_objects_v2(Bucket=BUCKET, Prefix=f"docs/{name}").get("Contents"):
                s3().delete_object(Bucket=BUCKET, Key=f"docs/{name}"); gone.append(name)
            if get("DOCLINK", name): table().delete_item(Key={"pk": "DOCLINK", "sk": name})
        if gone: audit(user, "除いた文書の削除", "手順書", "、".join(gone))
        return resp(200, {"removed": gone})
    if method == "POST" and parts[1:2] == ["upload-url"]:
        require(user, ROLE_ADMIN)
        name = re.sub(r"[^\w.\-一-龥ぁ-んァ-ン（）()・、]", "_", str(body.get("filename", "")))[:100]
        if re.match(r"SC-[1-4]", name) and name.endswith(".xlsx"):   # Scope(Minds 第3章の様式 SC-1〜SC-4)。「Scope」の画面に出す
            # Scope は、共有ドライブで編集した版(Google スプレッドシートでの編集)を正とする。source=drive: sync_drive.py が、編集された版を置く。
            # 編集済みの文書は、生成した版(upload_docs.py)では置き換えない(force のときだけ置き換え、編集済みの印を消す)
            cur = get("DOCLINK", name) or {}; from_drive = body.get("source") == "drive"
            if cur.get("edited") and not from_drive and not body.get("force"): return resp(409, {"error": "Google Drive で編集済みのため、編集済みの版を保ちます", "edited": True})
            if from_drive or cur.get("edited"): put("DOCLINK", name, {**({"url": cur["url"]} if cur.get("url") else {}), **({"edited": True, "edited_at": now()} if from_drive else {})})
            url = s3().generate_presigned_url("put_object", Params={"Bucket": BUCKET, "Key": f"scope/{name}", "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}, ExpiresIn=900)
            audit(user, "Scope の更新(Google Drive での編集を反映)" if from_drive else "Scope の登録", name); return resp(200, {"url": url, "key": f"scope/{name}"})
        if not name.endswith(".docx") or not any(k in name for k, _, _ in DOCS): return resp(400, {"error": "手順書のファイル名を指定してください"})
        url = s3().generate_presigned_url("put_object", Params={"Bucket": BUCKET, "Key": f"docs/{name}", "ContentType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}, ExpiresIn=900)
        audit(user, "手順書の登録", name); return resp(200, {"url": url, "key": f"docs/{name}"})
    if method == "PUT" and parts[1:2] == ["links"]:
        # Google Drive 上の同じファイルの URL(scripts/sync_drive.py が、転送したファイルの ID から登録する)
        require(user, ROLE_ADMIN); n = 0
        for name, url in (body.get("links") or {}).items():
            if not re.fullmatch(r"https://drive\.google\.com/[\w\-./?=&%]+", str(url)) or "/" in str(name): continue
            cur = get("DOCLINK", str(name)) or {}
            if cur.get("url") != url: put("DOCLINK", str(name), {**{k: cur[k] for k in ("edited", "edited_at") if k in cur}, "url": url}); n += 1
        if n: audit(user, "Google Drive のリンクの登録", f"{n}件")
        return resp(200, {"saved": n})
    if method == "GET":
        q_ = body.get("_query") or {}
        gd = g | ({SR_ASSIGNED} if user.get("cqs") else set())   # 手順書の一覧の判定に使う役割。SR の担当がある委員の印を加える(権限は、委員の記録の内容で決まる)
        if parts[1:2] == ["view"]:   # ブラウザで表示する(ダウンロードしない)
            L = doc_list(gd, "all", False)   # name: ファイル名 / doc: 手順書の名称の一部(画面の「手順書」のリンク)
            d = next((x for x in L if x["name"] == q_.get("name")), None) or next((x for x in L if q_.get("doc") and x["target"] != "Scope" and q_["doc"] in x["name"]), None)
            if not d: return resp(404, {"error": "該当する文書は 0件です"})
            import viewer
            data = s3().get_object(Bucket=BUCKET, Key=d["key"])["Body"].read()
            try: v = viewer.view(d["name"], data)
            except Exception: return resp(422, {"error": "この文書は、ダウンロードして開いてください(画面の表示の対象外の形式です)", "url": d["url"]})
            return resp(200, {**{k: d[k] for k in ("name", "target", "updated", "url", "drive")}, **v})
        return resp(200, [{k: v for k, v in d.items() if k != "key"} for d in doc_list(gd, q_.get("kind", ""), q_.get("missing") == "1" and bool(g & ROLE_ADMIN))])
    return resp(405, {"error": "方法が不正です"})


# ---------- 検索の記録、スクリーニング(2名独立の可否)、文献選択の流れ図 ----------
SCREEN_REASONS = ["18歳未満が対象", "がん患者でない", "英語でない", "国内で施行できない方法・薬物", "研究デザインが対象外(総説・症例報告など)", "CIPNに関する研究でない", "本CQの介入を評価していない",
                  "予防・治療の目的が本CQと異なる", "対象の化学療法が本CQと異なる", "重複", "計画書のみ", "副次解析", "主要評価が本CQのアウトカムでない", "全文が入手できない", "その他(備考に記載)"]
# 統括委員長の決定(2026-12-17): がん患者と、がん以外の患者の両方を含む研究は、解説に記載する。RCT が 1件以上ある項目は、観察研究を採用しない。重要な観察研究は、解説に記載する。「介入試験がある」の判定は、二次スクリーニングの時に、SR委員が行う
R_MIXED = "がん患者と、がん以外の患者の両方が対象(解説に記載)"; R_OBS = "観察研究(RCT が 1件以上ある項目)"; R_OBS_NOTE = "重要な観察研究(RCT が 1件以上ある項目。解説に記載)"
COMMENTARY_REASONS = (R_MIXED, R_OBS_NOTE)   # この理由で除外した文献は、推奨の根拠に数えない研究として、解説文案の AI下書きに渡す(解説に記載する研究)
SCREEN_REASONS[SCREEN_REASONS.index("その他(備考に記載)"):SCREEN_REASONS.index("その他(備考に記載)")] = [R_MIXED, R_OBS, R_OBS_NOTE]
SCREEN_REASONS += [r_ for r_ in __import__("title_filter").TITLE["除外基準"] if r_ not in SCREEN_REASONS]   # タイトルスクリーニングの除外基準(統括委員長の指示 2026-11-30)  # 前回Scopeの選択基準に対応
S2_ONLY_REASONS = ["主要評価が本CQのアウトカムでない", "副次解析", "全文が入手できない", R_OBS, R_OBS_NOTE]   # 全文を読んで決める理由。一次(タイトル・抄録)では使わない(Minds 第4章: 一次ではアウトカムを考慮せず、抄録で判断できないものは残す)
SCREEN_SOURCES = ["検索(PubMed)", "更新検索", "既存ガイドラインの引用文献", "ハンドサーチ", "作成委員のサーベイランス", "その他"]
DB_SOURCES = {"検索(PubMed)", "更新検索"}  # データベース検索。他は「その他の情報源」
S1_DEC = ["採用", "除外", "保留"]; S2_DEC = ["採用", "除外"]
STAGE_JA = {"s1": "一次", "s2": "二次"}


def can_edit_cq(user, c):
    return is_assignee(user, c) or bool(set(user["groups"]) & ROLE_LEAD)


DESIGN_JA = {"RCT": "RCT", "non_RCT": "非ランダム化比較試験", "meta_analysis": "メタアナリシス", "other": "その他"}   # 研究デザインの表示(画面の DESIGN と同じ)
CHAR_KEYS = ("design", "cancer", "chemo_drugs", "chemo_class", "n_total", "n_int", "intervention_detail", "comparator_detail", "followup")
SR8_AGREE = ("rob", "inconsistency", "imprecision", "indirectness", "publication_bias", "upgrade", "certainty", "design_n", "ctrl_den", "ctrl_num", "int_den", "int_num", "eff_type", "eff_val", "eff_ci", "abs_val", "abs_ci")   # 2名の承認が一致したかを比べる欄(判定と数値)


def agreed(versions):
    """承認した人ごとの内容(名前 → 内容)から、2名以上が同じ内容で承認したものを返す: (内容, その人たち)。なければ (None, [])。"""
    def plain(x):   # DynamoDB から読んだ数(Decimal)と、画面から来た数を、同じ表記にして比べる
        if isinstance(x, dict): return {k: plain(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)): return [plain(v) for v in x]
        if isinstance(x, bool) or x is None or isinstance(x, str): return x
        try: f = float(x); return int(f) if f == int(f) else f
        except (TypeError, ValueError): return str(x)
    groups = {}
    for n, v in versions.items(): groups.setdefault(json.dumps(plain(v), ensure_ascii=False, sort_keys=True), []).append(n)
    k, names = max(groups.items(), key=lambda kv: len(kv[1]), default=(None, []))
    return (json.loads(k), sorted(names)) if len(names) >= 2 else (None, [])


def member_papers(papers):
    """委員が「論文」に登録した論文。AI 採用候補として、プログラムが先に用意しただけの文献(prepared)を除く。"""
    return [p for p in papers if not p.get("prepared")]


def draft_record(cqid, pmid, outcome, out, paras, model, from_abs):
    """SR-5 の AI下書きの記録。basis: 下書きの根拠(抄録から作ったときだけ「抄録」。PDF の本文から作ったときは付けない)。"""
    rec = {"cq": cqid, "pmid": pmid, "outcome": outcome, "reviewer": "AI", "status": "下書き", "items": out["items"], "study": out.get("study") or {}, "design": out.get("design"),
           "counts": out.get("counts") or {}, "effect": out.get("effect") or {}, "numbers": out.get("numbers") or {}, "model": model, "paragraphs_used": [x["id"] for x in paras], "at": now(),
           "criteria": __import__("draft45").CRITERIA}   # criteria: 判定基準の版(LLM_ROB の指示文を取り込んだ版など)
    if from_abs: rec["basis"] = "抄録"
    return rec


ABS_SOURCE = "抄録(PubMed)"
ABS_LABEL = r"(?:^|(?<=[.!?] ))(?=[A-Z][A-Za-z /&,-]{2,40}: )"   # PubMed の抄録の区分(BACKGROUND: 、METHODS: など)の前


def abstract_paragraphs(pmid, abstract):
    """抄録を、段落 ID 付きの段落にする(SR-5 の下書きの根拠として示すため)。区分(METHODS: など)があれば区分ごと、なければ文ごと。ID は <PMID>-a001 の形(PDF の本文の段落 ID(-p001)と区別する)。"""
    t = re.sub(r"\s+", " ", str(abstract or "")).strip()
    parts = [x.strip() for x in re.split(ABS_LABEL, t) if x.strip()]
    if len(parts) <= 1: parts = [x.strip() for x in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", t) if x.strip()]
    def sec(x):
        m = re.match(r"^([A-Z][A-Za-z /&,-]{2,40}): ", x); lab = (m.group(1) if m else "").lower()
        return "methods" if re.search(r"method|design|patient|participant|setting|intervention|material", lab) else "results" if re.search(r"result|finding", lab) else "abstract"
    return [{"id": f"{pmid}-a{i + 1:03d}", "page": 0, "section": sec(x), "text": x} for i, x in enumerate(parts)]


PREP_PARALLEL = 4   # 1回の呼び出しで、同時に下書きを作る文献の数
PREP_TRIES = 2      # 1つの文献の下書きを試みる回数の上限(混雑以外の理由で作れないとき)
PREP_READ_TIMEOUT = 135   # 書類の用意の間の、AI の応答を待つ時間(秒)。再試行を含めて 270秒(1回分の時間の上限。設定の呼び出しは、1回分ずつ)


def is_target(cd, rs, registered=False):
    """この文献の書類を、先に用意するか。rs: この文献の、委員の判定の記録。registered: 委員が「論文」に登録した文献か。"""
    r1 = stage_result(cd, rs, "s1")["decision"]; r2 = stage_result(cd, rs, "s2")["decision"]
    if "除外" in (r1, r2): return False
    return (cd.get("ai_s1") or {}).get("decision") == "採用候補" or r1 in ("採用", "保留") or r2 == "採用" or bool(cd.get("direct")) or registered


def prep_targets(cqid, papers=None):
    """書類を先に用意する文献: AI の一次スクリーニングが「採用候補」、または委員の一次の結果が採用・保留、二次の結果が採用、一次を経ずに追加した文献、委員が「論文」に登録した文献。委員の結果が除外の文献は、用意しない。
    (統括委員長の指示 2026-12-02: 採用候補を含め、Minds の書類を先に用意し、委員が確認・修正する)
    スクリーニングの対象にない文献(「論文」に、PMID で登録した文献)は、論文の記録から、同じ形の記録を作って返す(paper_only)。"""
    cands, recs = screen_data(cqid); mine = member_papers(query("PAPER", f"{cqid}#") if papers is None else papers); reg = {p["pmid"] for p in mine}; have = {cd["pmid"] for cd in cands}
    out = [cd for cd in cands if is_target(cd, recs.get(cd["pmid"], []), cd["pmid"] in reg)]
    return out + [{"pmid": p["pmid"], "title": p.get("title", ""), "paper_only": True, "has_abstract": bool(p.get("has_abstract")), "meta_fetched": p.get("abs_tried", "")} for p in mine if p["pmid"] not in have]


def fetch_missing(cqid, targets, papers):
    """先に用意する文献のうち、本文も抄録もなく、PubMed に問い合わせた記録もない文献の、タイトル・著者・抄録を、PubMed から取る(1回に 100件まで)。
    委員が、PMID だけで追加した文献(検索以外の文献の追加、「論文」への登録)のため。PubMed から取れないときは、何もしない(次の回に、もう一度試みる)。戻り値: 抄録を保存した文献の数"""
    need = [cd for cd in targets if not (papers.get(cd["pmid"]) or {}).get("text_key") and not cd.get("has_abstract") and not cd.get("meta_fetched")][:100]
    if not need: return 0
    try: meta = pubmed_meta([cd["pmid"] for cd in need])
    except Exception as ex:
        print("fetch_missing:", type(ex).__name__, str(ex)[:200]); return 0
    n = 0
    for cd in need:
        m_ = dict(meta.get(cd["pmid"]) or {}); ab = str(m_.pop("abstract", "") or "")[:6000]; n += bool(ab)
        if ab: put("ABS", f"{cqid}#{cd['pmid']}", {"abstract": ab})
        if cd.get("paper_only"):
            p = papers.get(cd["pmid"])
            if p:
                p.update({k: v for k, v in m_.items() if v and k in ("authors", "journal", "year") and not p.get(k)})
                if m_.get("title") and not p.get("title"): p["title"] = m_["title"]
                p["abs_tried"] = now(); p["has_abstract"] = bool(ab); put("PAPER", p["sk"], p)
            cd["meta_fetched"] = now(); cd["has_abstract"] = bool(ab)
        else:
            cd.update({k: v for k, v in m_.items() if v}); cd["meta_fetched"] = now(); cd["has_abstract"] = bool(ab); cd.update({"pt_at": now()} if "pubtypes" in m_ else {}); put("CAND", cd["sk"], cd)
    if n: bump(cqid)
    return n


def prep_state(cqid, c=None):
    """先に用意する文献ごとの、残りの作業。戻り値: (対象の文献, 残り [(文献, 論文の記録, 下書きがないアウトカム)], 下書きを作れなかった文献の数, 抄録がない文献の数, 全てのアウトカムの下書きがある文献の数)"""
    c = c or get("CQ", cqid) or {}; outs = c.get("outcomes") or []
    papers = {p["pmid"]: p for p in query("PAPER", f"{cqid}#")}; targets = prep_targets(cqid, list(papers.values()))
    bare = [cd["pmid"] for cd in targets if not (papers.get(cd["pmid"]) or {}).get("text_key")]   # 本文(抄録の段落を含む)がまだない文献。抄録の有無を確かめる
    absd = ({a["sk"].split("#", 1)[1]: a.get("abstract", "") for a in query("ABS", f"{cqid}#")} if len(bare) > 25 else {pm: (get("ABS", f"{cqid}#{pm}") or {}).get("abstract", "") for pm in bare})
    ai = {}; fin = set(); crit = __import__("draft45").CRITERIA; rev = attempt_rev()
    for r in query("F45", f"{cqid}#"):
        base, reviewer = r["sk"].rsplit("#", 1)
        if reviewer == "AI": _, pm, o = base.split("#", 2); ai[(pm, o)] = r
        elif reviewer == "確定": _, pm, o = base.split("#", 2); fin.add((pm, o))
    todo = []; failed = 0; noabs = 0; ready = 0
    for cd in targets:
        p = papers.get(cd["pmid"]); has_text = bool(p and p.get("text_key"))
        if not has_text and not str(absd.get(cd["pmid"]) or "").strip():
            noabs += 1
            if not p: todo.append((cd, None, []))   # 抄録がない文献は、書誌だけを「論文」に入れる
            continue
        need = []; gave_up = False
        for o in outs:
            a = ai.get((cd["pmid"], o))
            if a and a.get("status") == "作成中": continue
            # 判定基準の版が変わったときは、以前の版で作った下書きを作り直す。確定した記録がある文献・アウトカムは、作り直さない。作り直しを PREP_TRIES 回試みて作れないときは、以前の下書きを残す
            if a and a.get("status") == "下書き" and (a.get("criteria") == crit or (cd["pmid"], o) in fin or int(a.get("redo_tries") or 0) >= PREP_TRIES): continue
            # 下書きを作れなかった記録: 今の作り方の版で PREP_TRIES 回試みたものは、もう試みない。以前の作り方の版の記録は、もう一度試みる
            if a and a.get("status") == "失敗" and int(a.get("prep_tries") or 0) >= PREP_TRIES and a.get("attempt") == rev: gave_up = True; continue
            need.append(o)
        if need or not p or not has_text: todo.append((cd, p, need))
        elif gave_up: failed += 1
        else: ready += 1
    return targets, todo, failed, noabs, ready


def attempt_rev():
    """SR-5 の下書きの作り方の版(判定基準の版と、書式の修復の版)。下書きを作れなかった記録に残す。版が変わったら、その文献を、もう一度試みる。"""
    d = __import__("draft45"); return f"{d.CRITERIA} / {d.REPAIR}"


def prep_failed_list(cqid):
    """SR-5 の下書きを作れなかった記録(今の作り方の版で、試みる回数の上限に達したもの): [{"pmid", "outcome", "error"}]。設定の出力に、文献と理由を出すため。"""
    rev = attempt_rev(); pm = {cd["pmid"] for cd in prep_targets(cqid)}; out = []
    for r in query("F45", f"{cqid}#"):
        if r["sk"].rsplit("#", 1)[1] == "AI" and r.get("status") == "失敗" and r.get("attempt") == rev and int(r.get("prep_tries") or 0) >= PREP_TRIES and r.get("pmid") in pm:
            out.append({"pmid": r["pmid"], "outcome": r.get("outcome", ""), "error": str(r.get("error", ""))[:200]})
    return sorted(out, key=lambda x: (x["pmid"], x["outcome"]))


def chain_todo(cqid, c=None):
    """SR-5 の下書きの後に作る下書きの、残り。SR-8(アウトカムごと)が先。SR-8 の残りがなくなってから、推奨文案(EtD)。
    根拠の記録が前回と同じなら、作り直さない(根拠の印 sig)。統括委員会が確定した推奨は、作り直さない。戻り値: [("sr8", アウトカム, 根拠の印)] または [("etd", "", 根拠の印)]"""
    c = c or get("CQ", cqid) or {}; rows, _ = evidence_rows(cqid); todo = []
    gave_up = lambda a, sig: a.get("status") == "失敗" and a.get("sig") == sig and int(a.get("prep_tries") or 0) >= PREP_TRIES
    for o in c.get("outcomes") or []:
        ev = [r for r in rows if r["outcome"] == o]; sig = sr8_sig(ev); a = get("SR8AI", f"{cqid}#{o}") or {}
        if ev and not (a.get("status") == "下書き" and a.get("sig") == sig) and not gave_up(a, sig): todo.append(("sr8", o, sig))
    if todo: return todo
    e = etd_get(cqid) or {}; a = e.get("ai_draft") or {}; sr8, rows, _, gl, sig = etd_basis(cqid, c)
    if (sr8 or rows or gl) and e.get("status") != "確定" and not (a.get("status") == "下書き" and a.get("sig") == sig) and not gave_up(a, sig): todo.append(("etd", "", sig))
    return todo


def prep_counts(cqid, c=None):
    """先に用意する書類の、記録の件数。prep_targets: 対象の文献、prep_ready: SR-5 の下書きがある文献、prep_left: 残り(SR-5 の下書きの残り。なければ、SR-8 と推奨文案の下書きの残り)、
    prep_failed: 下書きを作れなかった文献、prep_no_abstract: 抄録がない文献、sr8_drafts: SR-8 の AI下書きがあるアウトカムの数、etd_draft: 推奨文案の AI下書きの状態。
    paper_rows: 「論文」の表の行、paper_rows_ai: そのうち、研究特性の AI下書き(SR-5 の下書きが読み取った、研究デザイン・対象者数など)がある行、paper_rows_text: 本文(PDF の本文、または抄録)がある行、
    paper_rows_pdf_only: PDF を付けただけの行(スクリーニングの途中の文献。研究特性の読み取りは、書類を用意する対象になった後)。"""
    c = c or get("CQ", cqid) or {}; targets, todo, failed, noabs, ready = prep_state(cqid, c); st = get("PREP", cqid) or {}
    a = (etd_get(cqid) or {}).get("ai_draft") or {}; ps = query("PAPER", f"{cqid}#"); ij = info_jobs(cqid)
    f45s = {r.get("pmid"): {"design": r.get("design") or "", **{k: ("" if v is None else str(v)) for k, v in (r.get("study") or {}).items()}} for r in query("F45", f"{cqid}#") if r["sk"].rsplit("#", 1)[1] == "AI" and r.get("status") == "下書き"}
    # PDF を付けただけの文献(スクリーニングの途中で、書類を先に用意する対象の外。統括委員長が、まとめて PDF を付けた): 研究特性の読み取りは、対象になった後に行う。読み取りの失敗に数えない
    tset = {cd["pmid"] for cd in targets}; pdf_only = {p["pmid"] for p in ps if p.get("prepared") and p["pmid"] not in tset and not info_chars(p, f45s.get(p["pmid"]))[0]}   # prepared: 委員の登録の前に、先に作った行。対象(tset)の外の行は、PDF の添付で作った行
    no_info = [{"pmid": p["pmid"], "why": ("論文情報の抽出に失敗: " + str((p.get("info") or {}).get("error", ""))[:120]) if (p.get("info") or {}).get("status") == "失敗" else "本文と抄録の登録 0件" if not p.get("text_key") else "SR-5 の下書きの研究特性が空欄" if p["pmid"] in f45s else "SR-5 の下書き 0件"}
               for p in ps if p["pmid"] not in pdf_only and not info_chars(p, f45s.get(p["pmid"]))[0]]
    return {"paper_rows": len(ps), "paper_rows_ai": len(ps) - len(no_info) - len(pdf_only), "paper_rows_pdf_only": len(pdf_only), "paper_rows_text": sum(1 for p in ps if p.get("text_key")), "paper_rows_no_info": no_info[:20], "info_left": len(ij), "etd_rev": a.get("rev", ""), "prep_targets": len(targets), "prep_left": len(todo) or len(ij) or len(chain_todo(cqid, c)), "prep_failed": failed, "prep_failed_list": prep_failed_list(cqid) if failed else [], "prep_no_abstract": noabs, "prep_ready": ready, "prep_status": st.get("status", ""), "prep_error": st.get("error", ""),
            "sr8_drafts": sum(1 for o in c.get("outcomes") or [] if (get("SR8AI", f"{cqid}#{o}") or {}).get("status") == "下書き"), "outcomes": len(c.get("outcomes") or []), "etd_draft": a.get("status", "")}


def prepare_round(cqid, user):
    """書類の用意を、1回分だけ進める。順に、(1) AI 採用候補を「論文」に入れ(書誌)、抄録を段落にして保存し、抄録から SR-5 の AI下書き(研究特性を含む)を作る(1回に PREP_PARALLEL 件まで)。
    (2) SR-5(確定した記録。確定の前は AI下書き)から、SR-8 の AI下書きを作る。(3) SR-8 と SR-5 と 2023年版の記述から、推奨文案(EtD)の AI下書きを作る。
    戻り値: 状態の記録(PREP。status: 途中 / 完了 / 失敗)。自分自身を呼んで続けない(続きは、setup_portal.sh が、残りがなくなるまで繰り返し呼ぶ)。
    下書きは、委員が確認・修正する出発点であり、判定ではない。委員が PDF を登録したときは、SR-5 の下書きを、本文から作り直す(auto_drafts)。"""
    import time, concurrent.futures as cf
    c = get("CQ", cqid); st = get("PREP", cqid) or {}; going = st.get("status") == "途中"; prev = int(st.get("done", 0)) if going else 0
    single = bool(st.get("single")) and going; busy = int(st.get("busy", 0)) if going else 0
    def run(jobs, fn):   # 同時に行うのは、AI の呼び出しだけ(記録の読み書きは、この流れの中で行う)
        if len(jobs) <= 1: return [fn(j) for j in jobs]
        with cf.ThreadPoolExecutor(len(jobs)) as pool: return list(pool.map(fn, jobs))
    transient = lambda e: type(e).__name__ in TRANSIENT
    draft45 = None
    try:
        draft45 = ai_module(); draft45._CFG["read_timeout"] = PREP_READ_TIMEOUT   # AI の応答を待つ時間と再試行(2回まで)の合計を、関数の実行時間の上限(300秒)より短くする
        t0 = time.time(); fetch_missing(cqid, prep_targets(cqid), {p["pmid"]: p for p in query("PAPER", f"{cqid}#")})   # PMID だけで追加した文献の抄録を、PubMed から取る
        targets, todo, failed, noabs, ready = prep_state(cqid, c); made = 0; errs = []; phase = ""; par = 1
        if todo:
            phase = "SR-5"; batch = todo[:1 if single else PREP_PARALLEL]; par = len(batch); jobs = []; P_ = pico_of(c)
            for cd, p, need in batch:
                pmid = cd["pmid"]
                if not p:
                    p = put("PAPER", paper_key(cqid, pmid), {"cq": cqid, "pmid": pmid, "title": cd.get("title", ""), "s3_key": "", "status": "先に用意(AI 採用候補)" if (cd.get("ai_s1") or {}).get("decision") == "採用候補" else "先に用意(委員の採用・追加)", "prepared": True, "registered_by": "", "chars": {}})
                paras = None
                if not p.get("text_key"):
                    ab = (get("ABS", f"{cqid}#{pmid}") or {}).get("abstract", ""); paras = abstract_paragraphs(pmid, ab)
                    if paras:
                        key = f"text/{cqid}/{pmid}.json"
                        s3().put_object(Bucket=BUCKET, Key=key, Body=json.dumps({"pmid": pmid, "pages": 0, "source": ABS_SOURCE, "paragraphs": paras}, ensure_ascii=False).encode(), ContentType="application/json")
                        p.update({"text_key": key, "n_paragraphs": len(paras), "text_source": ABS_SOURCE, "sections": {s_: sum(1 for x in paras if x["section"] == s_) for s_ in ("abstract", "methods", "results", "discussion", "other")}}); put("PAPER", p["sk"], p)
                if not need or paras == []: continue
                if paras is None:
                    text = json.loads(s3().get_object(Bucket=BUCKET, Key=p["text_key"])["Body"].read()); from_abs = str(text.get("source", "")).startswith("抄録")
                    from extract_text import relevant
                    paras = text["paragraphs"] if from_abs else relevant(text["paragraphs"])
                else: from_abs = True
                for o in need: jobs.append((pmid, o, paras, from_abs))
            def one(job):
                try: return job, draft45.draft(c["title"], P_["P"], P_["I"], job[1], job[2], comparator=P_["C"]), None
                except Exception as ex: return job, None, ex
            for (pmid, o, paras, from_abs), out, err in run(jobs, one):
                key = f45_key(cqid, pmid, o, "AI")
                if err is None: rec_ = put("F45", key, draft_record(cqid, pmid, o, out, paras, draft45.model_id(), from_abs)); store_info(get("PAPER", paper_key(cqid, pmid)), rec_, from_abs); made += 1; continue
                errs.append(err)
                if not transient(err):   # 混雑以外の理由(応答が規定の形でない など)。回数を記録し、上限を超えたら、この文献の下書きは作らない
                    old = get("F45", key) or {}
                    if old.get("status") == "下書き": put("F45", key, {**{k_: v_ for k_, v_ in old.items() if k_ not in ("pk", "sk", "updated_at")}, "redo_tries": int(old.get("redo_tries") or 0) + 1, "redo_error": f"{type(err).__name__}: {err}"[:500]})   # 以前の版の下書きの作り直しに失敗: 以前の下書きを残す
                    else: put("F45", key, {"cq": cqid, "pmid": pmid, "outcome": o, "reviewer": "AI", "status": "失敗", "error": f"{type(err).__name__}: {err}"[:500], "attempt": attempt_rev(),
                                           "prep_tries": (int(old.get("prep_tries") or 0) if old.get("attempt") == attempt_rev() else 0) + 1, "at": now()})
        elif info_jobs(cqid, write=True):
            phase = "論文情報"; jobs = info_jobs(cqid)[:1 if single else PREP_PARALLEL]; par = len(jobs)   # SR-5 の下書きに研究特性がない文献: 論文の段落から、研究特性だけを読み取る
            def onei(p_):
                try: return p_, extract_info_record(cqid, c, p_, draft45), None
                except Exception as ex: return p_, None, ex
            for p_, rec_, err in run(jobs, onei):
                if err is None: p_["info"] = rec_; put("PAPER", p_["sk"], p_); made += 1; continue
                errs.append(err)
                if not transient(err):
                    old = p_.get("info") or {}; same = old.get("status") == "失敗" and old.get("rev") == draft45.INFO_REV
                    p_["info"] = {"status": "失敗", "error": f"{type(err).__name__}: {err}"[:300], "at": now(), "rev": draft45.INFO_REV, "tries": (int(old.get("tries") or 0) if same else 0) + 1}; put("PAPER", p_["sk"], p_)
        else:
            chain = chain_todo(cqid, c)
            if chain and chain[0][0] == "sr8":
                phase = "SR-8"; jobs = chain[:1 if single else PREP_PARALLEL]; par = len(jobs); rows, view = evidence_rows(cqid)
                def one8(job):
                    try: return job, make_sr8_draft(cqid, c, job[1], draft45, rows, view), None
                    except Exception as ex: return job, None, ex
                for (_, o, sig), rec8, err in run(jobs, one8):
                    if err is None: put("SR8AI", f"{cqid}#{o}", rec8); made += 1; continue
                    errs.append(err)
                    if not transient(err):
                        old = get("SR8AI", f"{cqid}#{o}") or {}
                        put("SR8AI", f"{cqid}#{o}", {"cq": cqid, "outcome": o, "status": "失敗", "error": f"{type(err).__name__}: {err}"[:500], "sig": sig, "prep_tries": (int(old.get("prep_tries") or 0) if old.get("sig") == sig else 0) + 1, "at": now()})
            elif chain:
                phase = "推奨文案"; sig = chain[0][2]; e = etd_get(cqid) or {"cq": cqid, "considerations": {}, "vote": {}, "status": "下書き"}; old = e.get("ai_draft") or {}
                try: e["ai_draft"] = make_etd_draft(cqid, c, draft45); put("ETD", cqid, e); made += 1
                except Exception as err:
                    errs.append(err)
                    if not transient(err):
                        e["ai_draft"] = {"status": "失敗", "error": f"{type(err).__name__}: {err}"[:500], "sig": sig, "prep_tries": (int(old.get("prep_tries") or 0) if old.get("sig") == sig else 0) + 1, "at": now()}; put("ETD", cqid, e)
        if phase:
            bump(cqid); targets, todo2, failed, noabs, ready = prep_state(cqid, c); left = len(todo2) or len(info_jobs(cqid)) or len(chain_todo(cqid, c)); soft = [e_ for e_ in errs if transient(e_)]
            rec = {"cq": cqid, "status": "途中", "phase": phase, "done": prev + made, "left": left, "targets": len(targets), "failed": failed, "no_abstract": noabs, "at": now(), "sec": int(time.time() - t0), "parallel": par,
                   "single": single or bool(soft), "busy": (busy + 1) if soft and not made else 0, "transient": bool(soft), "error": f"{type(errs[0]).__name__}: {errs[0]}"[:300] if errs else ""}
            if soft and par == 1 and rec["busy"] >= 3: rec["status"] = "失敗"
            if left or rec["status"] == "失敗": return put("PREP", cqid, rec)
            st = rec
        n = prep_counts(cqid, c)
        if st.get("done") and st.get("status") != "完了":
            audit(user, "書類の用意(AI下書き)", cqid, f"AI 採用候補などの文献 {len(targets)}件。SR-5 の下書きがある文献 {ready}件、下書きを作れなかった文献 {failed}件、抄録がない文献 {noabs}件。SR-8 の下書き {n['sr8_drafts']}/{n['outcomes']} アウトカム、推奨文案の下書き: {n['etd_draft'] or 'なし'}"
                  f"(今回作成した下書き {st.get('done')}件。下書きであり、確認・修正は委員が行う)。モデル {draft45.model_id()}")
        return put("PREP", cqid, {"cq": cqid, "status": "完了", "phase": phase, "done": int(st.get("done", 0)), "left": 0, "targets": len(targets), "failed": failed, "no_abstract": noabs, "sr8_drafts": n["sr8_drafts"], "etd_draft": n["etd_draft"], "at": now(), "sec": int(st.get("sec") or 0)})
    except Exception as ex:
        import traceback; traceback.print_exc()
        return put("PREP", cqid, {"cq": cqid, "status": "失敗", "error": f"{type(ex).__name__}: {ex}"[:300], "done": prev, "left": len(prep_state(cqid)[1]) or 1, "at": now()})
    finally:
        if draft45 is not None: draft45._CFG.pop("read_timeout", None)   # ほかの下書き(PDF の本文からの SR-5 など)の待ち時間は、変えない


PREP_LOCK_SEC = 330    # 書類の用意の、1回分の印の有効な時間(秒)。1回分の時間の上限(AI の応答を待つ時間と再試行で 270秒)より長い
PREP_ROUND_SEC = 290   # 1回分を始めるのに必要な、残りの実行時間(秒)
PREP_BUDGET = 870      # 残りの実行時間が分からないとき(AWS の外)の、1回の呼び出しで使う時間(秒)。AWS では、関数の実行時間の残りを使う(上限 900秒)
PREP_INLINE = bool(os.environ.get("PREP_INLINE"))   # 確認用(AWS の外で動かすとき): 自動の用意を、その場で進める


def prep_lock(cqid, owner):
    """書類の用意を、同じ CQ・FRQ で、同時に 2つ進めないための印を取る。取れたら True。ほかの処理の印が有効な間は False(同じ owner は、取り直せる)。"""
    t = int(time.time())
    try:
        table().put_item(Item={"pk": "PREPLOCK", "sk": cqid, "owner": owner, "t": t, "updated_at": now()}, ConditionExpression="attribute_not_exists(pk) OR #t < :old OR #o = :me",
                         ExpressionAttributeNames={"#t": "t", "#o": "owner"}, ExpressionAttributeValues={":old": t - PREP_LOCK_SEC, ":me": owner})
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException": return False
        raise


def prep_unlock(cqid, owner):
    try: table().delete_item(Key={"pk": "PREPLOCK", "sk": cqid}, ConditionExpression="#o = :me", ExpressionAttributeNames={"#o": "owner"}, ExpressionAttributeValues={":me": owner})
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException": raise


def prep_running(cqid):
    l = get("PREPLOCK", cqid); return bool(l) and int(l.get("t") or 0) > time.time() - PREP_LOCK_SEC


def prep_going(cqid):
    """書類の用意(AI下書き)が、進行中か(印が有効、または、直前の 2分以内に、委員の操作で始めて、まだ 1回分も終わっていない)。画面の表示に使う。"""
    if prep_running(cqid): return True
    k = get("PREPKICK", cqid) or {}   # 始めた直後(印を取る前)も、進行中として表示する。用意が終わった後(最後の記録が、操作より後)は、表示しない
    return float(k.get("t") or 0) > time.time() - 120 and str(k.get("at", "")) > str((get("PREP", cqid) or {}).get("at", ""))


def prep_progress(cqid):
    """書類の用意(AI下書き)の状態(画面の表示用): 進行中か、最後の記録の状態と時刻、残り、始めた操作。"""
    st = get("PREP", cqid) or {}; k = get("PREPKICK", cqid) or {}
    return {"running": prep_going(cqid), "left": int(st.get("left") or 0) if st.get("status") == "途中" else 0, "status": st.get("status", ""), "at": st.get("at", ""), "error": st.get("error", "") if st.get("status") == "失敗" else "", "kicked_at": k.get("at", ""), "kicked_why": k.get("why", "")}


def start_prepare(cqid, user):
    """書類の用意を、裏で進める呼び出しを 1つ送る(AWS では、自分自身を、非同期で 1回だけ呼ぶ。呼ばれた側は、自分自身を呼ばない)。"""
    ev = {"task": "prepare", "cq": cqid, "user": {"name": user.get("name", ""), "email": user.get("email", ""), "uid": user.get("uid", ""), "groups": list(user.get("groups", []))}}
    if FUNCTION: boto3.client("lambda").invoke(FunctionName=FUNCTION, InvocationType="Event", Payload=json.dumps(ev, ensure_ascii=False).encode()); return "started"
    if PREP_INLINE: run_prepare(ev); return "done"
    return ""


def poke_prepare(cqid, user):
    """書類の用意に、残りがあり(状態が「途中」)、進行中でないとき、続きを始める。画面を開いたときに呼ぶ(1回の呼び出しで終わらなかった用意を、続けるため)。戻り値: 始めたか"""
    try:
        st = get("PREP", cqid) or {}
        if st.get("status") != "途中" or not int(st.get("left") or 0) or prep_running(cqid): return False
        return start_prepare(cqid, user) == "started"
    except Exception as ex:
        print("poke_prepare:", cqid, type(ex).__name__, str(ex)[:200]); return False


def kick_prepare(cqid, user, why=""):
    """委員の操作で、先に用意する文献、または下書きの根拠の記録が変わったときに呼ぶ。書類の用意(「論文」への登録、抄録からの研究特性と SR-5 の AI下書き、SR-8・推奨文案の AI下書きの作り直し)を、裏で始める。
    (統括委員長の指摘 2026-12-05: 一次スクリーニングの後の追加が、どう反映されるかが不明。設定(setup_portal.sh)を待たずに、委員の操作の後に、自動で用意する)
    進行中の用意があるときは、操作の記録(PREPKICK)だけを残す(進行中の用意が、終わるときに、この記録を見て続ける)。戻り値: started / running / ""(AWS の外)
    AWS では、関数が、自分自身を、非同期で 1回だけ呼ぶ(呼ばれた側は、自分自身を呼ばない。AWS Lambda の再帰の検出に、止められないようにする)。"""
    try:
        put("PREPKICK", cqid, {"cq": cqid, "t": time.time(), "at": now(), "by": user.get("name") or user.get("email", ""), "why": str(why)[:200]})
        if prep_running(cqid): return "running"
        return start_prepare(cqid, user)
    except Exception as ex:   # 用意を始められなくても、委員の操作の記録は、成功として返す(用意は、次の操作、または設定のときに、続きから進む)
        print("kick_prepare:", cqid, type(ex).__name__, str(ex)[:200]); return ""


def run_prepare(ev, context=None):
    """書類の用意を進める(委員の操作の後の、裏の処理)。この 1回の呼び出しの中で、残りがなくなるまで、1回分ずつ繰り返す(実行時間の残りが、1回分に足りなくなったら、やめる)。
    自分自身を呼ばない(2026-12-02: 自分自身を呼んで続ける作りが、AWS Lambda の再帰の検出で 16回目に止められたため)。終わらなかった分は、次の委員の操作、画面を開いたとき(poke_prepare)、または設定(setup_portal.sh)で、続きから進む。"""
    cqid = ev["cq"]; user = ev.get("user") or {"name": "system", "email": ""}; owner = new_id()
    remain = (lambda: context.get_remaining_time_in_millis() / 1000 - 10) if context is not None and hasattr(context, "get_remaining_time_in_millis") else (lambda t_end=time.time() + PREP_BUDGET: t_end - time.time())
    if not get("CQ", cqid) or not prep_lock(cqid, owner): return {"ok": False, "busy": True}
    rounds = 0; r = {}
    try:
        while True:
            if rounds and remain() < PREP_ROUND_SEC: break                 # 残りの時間で、1回分を終えられない
            t0 = time.time(); r = prepare_round(cqid, user); rounds += 1; prep_lock(cqid, owner)   # 印を取り直す(有効な時間を延ばす)
            if r.get("status") == "途中" and r.get("left"): continue
            if r.get("status") == "完了" and float((get("PREPKICK", cqid) or {}).get("t") or 0) > t0: continue   # この回の間に、委員の操作があった
            break
    finally:
        prep_unlock(cqid, owner)
    return {"ok": True, "status": r.get("status"), "left": r.get("left", 0), "rounds": rounds}


def fill_biblio(papers, cands, save=True, limit=30):
    """登録した論文の書誌(タイトル、著者、雑誌、発行年)。スクリーニングの候補に書誌がなく、論文の記録にもないとき、PubMed から取り、論文の記録に保存する。
    PubMed に接続できないとき、PubMed にない PMID のときは、空のままにする(取得を試みたことを記録し、同じ PMID を毎回は問い合わせない)。"""
    need = [p for p in papers if not (cands.get(p["pmid"]) or {}).get("authors") and not p.get("authors") and not p.get("biblio_tried")][:limit]
    if not need: return
    try: meta = pubmed_meta([p["pmid"] for p in need], timeout=8, tries=1)   # 画面の表示・登録の中で呼ぶため、待ち時間を短くする(取れないときは、次に表示するときに、もう一度試みる)
    except Exception as ex:
        print("fill_biblio:", type(ex).__name__, str(ex)[:200]); return
    for p in need:
        m = meta.get(p["pmid"]) or {}
        for k in ("authors", "journal", "year"):
            if m.get(k): p[k] = m[k]
        if m.get("title") and not p.get("title"): p["title"] = m["title"]
        p["biblio_tried"] = now()
        if p.get("cq") and p["pmid"] not in cands:   # スクリーニングの対象にない文献(PMID で登録した論文): 抄録を保存する(抄録から、研究特性と SR-5 の AI下書きを用意するため)
            ab = str(m.get("abstract") or "")[:6000]; p["abs_tried"] = now(); p["has_abstract"] = bool(ab)
            if ab: put("ABS", f"{p['cq']}#{p['pmid']}", {"abstract": ab})
        if save: put("PAPER", p["sk"], p)


def pdf_keys(cqid):
    """この CQ の、置き場にある PDF の一覧(キー)。置き場を読めないときは None(その場合、画面は登録の記録だけで判断する)。"""
    if not BUCKET: return None
    try:
        keys = set(); kw = {"Bucket": BUCKET, "Prefix": f"papers/{cqid}/"}
        while True:
            r = s3().list_objects_v2(**kw); keys |= {o["Key"] for o in r.get("Contents", [])}
            if not r.get("IsTruncated"): return keys
            kw["ContinuationToken"] = r["NextContinuationToken"]
    except Exception as ex:
        print("pdf_keys:", type(ex).__name__, str(ex)[:200]); return None


# ---------- 論文 PDF の用意(統括委員長) ----------
# 統括委員長の指示(2026-12-10):「不足してる論文はDLしてきてUPするからタイトルスクリーニング後に残る論文で自動でPDFとってこれない論文はリストして教えてください」
# 対象: タイトルスクリーニングの後に残る文献(AI の除外でも、委員の結果の除外でもない文献)と、「論文」に登録した文献。PMID ごとに数える(同じ文献が 2つの項目にあるときは、1件)。
# fetch.sh が、PubMed Central のオープンアクセスの論文の PDF を自動で取得して付け、残りを一覧(Excel)にして、共有ドライブに置く。統括委員長は、一覧の論文の PDF を、ファイル名「PMID.pdf」で、同じフォルダに置く。次の fetch.sh が、ポータルに付ける。
# PDF を付けても、「論文」への登録の状態は変わらない(スクリーニングの途中の文献は、時期③の対象・SR-5 の対象に数えない)。
PDF_SHARE_MAX = 100   # 1回の呼び出しで、ほかの項目にある PDF を写す件数の上限(続きは、次の呼び出し。1回の呼び出しを、API の時間の上限 29秒の内に収める)


def register_adopted(cqid, pmid, user, rs=None, cd=None):
    """二次スクリーニングの結果が採用で、統括委員長が用意した PDF が付いている文献を、「論文」に登録する(担当の委員が、同じ PDF を登録し直す作業をなくす)。戻り値: 登録したか"""
    cd = cd or get("CAND", f"{cqid}#{pmid}"); p = get("PAPER", paper_key(cqid, pmid))
    if not cd or not p or not p.get("prepared") or not p.get("s3_key"): return False
    if stage_result(cd, query("SCR", f"{cqid}#{pmid}#") if rs is None else rs, "s2")["decision"] != "採用": return False
    p.pop("prepared", None); p["registered_by"] = "二次スクリーニングの採用(用意済みの PDF)"; put("PAPER", p["sk"], p); bump(cqid)
    audit(user, "論文の登録", f"{cqid} / PMID {pmid}", "二次スクリーニングの結果が採用。統括委員長が用意した PDF で登録"); return True


def pdf_attach_copy(src_cq, dst_cq, pmid, user):
    """同じ文献の PDF が、ほかの項目にあるとき、この項目にも付ける(置き場の中で写す。本文の抽出の結果も写す)。"""
    sp = get("PAPER", paper_key(src_cq, pmid)); dp = get("PAPER", paper_key(dst_cq, pmid)); cd = get("CAND", f"{dst_cq}#{pmid}") or {}
    key = f"papers/{dst_cq}/{pmid}.pdf"; s3().copy_object(Bucket=BUCKET, Key=key, CopySource={"Bucket": BUCKET, "Key": sp["s3_key"]}, ContentType="application/pdf", MetadataDirective="REPLACE")
    if not dp: dp = {"cq": dst_cq, "pmid": pmid, "title": cd.get("title", "") or sp.get("title", ""), "status": "先に用意(PDF の添付)", "prepared": True, "registered_by": "", "chars": {}, "sk": paper_key(dst_cq, pmid)}
    dp.update({"s3_key": key, "pdf_by": disp(user), "pdf_at": now(), "pdf_source": f"項目 {src_cq} の PDF"})
    if sp.get("text_key") and not dp.get("text_source"):   # 抽出済みの本文も写す(段落の番号は、PMID で決まるため、同じ)
        tk = f"text/{dst_cq}/{pmid}.json"; s3().copy_object(Bucket=BUCKET, Key=tk, CopySource={"Bucket": BUCKET, "Key": sp["text_key"]})
        dp.update({k: sp[k] for k in ("status", "pages", "n_paragraphs", "sections", "text_source") if k in sp and (k != "status" or str(sp[k]).startswith("本文抽出済"))}); dp["text_key"] = tk
    put("PAPER", dp["sk"] if "sk" in dp else paper_key(dst_cq, pmid), {k: v for k, v in dp.items() if k not in ("pk", "sk", "updated_at")})


def pdf_targets(user=None, share=False, fill=0):
    """PDF を用意する文献の一覧。戻り値: {"targets": [PDF を入手する論文(PMID ごと)], "remain": 対象の文献の数, "with_pdf": PDF がある文献の数, "shared": 今回、ほかの項目から写した数, "by_cq": 項目ごとの件数, "pmcid_left": PMC の番号を確かめる前の文献の数, "share_left": ほかの項目から写す PDF の残り, "done": [PDF がある文献の書誌]}
    share: 同じ文献の PDF が、ほかの項目にあるとき、置き場の中で写す。fill: PMC の番号の記録がない文献を、PubMed に問い合わせる件数の上限。"""
    rows = {}; by_cq = []; dropped = []; pmc = {x["sk"]: x for x in query("PMCID")}; auto = {x["sk"]: x for x in query("PDFAUTO")}; titles = {}
    for c in in_plan_order(query("CQ")):
        cid = c["id"]; titles[cid] = c["title"]; cands, recs = screen_data(cid); papers = {p["pmid"]: p for p in query("PAPER", f"{cid}#")}; keys = pdf_keys(cid); keep = {}; out_ = []
        has = lambda p: bool(p and p.get("s3_key")) and (keys is None or p["s3_key"] in keys)
        for cd in cands:
            rs = recs.get(cd["pmid"], []); ai = (cd.get("ai_s1") or {}).get("decision", ""); r1 = stage_result(cd, rs, "s1")["decision"]; r2 = stage_result(cd, rs, "s2")["decision"]
            if "除外" in (r1, r2): continue   # 委員の結果が除外
            if ai == "除外" and not cd.get("direct") and not any((r.get(st) or {}).get("decision") in ("採用", "保留") for r in rs for st in ("s1", "s2")):   # AI の除外(委員が採用・保留と判定した文献は、残す)
                if has(papers.get(cd["pmid"])):   # PDF を付けた後に、AI の一次スクリーニング(下書き)が除外になった文献(規則の版を改めて、タイトルを判定し直したときに生じる)。統括委員長が、一覧で確かめる
                    a1 = cd.get("ai_s1") or {}; t_ = cd.get("ai_title") or {}
                    out_.append({"cq": cid, "cq_title": c["title"], **{k: str(cd.get(k) or "") for k in ("pmid", "title", "authors", "journal", "year")}, "reason": str(a1.get("reason") or ""), "basis": str(a1.get("basis") or ""),
                                    "by": ABS_BY if a1.get("by") == ABS_BY else PT_BY if a1.get("by") == PT_BY else "タイトルの介入語の規則" if t_.get("by") == "介入語の規則" else "AI のタイトルスクリーニング",
                                    "rule": str((cd.get("ai_abs") or {}).get("rule") or "") if a1.get("by") == ABS_BY else __import__("title_filter").PUBTYPE.get("版", "") if a1.get("by") == PT_BY else str(t_.get("rule") or ""),
                                    "at": str((cd.get("ai_abs") or {}).get("at") or "") if a1.get("by") == ABS_BY else str(cd.get("pt_at") or "") if a1.get("by") == PT_BY else str(t_.get("at") or "")})
                continue
            keep[cd["pmid"]] = (cd, ai or "AI の結果の記録前")
        for pm, p_ in papers.items():
            if not p_.get("prepared") and pm not in keep: keep[pm] = (p_, "「論文」に登録")
        dropped += [x for x in out_ if x["pmid"] not in keep]   # 「論文」に登録した文献は、AI の結果が除外でも、対象に残る(一覧に入れない)
        n_have = 0
        for pm, (cd, ai) in keep.items():
            r = rows.setdefault(pm, {"pmid": pm, "title": "", "authors": "", "journal": "", "year": "", "doi": "", "pmcid": "", "need": [], "have": [], "ai": []})
            for k in ("title", "authors", "journal", "year", "doi", "pmcid"): r[k] = r[k] or str(cd.get(k) or "")
            ok = has(papers.get(pm)); n_have += ok; (r["have"] if ok else r["need"]).append(cid)
            if ai not in r["ai"]: r["ai"].append(ai)
        by_cq.append({"cq": cid, "title": c["title"], "remain": len(keep), "with_pdf": n_have, "need": len(keep) - n_have})
    shared = 0
    if share and user:
        for r in rows.values():
            if r["have"] and r["need"] and shared < PDF_SHARE_MAX:
                for dst in list(r["need"]):
                    try: pdf_attach_copy(r["have"][0], dst, r["pmid"], user); r["need"].remove(dst); r["have"].append(dst); shared += 1; bump(dst)
                    except Exception as e: print("PDF を写せません", dst, r["pmid"], type(e).__name__, e)
        if shared: audit(user, "PDF の添付", f"{shared}件", "同じ文献の PDF を、ほかの項目から写した")
    todo = [r["pmid"] for r in rows.values() if r["need"] and not r["pmcid"] and r["pmid"] not in pmc]
    if fill and todo:   # PMC の番号(全文が PubMed Central にある論文)を、PubMed に問い合わせる。問い合わせた結果は、番号がない場合も記録する
        try: meta_ = pubmed_meta(todo[:fill], timeout=12, tries=1)
        except Exception: meta_ = None
        if meta_ is not None:
            for pm in todo[:fill]: pmc[pm] = put("PMCID", pm, {"pmcid": (meta_.get(pm) or {}).get("pmcid", ""), "at": now()})
            todo = todo[fill:]
    out = []
    for r in rows.values():
        if not r["need"]: continue
        r["pmcid"] = r["pmcid"] or (pmc.get(r["pmid"]) or {}).get("pmcid", ""); a = auto.get(r["pmid"]) or {}
        out.append({**{k: r[k] for k in ("pmid", "title", "authors", "journal", "year", "doi", "pmcid")}, "cqs": r["need"], "cq_titles": [titles[x] for x in r["need"]], "ai": "、".join(r["ai"]),
                    "auto": {"status": a.get("status", ""), "reason": a.get("reason", ""), "at": a.get("at", ""), "ver": int(a.get("ver") or 1), "tries": int(a.get("tries") or 0)}})
    order = {c: i for i, c in enumerate(titles)}; out.sort(key=lambda r: (order.get(r["cqs"][0], 99), int(r["pmid"])))
    # done: PDF がある文献(書誌だけ)。fetch.sh が、フォルダに残った PDF を、「PDF の登録済みの論文と同じ論文の PDF(重複)」か「対象の文献にない論文の PDF」かに、見分けるために使う
    return {"targets": out, "remain": len(rows), "with_pdf": sum(1 for r in rows.values() if not r["need"]), "shared": shared, "by_cq": by_cq, "pmcid_left": len(todo),
            "share_left": sum(len(r["need"]) for r in rows.values() if r["have"] and r["need"]),
            "done": [{k: r[k] for k in ("pmid", "title", "authors", "journal", "year", "doi")} for r in rows.values() if not r["need"]],
            "ai_excluded_with_pdf": sorted(dropped, key=lambda x: (order.get(x["cq"], 99), int(x["pmid"])))}


PDF_EXCLUDED_SHEET = "PDFがありAIが除外とした文献"   # 「PDFを入手する論文の一覧」のシートの名前(統括委員長の選択 2026-12-18「一覧を作る」)


def pdf_list_xlsx(d):
    """PDF を入手する論文の一覧(Excel)。統括委員長が、この一覧の論文の PDF をダウンロードし、ファイル名「PMID.pdf」で、共有ドライブのフォルダに置く。"""
    import io, openpyxl
    from openpyxl.styles import Alignment, Font
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "PDFを入手する論文"
    ws.append([f"PDF を入手する論文の一覧({now()[:16].replace('T', ' ')} 現在): {len(d['targets'])}件。対象の文献(タイトルスクリーニングの後に残る文献と、「論文」に登録した文献。PMID の重複を除く) {d['remain']}件のうち、PDF がある文献 {d['with_pdf']}件"])
    ws.append(["PDF を、このフォルダに保存してください(ファイル名は、保存したときの名前のままでよい。「保存するファイル名」の名前でも登録します)。次の ./fetch.sh が、PDF の中の DOI・タイトルで一覧と照合して、ポータルに付けます。付けた PDF は、「登録済み」のフォルダに移ります。"])
    head = ["番号", "PMID", "保存するファイル名", "CQ・FRQ", "著者", "発行年", "雑誌", "タイトル", "DOI", "PubMed", "PubMed Central(無料で読める全文)", "AI の一次スクリーニング", "自動取得の結果"]; ws.append(head)
    for c in ws[3]: c.font = Font(bold=True)
    for i, r in enumerate(d["targets"], 1):
        a = r.get("auto") or {}; res = (a.get("status", "") + (f" {a['tries']}回" if a.get("status") == "取得に失敗" and a.get("tries") else "") + (f"({a['reason']})" if a.get("reason") else "")) or ("PubMed Central に全文の登録なし(自動取得の対象外)" if not r["pmcid"] else "自動取得の前")
        ws.append([i, r["pmid"], f"{r['pmid']}.pdf", "、".join(r["cq_titles"]), r["authors"], r["year"], r["journal"], r["title"], (f"https://doi.org/{r['doi']}" if r["doi"] else ""), f"https://pubmed.ncbi.nlm.nih.gov/{r['pmid']}/",
                   (f"https://pmc.ncbi.nlm.nih.gov/articles/{r['pmcid']}/" if r["pmcid"] else ""), r["ai"], res])
        for col in (9, 10, 11):
            c = ws.cell(row=ws.max_row, column=col)
            if c.value: c.hyperlink = c.value; c.font = Font(underline="single")
    for col, w in zip("ABCDEFGHIJKLM", (6, 11, 16, 30, 24, 8, 22, 60, 30, 34, 40, 18, 36)): ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=4):
        for c in row: c.alignment = Alignment(vertical="top", wrap_text=c.column in (4, 8, 13))
    ws.freeze_panes = "A4"
    w2 = wb.create_sheet("項目ごとの件数"); w2.append(["CQ・FRQ", "対象の文献", "PDF がある文献", "PDF を入手する論文"])
    for c in w2[1]: c.font = Font(bold=True)
    for x in d["by_cq"]: w2.append([x["title"], x["remain"], x["with_pdf"], x["need"]])
    w2.append(["合計(同じ文献が 2つの項目にあるときは、項目ごとに数える)", sum(x["remain"] for x in d["by_cq"]), sum(x["with_pdf"] for x in d["by_cq"]), sum(x["need"] for x in d["by_cq"])])
    w2.column_dimensions["A"].width = 60
    for col in "BCD": w2.column_dimensions[col].width = 20
    ex = d.get("ai_excluded_with_pdf") or []; w3 = wb.create_sheet(PDF_EXCLUDED_SHEET)
    w3.append([f"統括委員長が PDF を付けた後に、AI の一次スクリーニング(下書き)が「除外」になった文献: {len(ex)}件(同じ文献が 2つの項目にあるときは、項目ごとに数える。PMID の重複を除くと {len({x['pmid'] for x in ex})}件)。担当の委員は、「スクリーニング・流れ図」の「AI 除外」で、採用または保留を選べます。"])
    w3.append(["番号", "CQ・FRQ", "PMID", "著者", "発行年", "雑誌", "タイトル", "AI の除外理由", "根拠の語句", "判定の方法", "規則の版", "判定の日時", "PubMed"])
    for c in w3[2]: c.font = Font(bold=True)
    for i, x in enumerate(ex, 1):
        w3.append([i, x["cq_title"], x["pmid"], x["authors"], x["year"], x["journal"], x["title"], x["reason"], x["basis"], x["by"], x["rule"], x["at"][:16].replace("T", " "), f"https://pubmed.ncbi.nlm.nih.gov/{x['pmid']}/"])
        c = w3.cell(row=w3.max_row, column=13); c.hyperlink = c.value; c.font = Font(underline="single")
    for col, w in zip("ABCDEFGHIJKLM", (6, 30, 11, 24, 8, 22, 60, 34, 30, 24, 12, 17, 34)): w3.column_dimensions[col].width = w
    for row in w3.iter_rows(min_row=3):
        for c in row: c.alignment = Alignment(vertical="top", wrap_text=c.column in (2, 7, 8, 9))
    w3.freeze_panes = "A3"
    buf = io.BytesIO(); wb.save(buf); return buf.getvalue()


TRIAL_WORDS = ["random*", "trial*", "controlled", "pilot", "phase"]   # タイトルにある、臨床試験を示す語(fetch.sh の表示の順に使う。採否には使わない)


def title_rule_check(c):
    """タイトルに CIPN の語(規則の「採用する語」)があり、タイトルに介入語(D 群)がない文献と、AI の一次スクリーニングの結果(下書き)の一覧(1つの項目)。
    介入が、検索式の語と別の語で書かれた可能性がある文献である(例: 運動の項目の resistance training)。AI が、タイトルスクリーニングで判定する(title_filter.lacks_intervention)。
    統括委員長が、AI の結果(採用候補、判定なし、除外と、その理由)を確かめる(統括委員長の選択 2026-12-20「一覧を作る」、指摘「人が決定するプロセスのすべてをAIが下書きしておくように指示したはず」)。
    入れない文献: 委員が採用または保留と判定した文献、委員が直接加えた文献、「論文」に登録した文献(いずれも、対象に残っている)。表示だけで、AI の結果も、委員の判定も、変えない。
    戻り値: {"cq", "title", "d": 介入語の表示, "rows": [{pmid, title, authors, journal, year, title_words: タイトルの CIPN の語, abstract_words: 抄録にある介入語, has_abstract, trial_words: タイトルの試験の語,
            animal_words: タイトルの除外する語, ai: AI の結果(採用候補 / 判定なし / 除外), reason: 除外理由, basis: 根拠の語句, by: 判定の方法}]}"""
    import title_filter as tf
    cid = c["id"]; cands, recs = screen_data(cid); reg = {p["pmid"] for p in query("PAPER", f"{cid}#") if not p.get("prepared")}; d = (tf.RULES.get("D") or {}).get(cid) or []; hit = []
    for cd in cands:
        if not d or cd.get("direct") or cd["pmid"] in reg or tf.hits_d(d, cd.get("title", "")): continue
        words = tf.hits(tf.TITLE["採用する語"], cd.get("title", ""))
        if not words or any((r.get(st) or {}).get("decision") in ("採用", "保留") for r in recs.get(cd["pmid"], []) for st in ("s1", "s2")): continue
        hit.append((cd, words))
    absd = ({a["sk"].split("#", 1)[1]: a.get("abstract", "") for a in query("ABS", f"{cid}#")} if len(hit) > 25 else {cd["pmid"]: (get("ABS", f"{cid}#{cd['pmid']}") or {}).get("abstract", "") for cd, _ in hit})
    rows = []
    for cd, words in hit:
        ab = str(absd.get(cd["pmid"]) or ""); a1 = cd.get("ai_s1") or {}; t_ = cd.get("ai_title") or {}
        rows.append({**{k: str(cd.get(k) or "") for k in ("pmid", "title", "authors", "journal", "year")}, "title_words": words, "abstract_words": tf.hits_d(d, ab), "has_abstract": bool(ab.strip()),
                     "trial_words": tf.hits(TRIAL_WORDS, cd.get("title", "")), "animal_words": tf.hits(tf.TITLE["除外する語"], cd.get("title", "")),
                     "ai": str(a1.get("decision") or ""), "reason": str(a1.get("reason") or ""), "basis": str(a1.get("basis") or ""),
                     "by": ABS_BY if a1.get("by") == ABS_BY else "" if a1.get("decision") != "除外" else PT_BY if a1.get("by") == PT_BY else "タイトルの介入語の規則(AI の判定の前)" if t_.get("by") == "介入語の規則" else "AI のタイトルスクリーニング"})
    return {"cq": cid, "title": c["title"], "d": (tf.RULES.get("D_表示") or {}).get(cid) or "、".join(w.rstrip("*") for w in d[:4]), "rows": rows}


def pdf_admin(method, parts, body, user):
    # GET  /admin/pdf-targets                 PDF を用意する文献の一覧と件数(統括委員会。fetch.sh が呼ぶ)
    # POST /admin/pdf-targets {"fill": n}     同じ文献の PDF を、ほかの項目から写し、PMC の番号を、PubMed に問い合わせる(n件まで)
    # POST /admin/pdf-results {"items": [{"pmid", "status", "reason", "ver"}]}   自動取得の結果を記録する(ver: 判定の版)
    # POST /admin/pdf-list                    一覧(Excel)を作り、受け取り用のアドレスを返す
    require(user, ROLE_ADMIN); sub = parts[1]
    if sub == "pdf-targets": return resp(200, pdf_targets(user, share=method == "POST", fill=min(int(body.get("fill") or 0), 200) if method == "POST" else 0))
    if sub == "pdf-results" and method == "POST":
        n = 0
        for it in body.get("items") or []:
            pm = re.sub(r"\D", "", str(it.get("pmid", "")))
            if pm: put("PDFAUTO", pm, {"status": str(it.get("status", ""))[:40], "reason": str(it.get("reason", ""))[:300], "pmcid": str(it.get("pmcid", ""))[:20], "ver": int(it.get("ver") or 1), "tries": int(it.get("tries") or 0), "at": now()}); n += 1
        return resp(200, {"saved": n})
    if sub == "pdf-list" and method == "POST":
        d = pdf_targets(user); key = "admin/PDFを入手する論文の一覧.xlsx"
        s3().put_object(Bucket=BUCKET, Key=key, Body=pdf_list_xlsx(d), ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        audit(user, "PDF を入手する論文の一覧の作成", "統括委員長の作業用", f"対象 {d['remain']}件、PDF がある文献 {d['with_pdf']}件、PDF を入手する論文 {len(d['targets'])}件")
        return resp(200, {"url": s3().generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": key}, ExpiresIn=900), "remain": d["remain"], "with_pdf": d["with_pdf"], "need": len(d["targets"]), "by_cq": d["by_cq"]})
    return resp(405, {"error": "方法が不正です"})


def paper_view(p, user, ai=None):
    """論文の記録を、画面に返す形にする。研究特性は、AI下書き、自分の承認、相手の承認(自分が承認した後だけ)、一致の有無。"""
    ok = p.get("chars_ok") or {}; me = user["pid"]; show = bool(set(user["groups"]) & ROLE_LEAD) or me in ok
    nm = labels(ok, {k: v.get("name", "") for k, v in ok.items()}) if ok else {}   # 承認した人(UID)の、表示用の氏名
    out = {k: v for k, v in p.items() if k != "chars_ok"}
    out.update({"chars_ai": ai, "chars_mine": (ok.get(me) or {}).get("chars"), "chars_ok_by": sorted(nm.values()), "chars_ok_me": me in ok, "chars_others": {nm[n]: v["chars"] for n, v in ok.items() if n != me} if show else {},
                "chars_state": "一致" if p.get("chars_agreed_by") else ("不一致" if len(ok) >= 2 else "")})
    return out


def pair_status(c, cands, recs):
    """この CQ・FRQ の記録を変更できる利用者(アカウントを登録した委員の記録の cqs)ごとの、判定を記録した文献の件数(一次・二次)。判定の内容は含めない。"""
    out = []
    for u in sorted(query("MEMBER"), key=lambda u: u.get("name", "")):
        if not accounts(u) or not is_assignee(u, c): continue
        mine = [r for cd in cands for r in recs.get(cd["pmid"], []) if r.get("reviewer") == u["sk"]]
        out.append({"name": u.get("name", ""), "s1_done": sum(1 for r in mine if (r.get("s1") or {}).get("decision")), "s2_done": sum(1 for r in mine if (r.get("s2") or {}).get("decision"))})
    return out


def search_todo(cqid):
    """まだ実行していない、決定済みの検索(式が確認済みで、案でないもの)。"""
    done = {r.get("plan_id") for r in query("SEARCH", f"{cqid}#")}
    return [s_ for s_ in ((get("SEARCHREF", cqid) or {}).get("plan") or []) if s_.get("confirmed") and not s_.get("proposal") and s_.get("id") not in done]


def run_search(ev):
    """検索計画(search_plan.json)の式・期間で PubMed を検索し、検索の記録と、スクリーニングの対象を登録する(scripts/run_search.py --run から呼ぶ。画面からは実行しない)。
    検索の記録の「検索者」は、プログラムと記す(委員が検索したと記さない)。
    取得した文献のタイトルと抄録に、AI の一次スクリーニングの規則(title_filter.json。統括委員長の指示 2026-11-30)を当て、結果(採用候補・保留・除外)を、下書きとして文献に付ける。判定の記録は、委員が行う。"""
    import pubmed
    cqid = ev["cq"]; user = ev["user"]; who = user.get("name") or user.get("email", ""); out = []
    try:
        for s_ in search_todo(cqid):
            term = s_["full_query"]; n = pubmed.esearch(term)["count"]; ids = []
            for st in range(0, min(n, pubmed.ESEARCH_MAX), 500): ids += pubmed.esearch(term, retstart=st, retmax=500)["ids"]
            have = {x["pmid"] for x in query("CAND", f"{cqid}#")}; meta = pubmed.fetch([i for i in ids if i not in have])
            sid = new_id(); today = (datetime.datetime.utcnow() + datetime.timedelta(hours=9)).strftime("%Y-%m-%d")
            put("SEARCH", f"{cqid}#{sid}", {"cq": cqid, "id": sid, "plan_id": s_["id"], "database": "PubMed", "date": today, "searcher": "プログラム(検索計画の式と期間)", "period": f"{s_.get('start', '')}〜{s_.get('end', '')}", "query": term, "hits": n,
                                           "note": str(s_.get("formula_kind", "")), "created_by": who})
            audit(user, "検索の実行", cqid, f"PubMed {today} {n}件 期間 {s_.get('start', '')}〜{s_.get('end', '')} 式: {term}"[:1000])
            r = import_candidates(user, cqid, "検索(PubMed)", [{"pmid": i, **meta.get(i, {}), **({"ai_s1": ai_screen(cqid, meta[i])} if i in meta else {})} for i in ids], search_id=sid) or {"added": 0, "duplicates": 0, "error": f"対象が {MAX_CANDS}件を超えるため、登録を見送りました"}
            out.append({"plan_id": s_["id"], "hits": n, **r})
        put("SEARCHRUN", cqid, {"cq": cqid, "status": "完了", "by": who, "at": now(), "results": out})
    except Exception as e:
        put("SEARCHRUN", cqid, {"cq": cqid, "status": "失敗", "by": who, "at": now(), "error": f"{type(e).__name__}: {e}"[:300], "results": out})
    return {"ok": True}


def ai_module():
    """AI の下書きの部品(draft45)に、ポータルに記録したモデル(ai_model_select が、実際に呼んで確かめたもの)を設定して返す。"""
    import draft45
    m = get("AIMODEL", "current") or {}
    if m.get("model"): draft45.configure(m["model"], m.get("mode", "A"))
    return draft45


def ai_model_select(user, candidates, discover=False):
    """AI の下書き(タイトルスクリーニング、SR-5、SR-8、EtD)に使うモデルを決めて記録する。候補(このアカウントとリージョンで呼べるモデルの ID。setup_portal.sh が、AWS の一覧から作る。
    discover のときは、ポータルの側で、AWS の一覧から作る)を順に、実際に 1回呼んで確かめ、最初に応答したものを記録する。モデルの ID を、推測で決めない。"""
    import draft45, ai_models
    cands = [x for x in dict.fromkeys(str(c).strip() for c in (candidates or [])) if re.fullmatch(r"[A-Za-z0-9.:/_-]{3,200}", x)][:ai_models.MAX_TRY]
    if not cands and discover:
        try: cands = ai_models.discover(boto3.client("bedrock"))[:ai_models.MAX_TRY]
        except Exception as ex: return {"model": "", "tried": [], "error": f"AWS のモデルの一覧の取得に失敗: {type(ex).__name__}: {ex}"[:300]}
    if not cands: return {"model": "", "tried": [], "error": "候補は 0件です"}
    tried = []
    for mid in cands:
        for mode in draft45.MODES:
            try:
                got = draft45.check_model(mid, mode)
            except Exception as ex:
                tried.append({"model": mid, "mode": mode, "error": f"{type(ex).__name__}: {ex}"[:300]})
                if type(ex).__name__ not in ("ValidationException", "Truncated"): break   # 呼び出しの形が合わない(ValidationException)か、応答が途切れたときだけ、もう一方の形で確かめる
                continue
            rec = put("AIMODEL", "current", {"model": mid, "mode": mode, "checked": got, "at": now(), "by": user.get("name") or user.get("email", "")})
            audit(user, "AI のモデルの記録", "", f"{mid}(呼び出しの形 {mode})。実際に呼び、タイトルスクリーニングの形式の応答を確かめた")
            return {"model": rec["model"], "mode": mode, "tried": tried}
    return {"model": "", "tried": tried, "error": "全ての候補で、応答の取得に失敗しました"}


def ai_screen(cqid, m, ai_title=None, ai_abs=None):
    """AI の一次スクリーニングの結果(下書き)。タイトルスクリーニングで除外(タイトルに検索式の介入語も CIPN の語もない、または、タイトルから適格基準外が明確)なら「除外」。
    それ以外は、タイトルと抄録が論理式に当たれば「採用候補」。当たらない文献は、AI が抄録を読んだ結果(ai_abs。採用候補 / 除外。統括委員長の選択 2026-12-21「下書きを付ける」)。
    AI の抄録の判定の記録がない文献(抄録がない文献、AI の判定の前の文献、AI が検めを通る結果を返さなかった文献)は「判定なし」。判定の記録は、委員が行う。"""
    import title_filter
    dx = title_filter.lacks_intervention(cqid, m.get("title", ""))   # 介入語の規則は、現在の D 群で照合する(記録した結果でなく)
    if dx: return {"decision": "除外", "reason": dx["reason"], "stage": "タイトル", "basis": dx["basis"], "matched": {}}
    if (ai_title or {}).get("decision") == "除外" and ai_title.get("by") != "介入語の規則":
        return {"decision": "除外", "reason": ai_title.get("reason", ""), "stage": "タイトル", "basis": ai_title.get("basis", ""), "matched": {}}
    px = title_filter.pubtype_excluded(m.get("pubtypes"))   # PubMed の出版の種類が Editorial・Comment・News の文献(統括委員長の選択 2026-12-22)。タイトルスクリーニングで除外されなかった文献に当てる
    if px: return {"decision": "除外", "reason": px["reason"], "stage": PT_STAGE, "basis": px["basis"], "matched": {}, "by": PT_BY}
    r = title_filter.screen(cqid, m.get("title", ""), m.get("abstract", "")); matched = {g: v for g, v in r["matched"].items() if v}
    a = ai_abs or {}   # AI の抄録の判定は、いまの版の記録で、いまの抄録を読んだ結果だけを使う
    valid = a.get("decision") in ("採用候補", "除外") and a.get("rule") == title_filter.ABSTRACT.get("版", "") and a.get("abs") == title_filter.abs_key(m.get("abstract", ""))
    # タイトルに介入語がない文献は、論理式に当たっても(抄録に介入語がある)、AI が抄録を読んだ結果を使う(統括委員長の選択 2026-12-21「AI が抄録を読む」)。AI の判定の前は、論理式の印のまま
    if valid and (r["decision"] != "採用候補" or title_without_d(cqid, m.get("title", ""))):
        return {"decision": a["decision"], "reason": a.get("reason", ""), "stage": "抄録", "basis": a.get("basis", ""), "matched": matched, "by": ABS_BY}
    return {"decision": r["decision"], "reason": "", "stage": "抄録" if r["decision"] == "採用候補" else "", "basis": "", "matched": matched}


ABS_BY = "AI の抄録の判定"   # ai_s1 の by: AI が抄録を読んで付けた結果(論理式の印と区別する)
PT_BY = "出版の種類の規則"; PT_STAGE = "出版の種類"   # ai_s1 の by と stage: PubMed の出版の種類(Editorial・Comment・News)による除外の下書き(プログラムの照合。AI のモデルを呼ばない)
PT_BATCH = 400   # 1回の呼び出しで、PubMed に出版の種類を問い合わせる文献の数


def pubtype_round(user, limit=PT_BATCH):
    """AI の結果が除外でない文献(データベース検索の文献)のうち、PubMed の出版の種類の記録がない文献の、出版の種類を PubMed から取得して記録し、AI の一次スクリーニングの結果を作り直す
    (統括委員長の選択 2026-12-22「Editorial・Comment・News」)。1回に limit 件まで。残りがなくなるまで、setup_portal.sh が繰り返し呼ぶ。
    戻り値: {"fetched": 記録した文献の数(PMID), "left": 残りの文献の数(PMID), "no_type": PubMed の書誌に出版の種類の記録が 0件だった文献の数, "excluded": [この回に、出版の種類の規則で除外の下書きになった文献]}。
    PubMed から取得できないときは、記録しない(error)。"""
    need = {}; titles = {}
    for c in in_plan_order(query("CQ")):
        titles[c["id"]] = c["title"]
        for cd in query("CAND", f"{c['id']}#"):
            if cd.get("source") in DB_SOURCES and cd.get("title") and not cd.get("pt_at") and (cd.get("ai_s1") or {}).get("decision") != "除外": need.setdefault(cd["pmid"], []).append((c["id"], cd))
    pmids = sorted(need, key=lambda x: (len(x), x))[:max(1, int(limit))]
    if not pmids: return {"fetched": 0, "left": 0, "no_type": 0, "excluded": []}
    try: meta = pubmed_meta(pmids)
    except Exception as e: return {"fetched": 0, "left": len(need), "excluded": [], "error": f"PubMed からの取得に失敗しました({type(e).__name__})。時間をおいて、もう一度実行してください"}
    excluded = []; changed = set()
    for pm in pmids:
        types = [str(t)[:80] for t in ((meta.get(pm) or {}).get("pubtypes") or [])][:20]
        for cqid, cd in need[pm]:
            ab = (get("ABS", f"{cqid}#{pm}") or {}).get("abstract", "")
            new = ai_screen(cqid, {"title": cd["title"], "abstract": ab, "pubtypes": types}, cd.get("ai_title"), cd.get("ai_abs"))
            table().update_item(Key={"pk": "CAND", "sk": f"{cqid}#{pm}"}, UpdateExpression="SET pubtypes = :p, pt_at = :t, ai_s1 = :a", ExpressionAttributeValues={":p": types, ":t": now(), ":a": new})
            if new != (cd.get("ai_s1") or {}): changed.add(cqid)
            if new.get("by") == PT_BY:
                excluded.append({"cq": cqid, "cq_title": titles.get(cqid, ""), **{k: str(cd.get(k) or "") for k in ("pmid", "title", "authors", "journal", "year")}, "types": types, "basis": new["basis"], "before": (cd.get("ai_s1") or {}).get("decision", ""), "has_abstract": bool(cd.get("has_abstract"))})
    for cqid in changed: bump(cqid)
    audit(user, "出版の種類の取得(PubMed)", f"{len(pmids)}件", f"出版の種類の規則で、除外の下書きになった文献 {len(excluded)}件(項目ごとに数えた件数)")
    return {"fetched": len(pmids), "left": len(need) - len(pmids), "no_type": sum(1 for pm in pmids if not (meta.get(pm) or {}).get("pubtypes")), "excluded": excluded}


def title_without_d(cqid, title):
    """タイトルに、この項目の検索式の介入語(D 群)がない文献か(タイトルの CIPN の語で、タイトルスクリーニングを通った文献)。この文献は、抄録に介入語が出るだけで、論理式に当たる
    (本番の出力 2026-12-21: 少なくとも 178件が、語の照合だけで採用候補になった。例: PMID 35945582 は、抄録の "experiential exercises" が、運動の語に当たった)。"""
    import title_filter
    d = (title_filter.RULES.get("D") or {}).get(cqid) or []
    return bool(d) and not title_filter.hits_d(d, title)


TITLE_BATCH = 40   # 1回の AI の呼び出しで判定するタイトルの数


def title_todo(cqid):
    """タイトルスクリーニング(AI)がまだの文献。規則の版(title_filter.json の「版」)が変わったときは、以前の版で判定した文献も、判定し直す。"""
    tf = __import__("title_filter"); ver = tf.TITLE.get("版", "")
    stale = lambda c: c["ai_title"].get("by") == "介入語の規則" and not tf.lacks_intervention(cqid, c["title"])   # 介入語の規則で除外した記録がある文献のうち、いまの規則では除外の対象の外の文献(D 群の語、照合の方法、CIPN の語の扱いが変わった): AI が判定する
    return [c for c in query("CAND", f"{cqid}#") if c.get("source") in DB_SOURCES and c.get("title") and (not c.get("ai_title") or (c["ai_title"].get("rule", "") != ver) or stale(c))]


TITLE_PARALLEL = 4   # 1回の呼び出しで、同時に判定する回数の上限(文献が多い項目だけ。1回は TITLE_BATCH 件)
TRANSIENT = ("ThrottlingException", "TooManyRequestsException", "ServiceUnavailableException", "ModelTimeoutException", "ModelNotReadyException", "InternalServerException", "ReadTimeoutError", "ConnectTimeoutError", "EndpointConnectionError")   # 混雑・一時的な誤り


def title_round(cqid, user):
    """タイトルスクリーニング(AI)を、1回分だけ進める(最大 TITLE_PARALLEL 回を同時に判定。各 TITLE_BATCH 件)。戻り値: 状態の記録(AISCR。status: 途中 / 完了 / 失敗)。
    この関数は、自分自身を呼んで続けることをしない。続きは、呼び出し側(setup_portal.sh)が、残りがなくなるまで繰り返し呼ぶ
    (2026-12-02: 自分自身を呼んで続ける作りが、AWS Lambda の再帰の検出で 16回目に止められ、文献が多い項目が 600件で止まったため)。
    混雑(一時的な誤り)のときは、次から 1回ずつ判定する。1回ずつでも 3回続けて混雑のときは、失敗として記録する(残りは、次の実行で続ける)。"""
    import title_filter, time, concurrent.futures as cf
    c = get("CQ", cqid); st = get("AISCR", cqid) or {}; prev = int(st.get("done", 0))
    try:
        draft45 = ai_module(); todo = title_todo(cqid)
        if todo:
            single = bool(st.get("single")) and st.get("status") == "途中"; busy = int(st.get("busy", 0)) if st.get("status") == "途中" else 0
            par = 1 if single else min(TITLE_PARALLEL, 1 if len(todo) <= TITLE_BATCH * 4 else 2 if len(todo) <= TITLE_BATCH * 10 else TITLE_PARALLEL)
            batches = [todo[k:k + TITLE_BATCH] for k in range(0, len(todo), TITLE_BATCH)][:par]; t0 = time.time()
            def one(batch):   # タイトルに、検索式の介入語(D 群)、または CIPN の語がある文献を、AI が判定する(どちらもない文献は、介入語の規則で除外。AI のモデルを呼ばない)
                ask = [cd for cd in batch if not title_filter.lacks_intervention(cqid, cd["title"])]
                try: return batch, (draft45.screen_titles(intervention_of(c["title"]), title_filter.TITLE, [{"pmid": cd["pmid"], "title": cd["title"], "terms": title_filter.title_terms(cd["title"])} for cd in ask]) if ask else {}), None
                except Exception as ex: return batch, None, ex
            if len(batches) == 1: results = [one(batches[0])]
            else:
                with cf.ThreadPoolExecutor(len(batches)) as pool: results = list(pool.map(one, batches))
            done = 0; errs = []
            for batch, out, err in results:
                if err is not None: errs.append(err); continue
                for cd in batch:
                    dx = title_filter.lacks_intervention(cqid, cd["title"])
                    t = {**(dx or title_filter.check_title_result(cd["title"], out.get(cd["pmid"]) or {})), "model": "" if dx else draft45.model_id(), "rule": title_filter.TITLE.get("版", ""), "at": now()}
                    ab = (get("ABS", f"{cqid}#{cd['pmid']}") or {}).get("abstract", "")
                    table().update_item(Key={"pk": "CAND", "sk": f"{cqid}#{cd['pmid']}"}, UpdateExpression="SET ai_title = :t, ai_s1 = :a", ExpressionAttributeValues={":t": t, ":a": ai_screen(cqid, {"title": cd["title"], "abstract": ab, "pubtypes": cd.get("pubtypes")}, t, cd.get("ai_abs"))})
                done += len(batch)
            if done: bump(cqid)
            rec = {"cq": cqid, "status": "途中", "done": prev + done, "left": len(todo) - done, "at": now(), "sec": int(time.time() - t0), "parallel": len(batches), "single": single or bool(errs), "busy": (busy + 1) if errs and not done else 0,
                   "error": f"{type(errs[0]).__name__}: {errs[0]}"[:300] if errs else ""}
            if errs and (not all(type(e).__name__ in TRANSIENT for e in errs) or (len(batches) == 1 and rec["busy"] >= 3)): rec["status"] = "失敗"
            if rec["left"] or rec["status"] == "失敗": return put("AISCR", cqid, rec)
            st = rec
        n = sum(1 for cd in query("CAND", f"{cqid}#") if (cd.get("ai_title") or {}).get("decision") == "除外")
        if st.get("done") and st.get("status") != "完了": audit(user, "AI のタイトルスクリーニング", cqid, f"判定 {st.get('done')}件、うちタイトルから除外とした文献 {n}件(下書き。判定は委員が記録する)。モデル {draft45.model_id()}")
        return put("AISCR", cqid, {"cq": cqid, "status": "完了", "done": int(st.get("done", 0)), "left": 0, "at": now(), "sec": int(st.get("sec") or 0), "parallel": int(st.get("parallel") or 1)})
    except Exception as ex:
        return put("AISCR", cqid, {"cq": cqid, "status": "失敗", "error": f"{type(ex).__name__}: {ex}"[:300], "done": prev, "left": len(title_todo(cqid)), "at": now()})


ABS_BATCH = 8      # 1回の AI の呼び出しで判定する抄録の数
ABS_PARALLEL = 4   # 1回の呼び出しで、同時に判定する回数の上限
ABS_TRIES = 2      # AI が、検めを通る結果を返さなかった文献を、判定する回数の上限(この回数の後は「判定なし」のまま、担当の委員が判定する)
ABS_CHARS = 6000   # AI に渡す抄録の長さの上限(抄録の記録の上限と同じ)


def abs_todo(cqid):
    """AI の抄録の判定がまだの文献: タイトルスクリーニングを通り(現在の版の記録があり、除外でない)、抄録がある文献のうち、(1) タイトルと抄録が論理式に当たらない文献(AI の結果が「判定なし」)と、
    (2) タイトルに介入語がなく、論理式(抄録の語)だけで採用候補になっている文献(統括委員長の選択 2026-12-21「AI が抄録を読む」)。
    AI が、検めを通る結果を ABS_TRIES 回返さなかった文献は、入れない。規則の版(title_filter.json の「抄録の判定」の「版」)が変わったとき、抄録が変わったときは、判定し直す
    (その記録は、ai_screen が使わず、AI の結果が「判定なし」に戻るため、ここに入る)。"""
    tf = __import__("title_filter"); tver = tf.TITLE.get("版", ""); ver = tf.ABSTRACT.get("版", "")
    def need(c):
        t = c.get("ai_title") or {}; a = c.get("ai_abs") or {}
        if not t or t.get("rule", "") != tver or t.get("decision") == "除外" or tf.lacks_intervention(cqid, c["title"]): return False   # タイトルスクリーニングの前、または、タイトルから除外
        s1 = c.get("ai_s1") or {}; by_formula = s1.get("decision") == "採用候補" and s1.get("by") != ABS_BY and title_without_d(cqid, c["title"])
        if not (s1.get("decision") == "判定なし" or by_formula) or not c.get("has_abstract"): return False
        return not (a.get("rule") == ver and a.get("decision") == "判定なし" and int(a.get("tries") or 0) >= ABS_TRIES)
    return [c for c in query("CAND", f"{cqid}#") if c.get("source") in DB_SOURCES and c.get("title") and need(c)]


def abs_round(cqid, user):
    """AI の抄録の判定を、1回分だけ進める(最大 ABS_PARALLEL 回を同時に判定。各 ABS_BATCH 件)。戻り値: 状態の記録(AIABS。status: 途中 / 完了 / 失敗)。
    作りは、title_round と同じ(自分自身を呼んで続けることをしない。続きは、setup_portal.sh が、残りがなくなるまで繰り返し呼ぶ。混雑のときは、次から 1回ずつ判定する)。
    AI の結果は、title_filter.check_abstract_result で検める。結果は下書きで、判定は委員が記録する。"""
    import title_filter as tf, time, concurrent.futures as cf
    c = get("CQ", cqid); st = get("AIABS", cqid) or {}; prev = int(st.get("done", 0)); ver = tf.ABSTRACT.get("版", "")
    try:
        draft45 = ai_module(); todo = abs_todo(cqid)
        if todo:
            single = bool(st.get("single")) and st.get("status") == "途中"; busy = int(st.get("busy", 0)) if st.get("status") == "途中" else 0
            batches = [todo[k:k + ABS_BATCH] for k in range(0, len(todo), ABS_BATCH)][:1 if single else ABS_PARALLEL]; t0 = time.time()
            absd = {cd["pmid"]: str((get("ABS", f"{cqid}#{cd['pmid']}") or {}).get("abstract", "")) for batch in batches for cd in batch}
            READ = (ValueError, draft45.Truncated)   # AI の応答を読み取れない(形式の誤り、応答が途中で切れた)。AI を使えない誤り(権限、混雑など)とは、分けて扱う
            ask_ai = lambda items: draft45.screen_abstracts(intervention_of(c["title"]), tf.TITLE, items)
            def one(batch):
                ask = [{"pmid": cd["pmid"], "title": cd["title"], "abstract": absd[cd["pmid"]][:ABS_CHARS]} for cd in batch if absd[cd["pmid"]].strip()]
                if not ask: return batch, {}, None
                try: return batch, ask_ai(ask), None
                except READ as ex0:   # 応答を読み取れないときは、1件ずつ判定する。それでも読み取れない文献は、「判定なし」として記録する(ABS_TRIES 回まで)。1件の文献のために、項目の全体を失敗にしない(本番の出力 2026-12-21)
                    if len(ask) == 1: return batch, {ask[0]["pmid"]: {"unreadable": f"{type(ex0).__name__}: {ex0}"[:200]}}, None
                    out = {}
                    for it in ask:
                        try: out.update(ask_ai([it]))
                        except READ as ex: out[it["pmid"]] = {"unreadable": f"{type(ex).__name__}: {ex}"[:200]}
                        except Exception as ex: return batch, None, ex
                    return batch, out, None
                except Exception as ex: return batch, None, ex
            if len(batches) == 1: results = [one(batches[0])]
            else:
                with cf.ThreadPoolExecutor(len(batches)) as pool: results = list(pool.map(one, batches))
            done = 0; errs = []
            for batch, out, err in results:
                if err is not None: errs.append(err); continue
                for cd in batch:
                    ab = absd[cd["pmid"]]; key = tf.abs_key(ab); old = cd.get("ai_abs") or {}; same = old.get("rule") == ver and old.get("abs") == key
                    if ab.strip(): a = {**tf.check_abstract_result(cd["title"], ab, out.get(cd["pmid"]) or {}), "tries": (int(old.get("tries") or 0) if same else 0) + 1}
                    else: a = {"decision": "判定なし", "criterion": 0, "reason": "", "basis": "", "note": "抄録の記録なし", "tries": ABS_TRIES}
                    a = {**a, "model": draft45.model_id(), "rule": ver, "abs": key, "at": now()}
                    table().update_item(Key={"pk": "CAND", "sk": f"{cqid}#{cd['pmid']}"}, UpdateExpression="SET ai_abs = :b, ai_s1 = :a", ExpressionAttributeValues={":b": a, ":a": ai_screen(cqid, {"title": cd["title"], "abstract": ab, "pubtypes": cd.get("pubtypes")}, cd.get("ai_title"), a)})
                done += len(batch)
            if done: bump(cqid)
            rec = {"cq": cqid, "status": "途中", "done": prev + done, "left": len(abs_todo(cqid)) if done else len(todo), "at": now(), "sec": int(time.time() - t0), "parallel": len(batches), "single": single or bool(errs), "busy": (busy + 1) if errs and not done else 0,
                   "error": f"{type(errs[0]).__name__}: {errs[0]}"[:300] if errs else ""}
            if errs and (not all(type(e).__name__ in TRANSIENT for e in errs) or (len(batches) == 1 and rec["busy"] >= 3)): rec["status"] = "失敗"
            if rec["left"] or rec["status"] == "失敗": return put("AIABS", cqid, rec)
            st = rec
        if st.get("done") and st.get("status") != "完了":
            n = {k: 0 for k in ("採用候補", "除外", "判定なし")}
            for cd in query("CAND", f"{cqid}#"):
                a = cd.get("ai_abs") or {}
                if a.get("rule") == ver and a.get("decision") in n: n[a["decision"]] += 1
            audit(user, "AI の抄録の判定", cqid, f"AI が抄録を読んだ文献 {sum(n.values())}件: 採用候補 {n['採用候補']}件、除外 {n['除外']}件、判定なし {n['判定なし']}件(下書き。判定は委員が記録する)。モデル {draft45.model_id()}")
        return put("AIABS", cqid, {"cq": cqid, "status": "完了", "done": int(st.get("done", 0)), "left": 0, "at": now(), "sec": int(st.get("sec") or 0), "parallel": int(st.get("parallel") or 1)})
    except Exception as ex:
        return put("AIABS", cqid, {"cq": cqid, "status": "失敗", "error": f"{type(ex).__name__}: {ex}"[:300], "done": prev, "left": len(abs_todo(cqid)), "at": now()})


def run_abs_screen(ev):
    """AI の抄録の判定を、残りがなくなるか、失敗するまで、同じ実行の中で繰り返す(手元の実行とテスト用。AWS では、setup_portal.sh が abs_round を 1回分ずつ呼ぶ)。"""
    while True:
        st = abs_round(ev["cq"], ev.get("user") or {"name": "system", "email": ""})
        if st.get("status") != "途中": return {"ok": True}


def run_title_screen(ev):
    """タイトルスクリーニング(AI)を、残りがなくなるか、失敗するまで、同じ実行の中で繰り返す(手元の実行とテスト用。AWS では、setup_portal.sh が title_round を 1回分ずつ呼ぶ)。"""
    while True:
        st = title_round(ev["cq"], ev.get("user") or {"name": "system", "email": ""})
        if st.get("status") != "途中": return {"ok": True}


def ai_screen_all(user):
    """登録済みの文献(データベース検索の文献)の AI の一次スクリーニングを、現在の規則でやり直す(検索はやり直さない)。委員の判定の記録は変えない。
    タイトルスクリーニングがまだの文献の数(title_pending)と、AI の抄録の判定がまだの文献の数(abs_pending)を返す。AWS では、タイトルスクリーニングと抄録の判定を始めない
    (setup_portal.sh が、POST /admin/title-screen と POST /admin/abstract-screen を、残りがなくなるまで繰り返し呼ぶ)。"""
    out = {}
    for c in in_plan_order(query("CQ")):
        cqid = c["id"]; absd = {a["sk"].split("#", 1)[1]: a.get("abstract", "") for a in query("ABS", f"{cqid}#")}; n = {"採用候補": 0, "判定なし": 0, "除外": 0}; changed = 0
        for cd in query("CAND", f"{cqid}#"):
            if cd.get("source") not in DB_SOURCES or not cd.get("title"): continue
            new = ai_screen(cqid, {"title": cd.get("title", ""), "abstract": absd.get(cd["pmid"], ""), "pubtypes": cd.get("pubtypes")}, cd.get("ai_title"), cd.get("ai_abs"))
            n[new["decision"]] += 1
            if new != (cd.get("ai_s1") or {}):
                table().update_item(Key={"pk": "CAND", "sk": f"{cqid}#{cd['pmid']}"}, UpdateExpression="SET ai_s1 = :a", ExpressionAttributeValues={":a": new}); changed += 1
        if changed: bump(cqid)
        pending = len(title_todo(cqid))
        who = {"cq": cqid, "user": {"name": user.get("name", ""), "email": user.get("email", ""), "groups": list(user.get("groups", []))}}
        if pending and not FUNCTION: run_title_screen(who)   # 手元の実行とテスト。AWS では、setup_portal.sh が POST /admin/title-screen を繰り返し呼ぶ(関数が自分自身を呼ばない)
        abs_pending = len(abs_todo(cqid))   # AI の抄録の判定がまだの文献(タイトルスクリーニングが済んだ文献のうち)
        if abs_pending and not FUNCTION: run_abs_screen(who)   # 手元の実行とテスト。AWS では、setup_portal.sh が POST /admin/abstract-screen を繰り返し呼ぶ
        if sum(n.values()): out[cqid] = {"title": c["title"], **n, "changed": changed, "title_pending": pending, "abs_pending": abs_pending}
    return out


def redo_sr(user, version, old_queries=None):
    """SR のやり直し(統括委員長の指示 2026-11-30: 11月30日付で再SR)。プログラムが登録した検索の記録と、データベース検索の文献を除き、現在の検索式・規則で検索し直せる状態にする。
    版(version)ごとに 1回だけ行う(同じ版で、もう一度は除かない)。
    プログラムが登録した検索の記録: ポータルが実行した検索(plan_id がある)、検索計画の式(old_queries。現在の式と、以前の式)と同じ式の記録、取り込みのスクリプトが付けた備考がある記録(以前、保存した結果を取り込んだもの)。
    除く文献: データベース検索の文献のうち、残す検索の記録(委員が記録した検索)に付いていないもの。
    除かないもの: 委員の判定がある文献、「論文」に登録済みの文献、委員が追加した文献(ハンドサーチなど、データベース検索でない出典)、委員が記録した検索と、その検索に付けた文献。"""
    version = str(version or "").strip()
    if not version: return {"error": "版を指定してください"}
    cur = get("SRMETA", "version") or {}
    if cur.get("version") == version: return {"version": version, "reset": False, "at": cur.get("at", "")}
    norm = lambda q: re.sub(r"\s+", " ", str(q or "")).strip()
    olds = {norm(q) for q in (old_queries or []) if norm(q)}
    by_plan = lambda r: (bool(r.get("plan_id")) or any(norm(r.get("query")) == q or norm(r.get("query")).startswith(f"({q}) AND (") for q in olds)   # 式に、検索期間の条件が続く形も同じ式とする
                         or bool(re.search(r"式の出典: .*開始日の根拠: .*検索日時 \d{4}-\d{2}-\d{2}", str(r.get("note", "")))))                                  # 取り込みのスクリプト(run_search.py --import)が付けた備考
    out = {}; tot = {"searches": 0, "removed": 0, "kept": 0, "member_searches": 0}
    for c in in_plan_order(query("CQ")):
        cqid = c["id"]; judged = {r["pmid"] for r in query("SCR", f"{cqid}#")}; allp = query("PAPER", f"{cqid}#"); papers = {p["pmid"] for p in member_papers(allp)}; prep = {p["pmid"]: p for p in allp if p.get("prepared")}
        allsr = query("SEARCH", f"{cqid}#"); srch = [r for r in allsr if by_plan(r)]; sids = {r["id"] for r in srch}; member_sids = {r["id"] for r in allsr} - sids
        cands = [cd for cd in query("CAND", f"{cqid}#") if cd.get("source") in DB_SOURCES and cd.get("search_id") not in member_sids]
        keep = [cd for cd in cands if cd["pmid"] in judged or cd["pmid"] in papers or cd.get("final")]; drop = [cd for cd in cands if cd not in keep]
        imps = [r for r in query("SCRIMP", f"{cqid}#") if r.get("source") in DB_SOURCES and r.get("search_id") not in member_sids]
        tot["member_searches"] += len(member_sids)
        if not (srch or drop or imps or get("SEARCHRUN", cqid) or get("AISCR", cqid) or get("AIABS", cqid) or get("PREP", cqid)): continue
        with table().batch_writer() as bw:
            for r in srch: bw.delete_item(Key={"pk": "SEARCH", "sk": r["sk"]})
            for r in imps: bw.delete_item(Key={"pk": "SCRIMP", "sk": r["sk"]})
            for cd in drop: bw.delete_item(Key={"pk": "CAND", "sk": f"{cqid}#{cd['pmid']}"}); bw.delete_item(Key={"pk": "ABS", "sk": f"{cqid}#{cd['pmid']}"})
            for cd in drop:   # 除いた文献について、先に用意した記録(「論文」の行と、AI下書き)も除く
                if cd["pmid"] in prep:
                    bw.delete_item(Key={"pk": "PAPER", "sk": prep[cd["pmid"]]["sk"]})
                    for o in c.get("outcomes") or []: bw.delete_item(Key={"pk": "F45", "sk": f45_key(cqid, cd["pmid"], o, "AI")})
            bw.delete_item(Key={"pk": "SEARCHRUN", "sk": cqid}); bw.delete_item(Key={"pk": "AISCR", "sk": cqid}); bw.delete_item(Key={"pk": "AIABS", "sk": cqid}); bw.delete_item(Key={"pk": "PREP", "sk": cqid})
        bump(cqid); out[cqid] = {"title": c["title"], "searches": len(srch), "removed": len(drop), "kept": len(keep)}
        for k in ("searches", "removed", "kept"): tot[k] += out[cqid][k]
        audit(user, "SR のやり直し", cqid, f"{version}版。プログラムが登録した検索の記録 {len(srch)}件と、データベース検索の文献 {len(drop)}件を除いた。委員の判定または登録がある文献 {len(keep)}件は残した")
    put("SRMETA", "version", {"version": version, "at": now(), "by": user.get("name") or user.get("email", ""), **tot})
    return {"version": version, "reset": True, **tot, "items": out}


def sr_status():
    """検索と文献の登録の確認(記録された件数だけ)。項目ごとに、検索計画の検索の記録、検索の件数、登録・重複の件数、以前の検索から残した文献、委員が追加した文献、AI の一次スクリーニングの件数
    (ai。うち、AI が抄録を読んで付けた結果 ai_abs、「判定なし」のうち抄録がない文献 no_abstract、タイトルスクリーニングの残り title_left、抄録の判定の残り abs_left)。
    consistent: 検索計画の全ての検索に記録があり、検索の件数の合計 = 登録 + 重複(+ PMID でない行)で、以前の検索から残した文献が、全て、委員の判定または登録がある文献であること。"""
    out = {}
    for c in in_plan_order(query("CQ")):
        cqid = c["id"]; plan = [s_ for s_ in ((get("SEARCHREF", cqid) or {}).get("plan") or []) if s_.get("confirmed") and not s_.get("proposal")]
        allsr = query("SEARCH", f"{cqid}#"); cur = [r for r in allsr if r.get("plan_id") in {s_["id"] for s_ in plan}]; cur_ids = {r["id"] for r in cur}; other_sr = [r for r in allsr if r["id"] not in cur_ids]
        imps = [b for b in query("SCRIMP", f"{cqid}#") if b.get("search_id") in cur_ids]
        added = sum(len(b.get("added") or []) for b in imps); dup = sum(len(b.get("duplicates") or []) for b in imps); bad = sum(int(b.get("invalid") or 0) for b in imps); hits = sum(int(r.get("hits") or 0) for r in cur)
        cands = query("CAND", f"{cqid}#"); db = [cd for cd in cands if cd.get("source") in DB_SOURCES]; sr_ids = {r["id"] for r in allsr}
        judged = {r["pmid"] for r in query("SCR", f"{cqid}#")} | {p["pmid"] for p in member_papers(query("PAPER", f"{cqid}#"))}
        kept = [cd for cd in db if cd.get("search_id") not in sr_ids]; kept_bare = [cd["pmid"] for cd in kept if cd["pmid"] not in judged and not cd.get("final")]
        ai = {k: sum(1 for cd in db if (cd.get("ai_s1") or {}).get("decision") == k) for k in ("採用候補", "判定なし", "除外")}; st = get("AISCR", cqid) or {}; sa = get("AIABS", cqid) or {}
        by_abs = {k: sum(1 for cd in db if (cd.get("ai_s1") or {}).get("by") == ABS_BY and cd["ai_s1"].get("decision") == k) for k in ("採用候補", "除外")}   # うち、AI が抄録を読んで付けた結果
        by_pt = sum(1 for cd in db if (cd.get("ai_s1") or {}).get("by") == PT_BY); pt_left = sum(1 for cd in db if cd.get("title") and not cd.get("pt_at") and (cd.get("ai_s1") or {}).get("decision") != "除外")   # 出版の種類の規則による除外の件数と、出版の種類の記録の前の文献(除外でない文献のうち)
        out[cqid] = {"title": c["title"], "plan": len(plan), "searched": len({r.get("plan_id") for r in cur}), "hits": hits, "added": added, "duplicates": dup, "invalid": bad,
                     "db": len(db), "db_current": sum(1 for cd in db if cd.get("search_id") in cur_ids), "db_other_search": sum(1 for cd in db if cd.get("search_id") in sr_ids - cur_ids), "other_searches": len(other_sr),
                     "kept": len(kept), "kept_without_record": sorted(kept_bare)[:20], "non_db": len(cands) - len(db), "ai": ai, "ai_abs": by_abs, "ai_pubtype": by_pt, "pubtype_left": pt_left, "no_abstract": sum(1 for cd in db if (cd.get("ai_s1") or {}).get("decision") == "判定なし" and not cd.get("has_abstract")),
                     "title_left": len(title_todo(cqid)), "title_status": st.get("status", ""), "abs_left": len(abs_todo(cqid)), "abs_status": sa.get("status", ""), **prep_counts(cqid, c),
                     "consistent": len({r.get("plan_id") for r in cur}) == len(plan) and hits == added + dup + bad and not kept_bare}
    return out


def ai_screen_status():
    """タイトルスクリーニング(AI)と、AI の抄録の判定の状態と、AI の一次スクリーニングの件数。"""
    out = {}
    for c in in_plan_order(query("CQ")):
        cqid = c["id"]; st = get("AISCR", cqid); sa = get("AIABS", cqid) or {}
        if not st: continue
        n = {"採用候補": 0, "判定なし": 0, "除外": 0}
        for cd in query("CAND", f"{cqid}#"):
            d = (cd.get("ai_s1") or {}).get("decision")
            if d in n: n[d] += 1
        out[cqid] = {"title": c["title"], "status": st.get("status"), "error": st.get("error", ""), "left": len(title_todo(cqid)), "sec": int(st.get("sec") or 0), "parallel": int(st.get("parallel") or 1),
                     "abs_status": sa.get("status", ""), "abs_error": sa.get("error", ""), "abs_left": len(abs_todo(cqid)), **n}
    return out


def import_candidates(user, cqid, src, items, search_id="", direct=False, why=""):
    """スクリーニングの対象に文献を登録する。登録済みの文献は、重複として記録する。上限を超えるときは None。"""
    name = user.get("name") or user.get("email", ""); have = {x["pmid"] for x in query("CAND", f"{cqid}#")}
    added, dup, bad, new = [], [], 0, {}
    for it in items:
        pmid = re.sub(r"\D", "", str(it.get("pmid", "")))
        if not 5 <= len(pmid) <= 9: bad += 1
        elif pmid in have or pmid in new: dup.append(pmid)
        else: new[pmid] = it
    if len(have) + len(new) > MAX_CANDS: return None
    with table().batch_writer() as bw:
        for pmid, it in new.items():
            ab = str(it.get("abstract", ""))[:6000]; added.append(pmid)
            bw.put_item(Item=_py({"pk": "CAND", "sk": f"{cqid}#{pmid}", "updated_at": now(), "cq": cqid, "pmid": pmid, "title": str(it.get("title", ""))[:500], "authors": str(it.get("authors", ""))[:300],
                                  "authors_all": str(it.get("authors_all", ""))[:3000], "journal": str(it.get("journal", ""))[:200], "year": str(it.get("year", ""))[:10], "doi": str(it.get("doi", ""))[:100], "pmcid": str(it.get("pmcid", ""))[:20],
                                  "has_abstract": bool(ab), "meta_fetched": now() if it.get("title") and "abstract" in it else "", "source": src, "search_id": str(search_id), "direct": direct,
                                  "pubtypes": [str(t)[:80] for t in (it.get("pubtypes") or []) if isinstance(it.get("pubtypes"), list)][:20], "pt_at": now() if isinstance(it.get("pubtypes"), list) else "",   # PubMed の出版の種類(書誌を取得した文献)
                                  "added_by": name, "added_why": why, "ai_s1": it.get("ai_s1") or {}}))
            if ab: bw.put_item(Item={"pk": "ABS", "sk": f"{cqid}#{pmid}", "abstract": ab})
    dup = sorted(set(dup))
    put("SCRIMP", f"{cqid}#{new_id()}", {"cq": cqid, "at": now(), "by": name, "source": src, "search_id": str(search_id), "direct": direct, "why": why, "added": added, "duplicates": dup, "invalid": bad})
    bump(cqid)
    audit(user, "スクリーニング対象の取り込み", cqid, f"出典 {src}。追加 {len(added)}件、登録済みのため除いた重複 {len(dup)}件、PMIDでない行 {bad}件" + ("。一次を経ない(二次の対象)" if direct else "") + (f"。理由: {why}" if why else ""))
    return {"added": len(added), "duplicates": len(dup), "invalid": bad}


def search(method, parts, body, user):
    # GET /search/<cq>            検索の記録の一覧
    # POST /search/<cq>           追加(担当委員、SR委員長、統括委員会)
    # PUT /search/<cq>/<id>       修正(変更は作成経過の記録に残る)
    # DELETE /search/<cq>/<id>    削除(SR委員長、統括委員会)
    if len(parts) < 2: return resp(400, {"error": "CQ が必要です"})
    cqid = parts[1]; c = get("CQ", cqid)
    if not c: return resp(404, {"error": "該当する記録は 0件です"})
    if parts[2:3] == ["reference"]:
        # 参考: 2023年版の検索過程と、検索式の案(platform/data/search_reference.json。scripts/import_search_reference.py が置く)
        if method == "GET": return resp(200, get("SEARCHREF", cqid) or {})
        if method == "POST":
            require(user, ROLE_ADMIN)
            ref = {k: body.get(k) or [] for k in ("formula", "prior", "last_search_end_2023", "notes", "plan")}
            put("SEARCHREF", cqid, {"cq": cqid, **ref}); audit(user, "検索の参考資料の登録", cqid, f"検索式の案 {len(ref['formula'])}件、2023年版の検索過程 {len(ref['prior'])}件"); return resp(200, {"ok": True})
    if parts[2:3] == ["run"]:
        # GET  /search/<cq>/run   検索の実行の状態
        # POST /search/<cq>/run   決定済みの式・期間で PubMed を検索し、検索の記録と、スクリーニングの対象(タイトル・抄録つき)を登録する(統括委員会)
        if method == "GET": return resp(200, get("SEARCHRUN", cqid) or {})
        require(user, ROLE_ADMIN)
        if not search_todo(cqid): return resp(409, {"error": "実行する検索は 0件です(検索計画の検索は、全て実行済み)"})
        ev = {"task": "run_search", "cq": cqid, "user": {"name": user["name"], "email": user["email"], "groups": list(user["groups"])}}
        put("SEARCHRUN", cqid, {"cq": cqid, "status": "実行中", "by": user["name"] or user["email"], "at": now()})
        if FUNCTION: boto3.client("lambda").invoke(FunctionName=FUNCTION, InvocationType="Event", Payload=json.dumps(ev, ensure_ascii=False).encode())
        else: run_search(ev)
        return resp(200, get("SEARCHRUN", cqid))
    if method == "GET":
        return resp(200, sorted(query("SEARCH", f"{cqid}#"), key=lambda r: (r.get("date", ""), r["sk"])))
    if not can_edit_cq(user, c): raise Forbidden("この CQ の担当の委員、SR委員長、統括委員会に限ります")
    if method == "DELETE" and len(parts) > 2:
        require(user, ROLE_LEAD)
        r = get("SEARCH", f"{cqid}#{parts[2]}")
        if r: table().delete_item(Key={"pk": "SEARCH", "sk": r["sk"]}); bump(cqid); audit(user, "検索の記録の削除", cqid, f"{r.get('database', '')} {r.get('date', '')} {r.get('hits', '')}件")
        return resp(200, {"ok": True})
    if method in ("POST", "PUT"):
        old = get("SEARCH", f"{cqid}#{parts[2]}") if method == "PUT" and len(parts) > 2 else None
        if method == "PUT" and not old: return resp(404, {"error": "該当する記録は 0件です"})
        r = {k: str(body.get(k, "")).strip() for k in ("database", "date", "searcher", "period", "query", "note")}
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", r["date"]): return resp(400, {"error": "検索日は 年-月-日(例: 2026-12-01)で入力してください"})
        miss = [ja for k, ja in (("database", "データベース"), ("searcher", "検索者"), ("query", "検索式")) if not r[k]]
        if miss: return resp(400, {"error": "・".join(miss) + " が必要です"})
        try: r["hits"] = int(body.get("hits"))
        except (TypeError, ValueError): return resp(400, {"error": "件数は数で入力してください"})
        if r["hits"] < 0: return resp(400, {"error": "件数は 0 以上です"})
        sid = old["id"] if old else new_id()
        r.update({"cq": cqid, "id": sid, "created_by": (old or {}).get("created_by") or user["name"] or user["email"]})
        put("SEARCH", f"{cqid}#{sid}", r); bump(cqid)
        audit(user, "検索の記録の修正" if old else "検索の記録", cqid, f"{r['database']} {r['date']} 検索者 {r['searcher']} {r['hits']}件 期間 {r['period']} 式: {r['query']}"[:1000])
        return resp(200, r)
    return resp(405, {"error": "方法が不正です"})


def pubmed_meta(pmids, **kw):
    """PubMed(E-utilities の efetch)から、タイトル・著者・誌名・年・抄録を取る。取れなかった PMID は結果に含めない。"""
    import pubmed
    return pubmed.fetch(pmids, **kw)


def stage_result(c, recs, stage):
    """1つの文献・1つの段階の結果。協議の結論があればそれ。なければ、2名の判定が一致したときだけ結果になる。記録にない結果は作らない。"""
    fin = (c.get("final") or {}).get(stage)
    ds = [(r["reviewer"], r[stage]) for r in recs if (r.get(stage) or {}).get("decision")]
    if fin: return {"decision": fin["decision"], "reason": fin.get("reason", ""), "by": "協議の結論", "n": len(ds)}
    vals = {d["decision"] for _, d in ds}
    if len(ds) >= 2 and len(vals) == 1:
        return {"decision": vals.pop(), "reason": next((d.get("reason") for _, d in ds if d.get("reason")), ""), "by": "2名の一致", "n": len(ds)}
    return {"decision": "", "state": "不一致" if len(vals) > 1 else "", "n": len(ds)}


_SCREEN_MEMO = None   # screen_data の控え。ホームの集計(dashboard)と、お知らせの一覧の作成(notify_round)の、1回の集計の中だけで使う(同じ項目の文献を、1回だけ読む)。記録を書く処理では使わない


@contextlib.contextmanager
def screen_memo():
    """この中では、screen_data が、同じ項目の文献を 1回だけ読む。読むだけの集計(dashboard、consult_notices)を囲む。"""
    global _SCREEN_MEMO
    outer = _SCREEN_MEMO
    if outer is None: _SCREEN_MEMO = {}
    try: yield
    finally:
        if outer is None: _SCREEN_MEMO = None


def screen_data(cqid):
    if _SCREEN_MEMO is not None and cqid in _SCREEN_MEMO: return _SCREEN_MEMO[cqid]
    cands = sorted(query("CAND", f"{cqid}#"), key=lambda c: int(c["pmid"]))
    recs = {}
    for r in query("SCR", f"{cqid}#"): recs.setdefault(r["pmid"], []).append(r)
    if _SCREEN_MEMO is not None: _SCREEN_MEMO[cqid] = (cands, recs)
    return cands, recs


def to_s2(c, r1):
    """二次(全文)の対象。一次を経ずに追加した文献、または一次の結果が 採用・保留 の文献。"""
    return bool(c.get("direct")) or r1["decision"] in ("採用", "保留")


def classify(cands, recs):
    """文献を、流れ図の枠ごとの一覧に分ける。流れ図の件数と、別添の一覧は、この一覧から作る(件数と一覧が必ず一致する)。
    戻り値: 枠の名 → [(文献, 一次の結果, 二次の結果)]"""
    L = {k: [] for k in ("all", "db", "other", "s1_target", "s1_include", "s1_hold", "s1_exclude", "s1_open", "s1_conflict", "direct", "s2_target", "s2_include", "s2_exclude", "s2_open", "s2_conflict")}
    for c in cands:
        rs = recs.get(c["pmid"], []); r1 = stage_result(c, rs, "s1"); r2 = stage_result(c, rs, "s2"); row = (c, r1, r2)
        L["all"].append(row); L["db" if c.get("source") in DB_SOURCES else "other"].append(row)
        if c.get("direct"): L["direct"].append(row)
        else:
            L["s1_target"].append(row); L[{"採用": "s1_include", "保留": "s1_hold", "除外": "s1_exclude"}.get(r1["decision"], "s1_open")].append(row)
            if r1.get("state") == "不一致": L["s1_conflict"].append(row)
        if to_s2(c, r1):
            L["s2_target"].append(row); L[{"採用": "s2_include", "除外": "s2_exclude"}.get(r2["decision"], "s2_open")].append(row)
            if r2.get("state") == "不一致": L["s2_conflict"].append(row)
    return L


def flow(cqid, cands=None, recs=None):
    """文献選択の流れ図の件数。検索の記録と、スクリーニングの記録(2名の一致、または協議の結論)だけを数える。"""
    if cands is None: cands, recs = screen_data(cqid)
    searches = query("SEARCH", f"{cqid}#"); L = classify(cands, recs)
    by_db = {}
    for s_ in searches: by_db[s_.get("database", "")] = by_db.get(s_.get("database", ""), 0) + int(s_.get("hits") or 0)
    f = {"searches": len(searches), "db_hits": sum(by_db.values()), "by_db": by_db, "duplicates": sum(len(b.get("duplicates") or []) for b in query("SCRIMP", f"{cqid}#")),
         "cand_db": len(L["db"]), "cand_other": len(L["other"]), "cands": len(L["all"]), "s2_reasons": {}}
    for k in ("s1_target", "s1_include", "s1_hold", "s1_exclude", "s1_open", "s1_conflict", "direct", "s2_target", "s2_include", "s2_exclude", "s2_open", "s2_conflict"): f[k] = len(L[k])
    for _, _, r2 in L["s2_exclude"]: f["s2_reasons"][r2.get("reason") or "理由の記録なし"] = f["s2_reasons"].get(r2.get("reason") or "理由の記録なし", 0) + 1
    f["ai"] = {k: sum(1 for c, _, _ in L["all"] if (c.get("ai_s1") or {}).get("decision") == k) for k in ("採用候補", "判定なし", "除外")}   # AI の一次スクリーニング(下書き)の件数
    papers = {p["pmid"] for p in member_papers(query("PAPER", f"{cqid}#"))}   # 委員が登録した論文(先に用意しただけの文献を除く)
    f["registered"] = sum(1 for c, _, _ in L["s2_include"] if c["pmid"] in papers)
    f["papers"] = len(papers); f["papers_unscreened"] = len(papers - {c["pmid"] for c in cands})   # スクリーニングの記録がなく登録済みの論文(2023年版の引用文献として取り込んだ論文など)
    return f


def bump(cqid):
    """この CQ の検索・スクリーニング・論文の記録が変わったことを記す(保存してある流れ図の件数を、次に読むときに数え直す)。"""
    table().update_item(Key={"pk": "SCRMETA", "sk": cqid}, UpdateExpression="ADD rev :one", ExpressionAttributeValues={":one": 1})


def flow_cached(cqid, fresh=None):
    """流れ図の件数。記録が変わっていなければ、保存してある件数を返す(進捗ボードで、全CQの文献を毎回読まないため)。"""
    meta = get("SCRMETA", cqid) or {}; rev = int(meta.get("rev", 0))
    if fresh is None and meta.get("flow") is not None and int(meta.get("flow_rev", -1)) == rev: return meta["flow"]
    f = fresh if fresh is not None else flow(cqid)
    table().update_item(Key={"pk": "SCRMETA", "sk": cqid}, UpdateExpression="SET flow = :f, flow_rev = :r", ExpressionAttributeValues={":f": _py(f), ":r": rev})
    return f


def who_decisions(rs, st, fin=None):
    """出力(別添・Minds書類)に載せる、各委員の判定。2名独立のため、その段階を 2名以上が判定した後(または協議の結論がある場合)だけ載せる。
    1名だけが判定した段階は、空にする(共有ドライブに置いた出力から、もう一人の担当委員に見えないようにする)。"""
    ds = [r for r in rs if (r.get(st) or {}).get("decision")]
    if len(ds) < 2 and not (fin or {}).get(st): return ""
    return "、".join(f"{r.get('reviewer_name') or r['reviewer']}: {r[st]['decision']}" + (f"({r[st]['reason']})" if r[st].get("reason") else "") for r in ds)


def cand_row(cd, rs, me, mine, lead):
    """画面に返す 1 文献の行。抄録は含めない(別に取得する)。2名独立: 担当委員には、自分がその段階を判定するまで、他の委員の判定を返さない。me: 自分の UID"""
    my = next((r for r in rs if r["reviewer"] == me), None) or {}
    row = {k: cd.get(k, "") for k in ("pmid", "title", "authors", "journal", "year", "source", "added_by", "added_why")}
    row.update({"has_abstract": bool(cd.get("has_abstract")), "direct": bool(cd.get("direct")), "ai": {k: (cd.get("ai_s1") or {}).get(k, "") for k in ("decision", "reason", "stage", "basis")}, "final": cd.get("final") or {}, "mine": {k: my.get(k) for k in ("s1", "s2", "ft", "note", "history")}})
    for st in ("s1", "s2"):
        row[st] = stage_result(cd, rs, st)
        show = (lead and not mine) or bool((my.get(st) or {}).get("decision"))
        row[st + "_others"] = [{"reviewer": r.get("reviewer_name") or r["reviewer"], **(r.get(st) or {})} for r in rs if r["reviewer"] != me and (r.get(st) or {}).get("decision")] if show else []
    return row


MAX_CANDS = 8000  # 1つの CQ の対象の上限(画面が一度に読む量の上限)


def screening(method, parts, body, user):
    # GET /screening                          全CQの流れ図の件数
    # GET /screening/<cq>                     対象の文献、自分の判定、照合、流れ図の件数
    # POST /screening/<cq>/candidates         対象の文献の取り込み(検索結果、その他の情報源)。登録済みの文献は重複として記録する
    # POST /screening/<cq>/fetch              タイトル・抄録を PubMed から取得する(取得前の文献。1回に100件まで)
    # GET /screening/<cq>/<pmid>/abstract     抄録
    # PUT /screening/<cq>/<pmid>              自分の判定(一次・二次の可否、除外理由、全文の状態、備考)
    # PUT /screening/<cq>/<pmid>/final        協議の結論(不一致の解消、または結果の修正)
    if len(parts) < 2:
        return resp(200, {c["id"]: flow_cached(c["id"]) for c in query("CQ")})
    cqid = parts[1]; c = get("CQ", cqid)
    if not c: return resp(404, {"error": "該当する記録は 0件です"})
    name = user["name"]; me = user["pid"]; mine = is_assignee(user, c); lead = bool(set(user["groups"]) & ROLE_LEAD)   # 判定した人のキーは、委員の記録の番号(氏名は表示用)
    sub = parts[2] if len(parts) > 2 else ""
    if method == "GET" and not sub:
        cands, recs = screen_data(cqid); f = flow_cached(cqid, flow(cqid, cands, recs))
        return resp(200, {"cq": cqid, "can_edit": mine or lead, "reviewer": mine, "pair": pair_status(c, cands, recs), "candidates": [cand_row(cd, recs.get(cd["pmid"], []), me, mine, lead) for cd in cands], "flow": f, "reasons": SCREEN_REASONS, "reasons_s2_only": S2_ONLY_REASONS, "sources": SCREEN_SOURCES,
                          "pdf": sorted(p_["pmid"] for p_ in query("PAPER", f"{cqid}#") if p_.get("s3_key"))})   # PDF がある文献(二次スクリーニングで、全文を開ける)
    if method == "GET" and parts[3:4] == ["abstract"]:
        a = get("ABS", f"{cqid}#{re.sub(r'[^0-9]', '', sub)}"); return resp(200, {"abstract": (a or {}).get("abstract", "")})
    if not (mine or lead): raise Forbidden("この CQ の担当の委員、SR委員長、統括委員会に限ります")
    if method == "POST" and sub == "ai-confirm":
        # AI の一次スクリーニングで「除外」になった文献を、自分の一次の判定(除外。除外理由は AI の除外理由)として記録する。記録は、この委員の判定である(AI の結果は下書き)
        if not mine or not name: raise Forbidden("判定を入力できるのは、この CQ の担当の委員です")
        cands, recs = screen_data(cqid); n = 0
        for cd in cands:
            ai = cd.get("ai_s1") or {}
            if ai.get("decision") != "除外" or cd.get("direct") or ai.get("reason") not in SCREEN_REASONS: continue
            r = next((x for x in recs.get(cd["pmid"], []) if x["reviewer"] == me), None) or {"cq": cqid, "pmid": cd["pmid"], "reviewer": me, "s1": {}, "s2": {}, "ft": "入手前", "note": "", "history": []}
            if (r.get("s1") or {}).get("decision"): continue
            r["reviewer_name"] = name; r["s1"] = {"decision": "除外", "reason": ai["reason"], "at": now(), "via": "AI の除外を確認"}; put("SCR", f"{cqid}#{cd['pmid']}#{me}", r); n += 1
        if n: bump(cqid); audit(user, "スクリーニングの判定(一次)", cqid, f"AI の一次スクリーニングの結果の確認を記録({n}件)")
        return resp(200, {"recorded": n})
    if method == "POST" and sub == "candidates":
        src = str(body.get("source", "")); direct = bool(body.get("direct")); why = str(body.get("why", "")).strip()
        if src not in SCREEN_SOURCES: return resp(400, {"error": "出典は " + " / ".join(SCREEN_SOURCES)})
        if src not in DB_SOURCES and not why: return resp(400, {"error": "データベース検索以外の文献は、追加の理由が必要です"})
        if direct and src in DB_SOURCES: return resp(400, {"error": "データベース検索の文献は、一次スクリーニングを経ます"})
        items = [{k: v for k, v in it.items() if k != "ai_s1"} for it in (body.get("items") or []) if isinstance(it, dict)]   # AI の一次スクリーニングの結果は、プログラムだけが付ける(画面から受け取らない)
        if len(items) > 1000: return resp(400, {"error": "1回に取り込めるのは 1000件までです"})
        r = import_candidates(user, cqid, src, items, search_id=str(body.get("search_id", "")), direct=direct, why=why)
        if r is None: return resp(409, {"error": f"1つの CQ の対象は {MAX_CANDS}件までです。検索式を統括委員会で確認してください"})
        if direct and r["added"]: r["prep"] = kick_prepare(cqid, user, f"一次を経ない文献の追加 {r['added']}件")   # 一次を経ない文献は、「論文」に入れ、抄録から AI下書きを用意する
        return resp(200, r)
    if method == "POST" and sub == "fetch":
        todo = [cd for cd in query("CAND", f"{cqid}#") if not cd.get("has_abstract") and not cd.get("meta_fetched")][:100]
        if not todo: return resp(200, {"fetched": 0, "asked": 0, "remaining": 0})
        try: meta = pubmed_meta([cd["pmid"] for cd in todo])
        except Exception as e: return resp(502, {"error": f"PubMed からの取得に失敗しました({type(e).__name__})。時間をおいて、もう一度実行してください"})
        for cd in todo:
            m_ = dict(meta.get(cd["pmid"]) or {}); ab = m_.pop("abstract", "")
            cd.update({k: v for k, v in m_.items() if v}); cd["meta_fetched"] = now(); cd["has_abstract"] = bool(ab); cd.update({"pt_at": now()} if "pubtypes" in m_ else {}); put("CAND", cd["sk"], cd)
            if ab: put("ABS", cd["sk"], {"abstract": ab})
        rest = sum(1 for cd in query("CAND", f"{cqid}#") if not cd.get("has_abstract") and not cd.get("meta_fetched"))
        audit(user, "タイトル・抄録の取得(PubMed)", cqid, f"{len(todo)}件のうち {len(meta)}件を取得"); return resp(200, {"fetched": len(meta), "asked": len(todo), "remaining": rest})
    pmid = re.sub(r"\D", "", sub); cd = get("CAND", f"{cqid}#{pmid}") if pmid else None
    if not cd: return resp(404, {"error": "この文献は、スクリーニングの対象への登録の前です"})
    rs = query("SCR", f"{cqid}#{pmid}#")
    if method == "PUT" and parts[3:4] == ["final"]:
        st = body.get("stage"); dec = str(body.get("decision", "")); reason = str(body.get("reason", "")); why = str(body.get("why", "")).strip()
        if st not in ("s1", "s2") or dec not in (S1_DEC if st == "s1" else S2_DEC): return resp(400, {"error": "段階または判定の値が不正です"})
        if dec == "除外" and reason not in SCREEN_REASONS: return resp(400, {"error": "除外には、除外理由が必要です"})
        if st == "s1" and reason in S2_ONLY_REASONS: return resp(400, {"error": f"「{reason}」は、二次(全文)で使う除外理由です。一次では、ほかの除外理由を選んでください"})
        if not why: return resp(400, {"error": "協議の内容(結論の理由)が必要です"})
        opinion = str(body.get("opinion", "")).strip()
        if not opinion: return resp(400, {"error": "第三者の意見が必要です"})
        opinion_by = (name or user["email"]) if "SR委員長" in set(user["groups"]) else (str(body.get("opinion_by", "")).strip() or "SR委員長")
        if sum(1 for r in rs if (r.get(st) or {}).get("decision")) < 2 and not lead: return resp(409, {"error": "2名の判定がそろってから、協議の結論を記録します"})
        if st == "s2" and not to_s2(cd, stage_result(cd, rs, "s1")): return resp(409, {"error": "一次の結果が 採用・保留 の文献だけが、二次の対象です"})
        before = stage_result(cd, rs, st); was = is_target(cd, rs)
        cd.setdefault("final", {})[st] = {"decision": dec, "reason": reason if dec == "除外" else "", "why": why, "opinion": opinion[:1000], "opinion_by": opinion_by[:40], "by": name or user["email"], "at": now()}
        put("CAND", cd["sk"], cd); bump(cqid); register_adopted(cqid, pmid, user, rs, cd)
        prep = kick_prepare(cqid, user, f"協議の結論 PMID {pmid}") if was != is_target(cd, rs) or (before["decision"] == "除外") != (dec == "除外") else ""   # 採用・保留になった文献を用意する。除外になった文献を、下書きの根拠から除く
        audit(user, f"スクリーニングの協議の結論({STAGE_JA[st]})", f"{cqid} / PMID {pmid}", f"{before['decision'] or before.get('state') or '結果なし'} → {dec}" + (f"(除外理由: {reason})" if dec == "除外" else "") + f"。協議: {why}。第三者の意見({opinion_by}): {opinion[:300]}")
        return resp(200, {"ok": True, **stage_result(cd, rs, st), "row": cand_row(cd, rs, me, mine, lead), "prep": prep})
    if method == "PUT":
        if not mine or not name: raise Forbidden("判定を入力できるのは、この CQ の担当の委員です(SR委員長は協議の結論を記録できます)")
        excl = lambda rs_: "除外" in (stage_result(cd, rs_, "s1")["decision"], stage_result(cd, rs_, "s2")["decision"]); was = (is_target(cd, rs), excl(rs))   # 判定を記録する前の、この文献の結果
        r = next((x for x in rs if x["reviewer"] == me), None) or {"cq": cqid, "pmid": pmid, "reviewer": me, "s1": {}, "s2": {}, "ft": "入手前", "note": "", "history": []}
        r["reviewer_name"] = name
        log = lambda field, old, new_, why_: r["history"].append({"at": now(), "field": field, "from": old, "to": new_, "reason": why_})
        if "ft" in body:
            if body["ft"] not in ("入手前", "入手済", "読了"): return resp(400, {"error": "全文の状態は 入手前 / 入手済 / 読了"})
            if body["ft"] != r.get("ft"): log("全文", r.get("ft", ""), body["ft"], ""); r["ft"] = body["ft"]
        if "note" in body: r["note"] = str(body["note"])[:1000]
        st = body.get("stage")
        if st:
            dec = str(body.get("decision", "")); reason = str(body.get("reason", ""))
            if st not in ("s1", "s2") or dec not in (S1_DEC if st == "s1" else S2_DEC): return resp(400, {"error": "段階または判定の値が不正です"})
            if st == "s1" and cd.get("direct"): return resp(409, {"error": "二次に直接追加した文献です。二次の判定を入力してください"})
            if st == "s2" and not (cd.get("direct") or (r.get("s1") or {}).get("decision") in ("採用", "保留") or to_s2(cd, stage_result(cd, rs, "s1"))):
                return resp(409, {"error": "二次の対象は、一次が 採用・保留 の文献です"})
            if dec == "除外" and reason not in SCREEN_REASONS: return resp(400, {"error": "除外には、除外理由が必要です"})
            if st == "s1" and reason in S2_ONLY_REASONS: return resp(400, {"error": f"「{reason}」は、二次(全文)で使う除外理由です。一次では、ほかの除外理由を選んでください"})
            cur = r.get(st) or {}
            if cur.get("decision") and (cur["decision"] != dec or cur.get("reason", "") != (reason if dec == "除外" else "")):
                # 他の委員の判定が見える状態になった後(2名がそろった後)は、自分の判定を変えない。協議の結論で記録する
                if any((x.get(st) or {}).get("decision") for x in rs if x["reviewer"] != me) or (cd.get("final") or {}).get(st):
                    return resp(409, {"error": "2名の判定がそろった後の変更は、「協議の結論」で記録してください"})
                why = str(body.get("change_reason", "")).strip()
                if not why: return resp(400, {"error": "判定の変更には、変更の理由が必要です"})
                log(STAGE_JA[st] + "の判定", cur["decision"] + (f"({cur['reason']})" if cur.get("reason") else ""), dec + (f"({reason})" if dec == "除外" else ""), why)
            r[st] = {"decision": dec, "reason": reason if dec == "除外" else "", "at": now()}
        put("SCR", f"{cqid}#{pmid}#{me}", r)
        if st: bump(cqid); audit(user, f"スクリーニングの判定({STAGE_JA[st]})", f"{cqid} / PMID {pmid}", "判定を記録")   # 2名独立のため、作成経過の記録に判定の値を出さない
        rs = [x for x in rs if x["reviewer"] != me] + [r]
        if st == "s2": register_adopted(cqid, pmid, user, rs, cd)   # 二次の結果が採用になり、用意済みの PDF がある文献は、「論文」に登録する
        prep = kick_prepare(cqid, user, f"スクリーニングの結果 PMID {pmid}") if st and was != (is_target(cd, rs), excl(rs)) else ""   # 2名の判定が一致して、結果が変わったときだけ(1名だけの判定では、始めない)
        return resp(200, {"prep": prep, "mine": {k: r.get(k) for k in ("s1", "s2", "ft", "note", "history")}, "s1": stage_result(cd, rs, "s1"), "s2": stage_result(cd, rs, "s2"), "row": cand_row(cd, rs, me, mine, lead)})
    return resp(405, {"error": "方法が不正です"})


def screening_lists(cqid):
    """別添(文献の一覧)の材料。流れ図の件数と同じ分け方(classify)で、枠ごとの文献の一覧を返す。"""
    cands, recs = screen_data(cqid); L = classify(cands, recs); searches = {s_["id"]: s_ for s_ in query("SEARCH", f"{cqid}#")}
    batches = sorted(query("SCRIMP", f"{cqid}#"), key=lambda b: b["sk"]); title = {c["pmid"]: c for c in cands}
    def line(c, r1, r2):
        rs = recs.get(c["pmid"], []); fin = c.get("final") or {}; sr = searches.get(c.get("search_id") or "", {})
        who = lambda st: who_decisions(rs, st, fin)
        return {"pmid": c["pmid"], "title": c.get("title", ""), "authors": c.get("authors_all") or c.get("authors", ""), "journal": c.get("journal", ""), "year": c.get("year", ""), "doi": c.get("doi", ""),
                "source": c.get("source", ""), "search": f"{sr.get('date', '')} {sr.get('database', '')}".strip(), "added_why": c.get("added_why", ""),
                "s1": "一次を経ない" if c.get("direct") else (r1["decision"] or r1.get("state") or f"判定 {r1['n']}名"), "s1_reason": r1.get("reason", ""), "s1_by": r1.get("by", ""), "s1_who": who("s1"),
                "s2": (r2["decision"] or r2.get("state") or f"判定 {r2['n']}名") if to_s2(c, r1) else "", "s2_reason": r2.get("reason", ""), "s2_by": r2.get("by", ""), "s2_who": who("s2"),
                "why": " / ".join(f"{STAGE_JA[st]}: {fin[st].get('why', '')}({fin[st].get('by', '')})。第三者の意見({fin[st].get('opinion_by', '')}): {fin[st].get('opinion', '')}" for st in ("s1", "s2") if fin.get(st))}
    dups = [{"pmid": pm, "title": (title.get(pm) or {}).get("title", ""), "authors": (title.get(pm) or {}).get("authors_all") or (title.get(pm) or {}).get("authors", ""), "at": b.get("at", ""), "source": b.get("source", ""),
             "search": f"{searches.get(b.get('search_id') or '', {}).get('date', '')}".strip()} for b in batches for pm in (b.get("duplicates") or [])]
    per_search = []
    for s_ in sorted(searches.values(), key=lambda x: (x.get("date", ""), x["id"])):
        bs = [b for b in batches if b.get("search_id") == s_["id"]]; a = sum(len(b.get("added") or []) for b in bs); d = sum(len(b.get("duplicates") or []) for b in bs)
        per_search.append({**s_, "added": a, "dups": d, "diff": int(s_.get("hits") or 0) - a - d})
    return {"flow": flow(cqid, cands, recs), "lists": {k: [line(*row) for row in v] for k, v in L.items()}, "duplicates": dups, "searches": per_search}


# ---------- Word・Excel の取り込み ----------
# 統括委員長の指示(2026-12-09):「なるべく今まで通りWordとEXCELで作成したいというニーズ」「いずれも要望がある可能性があります。私が代行でもかまいません」
# 委員が Word・Excel で直したファイルを読み、その委員の記録にする。記録は、画面からの操作と同じ処理(f45、sr8、screening、etd)で行う: 権限、2名独立、照合、確定は、画面と同じ。
# 統括委員会は、委員の代わりに登録できる(代行)。作成経過の記録に、操作した人と、代行であることを残す(audit)。
IMPORT_KINDS = [("screening", "スクリーニングの判定(判定用の一覧。Excel)"), ("sr5", "SR-5 個別研究評価(様式。Excel)"), ("sr8", "SR-8 エビデンス総体(様式。Excel)"), ("etd", "推奨文・解説(Update 版。Word)")]
IMPORT_MAX = 4_700_000   # 取り込むファイルの大きさの上限(base64 の文字数。ファイルで約 3.5MB。ポータルの関数が 1回に受け取れる量は 6MB)
BLIND = ("blinding_participants", "blinding_assessors")
SR8_LABEL = {**dict(zip(SR8_KEYS, SR8_JA)), "design_n": "研究デザイン／研究数", "ctrl_den": "対照群分母", "ctrl_num": "対照群分子", "int_den": "介入群分母", "int_num": "介入群分子", "eff_type": "効果指標(種類)", "eff_val": "効果指標統合値",
             "eff_ci": "信頼区間", "abs_val": "絶対効果", "abs_ci": "絶対効果の信頼区間", "importance": "重要性", "note": "コメント", "effect_summary": "効果の要約", "strata": "化学療法の分類ごとの結論"}


def import_actor(user, member):
    """取り込んだ内容を記録する委員。member(委員の記録の番号)の指定がなければ、操作した本人。
    指定があれば、統括委員会が、その委員の代わりに登録する(代行)。権限は、その委員の記録の内容(役割、変更できる CQ・FRQ)で決める。委員の記録がなければ None。"""
    if not member or str(member) == user["pid"]: return user
    require(user, {"統括委員会"})
    m = get("MEMBER", str(member))
    if not m: return None
    return {"email": "", "groups": list(m.get("roles") or []), "name": m.get("name", ""), "uid": user["uid"], "pid": m["sk"], "cqs": list(m.get("cqs") or []), "soron": list(m.get("soron") or []),
            "via": {k: user.get(k, "") for k in ("name", "email", "uid", "pid")}}


def inner(fn, method, parts, body, actor):
    """画面からの操作と同じ処理を呼ぶ。戻り値: (状態コード, 内容)"""
    try: r = fn(method, parts, body, actor)
    except Forbidden as e: return 403, {"error": str(e)}
    return r["statusCode"], json.loads(r["body"])


def show(v):
    return "(空)" if v in (None, "") else str(v)


def import_sr5(cqid, c, actor, data):
    """SR-5 の様式(Excel)を読み、行ごとに、記録する内容(画面の「承認する」「一時保存」と同じ内容)を作る。"""
    import imports as I, minds_forms as M
    R = I.read_sr5(data, ITEM_KEYS); problems = list(R["problems"]); rows, ops = [], []; outs = c.get("outcomes") or []
    for sh in R["sheets"]:
        o = sh["outcome"]
        if o not in outs: problems.append(f"シート「{sh['sheet']}」: アウトカムの欄(C8)「{o}」を、この項目のアウトカム({'、'.join(outs)})と同じ表記にしてください"); continue
        code, sheet = inner(f45, "GET", ["f45", cqid], {"_query": {"outcome": o}}, actor)
        if code != 200: problems.append(sheet.get("error", "評価シートの読み込みに失敗しました")); continue
        if not sheet["can_edit"]: problems.append("SR-5 を記録できるのは、この項目の担当の委員と SR委員長です。統括委員会が代わりに登録するときは、「登録する委員」で担当の委員を選んでください"); break
        by = {r["pmid"]: r for r in sheet["rows"]}
        for x in sh["rows"]:
            where = f"シート「{sh['sheet']}」{x['row']}行({x['code']})"; r = by.get(x["pmid"])
            if not r: problems.append(where + ": この項目の「論文」にある研究の行を、取り込みます(研究コードの「PMID 番号」で照合します)"); continue
            skip = "確定済み" if r["final"] else "2名の内容が違う(画面で照合する)" if r["reconcile"] else "承認済み" if (r["submitted_me"] and not sheet["lead"]) else "スクリーニングの途中(二次スクリーニングで採用になると、取り込める)" if not r["stage3"] else ""
            if skip: rows.append({"label": x["code"], "group": o, "changes": [], "skip": skip}); continue
            mine = r.get("mine") or {}; ai = r.get("ai") or {}; cur = mine or ai; bad = []; items = {}; changes = []
            lines = {}; other = []   # コメントの行: 「項目名(値): 理由」の行と、その他の行(委員が書いた備考)
            for line in [l.strip() for l in x["comment"].split("\n") if l.strip()]:
                m = re.match(r"^(.+?)\((?:0|-1|-2)\)[::]\s*(.*)$", line)
                if m and m.group(1) in M.ITEM_JA: lines[m.group(1)] = m.group(2).strip()
                elif not (line == "確定" or line.startswith(M.DRAFT + "(") or re.search(r"の評価\((?:承認済み|一時保存)\)$", line)): other.append(line)
            for k, ja, ja_form in zip(ITEM_KEYS, ITEM_JA, M.ITEM_JA):
                s = x["items"][k]
                if s not in ("", "0", "-1", "-2") or (k in BLIND and s == "-2"): bad.append(f"{ja}「{s}」"); continue
                v = int(s) if s else None; a = (ai.get("items") or {}).get(k); it = (mine.get("items") or {}).get(k); why = lines.get(ja_form)
                if a and v is not None and v == a.get("v"): items[k] = {"v": v, "evidence": a.get("evidence") or [], "quote": why if why is not None and why != M.item_reason(a) else a.get("quote") or ""}   # 下書きのままの項目は、下書きの根拠と引用を記録する(画面と同じ)
                elif it and v == it.get("v"): items[k] = {"v": v, "evidence": it.get("evidence") or [], "quote": why if why is not None and why != M.item_reason(it) else it.get("quote") or ""}
                else: items[k] = {"v": v, "evidence": [], "quote": why or ""}
                was = ((cur.get("items") or {}).get(k) or {}).get("v")
                if was != v: changes.append(f"{ja}: {show(was)} → {show(v)}")
            counts = {}
            for k, ja in (("ctrl_den", "対照群分母"), ("ctrl_num", "対照群分子"), ("int_den", "介入群分母"), ("int_num", "介入群分子")):
                s = x["counts"][k]
                if s and not s.isdigit(): bad.append(f"{ja}「{s}」"); continue
                counts[k] = s; was = I.text((cur.get("counts") or {}).get(k))
                if was != s: changes.append(f"{ja}: {show(was)} → {show(s)}")
            ci = I.ci_parts(x["ci"])
            if ci is None: bad.append(f"信頼区間「{x['ci']}」(「下限〜上限」の形で記入します)"); ci = {}
            effect = {**x["effect"], **ci}
            for k, ja in (("measure", "効果指標(種類)"), ("value", "効果指標(値)"), ("ci_low", "信頼区間の下限"), ("ci_high", "信頼区間の上限")):
                was = I.text((cur.get("effect") or {}).get(k))
                if k in effect and was != effect[k]: changes.append(f"{ja}: {show(was)} → {show(effect[k])}")
            note = "\n".join(other)
            if note != str(cur.get("note") or "") and note != str(mine.get("note") or ""): changes.append("備考(コメントの行に書いた文)")
            if bad: problems.append(where + ": " + "、".join(bad) + " を、様式の値(項目は 0、-1、-2。盲検化の 2項目は 0、-1。人数は 0 以上の整数)にしてください"); continue
            ops.append({"key": f"{x['pmid']}|{o}", "pmid": x["pmid"], "outcome": o, "changed": len(changes), "body": {"items": items, "counts": counts, "effect": effect, "instrument": mine.get("instrument") or ai.get("instrument") or "", "note": note}})
            rows.append({"label": x["code"], "group": o, "changes": changes, "skip": ""})
    return {"rows": rows, "ops": ops, "problems": problems, "modes": [["save", "直した行を、一時保存として記録する"], ["approve", "全ての行を、承認として記録する"]]}


def import_sr8(cqid, c, actor, data):
    """SR-8 の様式(Excel)を読み、アウトカムごとに、記録する内容(画面の「承認する」と同じ内容)を作る。"""
    import imports as I
    R = I.read_sr8(data); problems = list(R["problems"]); rows, ops = [], []
    if not R["rows"]: return {"rows": rows, "ops": ops, "problems": problems or ["アウトカムの行がある SR-8 の様式を選んでください"], "modes": []}
    if not (is_assignee(actor, c) or set(actor["groups"]) & ROLE_LEAD): return {"rows": [], "ops": [], "problems": ["SR-8 を記録できるのは、この項目の担当の委員と SR委員長です。統括委員会が代わりに登録するときは、「登録する委員」で担当の委員を選んでください"], "modes": []}
    code, cur = inner(sr8, "GET", ["sr8", cqid], {}, actor); by = {o["outcome"]: o for o in cur.get("outcomes", [])}
    for x in R["rows"]:
        o = x["outcome"]; where = f"{x['row']}行({o})"; b = by.get(o)
        if not b: problems.append(where + ": アウトカムの名前を、この項目のアウトカム(" + "、".join(by) + ")と同じ表記にしてください"); continue
        if b.get("state") == "一致": rows.append({"label": o, "group": "", "changes": [], "skip": "2名の承認が一致した内容(変更は、画面で行う)"}); continue
        ai = b.get("ai") if (b.get("ai") or {}).get("status") == "下書き" else None; was = b.get("mine") or ai or {}; bad = []; body = {}
        for k in ("rob", "inconsistency", "imprecision", "indirectness", "publication_bias"):
            if x[k] not in ("", "0", "-1", "-2"): bad.append(f"{SR8_LABEL[k]}「{x[k]}」")
            body[k] = x[k]
        up = x["upgrade"].lstrip("+")
        if up not in ("", "0", "1", "2"): bad.append(f"上昇要因「{x['upgrade']}」")
        body["upgrade"] = up
        m = re.search(r"[A-D]", x["certainty"]); cert = next((v for v in CERT if m and v.startswith(m.group(0))), "")
        if x["certainty"] and not cert: bad.append(f"エビデンスの強さ「{x['certainty']}」")
        body["certainty"] = cert
        for k in ("ctrl_den", "ctrl_num", "int_den", "int_num"):
            if x[k] and not x[k].isdigit(): bad.append(f"{SR8_LABEL[k]}「{x[k]}」")
            body[k] = x[k]
        if x["importance"] and x["importance"] not in [str(i) for i in range(1, 10)]: bad.append(f"重要性「{x['importance']}」")
        body["importance"] = x["importance"]
        for k in ("design_n", "eff_type", "eff_val", "eff_ci", "abs_val", "abs_ci", "note"): body[k] = x[k]
        for k, label in (("effect_summary", "効果の要約"), ("strata", "化学療法の分類ごとの結論")):   # 様式の列にない欄: コメントの行の「効果の要約: …」の行。その行がなければ、いまの内容のまま
            v = I.comment_field(x["comment"], label); body[k] = v if v is not None else str(was.get(k) or "")
        if bad: problems.append(where + ": " + "、".join(bad) + " を、様式の値(判定は 0、-1、-2。上昇要因は 0、+1、+2。エビデンスの強さは A〜D。人数は 0 以上の整数。重要性は 1〜9)にしてください"); continue
        changes = [f"{SR8_LABEL[k]}: {show(I.text(was.get(k)))} → {show(body[k])}" for k in body if I.text(was.get(k)) != str(body[k]) and not (k == "certainty" and str(was.get(k) or "") == body[k])]
        ops.append({"key": o, "outcome": o, "changed": len(changes), "body": body}); rows.append({"label": o, "group": "", "changes": changes, "skip": ""})
    return {"rows": rows, "ops": ops, "problems": problems, "modes": [["approve", "全てのアウトカムを、承認として記録する"]]}


def screening_mine(cqid, actor):
    """スクリーニングの対象の文献と、この委員の判定: [(文献, その文献の全ての判定, この委員の判定, 二次の対象か)]"""
    cands, recs = screen_data(cqid); me = actor["pid"]; out = []
    for cd in cands:
        rs = recs.get(cd["pmid"], []); my = next((r for r in rs if r["reviewer"] == me), None) or {}
        out.append((cd, rs, my, bool(cd.get("direct")) or (my.get("s1") or {}).get("decision") in ("採用", "保留") or to_s2(cd, stage_result(cd, rs, "s1"))))
    return out


def import_screening(cqid, c, actor, data):
    """判定用の一覧(Excel)を読み、記入された判定のうち、記録と違うものを、記録する内容(画面の判定の入力と同じ内容)にする。"""
    import imports as I
    R = I.read_screening(data); problems = list(R["problems"]); ops = []; count = {"s1": {}, "s2": {}}; same = 0; me = actor["pid"]
    if not is_assignee(actor, c): return {"rows": [], "ops": [], "problems": ["判定を記録できるのは、この項目の担当の委員です。統括委員会が代わりに登録するときは、「登録する委員」で担当の委員を選んでください"], "modes": []}
    by = {cd["pmid"]: (cd, rs, my, t2) for cd, rs, my, t2 in screening_mine(cqid, actor)}
    for x in R["rows"]:
        if not (x["s1"] or x["s2"]): continue
        where = f"{x['row']}行(PMID {x['pmid']})"; hit = by.get(x["pmid"])
        if not hit: problems.append(where + ": この項目のスクリーニングの対象にある文献の行を、取り込みます"); continue
        cd, rs, my, t2 = hit
        for st, dec, reason in (("s1", x["s1"], x["s1_reason"]), ("s2", x["s2"], x["s2_reason"])):
            if not dec: continue
            cur = my.get(st) or {}; reason = reason if dec == "除外" else ""; ja = STAGE_JA[st]
            if cur.get("decision") == dec and cur.get("reason", "") == reason: same += 1; continue
            if dec not in (S1_DEC if st == "s1" else S2_DEC): problems.append(where + f": {ja}の判定「{dec}」を、{'・'.join(S1_DEC if st == 's1' else S2_DEC)} から選んでください"); continue
            if st == "s1" and cd.get("direct"): problems.append(where + ": 二次に直接追加した文献です。二次の判定の欄に記入してください"); continue
            if st == "s2" and not (t2 or x["s1"] in ("採用", "保留")): problems.append(where + ": 二次の判定は、一次が 採用・保留 の文献(「二次の対象」が「対象」の行)に記入してください"); continue
            if dec == "除外" and reason not in SCREEN_REASONS: problems.append(where + f": {ja}の除外理由「{reason}」を、選択肢から選んでください"); continue
            if st == "s1" and reason in S2_ONLY_REASONS: problems.append(where + f": 除外理由「{reason}」は、二次(全文)で使う理由です。一次は、ほかの理由を選んでください"); continue
            if cur.get("decision"):
                if any((r.get(st) or {}).get("decision") for r in rs if r["reviewer"] != me) or (cd.get("final") or {}).get(st): problems.append(where + f": {ja}は、2名の判定がそろっています。変更は、画面の「協議の結論」で記録します"); continue
                if not x["change_reason"]: problems.append(where + f": 記録済みの{ja}の判定({cur['decision']})を変える行です。「判定を変える理由」の列に、理由を記入してください"); continue
            count[st][dec] = count[st].get(dec, 0) + 1
            ops.append({"key": f"{x['pmid']}|{st}", "pmid": x["pmid"], "stage": st, "decision": dec, "reason": reason, "change_reason": x["change_reason"] if cur.get("decision") else "", "changed": 1})
    rows = [{"label": f"{STAGE_JA[st]}の判定", "group": "", "changes": [f"{k} {v}件" for k, v in count[st].items()], "skip": ""} for st in ("s1", "s2") if count[st]]
    if same: rows.append({"label": "記録済みの判定と同じ行", "group": "", "changes": [f"{same}件"], "skip": "記録済み"})
    return {"rows": rows, "ops": ops, "problems": problems, "modes": [["record", "記入された判定を、記録する"]] if ops else []}


def import_etd(cqid, c, actor, data):
    """CQ・FRQ の Update 版(Word)を読み、推奨文(FRQ は記載)と解説を、「EtD・推奨」の記録にする内容を作る。"""
    import imports as I, guideline, viewer
    frq = c.get("kind") == "FRQ"; first = "記載" if frq else "推奨文"
    if not (is_assignee(actor, c) or set(actor["groups"]) & (ROLE_GROUP | ROLE_LEAD)): return {"rows": [], "ops": [], "problems": ["推奨文・解説を記録できるのは、この項目の担当の委員、作成グループ、SR委員長です"], "modes": []}
    try: blocks = guideline.from_view(viewer.docx_view(data))
    except Exception: return {"rows": [], "ops": [], "problems": ["Word のファイル(.docx)として開けるファイルを選んでください"], "modes": []}
    R = I.read_update(blocks, frq); problems = list(R["problems"]); e = etd_get(cqid) or {}; g = get("GL2023", cqid) or {}
    rec = "" if R["rec"] in guideline.NONE_OLD else R["rec"]; narr = "" if R["narrative"] in guideline.NONE_OLD else R["narrative"]
    if not problems and not (rec or narr): problems.append(f"「{first}」と「解説」に、文を記入したファイルを選んでください")
    if not problems and rec == str(g.get("rec") or "") and narr == "\n".join(p["text"] for p in g.get("paragraphs") or []) and g:
        problems.append("推奨文と解説が、2023年版の記述と同じです。改訂した文を保存したファイルを選んでください")
    if problems: return {"rows": [], "ops": [], "problems": problems, "modes": []}
    changes = [k for k, a, b in ((first, rec, str(e.get("rec_draft") or "")), ("解説", narr, str(e.get("narrative") or ""))) if a != b]
    rows = [{"label": first, "group": "", "changes": [rec[:300] + ("…" if len(rec) > 300 else "")], "skip": "" if first in changes else "記録済みの文と同じ"},
            {"label": f"解説({len(narr)}字)", "group": "", "changes": [narr[:300] + ("…" if len(narr) > 300 else "")], "skip": "" if "解説" in changes else "記録済みの文と同じ"}]
    if R["tables"]: rows.append({"label": "表", "group": "", "changes": [f"{R['tables']}件"], "skip": "Word のファイルに残る(記録するのは、文だけ)"})
    note = f"いまの記録は、{e.get('saved_name', '')} が {str(e.get('saved_at', ''))[:16].replace('T', ' ')} に保存した版(第{int(e['rev'])}版)です。記録すると、ファイルの文が、次の版になります。いまの版は、「EtD・推奨」の「保存の記録」に残ります。" if e.get("rev") and changes else ""
    ops = [{"key": "etd", "changed": len(changes), "body": {"rec_draft": rec, "narrative": narr, "rev": int(e.get("rev", 0))}}] if changes or e.get("status", "下書き") == "下書き" else []
    return {"rows": rows, "ops": ops, "problems": [], "note": note, "modes": [["save", "下書きとして記録する"], ["submit", "提出として記録する"]] if ops else []}


def import_file(cqid, c, actor, kind):
    """委員が受け取るファイル: 判定用の一覧、その委員の評価を入れた SR-5・SR-8 の様式、Update 版。戻り値: (ファイル名, 内容 または None, 保存済みのキー)"""
    import imports as I, minds_forms as M
    who = fname(actor["name"] or "委員"); nm = fname(c["title"])
    plan = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8"))
    if kind == "screening":
        ab = {a["sk"].split("#", 1)[1]: a.get("abstract", "") for a in query("ABS", f"{cqid}#")}
        rows = [{**{k: cd.get(k, "") for k in ("pmid", "title", "authors", "journal", "year", "source")}, "ai": (cd.get("ai_s1") or {}).get("decision", ""), "ai_reason": (cd.get("ai_s1") or {}).get("reason", ""),
                 "s1": (my.get("s1") or {}).get("decision", ""), "s1_reason": (my.get("s1") or {}).get("reason", ""), "s2_target": t2, "s2": (my.get("s2") or {}).get("decision", ""), "s2_reason": (my.get("s2") or {}).get("reason", ""), "abstract": ab.get(cd["pmid"], "")}
                for cd, rs, my, t2 in screening_mine(cqid, actor)]
        return f"スクリーニングの判定用の一覧_{nm}_{who}.xlsx", I.screening_book(plan["タイトル"], c["title"], actor["name"], rows, SCREEN_REASONS, S2_ONLY_REASONS), ""
    if kind in ("sr5", "sr8"):
        d = form_data(cqid, c); me = actor["pid"]
        if kind == "sr5":   # 確定の前の行は、この委員の評価(なければ、AI下書き)
            mine = {}
            for r in query("F45", f"{cqid}#"):
                base, reviewer = r["sk"].rsplit("#", 1); _, pm, o = base.split("#", 2)
                if reviewer == me: mine[(pm, o)] = r
            d["evid"] = [r if r["state"] == "確定" or (r["pmid"], r["outcome"]) not in mine else
                         {**r, **{k: mine[(r["pmid"], r["outcome"])].get(k) for k in ("items", "counts", "effect", "note")}, "state_text": f"{actor['name']} の評価({'承認済み' if mine[(r['pmid'], r['outcome'])].get('submitted') else '一時保存'})"} for r in d["evid"]]
            return f"chap4_SR_5_{nm}_{who}.xlsx", M.sr5(d), ""
        oks = {r["outcome"]: r for r in query("SR8OK", f"{cqid}#") if r.get("by") == me}
        d["sr8"] = [r if r["state"] == "確定" or r["outcome"] not in oks else {**r, **{k: v for k, v in oks[r["outcome"]].items() if k not in ("pk", "sk", "by", "by_name", "at", "updated_at")}, "state_text": f"{actor['name']} の評価(承認済み)"} for r in d["sr8"]]
        return f"chap4_SR_8_{nm}_{who}.xlsx", M.sr8(d), ""
    u = next(iter(update_units({**actor, "groups": list(set(actor["groups"]) | {"作成グループ"})}, f"cq/{cqid}")), None)   # Update 版(共有ドライブで編集された版。なければ、ポータルの記録から作った版)
    return (u["name"], None, u["key"]) if u else ("", None, "")


def imports(method, parts, body, user):
    # GET  /import/<cq>          取り込みの画面の内容(代行で登録できる委員、Update 版の有無)
    # POST /import/<cq>/file     受け取るファイルを作る {kind, member}: 判定用の一覧、その委員の評価を入れた SR-5・SR-8 の様式、Update 版
    # POST /import/<cq>/read     ファイルを読み、記録する内容と、直す箇所を返す(記録しない) {kind, member, name, data(base64)}。etd は {source: "update"} で、ポータルにある Update 版を読む
    # POST /import/<cq>/write    記録する {kind, member, ops, mode, name}。記録は、画面からの操作と同じ処理で行う
    if len(parts) < 2: return resp(400, {"error": "CQ が必要です"})
    cqid = parts[1]; c = get("CQ", cqid); sub = parts[2] if len(parts) > 2 else ""; chair = "統括委員会" in set(user["groups"]); labels_ = dict(IMPORT_KINDS)
    if not c: return resp(404, {"error": "該当する記録は 0件です"})
    if method == "GET" and not sub:
        ms = [{"id": m["sk"], "name": m.get("name", "")} for m in sorted(query("MEMBER"), key=lambda m: m.get("name", "")) if cqid in (m.get("cqs") or [])] if chair else []
        u = get("UPD", f"cq/{cqid}") or {}
        return resp(200, {"cq": cqid, "title": c["title"], "frq": c.get("kind") == "FRQ", "outcomes": c.get("outcomes") or [], "kinds": IMPORT_KINDS, "me": {"id": user["pid"], "name": user["name"], "assignee": is_assignee(user, c)}, "proxy": chair, "members": ms,
                          "update": {"at": str(u.get("at", ""))[:10], "by": u.get("by", "")} if u.get("key") else None})
    if method != "POST" or sub not in ("file", "read", "write"): return resp(405, {"error": "方法が不正です"})
    kind = str(body.get("kind", "")); actor = import_actor(user, body.get("member"))
    if kind not in labels_: return resp(400, {"error": "取り込みの種類が不正です"})
    if actor is None: return resp(404, {"error": "「登録する委員」で、委員の一覧にある委員を選んでください"})
    if not actor["name"]: return resp(400, {"error": "氏名の登録の前です。統括委員長に連絡してください"})
    proxy = bool(actor.get("via")); who = {"id": actor["pid"], "name": actor["name"]}
    if sub == "file":
        if not (is_assignee(actor, c) or set(actor["groups"]) & (ROLE_GROUP | ROLE_LEAD)): raise Forbidden("この CQ の担当の委員、SR委員長、作成グループ、統括委員会に限ります")
        if kind == "screening" and not is_assignee(actor, c): return resp(400, {"error": "判定用の一覧は、担当の委員ごとに作ります。「登録する委員」で、担当の委員を選んでください"})
        name, data, key = import_file(cqid, c, actor, kind)
        if data is not None:
            key = f"imports/{cqid}/out/{actor['pid']}/{name}"
            s3().put_object(Bucket=BUCKET, Key=key, Body=data, ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        if not key: return resp(404, {"error": "受け取るファイルの作成に失敗しました"})
        url = s3().generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": key, "ResponseContentDisposition": "attachment; filename*=UTF-8''" + __import__("urllib.parse", fromlist=["x"]).quote(name)}, ExpiresIn=900)
        audit(user, "取り込み用のファイルの出力", cqid, f"{labels_[kind]}。対象の委員: {actor['name']}"); return resp(200, {"url": url, "name": name, "member": who, "proxy": proxy})   # 出力は、登録ではない: 操作した人の記録にし、「代行…が登録」の文を付けない
    if sub == "read":
        name = re.sub(r"[\\/\x00-\x1f]", "_", str(body.get("name", "")))[:120]; key = ""
        if kind == "etd" and body.get("source") == "update":
            u = get("UPD", f"cq/{cqid}") or {}
            if not u.get("key"): return resp(404, {"error": "共有ドライブで編集された Update 版は、fetch.sh がポータルに反映した後に、読めます"})
            data = s3().get_object(Bucket=BUCKET, Key=u["key"])["Body"].read(); name = "共有ドライブで編集された Update 版"; key = u["key"]
        else:
            raw = str(body.get("data", ""))
            if not raw or len(raw) > IMPORT_MAX: return resp(400, {"error": "3.5MB までのファイルを選んでください"})
            try: data = base64.b64decode(raw, validate=True)
            except Exception: return resp(400, {"error": "ファイルの読み込みに失敗しました。もう一度、ファイルを選んでください"})
            key = f"imports/{cqid}/{kind}/{actor['pid']}/{now()[:19].replace(':', '')}_{fname(name.rsplit('.', 1)[0])}.{'docx' if kind == 'etd' else 'xlsx'}"
            s3().put_object(Bucket=BUCKET, Key=key, Body=data)   # 取り込みの元のファイルを、残す(代行の登録の確認に使う)
        r = {"sr5": import_sr5, "sr8": import_sr8, "screening": import_screening, "etd": import_etd}[kind](cqid, c, actor, data)
        if not (r["rows"] or r["ops"] or r["problems"]): r["problems"] = ["記入された内容(スクリーニングは、判定の列。SR-5・SR-8 は、研究・アウトカムの行)があるファイルを選んでください"]
        return resp(200, {**r, "kind": kind, "label": labels_[kind], "member": who, "proxy": proxy, "name": name, "file": key})
    ops = body.get("ops") or []; mode = str(body.get("mode", "")); results = []
    if not isinstance(ops, list) or len(ops) > 100: return resp(400, {"error": "1回に記録できるのは 100件までです"})
    for op in ops:
        if not isinstance(op, dict): continue
        if kind == "sr5":
            code, r = inner(f45, "PUT", ["f45", cqid, str(op.get("pmid", "")), str(op.get("outcome", ""))], {**(op.get("body") or {}), "submitted": mode == "approve"}, actor)
            msg = "2名の内容が一致し、確定" if r.get("final") else ("承認" if mode == "approve" else "一時保存")
        elif kind == "sr8":
            code, r = inner(sr8, "PUT", ["sr8", cqid, str(op.get("outcome", ""))], op.get("body") or {}, actor); msg = "2名の承認が一致" if r.get("agreed_by") else "承認"
        elif kind == "screening":
            code, r = inner(screening, "PUT", ["screening", cqid, str(op.get("pmid", ""))], {k: op.get(k, "") for k in ("stage", "decision", "reason", "change_reason")}, actor); msg = "記録"
        else:
            code, r = inner(etd, "PUT", ["etd", cqid], {**{k: str((op.get("body") or {}).get(k, "")) for k in ("rec_draft", "narrative")}, **({"rev": (op.get("body") or {})["rev"]} if "rev" in (op.get("body") or {}) else {}), **({"status": ETD_SUBMITTED} if mode == "submit" else {})}, actor)
            msg = "提出" if mode == "submit" else "下書き"
        results.append({"key": str(op.get("key", "")), "ok": code == 200, "msg": msg if code == 200 else str(r.get("error", "記録に失敗しました"))})
    n = sum(1 for x in results if x["ok"]); ng = len(results) - n
    src = re.sub(r"[\x00-\x1f]", " ", str(body.get("name", "")))[:120]
    audit(actor, "Word・Excel の取り込み", cqid, f"{labels_[kind]}。ファイル: {src}。記録 {n}件" + (f"、記録を見送った行 {ng}件" if ng else ""))
    return resp(200, {"results": results, "recorded": n, "failed": ng, "member": who, "proxy": proxy})
