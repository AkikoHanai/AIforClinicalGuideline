"""定量的統合(メタアナリシス)の自動計算(統括委員長の決定 2026-12-10:「AIが自動計算して、SR-8 に表示するが削除修正可能」)。

計算は、決まった式で行う(同じ記録から、同じ値になる)。値は下書きであり、担当の委員が、確かめ、直し、消せる。

対象: そのアウトカムの SR-5(確定した記録。確定の前の文献は、AI下書き)のうち、対照群と介入群の、分母と分子が記録された研究。
      RCT が 1件以上あるときは、RCT だけを統合する。RCT が 0件のときは、分母と分子が記録された全ての研究を統合する(介入試験を優先する。統括委員長の指摘 2026-12-02)。
効果指標: リスク比(RR)。対照群に対する、介入群の、イベント(分子)の割合の比。
統合の方法: 逆分散法、ランダム効果モデル(DerSimonian-Laird 法)。95%信頼区間は、対数リスク比の標準誤差の 1.96 倍。
0 のセル: 2×2 表のいずれかのセルが 0 の研究は、4つのセルに 0.5 を加える。両群の分子が 0 の研究は、リスク比を計算できないため、統合から除く。
研究が 1件のとき: その研究のリスク比と 95%信頼区間を示す(統合ではない)。
絶対効果: 1000人あたりの差 = (RR − 1) × 対照群のリスク × 1000。対照群のリスクは、統合した研究の、対照群の分子の合計 ÷ 分母の合計。
"""
import math

METHOD = "リスク比(RR)。逆分散法、ランダム効果モデル(DerSimonian-Laird 法)。0 のセルがある研究は、4つのセルに 0.5 を加える"


def _int(v):
    try:
        f = float(str(v).strip())
        return int(f) if f == int(f) and f >= 0 else None
    except (TypeError, ValueError):
        return None


def usable(row):
    """研究 1件の、対照群・介入群の分母と分子。計算に使える値(整数、分母 > 0、分子 ≤ 分母)がそろっていれば (a, n1, c, n2)。"""
    n = row.get("counts") or {}
    a, n1, c, n2 = _int(n.get("int_num")), _int(n.get("int_den")), _int(n.get("ctrl_num")), _int(n.get("ctrl_den"))
    if None in (a, n1, c, n2) or n1 <= 0 or n2 <= 0 or a > n1 or c > n2: return None
    return a, n1, c, n2


def log_rr(a, n1, c, n2):
    """対数リスク比と、その分散。0 のセルがあれば、4つのセルに 0.5 を加える。"""
    if 0 in (a, c, n1 - a, n2 - c): a, c, n1, n2 = a + 0.5, c + 0.5, n1 + 1.0, n2 + 1.0
    return math.log((a / n1) / (c / n2)), 1.0 / a - 1.0 / n1 + 1.0 / c - 1.0 / n2


def f2(x):
    return f"{x:.2f}"


def pool(rows):
    """rows: 研究ごとの {pmid, design, counts}。戻り値: 統合の結果(SR-8 の欄に入れる文字列を含む)。計算できる研究が 0件のときは、理由だけを返す。"""
    have = [(r, usable(r)) for r in rows]; have = [(r, u) for r, u in have if u]
    rct = [(r, u) for r, u in have if (r.get("design") or "") == "RCT"]
    used = rct or have; scope = "RCT" if rct else "分母と分子が記録された全ての研究"
    zero = [r["pmid"] for r, u in used if u[0] == 0 and u[2] == 0]   # 両群の分子が 0: リスク比を計算できない
    used = [(r, u) for r, u in used if not (u[0] == 0 and u[2] == 0)]
    base = {"method": METHOD, "scope": scope, "n_rows": len(rows), "n_counts": len(have), "excluded_zero": zero, "pmids": [r["pmid"] for r, _ in used], "k": len(used)}
    if not used:
        return {**base, "ok": False, "reason": "対照群と介入群の、分母と分子が記録された研究が 0件です" if not have else "両群の分子が 0 の研究だけです"}
    ys, vs = zip(*(log_rr(*u) for _, u in used)); k = len(used)
    w = [1.0 / v for v in vs]; sw = sum(w); yf = sum(wi * yi for wi, yi in zip(w, ys)) / sw
    q = sum(wi * (yi - yf) ** 2 for wi, yi in zip(w, ys)); df = k - 1
    cc = sw - sum(wi * wi for wi in w) / sw
    tau2 = max(0.0, (q - df) / cc) if k > 1 and cc > 0 else 0.0
    ws = [1.0 / (v + tau2) for v in vs]; sws = sum(ws); y = sum(wi * yi for wi, yi in zip(ws, ys)) / sws; se = math.sqrt(1.0 / sws)
    rr, lo, hi = math.exp(y), math.exp(y - 1.96 * se), math.exp(y + 1.96 * se)
    i2 = max(0.0, (q - df) / q) * 100 if k > 1 and q > 0 else 0.0
    sums = {key: sum(u[i] for _, u in used) for i, key in enumerate(("int_num", "int_den", "ctrl_num", "ctrl_den"))}
    cr = sums["ctrl_num"] / sums["ctrl_den"]
    ab = lambda x: int(round((x - 1.0) * cr * 1000))
    sign = lambda n: f"+{n}" if n > 0 else str(n)
    return {**base, "ok": True, "rr": round(rr, 4), "ci_low": round(lo, 4), "ci_high": round(hi, 4), "i2": round(i2, 1), "tau2": round(tau2, 4), "sums": sums, "control_risk": round(cr, 4),
            "fields": {"eff_type": "RR", "eff_val": f2(rr), "eff_ci": f"{f2(lo)}〜{f2(hi)}", "abs_val": f"1000人あたり {sign(ab(rr))}人", "abs_ci": f"{sign(ab(lo))}〜{sign(ab(hi))}",
                       "ctrl_den": sums["ctrl_den"], "ctrl_num": sums["ctrl_num"], "int_den": sums["int_den"], "int_num": sums["int_num"]},
            "label": f"{scope} {k}件" + ("(1件。その研究の値)" if k == 1 else f"、I² {i2:.0f}%"),
            "studies": [{"pmid": r["pmid"], "rr": round(math.exp(yi), 4), "ci_low": round(math.exp(yi - 1.96 * math.sqrt(vi)), 4), "ci_high": round(math.exp(yi + 1.96 * math.sqrt(vi)), 4), "weight_pct": round(100 * wi / sws, 1)}
                        for (r, _), yi, vi, wi in zip(used, ys, vs, ws)]}
