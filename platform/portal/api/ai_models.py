"""AI の下書きに使う Bedrock のモデルの候補を、AWS の一覧から作る(モデルの ID を、推測で書かない)。
候補の順: 系統(Sonnet、Opus、Haiku)、処理される範囲(日本国内、アジア太平洋、全世界、その他)、新しい版、新しい日付。資料を委員に限って秘匿する方針に合わせ、同じ系統では、日本国内で処理されるものを先にする。
候補は、実際に呼んで確かめてから使う(draft45.check_model、handler.ai_model_select)。"""
import re

FAMILIES = ["sonnet", "opus", "haiku"]          # 優先する系統の順
SCOPES = {"": 0, "jp": 0, "apac": 1, "global": 2}   # ID の接頭辞 → 処理される範囲の順: 日本国内(接頭辞なし=東京リージョン内、jp=日本国内のリージョン)、アジア太平洋、全世界。他の接頭辞は、その後
MAX_TRY = 8                                     # 確かめる候補の数の上限


def parse(mid):
    """モデルの ID から、(系統, 版, 日付, 範囲) を読む。Claude のモデル(Sonnet、Opus、Haiku)でないときは None。
    例: apac.anthropic.claude-sonnet-4-5-20250929-v1:0 → ("sonnet", (4, 5), "20250929", "apac")"""
    m = re.match(r"^(?:([a-z]+)\.)?anthropic\.claude-(.+)$", str(mid))
    if not m: return None
    toks = m.group(2).split("-")
    fam = next((t for t in toks if t in FAMILIES), "")
    if not fam: return None
    return fam, tuple(int(t) for t in toks if re.fullmatch(r"\d{1,2}", t)), next((t for t in toks if re.fullmatch(r"\d{8}", t)), ""), m.group(1) or ""


def order(ids):
    """候補を並べる: 系統、処理される範囲、新しい版、新しい日付の順。Claude(Sonnet、Opus、Haiku)でない ID は除く。"""
    rows = [(i, parse(i)) for i in dict.fromkeys(ids)]
    neg = lambda v: tuple(-x for x in v) + (1,)   # 版が長い方(4-5 は 4 より新しい)を先にする
    return [i for i, p in sorted([r for r in rows if r[1]], key=lambda r: (FAMILIES.index(r[1][0]), SCOPES.get(r[1][3], len(SCOPES)), neg(r[1][1]), -int(r[1][2] or 0)))]


def discover(bedrock):
    """AWS の一覧から、呼べる Claude のモデルの ID を取る(オンデマンドで呼べる基盤モデルと、推論プロファイル。提供終了の予定があるモデルは除く)。
    bedrock: boto3.client("bedrock")"""
    fms = bedrock.list_foundation_models(byProvider="Anthropic").get("modelSummaries", [])
    legacy = {f["modelId"] for f in fms if (f.get("modelLifecycle") or {}).get("status") == "LEGACY"}
    ids = [f["modelId"] for f in fms if "ON_DEMAND" in (f.get("inferenceTypesSupported") or []) and f["modelId"] not in legacy]
    kw = {"typeEquals": "SYSTEM_DEFINED"}
    while True:
        r = bedrock.list_inference_profiles(**kw)
        for p in r.get("inferenceProfileSummaries", []):
            base = {str(m.get("modelArn", "")).rsplit("/", 1)[-1] for m in p.get("models") or []}
            if p.get("status", "ACTIVE") == "ACTIVE" and not (base & legacy): ids.append(p["inferenceProfileId"])
        if not r.get("nextToken"): break
        kw["nextToken"] = r["nextToken"]
    return order(ids)
