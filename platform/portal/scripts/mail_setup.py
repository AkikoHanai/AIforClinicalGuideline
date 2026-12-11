"""お知らせの送信の設定(統括委員長の決定 2026-12-11)。setup_portal.sh が呼ぶ。何度実行してもよい。
ポータルは、メールを送らない。統括委員長が、ポータルの画面「お知らせの送信」に出る、相手・宛先・件名・本文を確かめ、自分のメールソフトから送る。
  1. 以前の版(ポータルが送る方式。2026-12-10)が、AWS に登録した送信元のアドレスの登録を、AWS から除く(ポータルに送信元の設定の記録があるときだけ。1回だけ)
  2. ポータルの、お知らせの一覧(委員ごとの知らせる内容)を、1回分作る
  python3 platform/portal/scripts/mail_setup.py            設定する
  python3 platform/portal/scripts/mail_setup.py --status   状態を表示する(何も変えない)"""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
REGION = "ap-northeast-1"


def remove_sender(ses, addr):
    """以前の版が AWS(Amazon SES)に登録した送信元のアドレスの登録を除く。戻り値: "除いた" / "登録なし"。"""
    try: ses.delete_email_identity(EmailIdentity=addr); return "除いた"
    except ses.exceptions.NotFoundException: return "登録なし"


def lines(cfg):
    """設定の確認の行: [(状態, 文)]。状態: True(済み)、False(誤り、または途中)。"""
    out = []; last = cfg.get("last") or {}
    if cfg.get("old_sender"): out.append((False, "お知らせの送信: 以前の版の、送信元の登録を除く操作が、途中です。もう一度 ./setup_portal.sh を実行してください。同じ行が出るときは、この出力を、そのまま貼ってください"))
    else: out.append((True, "お知らせの送信: ポータルは、メールを送りません(送信の処理と、AWS の送信の権限を、除いた)。統括委員長が、自分のメールソフトから送ります"))
    if last.get("at"): out.append((not last.get("failed"), f"お知らせの送信: 一覧の作成 {str(last['at'])[:16].replace('T', ' ')}。知らせる相手 {cfg.get('waiting', 0)}名(ポータルの「お知らせの送信」に、相手・宛先・件名・本文が出ます)"
                                   + (f"。集計の失敗 {last.get('failed', 0)}件(" + " / ".join(last.get("errors") or [])[:300] + ")" if last.get("failed") else "")))
    out.append((True, f"お知らせの送信: アカウントの登録がある委員 {cfg.get('with_account', 0)} / {cfg.get('members', 0)}名(一覧には、アカウントの登録がある委員が出ます)"))
    return out


def main(email=None, tok=None, ses=None, out=print, only_status=False, show=True, wait=time.sleep):
    """設定する。戻り値: 確認の行(lines)。"""
    import admin_user
    tok = tok or admin_user.token(email); cfg = tok.call("GET", "/admin/mail") or {}
    if cfg.get("error"): raise SystemExit(f"お知らせの一覧を、ポータルから読めません: {cfg['error']}")
    if only_status: return lines(cfg)
    if cfg.get("old_sender"):   # 以前の版が登録した送信元(このアドレスだけ)を、AWS から除き、ポータルの設定の記録を除く
        addr = cfg["old_sender"]
        if ses is None: import boto3; ses = boto3.client("sesv2", region_name=REGION)
        try: r = admin_user.reach(lambda: remove_sender(ses, addr))
        except admin_user.Offline: raise   # AWS に接続できないときは、setup_portal.sh が、ここで止める
        except Exception as e: r = ""; out(f"AWS の送信元の登録({addr})を除く操作に失敗しました({type(e).__name__}: {str(e)[:200]})。この出力を、そのまま貼ってください。")
        if r:
            out(f"AWS の送信元の登録({addr})を、除きました。" if r == "除いた" else f"AWS の送信元の登録({addr})は、ありません。")
            x = tok.call("POST", "/admin/mail/sender-removed", {}) or {}
            if x.get("error"): raise SystemExit(f"送信元の設定の記録を、ポータルから除けません: {x['error']}")
            out("ポータルの、送信元の設定の記録を、除きました。")
    before = (cfg.get("last") or {}).get("at", ""); r = tok.call("POST", "/admin/mail/run", {}) or {}
    for _ in range(24 if r.get("status") == "開始" else 0):   # 本番では、ポータルが裏で実行する。結果の記録(一覧の作成の日時)が変わるまで、最長 2分、確かめる
        wait(5); last = (tok.call("GET", "/admin/mail") or {}).get("last") or {}
        if last.get("at") and last.get("at") != before: r = last; break
    if "members" in r: out(f"お知らせの一覧を作りました: アカウントの登録がある委員 {r.get('members', 0)}名、知らせる相手 {r.get('waiting', 0)}名、集計の失敗 {r.get('failed', 0)}件")
    elif r.get("status") == "開始": out("お知らせの一覧の作成を、開始しました(実行中)。結果は、次の ./setup_portal.sh の「一覧の作成」の行に出ます。")
    elif r.get("status") == "実行中": out("お知らせの一覧の作成は、1時間ごとの実行と重なりました(実行中)。結果は、次の ./setup_portal.sh の「一覧の作成」の行に出ます。")
    else: out(f"お知らせの一覧の作成に失敗しました: {r.get('error') or r.get('message') or r}")
    res = lines(tok.call("GET", "/admin/mail") or {})
    if show:
        for ok, msg in res: out(("[OK] " if ok else "[NG] ") + msg)
    return res


if __name__ == "__main__":
    from admin_user import email_arg
    if {"-h", "--help"} & set(sys.argv[1:]): sys.exit(__doc__)
    args = [a for a in sys.argv[1:] if a != "--status"]
    res = main(email_arg(args), only_status="--status" in sys.argv[1:])
    if "--status" in sys.argv[1:]:
        for ok, msg in res: print(("[OK] " if ok else "[NG] ") + msg)
