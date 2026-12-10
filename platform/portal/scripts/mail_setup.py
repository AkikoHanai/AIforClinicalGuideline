"""メールの通知の設定(統括委員長の決定 2026-12-10)。setup_portal.sh が呼ぶ。何度実行してもよい。
ポータルが、委員に、協議の依頼(2名の内容・判定が違う)・投票の開始・新しい作業を、メールで知らせる(Amazon SES。1時間ごとに、新しい依頼がある委員にだけ、まとめて 1通)。
送信元は、統括委員長がポータルで使うアカウントのメールアドレス(このコマンドを実行した利用者)。
  1. 送信元のアドレスを、AWS に登録する。AWS から、そのアドレスに、確認のメールが届く。メールの中のリンクを押すと、確認が済む
  2. AWS に、委員へのメールの送信を申請する(AWS の審査の間は、AWS が確認したアドレスだけに送れる)
  3. ポータルに、送信元を記録し、確認のメールを、送信元のアドレスに 1通送る
  python3 platform/portal/scripts/mail_setup.py            設定する
  python3 platform/portal/scripts/mail_setup.py --status   状態を表示する(何も変えない)"""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
REGION = "ap-northeast-1"
USE_CASE = ("日本がんサポーティブケア学会の診療ガイドライン作成委員会が使う、委員だけの作成ポータルです。ポータルに自分のアカウントを登録した委員本人({n}名まで)に、作業の依頼"
            "(2名の評価が違うときの協議の依頼、投票の開始、新しい作業)を、テキストのメールで知らせます。1人あたり 1時間に 1通までで、1日の合計は 200通までです。"
            "宛先は、委員本人がポータルに登録したメールアドレスだけです。配信の停止は、送信元(委員長)への返信で受け付け、委員の記録から、そのアドレスの登録を除きます。"
            "届かなかったメール(バウンス)と苦情は、送信元のアドレスで受け取り、同じ方法で宛先から除きます。")


def status(ses, addr):
    """送信元の確認の状態と、AWS の審査の状態。registered: AWS に登録済み。verified: 確認のメールのリンクを押した後。production: 委員のアドレスに送れる(審査の後)。review: 審査の状態。"""
    try: ident = ses.get_email_identity(EmailIdentity=addr); verified = bool(ident.get("VerifiedForSendingStatus"))
    except ses.exceptions.NotFoundException: ident = None; verified = False
    acct = ses.get_account(); review = ((acct.get("Details") or {}).get("ReviewDetails") or {}).get("Status", "")
    return {"registered": ident is not None, "verified": verified, "production": bool(acct.get("ProductionAccessEnabled")), "review": review}


def lines(st, addr, cfg):
    """設定の確認の行: [(状態, 文)]。状態: True(済み)、"確認"(統括委員長の操作が要る)、None(AWS の審査の途中)、False(誤り)。"""
    out = []
    if not st["verified"]:
        out.append(("確認", f"メールの通知: 送信元 {addr} の確認が、途中です。AWS から届いた英語のメール(差出人 Amazon Web Services)の中のリンクを押し、もう一度 ./setup_portal.sh を実行してください"))
        return out
    out.append((True, f"メールの通知: 送信元 {addr}(AWS の確認済み)。ポータルの設定: {'有効' if cfg.get('enabled') else '停止'}"))
    if st["production"]: out.append((True, "メールの通知: 委員のアドレスに送れます(AWS の審査の後)。1時間ごとに、新しい依頼がある委員にだけ、まとめて 1通を送ります"))
    elif st["review"] == "DENIED": out.append((False, "メールの通知: AWS の審査の結果は、不承認です。AWS から届いたメールの文面を、そのまま貼ってください"))
    else: out.append((None, "メールの通知: AWS の審査の途中です(申請済み)。審査の間は、AWS が確認したアドレス(送信元)だけに送れます。AWS から質問のメールが届いたときは、その文面を貼ってください。承認の後、もう一度 ./setup_portal.sh を実行すると、この行が [OK] になります"))
    last = cfg.get("last") or {}
    if last.get("at"): out.append((not last.get("failed"), f"メールの通知: 直近の実行 {str(last['at'])[:16].replace('T', ' ')}。対象の委員 {last.get('members', 0)}名、送信 {last.get('sent', 0)}通、失敗 {last.get('failed', 0)}件" + ("(" + " / ".join(last.get("errors") or [])[:300] + ")" if last.get("failed") else "")))
    out.append((True, f"メールの通知: アカウントの登録がある委員 {cfg.get('with_account', 0)} / {cfg.get('members', 0)}名(メールは、アカウントの登録がある委員に届きます)"))
    return out


def main(email=None, tok=None, ses=None, out=print, only_status=False, show=True, wait=time.sleep):
    """設定する。戻り値: 確認の行(lines)。"""
    import boto3, admin_user
    tok = tok or admin_user.token(email); addr = tok.email; site = admin_user.OUT.get("SiteUrl", "")
    ses = ses or boto3.client("sesv2", region_name=REGION)
    st = admin_user.reach(lambda: status(ses, addr))
    if only_status: return lines(st, addr, tok.call("GET", "/admin/mail"))
    if not st["registered"]:
        ses.create_email_identity(EmailIdentity=addr); st = status(ses, addr)
        out(f"送信元 {addr} を、AWS に登録しました。AWS から、このアドレスに、英語の確認のメール(差出人 Amazon Web Services)が届きます。メールの中のリンクを押してください。")
    if st["verified"]:
        cfg = tok.call("POST", "/admin/mail", {"from": addr, "enabled": True, "site": site})
        if cfg.get("error"): raise SystemExit(f"メールの通知の設定を、ポータルに記録できません: {cfg['error']}")
        if not st["production"] and st["review"] not in ("PENDING", "GRANTED", "DENIED"):
            n = (tok.call("GET", "/admin/mail") or {}).get("members") or 60
            ses.put_account_details(MailType="TRANSACTIONAL", WebsiteURL=site or "https://example.org", ContactLanguage="JA", UseCaseDescription=USE_CASE.format(n=n), AdditionalContactEmailAddresses=[addr], ProductionAccessEnabled=True)
            st = status(ses, addr); out("AWS に、委員へのメールの送信を申請しました。AWS の審査の結果は、AWS から、メールで届きます。")
        r = tok.call("POST", "/admin/mail/test", {})
        out(f"確認のメールを、{addr} に 1通送りました。届いたことを確認してください。" if r.get("sent") else f"確認のメールの送信に失敗しました: {r.get('error', '')}")
        before = ((tok.call("GET", "/admin/mail") or {}).get("last") or {}).get("at", ""); r = tok.call("POST", "/admin/mail/run", {}) or {}
        for _ in range(24 if r.get("status") == "開始" else 0):   # 本番では、ポータルが裏で実行する。結果の記録(直近の実行)が変わるまで、最長 2分、確かめる
            wait(5); last = (tok.call("GET", "/admin/mail") or {}).get("last") or {}
            if last.get("at") and last.get("at") != before: r = last; break
        if "members" in r: out(f"メールの通知を 1回実行しました: 対象の委員 {r.get('members', 0)}名、送信 {r.get('sent', 0)}通、失敗 {r.get('failed', 0)}件")
        elif r.get("status") == "開始": out("メールの通知を 1回、開始しました(実行中)。結果は、次の ./setup_portal.sh の「直近の実行」の行に出ます。")
        else: out(f"メールの通知の実行に失敗しました: {r.get('error') or r.get('message') or r}")
    res = lines(st, addr, tok.call("GET", "/admin/mail"))
    if show:
        for ok, msg in res: out(("[途中] " if ok is None else "[確認] " if ok == "確認" else "[OK] " if ok else "[NG] ") + msg)
    return res


if __name__ == "__main__":
    from admin_user import email_arg
    if {"-h", "--help"} & set(sys.argv[1:]): sys.exit(__doc__)
    args = [a for a in sys.argv[1:] if a != "--status"]
    res = main(email_arg(args), only_status="--status" in sys.argv[1:])
    if "--status" in sys.argv[1:]:
        for ok, msg in res: print(("[途中] " if ok is None else "[確認] " if ok == "確認" else "[OK] " if ok else "[NG] ") + msg)
