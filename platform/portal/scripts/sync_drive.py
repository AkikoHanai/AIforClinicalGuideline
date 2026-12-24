"""ポータルの提出物・出力・手順書を、Google 共有ドライブ「CIPNガイドライン作成」へ転送する(統括委員長の Mac。ポータル → ドライブ)。
Google Drive for desktop の同期フォルダへ書き込むと、Google Drive for desktop が共有ドライブへ同期する(Apps Script など、Google 側の設定は不要。学術アカウントでよい)。
使い方(統括委員長の Mac):
  cd ~/AIforClinicalGuideline && git pull && ./fetch.sh            ポータルから共有ドライブへ転送する(場所の指定・コードの修正は要らない)
  ./fetch.sh --dry-run   置く場所と内容の表示だけ    ./fetch.sh --tree   共有ドライブのフォルダの構成を表示    ./fetch.sh --watch   30分ごとに繰り返す(--watch=5: 5分ごと)
  ./fetch.sh --reset SC-3   名前に SC-3 を含む Scope を、生成した版に戻す(共有ドライブで編集された版は、別の名前で残す)
Scope(SC-1〜SC-4)は、共有ドライブの Excel を Google スプレッドシートで編集した版を正とする。編集された版は、ポータルに反映する(ドライブ → ポータル)。上書きしない。
直接実行するとき:
  python3 <このファイル> [メールアドレス] [--dry-run] [--tree] [--watch[=分]] [--drive <フォルダ>]
メールアドレスの指定は省略できる(保存済みのもの、なければ統括委員会の唯一の利用者を使う。プールにいないメールアドレスを指定したときは、プールの利用者の一覧を表示する)。
共有ドライブのフォルダは、自動で見つける(~/Library/CloudStorage/GoogleDrive-*/共有ドライブ/CIPNガイドライン作成。英語表示の Shared drives も)。環境変数 DRIVE_DIR か --drive で指定もできる。
ドライブの中の置き場所(共有ドライブの既存のフォルダを、深さ4まで調べる。同じ名前のフォルダがあればそこへ置き、なければ 新規ガイドライン作成/ポータル出力/ に作る。既存のフォルダの構成には作らない):
  CQ・FRQ     企画書の dir の名前(例: CQ1-牛車腎気丸、CQ2-デュロキセチン)のフォルダがあれば、その中に。なければ ポータル出力/<dir の名前>/ に、Minds書類(xlsx)、文献選択の別添(xlsx)。出力のたびに、同じ名前で置き換える(ドライブの版の履歴に残る)
  総論        「総論A」「総論I-1」などで始まるフォルダに、原稿の全ての版(<日時>_<版ID末尾>_<ファイル名>)、状態.txt(状態・期限・提出者・査読コメント)。なければ ポータル出力/総論/総論<項目>_<タイトル>/
  様式ごと    Minds の公式テンプレートに記入したファイル(SR-1・2・3・4・5・8・9・11・12、FRQ は SR-15、CQ は RC-1・4・5)を、Chap4_SR/SR_1 …、Chap6_推奨 のフォルダに、chap4_SR_<n>_<名称>.xlsx、chap6_RC_<n>_<名称>.xlsx として置く(テンプレートと同じフォルダ。フォルダがなければ CQ のフォルダの 様式別/)
  Scope       SC-1〜SC-4(Excel)を、chap3_SC_1_… 〜 chap3_SC_4_… のフォルダへ。なければ Chap3_スコープ/、なければ ポータル出力/Scope/
  依頼書/     総論の依頼書(Word。2023年版の全文入り)
  マニュアル/<対象>/  手順書(Word)。対象(全委員、SR委員、SR委員長、作成グループ、総論の執筆者、統括委員会)ごとのフォルダに分ける
  共有ドライブの構成を確かめるには --tree[=深さ] [フォルダ名] [--files](フォルダの構成を表示する。例: --tree=4 Chap4_SR --files)。置き場所は --dry-run で、置く前に確かめられる。
転送済みの版(同じ名前・同じ大きさ)は、飛ばす。転送した内容は、ポータルの「作成経過の記録」に残る。
注意: 共有ドライブのメンバーは、委員に限る(学生を含めない。委員以外に資料を見せない)。
ポータルでは役割ごとに見える範囲を分けているが、ドライブのフォルダは、ドライブの共有設定で分ける(例: マニュアル/統括委員会 は統括委員会だけ)。
文献選択の別添と Minds書類は、各委員の判定を、その段階を 2名が判定した後だけ載せる(2名独立)。"""
import datetime, json, os, re, sys, time, urllib.error, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

DRIVE_NAME = "CIPNガイドライン作成"


def find_drive(home=None, name=DRIVE_NAME):
    """Google Drive for desktop の同期フォルダの中から、共有ドライブ「CIPNガイドライン作成」を見つける。見つけた場所の一覧を返す(先頭を使う)。"""
    import glob
    home = home or os.path.expanduser("~"); found = []
    for base in (os.path.join(home, "Library", "CloudStorage", "GoogleDrive-*"), "/Volumes/GoogleDrive*", os.path.join(home, "Google Drive*")):
        for shared in ("共有ドライブ", "Shared drives"):
            found += [p for p in sorted(glob.glob(os.path.join(base, shared, name))) if os.path.isdir(p)]
    return found


def drive_help(home=None):
    """見つからないときの案内(見つかった Google ドライブと、その中の共有ドライブの名前)"""
    import glob
    home = home or os.path.expanduser("~"); lines = []
    for base in sorted(glob.glob(os.path.join(home, "Library", "CloudStorage", "GoogleDrive-*"))):
        names = [x for sh in ("共有ドライブ", "Shared drives") for x in sorted(os.listdir(os.path.join(base, sh)))] if any(os.path.isdir(os.path.join(base, sh)) for sh in ("共有ドライブ", "Shared drives")) else []
        lines.append(f"  {base}  → 共有ドライブ: {', '.join(names) if names else '(なし。Google Drive for desktop の「共有ドライブ」が表示されているか確認)'}")
    return "\n".join(lines) or "  Google Drive for desktop の同期フォルダ(~/Library/CloudStorage/GoogleDrive-...)が見つかりません。アプリが起動し、ログイン済みか確認してください"


safe = lambda s: re.sub(r'[\\/:*?"<>|\n\r]', "_", str(s)).strip()[:80]


NET_WAITS = (5, 15, 30)   # ファイルの受け取り・送りで、接続に失敗したとき、もう一度試すまでの待ち時間(秒)
OFFLINE = "ネットワークに接続できません(このコンピューターのネットワーク)。Wi-Fi・VPN を確かめて、同じコマンドを、もう一度実行してください。済んだ内容は、残っています。"


class Offline(Exception):
    """ファイルの受け取り・送りの途中で、ネットワークに接続できない(名前の解決、接続、時間切れ)。"""


def net_retry(fn, sleep=None):
    """ファイルの受け取り・送り。接続の失敗(名前の解決、接続、時間切れ)は、待って、もう一度試す。それでも失敗したときは、Offline(呼び出し側が、短い説明を出して止める)。
    サーバーが返した誤り(HTTP 403 など)は、そのまま伝える。"""
    for i, w in enumerate(NET_WAITS + (None,)):
        try: return fn()
        except urllib.error.HTTPError: raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if w is None: raise Offline(OFFLINE) from None
            print(f"  接続できません({type(e).__name__})。{w}秒後に、もう一度試します({i + 1}/{len(NET_WAITS)})", flush=True); (sleep or time.sleep)(w)


def get_bytes(url):
    return net_retry(lambda: urllib.request.urlopen(url, timeout=120).read())


def same_xlsx(a, b):
    """xlsx の内容が同じか。作成日時(docProps)と、出力日時の文字列を除いて比べる(出力のたびに変わるため。ドライブの版の履歴を、内容が変わったときだけ増やす)。"""
    import io, zipfile
    iso = re.compile(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:[+-]\d\d:\d\d|Z)?")
    try:
        za, zb = zipfile.ZipFile(io.BytesIO(a)), zipfile.ZipFile(io.BytesIO(b))
        names = sorted(n for n in za.namelist() if not n.startswith("docProps/"))
        if names != sorted(n for n in zb.namelist() if not n.startswith("docProps/")): return False
        return all(iso.sub(b"", za.read(n)) == iso.sub(b"", zb.read(n)) for n in names)
    except Exception:
        return False


def put_bytes(url, data, content_type):
    net_retry(lambda: urllib.request.urlopen(urllib.request.Request(url, method="PUT", data=data, headers={"Content-Type": content_type}), timeout=120))


def doc_digest(data):
    """文書(xlsx・docx)の内容の要約値。作成日時(docProps)と日時の文字列を除いて計算する(生成のたびに変わるため)。"""
    import hashlib, io, zipfile
    iso = re.compile(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:[+-]\d\d:\d\d|Z)?"); h = hashlib.sha256()
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        for n in sorted(x for x in z.namelist() if not x.startswith("docProps/")): h.update(n.encode("utf-8")); h.update(iso.sub(b"", z.read(n)))
    except Exception:
        h = hashlib.sha256(data)
    return h.hexdigest()


REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
GEN_DIRS = ("platform/scope/out/minds", "platform/manuals/out", "platform/procedures/out", "platform/soron/out")   # 生成した文書の置き場所(リポジトリ)


def generated_file(name, repo=REPO):
    """リポジトリにある、生成した版のファイル。なければ None。"""
    return next((p for p in (os.path.join(repo, d, name) for d in GEN_DIRS) if os.path.exists(p)), None)


def generated_digests(name, repo=REPO):
    """生成した版(リポジトリの現在のファイルと、git の履歴にある全ての版)の要約値の集合。
    共有ドライブのファイルの要約値がこの集合にあれば、生成した版のままである(人が編集していない)。git の履歴を読めないときは None(判定できない)。"""
    import subprocess, unicodedata
    name = unicodedata.normalize("NFC", name); out = set()
    for d in GEN_DIRS:
        rel = f"{d}/{name}"; path = os.path.join(repo, rel)
        if os.path.exists(path): out.add(doc_digest(open(path, "rb").read()))
        try:
            r = subprocess.run(["git", "-C", repo, "log", "--format=%H", "--", rel], capture_output=True, text=True, timeout=60)
            if r.returncode != 0: return None
            for rev in r.stdout.split():
                b = subprocess.run(["git", "-C", repo, "show", f"{rev}:{rel}"], capture_output=True, timeout=60)
                if b.returncode == 0: out.add(doc_digest(b.stdout))
        except Exception:
            return None
    return out or None


def keep_aside(dest, data, dry):
    """人が編集した版を、別の名前で残す(上書きで失わないため)。残した場所を返す。"""
    stem, ext = os.path.splitext(dest); side = f"{stem}(Driveで編集 {datetime.datetime.now().strftime('%Y%m%d-%H%M')}){ext}"
    if not dry:
        with open(side, "wb") as fh: fh.write(data)
    return side


def place(dest, data, copied, skipped, dry, overwrite=False):
    """ファイルを置く。同じ名前・同じ大きさのファイルがあれば飛ばす(overwrite=True のときは、内容が違えば置き換える。xlsx は、作成日時を除いて比べる)。"""
    if os.path.exists(dest) and overwrite and dest.endswith(".xlsx") and same_xlsx(open(dest, "rb").read(), data):
        skipped.append(dest); return
    if os.path.exists(dest) and (len(data) == os.path.getsize(dest)) and (not overwrite or open(dest, "rb").read() == data):
        skipped.append(dest); return
    if not dry:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as fh: fh.write(data)   # 一時ファイルを作らない(Google Drive for desktop が一時ファイルを同期しないように)
    copied.append(dest)


RENAMED = []   # 名称が変わったため、名前を変えたファイル(表示用)
KEPT = []      # 共有ドライブの依頼書のうち、ポータルの版と違い、生成した版と照合できないため、置き換えなかったもの(表示用)
RETIRED_DOCS = ["2_統括委員会の検討事項.docx", "2_統括委員会へのお願い_スケジュールとアプリの精査.docx"]   # 除いた文書(統括委員長の決定 2026-12-10: 決定を待つ事項を、全て決定した。一覧の文書は、置かない)
RETIRED = []   # 共有ドライブから除いた文書、または編集された版として残した文書(表示用): (場所, 扱い)


def retire(base, generated, dry):
    """除いた文書を、共有ドライブの「マニュアル」のフォルダから除く。生成した版のままのファイルだけを除く。人が編集した版、または判定できない版は、残して知らせる。"""
    if not os.path.isdir(base): return
    for name in RETIRED_DOCS:
        gens = generated(name)
        for sub in sorted(os.listdir(base)):
            old = os.path.join(base, sub, name)
            if not os.path.isfile(old): continue
            if gens is not None and doc_digest(open(old, "rb").read()) in gens:
                if not dry: os.remove(old)
                RETIRED.append((old, "除いた"))
            else: RETIRED.append((old, "編集された版のため、残した(内容を確かめて、手で除いてください)"))


MOVED = []     # 配る相手(対象)が変わったため、フォルダを移した、または以前のフォルダから除いた手順書(表示用): (以前の場所, 扱い)


def regroup(base, folder, name, generated, dry=False):
    """配る相手(対象)が変わった手順書を、以前の対象のフォルダに残さない(古い版が、共有ドライブに 2つ目として残るため)。
    base: 「マニュアル」のフォルダ。folder: いまの対象のフォルダ。以前の対象のフォルダに、同じ名前のファイルがあるとき:
      いまのフォルダにまだない → いまのフォルダに移す(Google Drive のリンクを引き継ぐ)。
      いまのフォルダに既にある → 以前のフォルダのファイルが、生成した版のままなら除く。人が編集した版、または判定できない版は、そのまま残して知らせる。"""
    if not os.path.isdir(base): return
    dest = os.path.join(folder, name)
    for sub in sorted(os.listdir(base)):
        old = os.path.join(base, sub, name)
        if nfc(os.path.join(base, sub)) == nfc(folder) or not os.path.isfile(old): continue
        if not os.path.exists(dest):
            if not dry: os.makedirs(folder, exist_ok=True); os.rename(old, dest)
            MOVED.append((old, "対象のフォルダに移した: " + os.path.basename(folder))); continue
        gens = generated(name)
        if gens is not None and doc_digest(open(old, "rb").read()) in gens:
            if not dry: os.remove(old)
            MOVED.append((old, "以前の対象のフォルダの古い版を除いた"))
        else: MOVED.append((old, "以前の対象のフォルダに、編集された版が残っています(内容を確かめて、手で移すか、除いてください)"))


def carry(dest, olds, dry=False, stem="", suffix=""):
    """名称が変わったもの(企画書の項目の名称、総論のタイトル、手順書の名前)のファイルを、新しい名前に変える(共有ドライブでの編集と、Google Drive のリンクを引き継ぐ。古い名前のファイルを残さない)。
    olds: 以前のファイル名。stem・suffix: 名前の先頭と末尾(総論はタイトルが名前に入るため、「総論J-2_」で始まり suffix で終わるファイルが 1つだけのとき、それを引き継ぐ)。"""
    if os.path.exists(dest): return False
    folder = os.path.dirname(dest); cand = [os.path.join(folder, o) for o in olds or []]
    if stem and os.path.isdir(folder):
        same = [f for f in os.listdir(folder) if nfc(f).startswith(nfc(stem)) and nfc(f).endswith(nfc(suffix))]
        if len(same) == 1: cand.append(os.path.join(folder, same[0]))
    for old in cand:
        if os.path.exists(old):
            if not dry: os.rename(old, dest)
            RENAMED.append((old, dest)); return True
    return False


def edition_hits(folder, repo=REPO):
    """フォルダの中の、書名の表記の誤り(「手引き」に 2023年版・2028年版が続く表記。governance/edition_check.py)の一覧: [(場所, 見つかった箇所)]。
    ファイルとフォルダの名前と、Word・Excel・テキストの中身を調べる(PDF は、調べない)。統括委員長の指示 2026-12-23「手引きでなくガイドライン。絶対に間違えてはいけない。」
    中身も調べる理由: 共有ドライブで編集された総論の Update 版は、編集された内容のまま残るため、題の表記を、名前だけでは確かめられない(本番の出力 2026-12-24)。"""
    sys.path.insert(0, os.path.join(repo, "platform", "governance")); import edition_check
    return [(os.path.join(folder, rel_), where) for rel_, where in edition_check.scan(folder)]


def carry_soron_folder(L, s, dry=False):
    """タイトルが変わった総論の、原稿のフォルダの名前を、新しいタイトルに変える(以前のタイトルの名前のフォルダを、共有ドライブに残さない。本番の再現 2026-12-23: 総論 L のタイトルを改めた後も、フォルダの名前が以前のタイトルのままだった)。
    対象は、ポータルが作ったフォルダ(ポータル出力/総論/総論<記号>_<タイトル>)だけ。既存の構成のフォルダは、変えない。戻り値: この総論の原稿を置くフォルダ。"""
    cur = L.soron(s); base = os.path.join(L.out, "総論"); want = os.path.join(base, f"総論{s['label']}_{safe(s['title'])}")
    if not os.path.isdir(cur) or os.path.dirname(cur) != base or nfc(os.path.basename(cur)) == nfc(os.path.basename(want)) or os.path.exists(want): return cur
    if not nfc(os.path.basename(cur)).startswith(nfc(f"総論{s['label']}_")): return cur
    RENAMED.append((cur, want))
    if dry: return cur
    os.rename(cur, want); L.dirs = [((nfc(os.path.basename(want)) if q == cur else n), (want + q[len(cur):] if q == cur or q.startswith(cur + os.sep) else q)) for n, q in L.dirs]
    return want


def nfc(x):
    """フォルダ名の比較用。NFD(macOS)と全角・半角の違い(SR_１ と SR_1 など)を同じとみなす。"""
    import unicodedata
    return unicodedata.normalize("NFKC", x)


class Layout:
    """共有ドライブの既存のフォルダ(ガイドラインの目次に沿った構成)を、深さ4まで調べ、置き場所を決める。既存の同名のフォルダがあれば、そこへ置く。なければ、新規ガイドライン作成/ポータル出力/ に作る(既存の構成には作らない)。"""

    def __init__(self, root, depth=4):
        self.root = root; self.dirs = []   # (比較用の名前, パス)
        def walk(path, d):
            try: names = sorted(os.listdir(path))
            except OSError: return
            for n in names:
                q = os.path.join(path, n)
                if n.startswith(".") or not os.path.isdir(q): continue
                self.dirs.append((nfc(n), q))
                if d < depth: walk(q, d + 1)
        walk(root, 1)
        # 既存の目次に沿ったフォルダ(Chap2_準備 〜 Chap8_公開後調整)を汚さないため、置き場所が決まっていないものは、ここへまとめる
        self.out = os.path.join(self.find(["新規ガイドライン作成"]) or root, "ポータル出力")

    def find(self, names, prefix=False):
        """名前が完全に一致するフォルダ(なければ、prefix=True のとき、名前で始まり、次の文字が英数字・- でないフォルダ)。浅いものを優先する。"""
        for nm in names:
            nm = nfc(nm); hit = [q for n, q in self.dirs if n == nm]
            if not hit and prefix: hit = [q for n, q in self.dirs if n.startswith(nm) and not re.match(r"[A-Za-z0-9-]", n[len(nm):len(nm) + 1] or " ")]
            if hit: return sorted(hit, key=lambda q: (q.count(os.sep), q))[0]
        return None

    def soron(self, s):
        found = self.find([f"総論{s['label']}", f"総論{s['key']}"], prefix=True)
        return found or os.path.join(self.out, "総論", f"総論{s['label']}_{safe(s['title'])}")

    def cq(self, c):
        names = c.get("dirs") or []; found = self.find(names)
        return found or os.path.join(self.out, safe((names or [c["title"]])[0]))

    def form(self, folder):
        """様式番号のフォルダ(SR_1、Chap6_推奨 など)。なければ None"""
        return self.find([folder])

    def top(self, name):
        return self.find([name]) or os.path.join(self.out, name)


def tree(root, depth=3, sub=None, files=False):
    """共有ドライブのフォルダの構成を表示する。sub: そのフォルダの名前(例: Chap4_SR)から表示する。files: ファイル名(各フォルダ 8件まで)も表示する。"""
    if sub:
        hit = Layout(root, depth=5).find([sub], prefix=True)
        if not hit: sys.exit(f"フォルダが見つかりません: {sub}")
        root = hit
    def walk(path, d, pre):
        try: names = sorted(x for x in os.listdir(path) if not x.startswith("."))
        except OSError: return
        dirs = [x for x in names if os.path.isdir(os.path.join(path, x))]; fl = [x for x in names if x not in dirs]
        if files:
            for x in fl[:8]: print(f"{pre}{x}")
            if len(fl) > 8: print(f"{pre}…(ほか {len(fl) - 8} ファイル)")
        for n in dirs:
            print(f"{pre}{n}/")
            if d < depth: walk(os.path.join(path, n), d + 1, pre + "  ")
    print(root); walk(root, 1, "  ")


def drive_attr(path):
    """Google Drive for desktop が、同期フォルダのファイルに付ける ID(拡張属性 com.google.drivefs.item-id#S)。取得できないときは None。同期前のファイルは local- で始まる。"""
    import subprocess
    try: r = subprocess.run(["xattr", "-p", "com.google.drivefs.item-id#S", path], capture_output=True, text=True, timeout=10)
    except Exception: return None
    v = (r.stdout or "").strip()
    return v if r.returncode == 0 and re.fullmatch(r"[A-Za-z0-9_\-]{10,}", v) else None


def register_links(tok, docs, ids=drive_attr, wait=300, sleep=time.sleep):
    """転送した文書(Scope・手順書)の Google Drive 上の URL を、ポータルに登録する(ポータルの「Google Drive」のリンクになる)。
    docs: {ファイル名: (置いた場所, 登録済みの URL)}。同期前のファイルは、同期が終わるまで、wait 秒まで待つ(もう一度実行しなくてよいように)。戻り値: (登録した件数, URL を取得できなかったファイル名, ID を 1件でも読めたか)"""
    links, pending, seen, t = {}, {n: p for n, (p, _) in docs.items()}, False, 0
    while pending:
        local = False   # 同期前(local- で始まる ID)のファイルがあるか
        for name, path in list(pending.items()):
            v = ids(path); seen = seen or bool(v); local = local or bool(v and v.startswith("local-")) or (not v and seen and t < 30)   # 置いた直後は、ID がまだ付いていないことがある
            if v and not v.startswith("local-"): links[name] = f"https://drive.google.com/file/d/{v}/view"; del pending[name]
        if not pending or not local or t >= wait: break
        if t and t % 30 == 0: print(f"  Google Drive の同期の完了を確認しています(残り {len(pending)}件。最長 {wait // 60}分)", flush=True)
        sleep(5); t += 5
    new = {n: u for n, u in links.items() if u != docs[n][1]}
    if new: tok.call("PUT", "/docs/links", {"links": new})
    return len(new), sorted(pending), seen


DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def sync_updates(tok, L, dry=False, fetch=get_bytes, upload=put_bytes, only=None):
    """ガイドラインと総論の Update 版(Word)を、共有ドライブの「ガイドライン_Update版」に置き、委員が共有ドライブで編集した版を、ポータルに反映する。
    どちらが変わったかは、最後に転送した内容の要約値(ポータルに記録)で判定する: 共有ドライブが変わっていれば、ポータルに反映する(上書きしない)。ポータルだけが変わっていれば、共有ドライブを新しい版にする。
    戻り値: {"placed": 置いたファイル, "pushed": ポータルに反映したファイル, "files": {ファイル名: (場所, 登録済みの Google Drive の URL)}}"""
    folder = L.top("ガイドライン_Update版"); state = tok.call("GET", "/sync/state"); state = state if isinstance(state, dict) and "error" not in state else {}
    new, placed, pushed, files = {}, [], [], {}
    for u in tok.call("GET", "/update"):
        if only and u["unit"] != only: continue
        dest = os.path.join(folder, u["name"]); carry(dest, u.get("old_names"), dry, u.get("stem", ""), "_Update版.docx")
        P = fetch(u["url"]) if u.get("url") else None; D = open(dest, "rb").read() if os.path.exists(dest) else None; last = state.get(u["unit"]) or ""
        if D is None and u.get("legacy"):   # 以前の置き場所(依頼書/)で編集されていた総論は、Update 版として引き継ぐ
            old = os.path.join(L.top("依頼書"), u["legacy"])
            if os.path.exists(old) and P is not None and doc_digest(open(old, "rb").read()) != doc_digest(P):
                D = open(old, "rb").read(); last = ""
                if not dry:
                    os.makedirs(folder, exist_ok=True)
                    with open(dest, "wb") as fh: fh.write(D)
        if P is None and D is None: continue
        files[u["name"]] = (dest, u.get("drive", ""))
        if D is None:                                                     # 共有ドライブにない: 置く
            if not dry:
                os.makedirs(folder, exist_ok=True)
                with open(dest, "wb") as fh: fh.write(P)
            placed.append(dest); new[u["unit"]] = doc_digest(P)
        elif P is not None and doc_digest(D) == doc_digest(P):            # 同じ内容
            if last != doc_digest(P): new[u["unit"]] = doc_digest(P)
        elif P is not None and last == doc_digest(D):                     # 共有ドライブは変わっていない。ポータルが変わった: 新しい版にする
            if not dry:
                with open(dest, "wb") as fh: fh.write(P)
            placed.append(dest); new[u["unit"]] = doc_digest(P)
        else:                                                             # 共有ドライブで編集された: ポータルに反映する
            if not dry:
                r = tok.call("POST", f"/update/{u['unit']}/upload-url", {})
                if "url" not in r: sys.exit(f"ポータルへの反映に失敗しました({u['name']}): {r.get('error', r)}")
                upload(r["url"], D, DOCX)
            pushed.append(dest); new[u["unit"]] = doc_digest(D)
    if not dry and new: tok.call("PUT", "/sync/state", {"items": new})
    if not only:   # 結合した草案(出力。共有ドライブで編集しても、反映されない)
        r = tok.call("GET", "/export/guideline?sync=1")
        if r.get("url"):
            dest = os.path.join(folder, "ガイドライン草案(結合).docx"); data = fetch(r["url"])
            if not (os.path.exists(dest) and doc_digest(open(dest, "rb").read()) == doc_digest(data)):
                if not dry:
                    os.makedirs(folder, exist_ok=True)
                    with open(dest, "wb") as fh: fh.write(data)
                placed.append(dest)
    return {"placed": placed, "pushed": pushed, "files": files}


def sync(tok, drive, dry=False, fetch=get_bytes, ids=drive_attr, wait=300, upload=put_bytes, generated=generated_digests, reset=None, repo=REPO):
    if not os.path.isdir(drive): sys.exit(f"共有ドライブのフォルダがありません: {drive}")
    copied, skipped, rel = [], [], lambda p: os.path.relpath(p, drive); L = Layout(drive)
    # 1. 総論の原稿(全ての版)と状態
    for s in tok.call("GET", "/soron"):
        if isinstance(s, str): break
        folder = carry_soron_folder(L, s, dry)   # タイトルが変わった総論は、フォルダの名前を、新しいタイトルに変える
        txt = "\n".join([f"総論{s['label']} {s['title']}", f"担当: {s.get('author', '')}", f"状態: {s.get('status', '')}", f"期限: {s.get('due', '')}", f"最新の原稿: {s.get('file', '')}({s.get('file_by', '')}、{s.get('file_at', '')})",
                         f"査読コメント({s.get('review_by', '')}、{s.get('review_at', '')}):", s.get("review", ""), f"備考: {s.get('note', '')}"]) + "\n"
        place(os.path.join(folder, "状態.txt"), txt.encode("utf-8"), copied, skipped, dry, overwrite=True)
        files = tok.call("GET", f"/soron/{s['key']}/files")
        for v in (files if isinstance(files, list) else []):
            stamp = v["at"][:19].replace("-", "").replace(":", "").replace("T", "-")                 # 秒まで + 版IDの末尾(同じ時刻の 2つの版を、上書きしないため)
            dest = os.path.join(folder, f"{stamp}_{str(v['version'])[-6:]}_{safe(v['key'])}")
            if os.path.exists(dest) and os.path.getsize(dest) == v["size"]: skipped.append(dest); continue
            r = tok.call("GET", f"/soron/{s['key']}/download-url?v={v['version']}&name={urllib.request.quote(v['key'])}")
            if "url" in r: place(dest, fetch(r["url"]), copied, skipped, dry)
    # 2. SR の出力(CQ ごとの Minds 書類と、文献選択の別添)
    for c in tok.call("GET", "/cq"):
        folder = L.cq(c)
        for kind, path in (("Minds書類", f"/export/{c['id']}?sync=1"), ("文献選択の別添", f"/export/{c['id']}/screening?sync=1")):
            r = tok.call("GET", path)
            if "url" in r and r["url"]:
                dest = os.path.join(folder, f"{kind}_{safe(c['title'])}.xlsx"); carry(dest, [f"{kind}_{safe(o)}.xlsx" for o in c.get("old_titles") or []], dry)
                place(dest, fetch(r["url"]), copied, skipped, dry, overwrite=True)
            elif "error" in r: print("  出力できませんでした:", c["id"], kind, r["error"])
        # Minds 様式ごとのファイルを、様式番号のフォルダ(Chap4_SR/SR_n、Chap6_推奨)へ置く。フォルダがなければ、この CQ のフォルダの 様式別/ に置く
        r = tok.call("GET", f"/export/{c['id']}/forms?sync=1")
        for fm in r.get("forms", []) if isinstance(r, dict) else []:
            if fm.get("url"):
                dest = L.form(fm["folder"]) or os.path.join(folder, "様式別"); carry(os.path.join(dest, fm["name"]), fm.get("old_names"), dry)
                place(os.path.join(dest, fm["name"]), fetch(fm["url"]), copied, skipped, dry, overwrite=True)
    # 3. 依頼書(総論)と手順書
    for g in tok.call("GET", "/gl2023/soron"):
        if g.get("docx_key"):
            r = tok.call("GET", f"/soron/{g['key']}/gl2023")
            dest_ = os.path.join(L.top("依頼書"), os.path.basename(g["docx_key"])); was_ = os.path.basename(RENAMED[-1][0]) if carry(dest_, [], dry, f"総論{g['key']}_", ".docx") else ""   # タイトルが変わった総論の依頼書
            if not r.get("docx_url"): continue
            new_ = fetch(r["docx_url"]); cur_ = open(dest_, "rb").read() if os.path.exists(dest_) else (open(RENAMED[-1][0], "rb").read() if was_ and dry and os.path.exists(RENAMED[-1][0]) else None)
            if cur_ is None: place(dest_, new_, copied, skipped, dry)
            elif doc_digest(cur_) == doc_digest(new_): skipped.append(dest_)
            else:   # 生成した版のままのファイルは、新しい版にする。共有ドライブで編集されたファイルは、置き換えない(編集を失わない。編集は「ガイドライン_Update版」で行う)
                gens_ = set().union(*[x_ for x_ in (generated(n_) for n_ in (os.path.basename(dest_), was_) if n_) if x_])
                if doc_digest(cur_) in gens_: place(dest_, new_, copied, skipped, dry, overwrite=True)
                else: KEPT.append(dest_)   # 「変更なし」ではない: 置き換えなかったことを、表示する
    # Scope は、共有ドライブで人が編集した版(Google スプレッドシートでの編集)を正とし、ポータルへ反映する(ドライブ → ポータル)。
    # 生成した版のままのファイルは、ポータルの新しい版で置き換える(ポータル → ドライブ)。手順書は、生成した版を正とする(編集された版は、別の名前で残してから置き換える)
    placed = {}; pushed, unknown, aside, resets, gsheets = [], [], [], [], []   # placed: 文書のファイル名 -> (置いた場所, ポータルに登録済みの Google Drive の URL)
    def up_url(body):
        r = tok.call("POST", "/docs/upload-url", body)
        if "url" not in r: sys.exit(f"ポータルへの登録に失敗しました({body['filename']}): {r.get('error', r)}")
        return r["url"]
    XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    retire(L.top("マニュアル"), generated, dry)   # 除いた文書を、共有ドライブから除く
    for d in tok.call("GET", "/docs?kind=all"):
        name = d["name"]; scope = d["target"] == "Scope"
        if scope:   # SC-1〜SC-4 は、第3章の様式ごとのフォルダ(chap3_SC_1_… など)。なければ Chap3_スコープ、なければ ポータル出力/Scope
            m_ = re.match(r"SC-([1-4])", name); folder = (L.find([f"chap3_SC_{m_.group(1)}"], prefix=True) if m_ else None) or L.find(["Chap3_スコープ"]) or L.top("Scope")
        else:
            folder = os.path.join(L.top("マニュアル"), safe(d["target"]))   # 対象(全委員・SR委員・総論の執筆者・統括委員会など)ごとのフォルダ
            regroup(L.top("マニュアル"), folder, name, generated, dry)        # 対象が変わった手順書を、以前の対象のフォルダに残さない
        dest = os.path.join(folder, name); placed[name] = (dest, d.get("drive", "")); carry(dest, d.get("old_names"), dry)
        cur = open(dest, "rb").read() if os.path.exists(dest) else None
        if scope and os.path.isdir(folder): gsheets += [os.path.join(folder, f) for f in os.listdir(folder) if f.endswith(".gsheet") and nfc(f).startswith(os.path.splitext(name)[0]) and os.path.join(folder, f) not in gsheets]
        if scope and reset and reset in name:   # 生成した版に戻す(--reset)。編集された版は、別の名前で残す
            src = generated_file(name, repo)
            if not src: print("生成した版がありません:", name); continue
            gen = open(src, "rb").read()
            if cur is not None and doc_digest(cur) != doc_digest(gen): aside.append(keep_aside(dest, cur, dry))
            if not dry:
                upload(up_url({"filename": name, "force": True}), gen, XLSX)
                os.makedirs(folder, exist_ok=True)
                with open(dest, "wb") as fh: fh.write(gen)
            resets.append(dest); continue
        data = fetch(d["url"])
        if cur is not None and doc_digest(cur) != doc_digest(data):
            gens = generated(name)
            for o in d.get("old_names") or []:   # 名称が変わった項目: 以前の名前で生成した版も、生成した版として扱う(人が編集した版と取り違えない)
                g_ = generated(o); gens = (gens | g_) if gens is not None and g_ else gens
            if gens is None: unknown.append(dest); continue            # 人が編集したかを判定できない: 置き換えない
            if doc_digest(cur) not in gens:                            # 人が編集した版
                if scope:
                    if not dry: upload(up_url({"filename": name, "source": "drive"}), cur, XLSX)
                    pushed.append(dest); continue
                aside.append(keep_aside(dest, cur, dry))
        place(dest, data, copied, skipped, dry, overwrite=True)
    up = sync_updates(tok, L, dry=dry, fetch=fetch, upload=upload); copied += up["placed"]; placed.update(up["files"])   # ガイドラインと総論の Update 版
    print(("【転送の内容の表示だけ。ファイルは置いていません】\n" if dry else "") + f"転送 {len(copied)}件、変更なしで飛ばした {len(skipped)}件")
    for p in copied: print("  置いた:" if not dry else "  置く:", rel(p))
    if RENAMED: print(f"名称の変更(項目の名称、総論のタイトル、手順書の名前)に合わせて、ファイル・フォルダの名前を変え{'る' if dry else 'た'}: {len(RENAMED)}件"); [print("  ", rel(a), "→", os.path.basename(b)) for a, b in RENAMED]; RENAMED.clear()
    if RETIRED: print(f"統括委員長の決定で除いた文書を、共有ドライブから片づけ{'る' if dry else 'た'}: {len(RETIRED)}件"); [print("  ", rel(a_), "→", b_) for a_, b_ in RETIRED]
    if MOVED: print(f"配る相手が変わった手順書を、以前のフォルダから片づけ{'る' if dry else 'た'}: {len(MOVED)}件"); [print("  ", rel(a), "→", b) for a, b in MOVED]; MOVED.clear()
    if KEPT: print(f"共有ドライブの依頼書が、ポータルの版と違う。生成した版と照合できないため、共有ドライブで編集された版として、置き換えずに残{'す' if dry else 'した'}: {len(KEPT)}件"); [print("  ", rel(p)) for p in KEPT]; KEPT.clear()
    if pushed: print(f"Google Drive で編集された Scope を、ポータルに反映{'する' if dry else 'した'}: {len(pushed)}件")
    for p in pushed: print("  反映:", rel(p))
    if up["pushed"]: print(f"共有ドライブで編集された Update 版(ガイドライン・総論)を、ポータルに反映{'する' if dry else 'した'}: {len(up['pushed'])}件")
    for p in up["pushed"]: print("  反映:", rel(p))
    if resets: print(f"生成した版に戻{'す' if dry else 'した'}: {len(resets)}件"); [print("  ", rel(p)) for p in resets]
    if aside: print(f"編集された版を、別の名前で残{'す' if dry else 'した'}: {len(aside)}件"); [print("  ", rel(p)) for p in aside]
    if unknown: print(f"ポータルと内容が違うが、編集の有無を判定できないため、置き換えていない(git の履歴を読めない): {len(unknown)}件"); [print("  ", rel(p)) for p in unknown]
    wrong = edition_hits(L.out) if os.path.isdir(L.out) else []   # 書名の表記の点検(共有ドライブの「ポータル出力」。名前と中身)
    print(f"書名の表記(共有ドライブの「ポータル出力」。ファイルとフォルダの名前と、Word・Excel・テキストの中身): 「手引き」に 2023年版・2028年版が続く表記 {len(wrong)}件"); [print("  [確認]", rel(p), "|", w_) for p, w_ in wrong]
    if gsheets: print("Google スプレッドシート形式に変換されたファイルは、ポータルに反映できません。Excel 形式(.xlsx)のファイルを編集してください:"); [print("  ", rel(p)) for p in gsheets]
    if not dry and (copied or skipped or pushed or up["pushed"]):
        tok.call("POST", "/sync/log", {"copied": len(copied), "skipped": len(skipped), "detail": "; ".join([rel(p) for p in copied] + ["ドライブ→ポータル: " + rel(p) for p in pushed + up["pushed"]])[:800]})
    if not dry and placed:
        n, pending, seen = register_links(tok, placed, ids, wait)
        if not seen: print("Google Drive のリンク: 登録していません(このフォルダのファイルから、Google Drive の ID を読めない)")
        else:
            print(f"Google Drive のリンク: 新規に登録 {n}件、登録済み {len(placed) - len(pending) - n}件" + (f"、登録前 {len(pending)}件" if pending else ""))
            if pending: print("  登録前のファイルは、Google Drive の同期の後に登録します。同期の後に、./fetch.sh をもう一度実行してください: " + "、".join(pending[:5]) + (" ほか" if len(pending) > 5 else ""))
    return copied, skipped


def settings(argv, home=None, need_email=True):
    """引数から (メールアドレス, 共有ドライブのフォルダ, オプション) を決める。"""
    home = home or os.path.expanduser("~"); conf = os.path.join(home, ".jascc_gl_portal.json")
    opts = {"dry": "--dry-run" in argv, "watch": None, "reset": argv[argv.index("--reset") + 1] if "--reset" in argv and argv.index("--reset") + 1 < len(argv) else None}
    for x in argv:
        if x == "--watch": opts["watch"] = 30
        elif x.startswith("--watch="): opts["watch"] = max(1, int(x.split("=", 1)[1]))
    pos, skip = [], False
    for k, x in enumerate(argv):
        if skip: skip = False; continue
        if x in ("--drive", "--reset"): skip = True; continue
        if not x.startswith("--"): pos.append(x)
    drive = (argv[argv.index("--drive") + 1] if "--drive" in argv else "") or os.environ.get("DRIVE_DIR", "")
    if not drive:
        found = find_drive(home)
        if not found: sys.exit(f"共有ドライブ「{DRIVE_NAME}」の同期フォルダが見つかりません。見つかった Google ドライブ:\n{drive_help(home)}")
        drive = found[0]
        if len({os.path.realpath(x) for x in found}) > 1: print("共有ドライブが複数見つかりました。最初のものを使います:", *found, sep="\n  ")
    cfg = json.load(open(conf, encoding="utf-8")) if os.path.exists(conf) else {}
    ok = lambda x: bool(re.fullmatch(r"[^@\s/]+@[^@\s/]+\.[^@\s/]+", x or ""))   # メールアドレスの形のものだけを使う(フォルダ名などを、誤って扱わない)
    given = [x for x in pos if ok(x)]
    if pos and not given and need_email: sys.exit(f"メールアドレスの形ではありません: {pos[0]}(メールアドレスの指定は、省略できます)")
    email = (given[0] if given else "") or (os.environ.get("JASCC_EMAIL", "") if ok(os.environ.get("JASCC_EMAIL", "")) else "") or None   # なければ None: 保存済みのもの、または統括委員会の唯一の利用者が使われる(admin_user.resolve_email)
    return email, drive, opts


def main(argv, session=None, fetch=get_bytes, home=None):
    tr = [x for x in argv if x == "--tree" or x.startswith("--tree=")]
    if tr:
        rest = [x for x in argv if x not in tr]; depth = int(tr[0].split("=", 1)[1]) if "=" in tr[0] else 3
        _, drive, _ = settings([x for x in rest if x != "--files"], home, need_email=False)
        pos = [x for x in rest if not x.startswith("--") and x != drive and "@" not in x]; return tree(drive, depth, pos[0] if pos else None, "--files" in rest)
    email, drive, opts = settings(argv, home); print(f"共有ドライブ: {drive}")
    if session is None:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from admin_user import Session
        session = Session
    import time
    while True:
        try:
            tok = session(email); sync(tok, drive, dry=opts["dry"], fetch=fetch, reset=opts["reset"])
            try:   # 論文 PDF の用意(フォルダの PDF をポータルに付ける、PMC のオープンアクセスの論文を自動で取得する、PDF を入手する論文の一覧を置く)。ここでの誤りは、文書の転送の結果に影響させない
                import sync_pdfs; sync_pdfs.run(tok, Layout(drive).top(sync_pdfs.FOLDER), dry=opts["dry"], fetch=fetch)
            except Exception as e: print("論文 PDF の用意を、途中で止めました(次の ./fetch.sh で、続きを行います):", e if type(e).__name__ == "Offline" else f"{type(e).__name__} {e}")
        except SystemExit: raise
        except Exception as e:
            if not opts["watch"]:
                if type(e).__name__ == "Offline": raise SystemExit(f"\n転送を、途中で止めました。{e}") from None   # ネットワークに接続できない(ポータルの呼び出し、ファイルの受け取り・送り)。長いエラーの表示を出さない
                raise
            print("転送に失敗しました(次の回に再び試します):", e)
        if not opts["watch"]: return
        print(f"{opts['watch']}分後に、もう一度転送します(止めるときは Ctrl+C)"); time.sleep(opts["watch"] * 60)


if __name__ == "__main__":
    if "-h" in sys.argv or "--help" in sys.argv: sys.exit(__doc__)
    main(sys.argv[1:])
