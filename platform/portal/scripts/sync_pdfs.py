"""論文 PDF の用意(統括委員長の指示 2026-12-10:「不足してる論文はDLしてきてUPするからタイトルスクリーニング後に残る論文で自動でPDFとってこれない論文はリストして教えてください」)。
fetch.sh が、文書の転送の後に呼ぶ。単独でも実行できる(python3 platform/portal/scripts/sync_pdfs.py)。
  1. 共有ドライブのフォルダ「論文PDF」に置かれた PDF(ファイル名 PMID.pdf)を、ポータルの文献に付ける。付けた PDF は、「登録済み」のフォルダに移す
  2. PubMed Central のオープンアクセスの論文の PDF を、自動で取得して、ポータルの文献に付ける(1回に PDF_MAX 件まで。続きは、次の回)
  3. 「PDFを入手する論文の一覧.xlsx」を、同じフォルダに置く(自動で取得できない論文。統括委員長が、PDF をダウンロードして、このフォルダに置く)
対象: タイトルスクリーニングの後に残る文献(AI の除外でも、委員の結果の除外でもない文献)と、「論文」に登録した文献。同じ文献が 2つの項目にあるときは、1件。
PDF を付けても、「論文」への登録の状態は変わらない(スクリーニングの途中の文献は、時期③の対象に数えない)。
自動で取得するのは、PubMed Central がオープンアクセスとして配布を認めている論文だけ(PMC のオープンアクセスの窓口が、PDF の場所を返す論文)。"""
import io, os, re, shutil, sys, tarfile, time, urllib.request
import xml.etree.ElementTree as ET
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

FOLDER = "論文PDF"; DONE = "登録済み"; LIST_NAME = "PDFを入手する論文の一覧.xlsx"
PDF_MAX = 100   # 1回の実行で、自動で取得する PDF の数の上限(続きは、次の実行)
OA = "https://www.ncbi.nlm.nih.gov/pmc/utils/oa/oa.fcgi?id={}"                       # PMC のオープンアクセスの窓口(論文ごとに、PDF の場所を返す)
EPMC = "https://europepmc.org/backend/ptpmcrender.fcgi?accid={}&blobtype=pdf"        # Europe PMC(PMC のオープンアクセスの論文を、同じ番号で公開している)
UA = {"User-Agent": "jascc-gl-portal/1.0"}
NOT_OA = "オープンアクセスの対象外(PubMed Central のページから、手作業で保存できる)"


def http_get(url, timeout=60):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()


def is_pdf(data):
    return isinstance(data, (bytes, bytearray)) and bytes(data[:5]) == b"%PDF-" and len(data) > 500


def pdf_in_tgz(data):
    """圧縮ファイル(tgz)の中の、最も大きい PDF。ファイルは、ディスクに展開しない(メモリの中で読む)。"""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        ms = [m for m in tf.getmembers() if m.isfile() and m.name.lower().endswith(".pdf")]
        return tf.extractfile(max(ms, key=lambda m: m.size)).read() if ms else None


def pmc_pdf(pmcid, get=http_get, sleep=time.sleep):
    """PubMed Central のオープンアクセスの論文の PDF を取得する。戻り値: (PDF のバイト列 または None, 取得元 または 取得できない理由)。
    1. PMC のオープンアクセスの窓口に問い合わせる。対象外の論文は、取得しない  2. 窓口が返した場所から、PDF(または PDF を含む圧縮ファイル)を取得する  3. 2 で PDF を得られなかったときは、Europe PMC から取得する"""
    try: sleep(0.4); root = ET.fromstring(get(OA.format(pmcid)))
    except Exception as e: return None, f"PMC のオープンアクセスの窓口への接続に失敗({type(e).__name__})"
    err = root.find(".//error")
    if err is not None: return None, (NOT_OA if err.get("code") in ("idIsNotOpenAccess", "idDoesNotExist") else f"PMC の応答: {err.get('code') or (err.text or '').strip()[:60]}")
    links = {x.get("format"): x.get("href", "") for x in root.findall(".//record/link")}
    if not links: return None, NOT_OA
    why = ""
    for fmt in ("pdf", "tgz"):
        if not links.get(fmt): continue
        try:
            sleep(0.4); data = get(links[fmt].replace("ftp://ftp.ncbi.nlm.nih.gov/", "https://ftp.ncbi.nlm.nih.gov/"), timeout=180)
            if fmt == "tgz": data = pdf_in_tgz(data)
            if is_pdf(data): return data, "PubMed Central(オープンアクセス)"
            why = "PMC の配布ファイルは、PDF 以外の形式だけ"
        except Exception as e: why = f"PMC の配布ファイルの取得に失敗({type(e).__name__})"
    try:
        sleep(0.4); data = get(EPMC.format(pmcid), timeout=180)
        if is_pdf(data): return data, "Europe PMC(オープンアクセス)"
    except Exception as e: why = why or f"Europe PMC からの取得に失敗({type(e).__name__})"
    return None, why or "PDF の取得に失敗"


def attach(tok, pmid, cqs, data, source, put):
    """PDF を、この文献がある全ての項目に付け、本文を抽出する。戻り値: (付けた項目の数, 誤りの一覧)"""
    n, bad = 0, []
    for cq in cqs:
        r = tok.call("POST", f"/papers/{cq}/{pmid}/upload-url", {"attach": True, "source": source})
        if not (r or {}).get("url"): bad.append(f"{cq} PMID {pmid}: {(r or {}).get('error', '')}"); continue
        put(r["url"], data, "application/pdf"); x = tok.call("POST", f"/papers/{cq}/{pmid}/extract", {}); n += 1
        if (x or {}).get("error"): bad.append(f"{cq} PMID {pmid}: 本文の抽出 {x['error']}")
    return n, bad


def run(tok, folder, dry=False, limit=PDF_MAX, get=http_get, put=None, fetch=None, sleep=time.sleep, out=print):
    """論文 PDF の用意を、1回分行う。folder: 共有ドライブのフォルダ「論文PDF」。戻り値: 件数の記録(対象の一覧を取得できないときは None)。"""
    import sync_drive
    put = put or sync_drive.put_bytes; fetch = fetch or sync_drive.get_bytes
    out("\n===== 論文 PDF(タイトルスクリーニングの後に残る文献と、「論文」に登録した文献) =====")
    d = tok.call("GET", "/admin/pdf-targets") if dry else tok.call("POST", "/admin/pdf-targets", {"fill": 200})
    shared = d.get("shared", 0) if isinstance(d, dict) else 0
    for _ in range(80):   # PMC の番号を確かめる前の文献を、200件ずつ、PubMed に問い合わせる。同じ文献の PDF を、ほかの項目から、100件ずつ写す
        if dry or not isinstance(d, dict) or not (d.get("pmcid_left") or d.get("share_left")): break
        left = d.get("pmcid_left", 0) + d.get("share_left", 0); d = tok.call("POST", "/admin/pdf-targets", {"fill": 200})
        if isinstance(d, dict): shared += d.get("shared", 0)
        if isinstance(d, dict) and d.get("pmcid_left", 0) + d.get("share_left", 0) >= left: break   # PubMed への接続に失敗した回は、次の実行で続ける
    if not isinstance(d, dict) or "targets" not in d:
        out(f"対象の一覧の取得に失敗しました: {(d or {}).get('error', '') or (d or {}).get('message', '') if isinstance(d, dict) else d}。もう一度 ./fetch.sh を実行してください。"); return None
    need = {r["pmid"]: r for r in d["targets"]}; placed = got = 0; odd = []; results = []; bad = []
    done_dir = os.path.join(folder, DONE)
    if not dry: os.makedirs(done_dir, exist_ok=True)
    # 1. 統括委員長が、フォルダに置いた PDF
    for f in (sorted(os.listdir(folder)) if os.path.isdir(folder) else []):
        path = os.path.join(folder, f)
        if not f.lower().endswith(".pdf") or not os.path.isfile(path): continue
        m = re.fullmatch(r"(?:PMID[_ -]?)?(\d{5,9})\.pdf", f, re.I)
        if not m: odd.append(f"{f}: ファイル名を「PMID.pdf」(例 12345678.pdf)にしてください"); continue
        r = need.get(m.group(1))
        if not r: odd.append(f"{f}: 一覧の外の PMID です(PDF の登録済み、または対象の外)"); continue
        data = open(path, "rb").read()
        if not is_pdf(data): odd.append(f"{f}: PDF として読めるファイルを置いてください"); continue
        if dry: placed += 1; continue
        n, b = attach(tok, r["pmid"], r["cqs"], data, "統括委員長が用意", put); bad += b
        if n: placed += 1; need.pop(r["pmid"]); shutil.move(path, os.path.join(done_dir, f))
    # 2. PubMed Central のオープンアクセスの論文の、自動取得
    tried = 0; wait = [r for r in need.values() if r.get("pmcid") and (r.get("auto") or {}).get("status") != "自動取得の対象外"]
    for r in ([] if dry else wait):
        if got >= limit or tried >= limit * 2: break
        tried += 1; data, why = pmc_pdf(r["pmcid"], get, sleep)
        if data:
            n, b = attach(tok, r["pmid"], r["cqs"], data, why, put); bad += b
            if n: got += 1; need.pop(r["pmid"]); results.append({"pmid": r["pmid"], "status": "取得済み", "reason": why, "pmcid": r["pmcid"]}); continue
            why = "ポータルへの登録に失敗"
        results.append({"pmid": r["pmid"], "status": "自動取得の対象外" if why == NOT_OA else "取得に失敗", "reason": why, "pmcid": r["pmcid"]})
    if results: tok.call("POST", "/admin/pdf-results", {"items": results})
    later = max(0, len(wait) - tried) if not dry else len(wait)
    # 3. 一覧(Excel)
    lst = os.path.join(folder, LIST_NAME); r = {} if dry else tok.call("POST", "/admin/pdf-list", {})
    if (r or {}).get("url"):
        with open(lst, "wb") as fh: fh.write(fetch(r["url"]))
    remain = (r or {}).get("remain", d["remain"]); with_pdf = (r or {}).get("with_pdf", d["with_pdf"]); n_need = (r or {}).get("need", len(need))
    out(f"対象の文献(PMID の重複を除く): {remain}件")
    out(f"PDF がある文献: {with_pdf}件(今回: フォルダの PDF {placed}件、自動取得 {got}件、ほかの項目の PDF を写した {shared}件)")
    out(f"PDF を入手する論文: {n_need}件" + (f" → 一覧: {lst}" if (r or {}).get("url") else "(表示だけ。一覧は、--dry-run を外した実行で作る)" if dry else ""))
    if later: out(f"  うち、自動取得を次の回に行う論文: {later}件(もう一度 ./fetch.sh を実行すると、続きを取得します)")
    out(f"  一覧の論文の PDF を、ファイル名「PMID.pdf」で、フォルダ「{folder}」に置いてください。次の ./fetch.sh が、ポータルに付けます。")
    for x in odd: out("  [確認] " + x)
    for x in bad[:20]: out("  [NG] " + x)
    return {"remain": remain, "with_pdf": with_pdf, "need": n_need, "placed": placed, "auto": got, "shared": shared, "later": later, "odd": odd, "bad": bad, "list": lst if (r or {}).get("url") else ""}


if __name__ == "__main__":
    if {"-h", "--help"} & set(sys.argv[1:]): sys.exit(__doc__)
    import sync_drive
    from admin_user import Session
    email, drive, opts = sync_drive.settings([a for a in sys.argv[1:]])
    run(Session(email), sync_drive.Layout(drive).top(FOLDER), dry=opts["dry"])
