"""統括委員長の利用者を Cognito に作り、統括委員会のグループに入れる。必要なら初期データ(企画書)を入れる。
  python3 platform/portal/scripts/admin_user.py <メールアドレス> <氏名>           招待メールを送る
  python3 platform/portal/scripts/admin_user.py --users                          利用者プールの利用者の一覧(メールアドレス・氏名・グループ)
  ./member.sh <氏名> <メールアドレス>(= admin_user.py --pre)                    委員のメールアドレスを、その委員の記録に、あらかじめ登録する(統括委員長の指示 2026-12-11)。統括委員長の Mac では、./member.sh で実行する(リポジトリの .venv を使う)。
      アカウントが作成済みのときは、その場で登録する。作成の前のときは、本人が、そのメールアドレスで Sign up を済ませると、初回のログインで、その委員の記録の役割で使える(氏名の選択は、ない)
  python3 platform/portal/scripts/admin_user.py --diagnose [<メールアドレス>]    ログインできない原因を調べる(ログイン画面の設定との一致、利用者の状態、大文字・小文字の違い、ログイン試験)
  python3 platform/portal/scripts/admin_user.py --password [<メールアドレス>]     既存の利用者のパスワードを直接設定し、直後にログイン試験をする(確認コード不要)
  python3 platform/portal/scripts/admin_user.py --chair <メールアドレス> <氏名>   統括委員長の利用者を作り(なければ)、パスワードを設定し、統括委員会に入れる(招待メールは送らない)
  python3 platform/portal/scripts/admin_user.py --seed <メールアドレス>            その利用者として POST /admin/seed を実行(仮パスワードの入力を求める)
  python3 platform/portal/scripts/admin_user.py --gl2023 <etd_2023.json> <メールアドレス>   2023年版の記述(run_jascc.sh first が作る)を取り込む
  python3 platform/portal/scripts/admin_user.py --outcomes <メールアドレス> [アウトカム名]   全CQ・FRQにアウトカムを登録する(既定は CIPN。統括委員長の決定 2026-11-16)。
      アウトカムの登録前の CQ だけに登録する。別のアウトカムが登録済みの CQ は変えずに一覧に出す
展開の出力(platform/portal/out/outputs.json)から、利用者プールと API の URL を読む。
"""
import getpass, json, os, re, sys, time, urllib.error, urllib.request
import boto3
from botocore.exceptions import ConnectTimeoutError, EndpointConnectionError

# AWS に届く前の失敗(名前の解決、接続)。呼び出しは実行されていないため、同じ呼び出しを、もう一度試してよい(届いた後の失敗と、応答の待ち時間切れは、含めない)
NET_ERRORS = (EndpointConnectionError, ConnectTimeoutError)
NET_WAITS = (5, 15, 30, 60)   # もう一度試すまでの待ち時間(秒)
OFFLINE = "AWS に接続できません(このコンピューターのネットワーク)。Wi-Fi・VPN を確かめて、同じコマンドを、もう一度実行してください。済んだ内容は、ポータルに残っています。"


class Offline(Exception):
    """AWS に接続できない(ネットワーク)。認証情報の有無とは、別の失敗。"""


def reach(fn):
    """AWS への呼び出し。接続できないときは、待って、もう一度試す(NET_WAITS の回数)。それでも接続できないときは、Offline。"""
    for i, w in enumerate(NET_WAITS + (None,)):
        try: return fn()
        except NET_ERRORS as e:
            if w is None: raise Offline(OFFLINE) from e
            print(f"  AWS に接続できません。{w}秒後に、もう一度試します({i + 1}/{len(NET_WAITS)})", flush=True); time.sleep(w)

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = json.load(open(os.environ.get("JASCC_OUTPUTS") or os.path.join(HERE, "..", "out", "outputs.json"), encoding="utf-8"))["jascc-gl-portal"]
idp = boto3.client("cognito-idp", region_name="ap-northeast-1")


def live_config(site):
    """ログイン画面(CloudFront の config.js)が実際に使っている設定。取得できなければ None。"""
    try:
        txt = urllib.request.urlopen(site.rstrip("/") + "/config.js", timeout=6).read().decode("utf-8", "replace")
        return json.loads(txt[txt.index("{"):txt.rindex("}") + 1])
    except Exception:
        return None


def sync_with_site():
    """outputs.json(展開のときに保存した値)が古く、ログイン画面が別の利用者プール・クライアントを使っているとき、画面の設定に合わせる。
    (別のプールの利用者にパスワードを設定しても、画面からは反映されないため。)"""
    if os.environ.get("JASCC_OUTPUTS") or not OUT.get("SiteUrl"): return
    live = live_config(OUT["SiteUrl"])
    if not live: print("(ログイン画面の設定を取得できませんでした。outputs.json の値を使います)"); return
    diff = [(k, OUT.get(o), live.get(l)) for k, o, l in (("利用者プール", "UserPoolId", "userPoolId"), ("クライアント", "ClientId", "clientId")) if live.get(l) and OUT.get(o) != live.get(l)]
    if diff:
        print("【注意】ログイン画面が使っている設定は、outputs.json と違います。画面の設定に合わせます。\n" + "\n".join(f"  {k}: outputs.json={a} / ログイン画面={b}" for k, a, b in diff))
        OUT["UserPoolId"] = live.get("userPoolId", OUT["UserPoolId"]); OUT["ClientId"] = live.get("clientId", OUT["ClientId"])


sync_with_site()


def create(email, name):
    try:
        idp.admin_create_user(UserPoolId=OUT["UserPoolId"], Username=email, UserAttributes=[{"Name": "email", "Value": email}, {"Name": "email_verified", "Value": "true"}, {"Name": "name", "Value": name}],
                              DesiredDeliveryMediums=["EMAIL"])
        print("招待メールを送りました:", email)
    except idp.exceptions.UsernameExistsException:
        print("既に登録されています:", email)
    idp.admin_add_user_to_group(UserPoolId=OUT["UserPoolId"], Username=email, GroupName="統括委員会")
    print("統括委員会のグループに入れました")


def ask_password():
    """パスワードを 2回入力させる(12文字以上、大文字・小文字・数字を含む。ポータルの利用者プールの規則)。"""
    while True:
        a = getpass.getpass("新しいパスワード(12文字以上、大文字・小文字・数字を含む。入力は表示されません): "); b = getpass.getpass("もう一度: ")
        if a != b: print("2回の入力が違います"); continue
        if len(a) < 12 or not re.search("[a-z]", a) or not re.search("[A-Z]", a) or not re.search("[0-9]", a): print("12文字以上で、大文字・小文字・数字を含めてください"); continue
        return a


def chair(email, name, force=False):
    """統括委員長の利用者を作り(なければ。招待メールは送らない)、パスワードを設定し、統括委員会のグループに入れる。ログインできないときに使う。"""
    if not EMAIL_RE.fullmatch(email): sys.exit(f"メールアドレスの形ではありません: {email}")
    near = [x for x in suggest(email) if x != email]
    if near and not force and find_user(email)[0] is None: sys.exit(f"綴りが近い利用者が、既にいます: {' / '.join(near)}\n(綴りの間違いで、別の利用者を作らないため止めました。その利用者なら --password を使ってください。別の利用者として作る場合は、コマンドの最後に --force を付けてください)")
    stored, allm = find_user(email)
    if stored and stored != email: sys.exit(f"大文字・小文字だけが違う利用者が、既にいます: {', '.join(allm)}\n(別の利用者を作らないため、止めました。その表記で --password を実行してください)")
    try:
        idp.admin_create_user(UserPoolId=OUT["UserPoolId"], Username=email, MessageAction="SUPPRESS",
                              UserAttributes=[{"Name": "email", "Value": email}, {"Name": "email_verified", "Value": "true"}, {"Name": "name", "Value": name}])
        print("利用者を作りました(招待メールは送りません):", email)
    except idp.exceptions.UsernameExistsException:
        print("既に登録されています:", email)
    reset_password(email)
    idp.admin_add_user_to_group(UserPoolId=OUT["UserPoolId"], Username=email, GroupName="統括委員会")
    print("統括委員会のグループに入れました。ポータルで、このメールアドレスとパスワードでログインしてください")


def suggest(email):
    """入力に近いメールアドレス(綴りの間違い。例: akkiko と akiko)が、プールにあれば、示す。"""
    import difflib
    near = difflib.get_close_matches(email.lower(), [u["email"].lower() for u in pool_users()], n=2, cutoff=0.8)
    real = {u["email"].lower(): u["email"] for u in pool_users()}
    return [real[n] for n in near]


def not_found_message(email):
    near = suggest(email)
    return (f"【綴りの確認】もしかして: {' / '.join(near)}\n(入力は {email}。違いがないか確認してください。メールアドレスの指定は省略もできます)\n" if near else "") + users_help()


def find_user(email):
    """利用者を探す。この利用者プールは、ログインで大文字・小文字を区別する(Akiko@… と akiko@… は別の利用者)。完全一致がなければ、大文字・小文字を無視して探す。
    戻り値: (保存されているメールアドレス, 一致した全員のリスト)"""
    try:
        idp.admin_get_user(UserPoolId=OUT["UserPoolId"], Username=email); exact = [email]
    except idp.exceptions.UserNotFoundException:
        exact = []
    like = [u["email"] for u in pool_users() if u["email"].lower() == email.lower()]
    allm = list(dict.fromkeys(exact + like))
    return (exact[0] if exact else (like[0] if like else None)), allm


def login_test(email, password):
    """ポータルのログインと同じ認証(メールアドレスとパスワード)を、実際に行う。戻り値: (成功か, 説明)"""
    try:
        r = idp.initiate_auth(ClientId=OUT["ClientId"], AuthFlow="USER_PASSWORD_AUTH", AuthParameters={"USERNAME": email, "PASSWORD": password})
    except idp.exceptions.NotAuthorizedException as e:
        return False, f"認証できません(メールアドレスまたはパスワードが違う): {e}"
    except idp.exceptions.UserNotConfirmedException:
        return False, "アカウントが確認されていません(確認コードの入力が済んでいません)"
    except idp.exceptions.PasswordResetRequiredException:
        return False, "パスワードの再設定が求められています(--password で設定し直してください)"
    except idp.exceptions.UserNotFoundException:
        return False, "この利用者プール・クライアントに、この利用者がいません"
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:200]}"
    ch = r.get("ChallengeName")
    if ch == "NEW_PASSWORD_REQUIRED": return False, "初回のパスワード変更が求められています(--password で設定し直してください)"
    if ch in ("SOFTWARE_TOKEN_MFA", "MFA_SETUP", "SMS_MFA"): return True, f"パスワードは正しい。ログインのとき、多要素認証({ch})のコードも入力が必要です"
    return True, "ログインできました(パスワードは正しい)"


def reset_password(email=None):
    """既存の利用者のパスワードを、直接(確認コード・メールなしで)設定し、設定した直後に、実際のログイン試験を行う。
    メールアドレスの大文字・小文字が違うときは、保存されているものを使い、ログインで入力するメールアドレスを示す。"""
    if email is None: email = resolve_email(None)
    stored, allm = find_user(email)
    if not stored: sys.exit(f"利用者プールに、このメールアドレスの利用者がいません: {email}\n{not_found_message(email)}")
    if len(allm) > 1: print("【注意】大文字・小文字だけが違う利用者が複数います(ログインでは別の利用者として扱われます):", *allm, sep="\n  ")
    if stored != email: print(f"【注意】入力は {email} ですが、保存されているメールアドレスは {stored} です。ログインでは、この表記(大文字・小文字を含む)を入力してください")
    u = idp.admin_get_user(UserPoolId=OUT["UserPoolId"], Username=stored)
    if not u.get("Enabled", True): idp.admin_enable_user(UserPoolId=OUT["UserPoolId"], Username=stored); print("無効になっていた利用者を、有効にしました")
    if u.get("UserStatus") == "UNCONFIRMED":
        idp.admin_confirm_sign_up(UserPoolId=OUT["UserPoolId"], Username=stored); print("利用者を、確認済みにしました")
    if {a["Name"]: a["Value"] for a in u.get("UserAttributes", [])}.get("email_verified") != "true":
        idp.admin_update_user_attributes(UserPoolId=OUT["UserPoolId"], Username=stored, UserAttributes=[{"Name": "email_verified", "Value": "true"}]); print("メールアドレスを、確認済みにしました(「Forgot your password?」のメールが届くようにするため)")
    while True:
        pw = ask_password()
        try:
            idp.admin_set_user_password(UserPoolId=OUT["UserPoolId"], Username=stored, Password=pw, Permanent=True); break
        except idp.exceptions.InvalidPasswordException as e:
            print("利用者プールの規則に合いません:", str(e).split(":", 1)[-1].strip())
    print("パスワードを設定しました:", stored)
    ok, msg = login_test(stored, pw)
    print(("【確認OK】" if ok else "【確認NG】") + f" 設定した直後のログイン試験: {msg}")
    print(f"利用者プール {OUT['UserPoolId']} / クライアント {OUT['ClientId']}")
    if ok: print(f"ポータルでは、メールアドレス「{stored}」(大文字・小文字もそのまま)と、いま設定したパスワードでログインしてください")
    else: print("ログインできない原因は、上の説明のとおりです。--diagnose でも詳しく確認できます")


def diagnose(email=None):
    """ログインできない原因を調べる: ログイン画面の設定との一致、利用者の状態(大文字・小文字の違いを含む)、実際のログイン試験。"""
    print(f"outputs.json: 利用者プール {OUT['UserPoolId']} / クライアント {OUT['ClientId']}")
    live = live_config(OUT["SiteUrl"]) if OUT.get("SiteUrl") else None
    print(f"ログイン画面({OUT.get('SiteUrl', '')}): " + (f"利用者プール {live.get('userPoolId')} / クライアント {live.get('clientId')} / ドメイン {live.get('domain')}" if live else "設定を取得できませんでした"))
    if live and (live.get("userPoolId") != OUT["UserPoolId"] or live.get("clientId") != OUT["ClientId"]): print("【不一致】outputs.json と、ログイン画面が使っている設定が違います。(このスクリプトは、画面の設定に合わせて動いています)")
    elif live: print("一致しています(画面と、このスクリプトは、同じ利用者プール・クライアントを使っています)")
    if not email:
        us = pool_users()
        if len(us) != 1 and len([u for u in us if "統括委員会" in u["groups"]]) != 1: print(users_help()); return
        email = resolve_email(None)
    stored, allm = find_user(email)
    if not stored: print(f"この利用者プールに、{email} の利用者はいません(大文字・小文字を無視しても)。\n{not_found_message(email)}"); return
    for m in allm:
        u = idp.admin_get_user(UserPoolId=OUT["UserPoolId"], Username=m); at = {a["Name"]: a["Value"] for a in u.get("UserAttributes", [])}
        print(f"利用者 {m}: 状態 {u['UserStatus']}、{'有効' if u.get('Enabled', True) else '無効'}、メール確認 {at.get('email_verified', '')}、多要素認証 {u.get('UserMFASettingList') or 'なし'}、氏名 {at.get('name', '')}")
    if len(allm) > 1: print("【注意】大文字・小文字だけが違う利用者が複数います。ログインでは別の利用者として扱われます")
    if stored != email: print(f"【注意】入力は {email} ですが、保存されているのは {stored} です。ログインの画面では、保存されている表記を入力してください")
    pw = getpass.getpass(f"ログイン試験をします。{stored} のパスワードを入力(試験をしないときは、そのまま Enter。入力は表示されません): ")
    print(f"ログインで入力するメールアドレス: {stored}")
    if pw:
        ok, msg = login_test(stored, pw); print(("【OK】" if ok else "【NG】"), msg)


CONF = os.path.expanduser("~/.jascc_gl_portal.json")
EMAIL_RE = re.compile(r"[^@\s/]+@[^@\s/]+\.[^@\s/]+")


def email_arg(argv):
    """引数の中の、メールアドレスの形のもの(なければ None。保存済みのもの、または統括委員会の唯一の利用者が使われる)。"""
    return next((x for x in argv if EMAIL_RE.fullmatch(x)), None)


def pool_users():
    """利用者プールの全利用者: [{email, name, groups, status}]。status は、Cognito のアカウントの状態(UNCONFIRMED: 確認コードの入力の前)"""
    out, kw = [], {}
    while True:
        r = idp.list_users(UserPoolId=OUT["UserPoolId"], **kw)
        for u in r["Users"]:
            at = {a["Name"]: a["Value"] for a in u.get("Attributes", [])}
            gs = [g["GroupName"] for g in idp.admin_list_groups_for_user(UserPoolId=OUT["UserPoolId"], Username=u["Username"])["Groups"]]
            out.append({"email": at.get("email", u["Username"]), "name": at.get("name", ""), "groups": gs, "status": u.get("UserStatus", ""), "uid": at.get("sub", "")})
        if "PaginationToken" not in r: return out
        kw = {"PaginationToken": r["PaginationToken"]}


def user_state(u):
    """アカウントが、ログインのどこまで進んだか(Cognito の状態と、役割の有無から)と、次に誰が何をするか。"""
    if u.get("status") == "UNCONFIRMED": return "確認コードの入力の前 → 本人が、メール(差出人 no-reply@verificationemail.com)の確認コードを、Sign up の画面に入力する"
    if u.get("status") in ("FORCE_CHANGE_PASSWORD", "RESET_REQUIRED"): return "パスワードの設定の前 → 本人が、ログインの画面で、パスワードを設定する"
    if not u["groups"]: return "氏名の登録の前 → 統括委員長が、ポータルの「利用者」で、その委員の行の「変更」を押し、「アカウントを登録する」に、このメールアドレスを入れて「保存」を押す(本人が、委員の一覧から氏名を選んでもよい)"
    return "ログインできる(ログインすると、画面が開く)"


def member_state(u, members):
    """このアカウントが、どの委員の記録に登録されているか(ポータルの記録。UID で照合する)。members: ポータルの委員の記録の一覧(GET /users)。None のときは、空(ポータルに問い合わせていない)。
    本番の出力(2026-12-20)の食い違いへの対応: 一覧は、役割があるアカウントを「登録済み」と表示し、設定の確認は「委員の記録への登録は 0件」と表示していた。2つは、別の事実である
    (アカウントに役割があること / 委員の記録に、アカウントが登録されていること)。一覧に、両方を出す。"""
    if members is None: return ""
    m = next((x for x in members if any(a.get("uid") and a.get("uid") == u.get("uid") for a in x.get("accounts") or [])), None)
    if m: return f"委員の記録: {m.get('name', '')} に登録済み"
    return "委員の記録への登録の前 → 統括委員長が、./member.sh <その委員の氏名> " + u["email"] + " を実行する(推奨の投票の投票者と、作業の記録の氏名に、委員の記録を使うため)"


def member_lines(m):
    """委員の記録(ポータルに保存された内容)の表示: 役割、登録されたアカウント、あらかじめ登録したメールアドレス。"""
    acc = [f"{a.get('email', '')}({str(a.get('registered_at', ''))[:10]} 登録)" for a in m.get("accounts") or []]; pre = [f"{a.get('email', '')}({str(a.get('at', ''))[:10]} {a.get('by', '')})" for a in m.get("pre") or []]
    return [f"ポータルの記録: {m.get('name', '')}", f"  役割: {'・'.join(m.get('roles') or []) or 'なし'}", f"  登録されたアカウント {len(acc)}件" + (": " + "、".join(acc) if acc else ""),
            f"  あらかじめ登録したメールアドレス {len(pre)}件" + (": " + "、".join(pre) if pre else "")]


def pre_register(name, addr=None, email=None, tok=None, out=print):
    """委員の記録(氏名で探す。空白の有無は、区別しない)に、メールアドレスを登録する。addr がないときは、その委員の記録を表示する(何も変えない)。
    登録の後に、ポータルに保存された記録を読み直して、表示する(登録されたことを、保存された内容で確かめる)。戻り値: 読み直した委員の記録。"""
    tok = tok or token(email); key = lambda x: re.sub(r"[\s　]+", "", str(x or ""))
    def find():
        ms = tok.call("GET", "/users")
        if isinstance(ms, dict): sys.exit(f"委員の記録の一覧を、ポータルから読めません: {ms.get('error') or ms}")
        hit = [m for m in ms if key(m.get("name")) == key(name)]
        if len(hit) != 1: sys.exit(f"委員の記録に、氏名「{name}」が {len(hit)}件です。「利用者」の画面の氏名のとおりに、指定してください。")
        return hit[0]
    m = find()
    if not addr:
        for x in member_lines(m): out(x)
        return m
    a = addr.strip().lower(); r = tok.call("POST", "/users", {"id": m["id"], "email": addr}) or {}
    if r.get("error"): sys.exit(f"登録できません: {r['error']}")
    m = find(); done = any(x.get("email") == a for x in m.get("accounts") or []); pre = any(x.get("email") == a for x in m.get("pre") or [])   # ポータルに保存された記録を、読み直す
    for x in member_lines(m): out(x)
    if done: out(f"[OK] {m['name']} 先生の記録に、{a} のアカウントが登録されています。本人が「ログイン」を押すと、この役割で、画面が開きます。")
    elif pre: out(f"[OK] {m['name']} 先生の記録に、{a} が、あらかじめ登録されています。本人が、このメールアドレスで Sign up を済ませると、その場で、この役割で使えます(氏名の選択は、ありません)。")
    else: sys.exit(f"[NG] {m['name']} 先生の記録に、{a} が見つかりません。この出力を、そのまま貼ってください。")
    return m


def users_help(members=None):
    us = pool_users(); line = lambda u: (f"  {u['email']}  {u['name']}  {'・'.join(u['groups']) or '(グループなし)'}\n      状態: {user_state(u)}" + (f"\n      {member_state(u, members)}" if members is not None and u.get("status") != "UNCONFIRMED" else ""))
    return f"利用者プール {OUT['UserPoolId']} の利用者({len(us)}人):\n" + "\n".join(line(u) for u in us) + \
        "\n一覧にメールアドレスがない委員は、Sign up が済んでいません(パスワードは、12文字以上で、英大文字・英小文字・数字を、それぞれ 1字以上)。" if us else \
        f"利用者プール {OUT['UserPoolId']} に、利用者がいません。次で統括委員長の利用者を作ってください:\n  python3 platform/portal/scripts/admin_user.py <メールアドレス> 華井明子"


def users_report(tok=None, out=print):
    """アカウントの一覧(./member.sh)。ポータルの委員の記録(GET /users)を読み、アカウントごとに、状態と、委員の記録への登録の有無を表示する。
    委員の記録を読めないときは、その理由を示し、アカウントの状態だけを表示する。
    2026-12-21 の本番の出力: この処理が、定義のない名前(Tok)を呼び、「読めませんでした(NameError)」と表示した(AI の書き誤り。テストは、文字の並びだけを確かめていた)。"""
    try:
        ms = (tok or token()).call("GET", "/users")
        if not isinstance(ms, list): out(f"ポータルの委員の記録を、読めませんでした({(ms or {}).get('error', ms) if isinstance(ms, dict) else ms})。アカウントの状態だけを表示します。"); ms = None
    except Exception as e:
        if type(e).__name__ == "Offline": raise
        ms = None; out(f"ポータルの委員の記録を、読めませんでした({type(e).__name__}: {e})。アカウントの状態だけを表示します。")
    out(users_help(ms)); return ms


def resolve_email(email=None):
    """使う利用者のメールアドレスを決める。指定がなければ、保存済みのもの、なければ統括委員会の唯一の利用者。プールにいなければ、プールの利用者の一覧を示して止まる。"""
    if email is not None and not EMAIL_RE.fullmatch(email): sys.exit(f"メールアドレスの形ではありません: {email}")
    if email is None:
        try: saved = json.load(open(CONF, encoding="utf-8")).get("email", "") if os.path.exists(CONF) else ""
        except ValueError: saved = ""
        email = saved if EMAIL_RE.fullmatch(saved or "") else None
    if email is None:
        admins = [u for u in pool_users() if "統括委員会" in u["groups"]]
        if len(admins) != 1: sys.exit("使う利用者を決められません。メールアドレスを指定してください。\n" + users_help())
        email = admins[0]["email"]; print("統括委員会の利用者:", email)
    try:
        idp.admin_get_user(UserPoolId=OUT["UserPoolId"], Username=email)
    except idp.exceptions.UserNotFoundException:
        sys.exit(f"利用者プールに、このメールアドレスの利用者がいません: {email}\n{not_found_message(email)}\n(上の一覧の統括委員会のメールアドレスで、もう一度実行してください。メールアドレスの指定は、省略もできます)")
    try:
        cfg = json.load(open(CONF, encoding="utf-8")) if os.path.exists(CONF) else {}
        if cfg.get("email") != email: cfg["email"] = email; json.dump(cfg, open(CONF, "w", encoding="utf-8"), ensure_ascii=False)
    except (OSError, ValueError): pass
    return email


class Session:
    """ポータルの API を、統括委員長の AWS 認証情報で直接呼ぶ(Lambda を invoke。パスワード不要)。
    利用者のメールアドレスとグループは Cognito から読み、監査記録(AUDIT)にはその利用者が記録される。
    AWS 認証情報が無いときは、Cognito のパスワードで ID トークンを取り、API Gateway 経由で呼ぶ。"""

    def __init__(self, email=None):
        self.tok = None; self.fn = None; why = ""
        try:
            reach(lambda: boto3.client("sts", region_name="ap-northeast-1").get_caller_identity()); has_aws = True
        except Offline: raise   # 接続できないときは、認証情報が無い場合の手順(パスワード)に進まない
        except Exception as e:
            has_aws = False; why = type(e).__name__
        try:
            if has_aws: email = resolve_email(email)
        except NET_ERRORS as e: raise Offline(OFFLINE) from e
        self.email = email
        try:
            if not has_aws: raise RuntimeError(why)
            fns = reach(lambda: boto3.client("lambda", region_name="ap-northeast-1").list_functions()["Functions"])
            cands = [f["FunctionName"] for f in fns if f["FunctionName"].startswith("jascc-gl-portal-Api")]
            if len(cands) != 1: raise RuntimeError(f"API の Lambda が特定できません: {cands}")
            self.fn = cands[0]
            groups = [g["GroupName"] for g in idp.admin_list_groups_for_user(UserPoolId=OUT["UserPoolId"], Username=email)["Groups"]]
            if not groups: raise RuntimeError(f"{email} はどのグループにも入っていません")
            uid = next((a["Value"] for a in idp.admin_get_user(UserPoolId=OUT["UserPoolId"], Username=email).get("UserAttributes", []) if a["Name"] == "sub"), "")
            if not uid: raise RuntimeError(f"{email} のアカウントの UID が、取得できません")
            self.claims = {"email": email, "email_verified": "true", "cognito:groups": groups, "sub": uid}   # IAM の権限で、関数を直接呼ぶ(API の認証を通らない)。利用者は、アカウントの UID で識別する
            print(f"AWS 認証情報で実行(利用者 {email}、グループ {'・'.join(groups)})")
        except NET_ERRORS as e: raise Offline(OFFLINE) from e
        except Exception as e:
            if isinstance(e, Offline) or self.fn is not None or "特定できません" in str(e) or "グループ" in str(e): raise
            print(f"AWS 認証情報を使えないため({why or type(e).__name__})、ポータルのパスワードで認証します")
            self.tok = _id_token(email)

    def call(self, method, path, data=None):
        body = json.dumps(data, ensure_ascii=False) if data is not None else None
        if self.fn:
            ev = {"rawPath": path, "requestContext": {"http": {"method": method}, "authorizer": {"jwt": {"claims": self.claims}}}, "body": body, "source": "mac"}   # source: 作成経過の記録に、設定(この Mac のスクリプト)からの呼び出しと残す
            from botocore.config import Config   # 関数の実行時間の上限(900秒)まで待つ。待ち時間切れで同じ呼び出しを繰り返さない(SR のやり直しなど、時間がかかる処理のため)
            cl = boto3.client("lambda", region_name="ap-northeast-1", config=Config(read_timeout=910, connect_timeout=10, retries={"max_attempts": 1}))
            r = reach(lambda: cl.invoke(FunctionName=self.fn, Payload=json.dumps(ev).encode()))   # 接続できないとき(関数に届く前)だけ、待って、もう一度試す
            out = json.loads(r["Payload"].read().decode() or "{}")
            if "FunctionError" in r: raise RuntimeError(f"API の実行に失敗: {out}")
            res = json.loads(out.get("body") or "{}")
            if out.get("statusCode", 200) >= 400: return {"error": f"{out.get('statusCode')} {json.dumps(res, ensure_ascii=False)[:200]}"}
            return res
        req = urllib.request.Request(OUT["ApiUrl"] + path, method=method, headers={"Authorization": "Bearer " + self.tok, "Content-Type": "application/json"}, data=body.encode() if body else None)
        try:
            return json.loads(urllib.request.urlopen(req).read().decode())
        except urllib.error.HTTPError as e:
            return {"error": f"{e.code} {e.read().decode()[:200]}"}
        except urllib.error.URLError as e: raise Offline(OFFLINE) from e


def _id_token(email):
    pw = getpass.getpass("パスワード(仮パスワードの場合は初回ログインで変更後のもの): ")
    r = reach(lambda: idp.initiate_auth(ClientId=OUT["ClientId"], AuthFlow="USER_PASSWORD_AUTH", AuthParameters={"USERNAME": email, "PASSWORD": pw}))
    if r.get("ChallengeName") == "NEW_PASSWORD_REQUIRED":
        new = getpass.getpass("新しいパスワード(12文字以上、大文字・小文字・数字): ")
        r = idp.respond_to_auth_challenge(ClientId=OUT["ClientId"], ChallengeName="NEW_PASSWORD_REQUIRED", Session=r["Session"], ChallengeResponses={"USERNAME": email, "NEW_PASSWORD": new})
    return r["AuthenticationResult"]["IdToken"]


def token(email=None):
    return Session(email)


def post(path, tok, data):
    print(json.dumps(tok.call("POST", path, data), ensure_ascii=False))


def seed(email):
    r = token(email).call("POST", "/admin/seed", {})
    if "error" in r: raise SystemExit(r["error"])
    print(f"企画書の項目(CQ・FRQ・総論): 新しく作った {r['created']}件、企画書に合わせて変えた {len(r['updated'])}件" + (f"({'、'.join(r['updated'])})" if r["updated"] else "") + f"。委員の記録: 新しく作った {len(r.get('members') or [])}件")
    if r.get("withdrawn"): print("  辞退の反映(委員の記録):", "、".join(r["withdrawn"]))
    if r.get("added"): print("  担当の追加の反映(委員の記録):", "、".join(r["added"]))
    if r.get("replaced"): print("  担当の交代の反映(委員の記録):", "、".join(r["replaced"]))
    if r.get("renamed"): print("  氏名の表記(委員の記録を、名簿の表記にした):", "、".join(r["renamed"]))


def migrate_users(email):
    """委員の記録を、企画書の名簿から作り(まだない委員だけ)、以前の版の利用者の記録を、委員の記録へのアカウントの登録に移す。"""
    r = token(email).call("POST", "/admin/migrate-users", {})
    if "error" in r: raise SystemExit(r["error"])
    print(f"委員の記録: {r['members']}件(今回、企画書の名簿から作った {len(r['made'])}件)。アカウントの登録がある委員: {r['registered']}名(登録されたアカウント {r['accounts']}件。今回、以前の版の記録から移した {len(r['moved'])}件)")
    if r["left"]: print("  以前の版の利用者の記録のうち、移していない記録(権限にはなりません):", "、".join(r["left"]))
    if r["differs"]: print("  内容(役割、変更できる CQ・FRQ、変更できる総論)が、企画書と異なる委員の記録(「利用者」の画面で確認してください):", "、".join(r["differs"]))
    if r["unlisted"]: print("  企画書の名簿にない委員の記録:", "、".join(r["unlisted"]))


def gl2023(path, email):
    items = json.load(open(path, encoding="utf-8"))
    post("/gl2023", token(email), {"items": items})


def outcomes(email, name="CIPN"):
    tok = token(email); done, same, other = [], [], []
    for c in tok.call("GET", "/cq"):
        cur = c.get("outcomes") or []
        if cur == [name]: same.append(c["id"]); continue
        if cur: other.append(f"{c['id']}({'、'.join(cur)})"); continue
        r = tok.call("PUT", "/cq/" + c["id"], {"outcomes": [name], "pico": {**c.get("pico", {}), "O": c.get("pico", {}).get("O") or name}})
        (done if "error" not in r else other).append(c["id"] if "error" not in r else f"{c['id']}: {r['error']}")
    print(f"アウトカム「{name}」を登録: {len(done)}件 {' '.join(done)}")
    print(f"登録済み(変更なし): {len(same)}件 {' '.join(same)}")
    if other: print("別のアウトカムが登録済み、または失敗(変更していない):\n  " + "\n  ".join(other))


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["--seed"]:
        seed(a[1])
    elif a[:1] == ["--outcomes"] and len(a) >= 2:
        outcomes(a[1], *(a[2:3]))
    elif a[:1] == ["--users"]:
        users_report()
    elif a[:1] == ["--pre"] and len(a) in (2, 3, 4):
        pre_register(a[1], *(a[2:4]))
    elif a[:1] == ["--diagnose"]:
        diagnose(a[1] if len(a) > 1 else None)
    elif a[:1] == ["--password"] and len(a) <= 2:
        reset_password(a[1] if len(a) == 2 else None)
    elif a[:1] == ["--chair"] and len(a) in (3, 4):
        chair(a[1], a[2], force="--force" in a)
    elif a[:1] == ["--gl2023"]:
        gl2023(a[1], a[2])
    elif len(a) == 2:
        create(a[0], a[1])
    else:
        print(__doc__)
