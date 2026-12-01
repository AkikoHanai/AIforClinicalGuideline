"""AI の下書き(タイトルスクリーニング、SR-5、SR-8、EtD)に使う Bedrock のモデルを、確かめて、ポータルに記録する(統括委員長の Mac。setup_portal.sh が呼ぶ)。
  python3 platform/portal/scripts/ai_model.py [メールアドレス]
手順:
  1. このアカウントとリージョン(ap-northeast-1)で呼べる Claude のモデルの ID を、AWS の一覧(推論プロファイルと、基盤モデル)から取る。モデルの ID を、推測で書かない。
  2. 候補を並べる(portal/api/ai_models.py: 系統は Sonnet、Opus、Haiku の順。同じ系統では、日本国内で処理されるもの、アジア太平洋、全世界の順。その中で、新しい版が先)。
  3. 候補を順に、実際に 1回呼ぶ(タイトルスクリーニングと同じ呼び出し。確認用のタイトル 2件)。最初に応答したモデルを、ポータルに渡す。
  4. ポータルの側(Lambda)でも、同じ呼び出しで確かめてから、記録する(POST /admin/ai-model)。
Mac の側で一覧の取得または呼び出しができないとき(boto3 が古い など)は、1〜3 を、ポータルの側で行う。
どの候補も応答しないときは、AWS が返したエラーを、そのまま表示する。
"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, "..", "api"))
import ai_models  # noqa: E402
REGION = "ap-northeast-1"
LOCAL_UNAVAILABLE = ("AttributeError", "UnknownServiceError", "ImportError", "ModuleNotFoundError", "ParamValidationError")   # Mac の側の道具(boto3)が、この呼び出しに対応していないときの例外


def check_local(mid):
    """Mac の認証で、モデルを実際に呼ぶ。戻り値: (呼び出しの形 または None, エラーの一覧)"""
    import draft45
    errs = []
    for mode in draft45.MODES:
        try: draft45.check_model(mid, mode, region=REGION); return mode, errs
        except Exception as ex:
            errs.append(f"{type(ex).__name__}: {ex}"[:300])
            if type(ex).__name__ not in ("ValidationException", "Truncated"): break
    return None, errs


def by_portal(tok, out, why):
    """一覧の取得と確認を、ポータルの側(Lambda)で行う。"""
    out(f"  Mac の側では確かめられないため({why})、ポータルの側で、AWS の一覧の候補を順に確かめます")
    r = tok.call("POST", "/admin/ai-model", {"discover": True})
    for t in (r.get("tried") or []) if isinstance(r, dict) else []: out(f"  {t.get('model')}(呼び出しの形 {t.get('mode')}): 応答なし。{t.get('error')}")
    if isinstance(r, dict) and r.get("model"):
        out(f"  AI のモデル: {r['model']}(ポータルの側で、実際に呼んで確かめました)"); return r["model"]
    raise SystemExit(f"AI のモデルを記録できません({(r or {}).get('error', r) if isinstance(r, dict) else r})。上の行のエラー(AWS が返したもの)を、そのまま貼ってください")


def select(tok, bedrock=None, check=check_local, out=print):
    """戻り値: 記録したモデルの ID(記録できないときは、SystemExit)。"""
    try:
        if bedrock is None:
            import boto3
            bedrock = boto3.client("bedrock", region_name=REGION)
        cands = ai_models.discover(bedrock)
    except Exception as ex:
        if type(ex).__name__ in LOCAL_UNAVAILABLE: return by_portal(tok, out, f"{type(ex).__name__}: {ex}"[:200])
        raise SystemExit(f"AWS のモデルの一覧を取得できません: {type(ex).__name__}: {ex}")
    if not cands: raise SystemExit(f"リージョン {REGION} で呼べる Claude のモデルが、AWS の一覧にありません")
    out(f"  AWS の一覧にある候補 {len(cands)}件。順に、実際に呼んで確かめます")
    for mid in cands[:ai_models.MAX_TRY]:
        mode, errs = check(mid)
        if not mode:
            if any(e.split(":")[0] in LOCAL_UNAVAILABLE for e in errs): return by_portal(tok, out, errs[-1][:200])
            out(f"  {mid}: 応答なし。{' / '.join(errs)}"); continue
        r = tok.call("POST", "/admin/ai-model", {"candidates": [mid]})
        if isinstance(r, dict) and r.get("model"):
            out(f"  AI のモデル: {r['model']}(Mac とポータルの両方で、実際に呼んで確かめました)"); return r["model"]
        out(f"  {mid}: Mac からは応答しましたが、ポータルからは応答しません。{(r.get('tried') or r.get('error')) if isinstance(r, dict) else r}")
    raise SystemExit("AI のモデルを記録できません。上の行のエラー(AWS が返したもの)を、そのまま貼ってください")


def main(email=None):
    import admin_user
    return select(admin_user.token(email))


if __name__ == "__main__":
    from admin_user import email_arg
    if {"-h", "--help"} & set(sys.argv[1:]): sys.exit(__doc__)
    main(email_arg(sys.argv[1:]))
