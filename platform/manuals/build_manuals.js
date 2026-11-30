// 操作マニュアルと各手順書を Word(.docx)で生成する。 node build_manuals.js
const fs = require("fs");
const { Document, Packer, Paragraph, TextRun, HeadingLevel, Table, TableRow, TableCell, WidthType, AlignmentType,
        BorderStyle, ShadingType, LevelFormat, PageOrientation, Footer, PageNumber } = require("docx");

const FONT = "Yu Gothic";
const T = (t, o = {}) => new TextRun({ text: t, font: FONT, size: 20, ...o });
const P = (t, o = {}) => {
  if (typeof t === "string" && t.includes("\n")) return t.split("\n").map(l => new Paragraph({ children: [T(l)], spacing: { after: 100 }, ...o }));
  return new Paragraph({ children: Array.isArray(t) ? t : [T(t)], spacing: { after: 100 }, ...o });
};
const H1 = (t) => new Paragraph({ heading: HeadingLevel.HEADING_1, children: [new TextRun({ text: t, font: FONT, bold: true, size: 26 })], spacing: { before: 280, after: 120 } });
const H2 = (t) => new Paragraph({ heading: HeadingLevel.HEADING_2, children: [new TextRun({ text: t, font: FONT, bold: true, size: 22 })], spacing: { before: 200, after: 80 } });
const B = (t, lvl = 0) => new Paragraph({ numbering: { reference: "b", level: lvl }, children: Array.isArray(t) ? t : [T(t)], spacing: { after: 50 } });
const N = (t) => new Paragraph({ numbering: { reference: "n", level: 0 }, children: Array.isArray(t) ? t : [T(t)], spacing: { after: 60 } });
const note = (t) => P([T(t, { size: 18, italics: true })]);
const bord = { style: BorderStyle.SINGLE, size: 4, color: "000000" };
const borders = { top: bord, bottom: bord, left: bord, right: bord };
function table(widths, rows, opts = {}) {
  const total = widths.reduce((a, b) => a + b, 0);
  return new Table({ columnWidths: widths, width: { size: total, type: WidthType.DXA },
    rows: rows.map((r, i) => new TableRow({ tableHeader: i === 0 && !opts.noHeader, cantSplit: true, children: r.map((c, j) => new TableCell({
      width: { size: widths[j], type: WidthType.DXA }, borders,
      shading: (i === 0 && !opts.noHeader) ? { type: ShadingType.CLEAR, fill: "EDEDED", color: "auto" } : undefined,
      margins: { top: 40, bottom: 40, left: 80, right: 80 },
      children: String(c ?? "").split("\n").map(line => new Paragraph({ children: [T(line, { size: opts.size || 18, bold: i === 0 && !opts.noHeader })] })) })) })) });
}
const numbering = { config: [
  { reference: "b", levels: [{ level: 0, format: LevelFormat.BULLET, text: "・", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 440, hanging: 280 } } } },
                              { level: 1, format: LevelFormat.BULLET, text: "－", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 880, hanging: 280 } } } }] },
  { reference: "n", levels: [{ level: 0, format: LevelFormat.DECIMAL, text: "%1.", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 440, hanging: 360 } } } }] }] };
const footer = (t) => new Footer({ children: [new Paragraph({ alignment: AlignmentType.CENTER, children: [T(t + "　", { size: 16 }), new TextRun({ children: [PageNumber.CURRENT], font: FONT, size: 16 })] })] });
const PORTRAIT = { page: { size: { width: 11906, height: 16838 }, margin: { top: 1134, bottom: 1134, left: 1134, right: 1134 } } };
const LANDSCAPE = { page: { size: { width: 11906, height: 16838, orientation: PageOrientation.LANDSCAPE }, margin: { top: 1000, bottom: 1000, left: 1000, right: 1000 } } };
const doc = (children, foot, extraSections = []) => new Document({ styles: { default: { document: { run: { font: FONT, size: 20 } } } }, numbering,
  sections: [{ properties: PORTRAIT, footers: { default: footer(foot) }, children: children.flat() }, ...extraSections.map(s => ({ properties: s.landscape ? LANDSCAPE : PORTRAIT, footers: { default: footer(foot) }, children: s.children.flat() }))] });
const plan = JSON.parse(fs.readFileSync(__dirname + "/../governance/approved_plan.json", "utf8"));
const TF = JSON.parse(fs.readFileSync(__dirname + "/../portal/api/title_filter.json", "utf8"));   // AI の一次スクリーニングの規則(統括委員長の指示 2026-11-30)
const TITLE = plan["タイトル"];
const head = (name, sub) => [new Paragraph({ children: [T(TITLE, { size: 18 })] }),
  new Paragraph({ heading: HeadingLevel.TITLE, children: [new TextRun({ text: name, font: FONT, bold: true, size: 34 })], spacing: { before: 100, after: 80 } }), P(sub)];
// CQ か FRQ かは、企画書のどちらの表にあるかで決まる。担当の決まっていない枠は「公募」(企画書の表記)
const ITEMS = [...plan["SR項目"].map(it => ({ ...it, frq: false })), ...plan["FRQ項目"].map(it => ({ ...it, frq: true }))];
const tanto = it => [...it["担当"], ...(it["公募"] ? ["公募"] : [])];

// ==================================================================== 1 操作マニュアル(全委員)
// 委員の先生方にお願いする作業の手順だけを書く。仕組みの説明、根拠の注記、統括委員長の操作(README)は書かない
const steps = (arr) => arr.map((t, i) => new Paragraph({ children: [T(`${i + 1}. ${t}`)], indent: { left: 440, hanging: 360 }, spacing: { after: 60 } }));
const REV = "2026年11月30日 改訂";
const CHAIR = "統括委員長(華井)";
const LOGIN = ["統括委員長からのメールにあるアドレスを、ブラウザで開き、「ログイン」を押してください。",
  "「Sign up」を押し、メールアドレスとパスワードを決めてください。メールに届く確認コードを入力すると、アカウントができます。",
  "氏名と所属を入力し、「申請する」を押してください。",
  "統括委員長の承認の後に、ログインし直してください。使えるようになります。"];
const SECRET = "ポータルの内容(画面、PDF、判定)を、委員以外の方に見せないでください。";
const ASK = `分からない点は、${CHAIR}に連絡してください。`;
const A = head("操作マニュアル", "委員の先生方へ　／　" + REV);
A.push(P("GL作成ポータルの、ログイン、画面の見方、推奨の投票の手順です。SR と総論の作業の手順は、「SR委員の手順書」「総説(総論)執筆者の手順書」をご覧ください。"));
A.push(H1("1. はじめに(初回だけ)"));
A.push(...steps(LOGIN));
A.push(H1("2. 画面の見方"));
A.push(table([2400, 7200], [["画面", "内容"],
 ["Scope", "ログインすると開きます。本ガイドラインの Scope(Minds の様式 SC-1〜SC-4)です。「開く」で画面に表示します"],
 ["ホーム", "ご自分に必要な作業が出ます(「対応が必要なもの」「担当 CQ」「担当の総論」)。「開く」を押すと、その作業の画面に移ります"],
 ["手順書", "役割ごとの手順書です。「開く」で画面に表示します"],
 ["作成経過の記録", "誰が、いつ、何をしたかの記録です"]], { size: 18 }));
A.push(P(`画面の左下に、氏名と役割が出ます。ご担当の項目が表示されないときは、${CHAIR}に連絡してください。`));
A.push(H1("3. 推奨の投票(統括委員会・作成グループの先生方)"));
A.push(P("推奨の強さは、ポータルの投票で決めます。会議は開きません。"));
A.push(...steps(["投票が始まると、ホームの「対応が必要なもの」に「推奨の投票」が出ます。「投票する」を押してください。",
  "推奨文案と、エビデンスの確実性を読んでください。解説は、メニューの「EtD・推奨」で読めます。",
  "推奨の強さ(1 強く推奨、2 弱く推奨、3 推奨なし、4 行わないことを弱く推奨、5 行わないことを強く推奨)または棄権を選び、「投票する」を押してください。投票は 1 回で、変更できません。無記名です。"]));
A.push(P("参加が投票者の 75% 以上で、最多の選択肢が参加者の 80% 以上のとき、成立します。成立しないときは、次の回の投票を行います(最大 3 回)。3 回で成立しないときは「推奨なし」になります。"));
A.push(P("ご自分が SR を担当した項目と、利益相反(COI)で除外された項目は、投票できません。"));
A.push(H1("4. 困ったとき"));
A.push(table([3600, 6000], [["症状", "対応"],
 ["ログインできない", "メールアドレス(大文字・小文字を区別します)とパスワードを確認してください。パスワードを忘れたときは、ログインの画面の「Forgot your password?」から再設定できます"],
 ["申請の後、画面が変わらない", "統括委員長の承認の後に、ログインし直してください"],
 ["ご担当の項目が表示されない", `左下の氏名を確認し、${CHAIR}に連絡してください`]], { size: 18 }));
A.push(H1("5. お願い"));
[SECRET, ASK].forEach(t => A.push(B(t)));

// ==================================================================== 2 統括委員会の検討事項
// 統括委員会が決める必要がある事項の一覧だけを書く。日程の案、動作の確認、仕組みの説明は書かない
const C = head("統括委員会の検討事項", "統括委員会(華井明子委員長、吉田陽一郎WG長)へ　／　" + REV);
C.push(P("決まっていない事項の一覧です。決まるまで、ポータルは「現在の扱い」のとおりに動きます。"));
C.push(table([500, 4500, 4600], [["No", "決まっていない事項", "現在の扱い"],
 ["1", "AI の一次スクリーニングの規則の、C群(抗がん薬関連用語)の「等」に当たる語、D群(介入関連用語)の同義語、「適格性の判断が困難な文献」の範囲", "C群は、ご指示にある 13語だけを使っています。D群は、検索式の介入語だけを使っています。抄録がなく、題名だけでは規則に当たらない文献を、保留にしています"],
 ["2", "公募の担当(ガバペンチノイド(予防)の 1名、オピオイドによる治療の 1名)", "担当表に、氏名を入れていません"],
 ["3", "併用療法の検索式の、3条件(Combination を必須、CIPN に対するもの、がんの併用化学療法を除外)の書き方", "MeSH の見出し語だけで書くと 0件のため、題名・抄録の語(combination therapy、combined therapy)を加え、combination chemotherapy の語がある文献を除いています(14件)"],
 ["4", "MeSH の見出し語だけで検索するか、成分名の語(題名・抄録などの全ての項目)も加えるか", "MeSH の見出し語がある成分は、見出し語だけで検索します(プレガバリン 34件。成分名の語を加えると 73件)"],
 ["5", "ガバペンチノイド(治療)を、プレガバリンとミロガバリンに分けて評価・投票するか", "検索は、プレガバリンとミロガバリンの 2つです。評価と投票は、1つの項目です"],
 ["6", "投票の成立の判定での、棄権の扱い", "棄権を、参加に含めています。最多の選択肢の割合の分母にも含めています"],
 ["7", "個別研究の評価(SR-5)で、担当の 2名の内容が違い、決まらないときの決め方", "評価を提出した 2名、SR委員長、統括委員会が、確定できます"],
 ["8", "定量的統合(メタアナリシス)を行うか", "ポータルは、統合値を計算しません。委員が計算した値を、SR-8 に入力します"],
 ["9", "外部評価とパブリックコメントの記録の場所", "ポータルに、記録の画面はありません"],
 ["10", "ASCO のガイドラインが評価した研究を、0 / -1 / -2 で評価し直すか", "決まっていません"],
 ["11", "害のアウトカムの扱い(アウトカムは「CIPN」の 1つ)", "有害事象を、アウトカムとして評価していません"]], { size: 17 }));

// ==================================================================== 3 SR委員長の業務手順
const kanshu = (it) => ((it["区分"] || "").match(/監修:(.+?)\)/) || [])[1] || "—";
const TANTO_TABLE = table([4700, 3300, 1600], [["CQ・FRQ", "ご担当", "監修"], ...ITEMS.map(it => [it["名称"], tanto(it).join("・"), kanshu(it)])], { size: 16 });
const SRC = head("SR委員長の業務手順", "SR委員長 中川夏樹 先生へ　／　" + REV);
SRC.push(P("担当の先生の間で、スクリーニングの判定が分かれた文献について、第三者としてのご意見をお願いします。作業は、GL作成ポータル(ブラウザ)で行います。"));
SRC.push(H1("1. はじめに(初回だけ)"));
SRC.push(...steps(LOGIN));
SRC.push(H1("2. 手順"));
SRC.push(...steps(["メニューの「スクリーニング・流れ図」を開き、「CQ」で相談のあった項目を選びます。",
  "「不一致」を押します。判定が分かれた文献と、担当の先生方の判定が出ます。",
  "題名と抄録(二次スクリーニングは全文)を読み、担当の先生に意見を伝えてください。",
  "担当の先生が、結論と、中川先生の意見を記録します。中川先生が、文献の行の「協議の結論を記録する」で記録しても構いません。"]));
SRC.push(H1("3. ご担当の一覧"));
SRC.push(TANTO_TABLE);
SRC.push(P("「公募」は、担当の先生が決まっていない枠です。"));
SRC.push(H1("4. お願い"));
[SECRET, ASK].forEach(t => SRC.push(B(t)));

// ==================================================================== 4 SR委員の手順書
const SRM = head("SR委員の手順書", "SR委員の先生方へ　／　" + REV);
SRM.push(P("ご担当の CQ・FRQ について、一次スクリーニングと二次スクリーニングの確認、ハンドサーチで見つけた文献の追加、個別研究の評価、エビデンス総体の評価をお願いします。作業は、すべて GL作成ポータル(ブラウザ)で行います。検索式で得た文献は、AI が、題名と抄録による一次スクリーニングを行い、結果(採用候補、保留、除外)を付けて、ポータルに保存してあります。先生方には、その確認と修正をお願いします(検索式と検索期間は、メニューの「検索の記録」に出ます)。"));
SRM.push(H1("1. ご担当"));
SRM.push(TANTO_TABLE);
SRM.push(P("「公募」は、担当の先生が決まっていない枠です。"));
SRM.push(H1("2. はじめに(初回だけ)"));
SRM.push(...steps(LOGIN));
SRM.push(P("メニューの「ホーム」に、ご担当の項目と、残りの件数(一次 未判定、二次 未判定、SR-5 未提出、SR-8 未記入)が出ます。「開く」を押すと、その作業の画面に移ります。"));
SRM.push(H1("3. 作業の手順"));
SRM.push(P("手順 1〜3 は、ほかの担当の先生の判定を見ずに行います(相手の判定は、ご自分が判定した後に表示されます)。手順 6〜8 は、AI(Claude)の下書きが入っています。論文と照らして確かめ、違うところを直して「承認する」を押してください。担当の先生 2名の内容が同じになると、確定します。"));
SRM.push(H2("手順1 一次スクリーニング(題名と抄録)"));
SRM.push(...steps(["メニューの「スクリーニング・流れ図」を開き、「CQ」でご担当の項目を選びます。",
  "「AI 採用候補」を押します。AI が採用候補とした文献が並びます。文献ごとに、題名と「抄録」を読み、「自分」の欄で、採用・除外・保留のどれかを選びます。除外のときは、隣の欄で除外理由も選びます。選ぶと、記録されます。",
  "「AI 保留」を押します。抄録がなく、AI が判断できなかった文献が並びます。同じように、「自分」の欄で選びます。",
  "「AI 除外」を押します。AI が除外とした文献と、除外理由が並びます。採用または保留にする文献があれば、その文献の「自分」の欄で選びます。",
  "残りの文献が除外でよければ、「自分の判定(除外)として記録する」のボタンを押します。",
  "「一次 未判定」が 0 になれば、終わりです。"]));
SRM.push(P("AI の結果は下書きです。先生が選んだ内容が、判定として記録されます。AI の規則は「4.4 AI の一次スクリーニングの規則」です。"));
SRM.push(P("基準は「4.1 文献を選ぶ基準」です。「保留」を選んだ文献は、二次スクリーニングの対象になります。"));
SRM.push(H2("手順2 判定が分かれた文献"));
SRM.push(...steps(["同じ画面の「不一致」を押します。担当の先生の間で判定が分かれた文献が並びます。",
  "担当の先生どうしで相談し、SR委員長(中川夏樹)の意見を聞いてください。",
  "文献の行の「協議の結論を記録する」を押し、結論、協議の内容、第三者の意見、意見を述べた人を入力して、「協議の結論を記録する」を押します。"]));
SRM.push(H2("手順3 二次スクリーニング(全文)"));
SRM.push(...steps(["「二次 未判定」を押します。一次スクリーニングで採用または保留になった文献が並びます。",
  "PMID を押すと、PubMed が開きます。全文を入手してください。入手したら「全文」を「入手済」に、読み終えたら「読了」にします。",
  "全文を読み、「自分」の欄で、採用・除外のどちらかを選びます。除外のときは、除外理由も選びます。",
  "判定が分かれた文献は、手順2 と同じです。"]));
SRM.push(P(`ご自分での入手が難しい論文は、監修の先生に相談のうえ、${CHAIR}に取り寄せを依頼してください。`));
SRM.push(H2("手順4 ハンドサーチで見つけた文献の追加"));
SRM.push(...steps(["「スクリーニング・流れ図」の「検索以外の文献を追加する(引用文献、ハンドサーチなど)」を開きます。",
  "「出典」を選び、「追加の理由」を書きます。",
  "PMID を 1 行に 1 件で貼り付け、「取り込む」を押します。",
  "「題名・抄録を取得」を押します。追加した文献が、スクリーニングの対象に入ります。"]));
SRM.push(H2("手順5 採用した論文の登録"));
SRM.push(...steps(["メニューの「論文」を開き、「CQ」でご担当の項目を選びます。",
  "「PMID」に番号を入力し、PDF のファイルを選んで、「登録する」を押します。本文が取り出されます。",
  "行に「本文を抽出する」が出ているときは、押してください。押しても消えないときは、統括委員長に連絡してください(文字を取り出せない PDF です)。"]));
SRM.push(H2("手順6 研究特性の確認"));
SRM.push(...steps(["「論文」の行の「研究特性」を押します。AI の下書きが入った欄(研究デザイン、がん種、化学療法の分類、薬剤名、対象者数、介入群の人数、介入、対照、評価時点)が開きます。",
  "論文と照らして確かめ、違う欄を直して、「承認する」を押します。",
  "ほかの担当の先生と内容が違うときは、違う欄が表示されます。相談して、同じ内容で承認し直してください。"]));
SRM.push(P("「AI下書きなし」と出るときは、本文の抽出の後に、開き直してください。"));
SRM.push(H2("手順7 個別研究の評価(SR-5)"));
SRM.push(...steps(["メニューの「SR-5 個別研究評価」を開き、項目と論文を選びます。左に論文の本文、右に判定の欄が出ます。",
  "右の欄に、AI の下書き(バイアスリスク 10 項目、非直接性 5 項目、測定尺度、対照群・介入群の人数、効果指標)が入っています。段落 ID を押すと、本文の該当箇所に移ります。下書きがないときは、「AI下書きを作る」を押してください。",
  "本文と照らして確かめます。判定が違う項目だけ直し、「修正の理由」を書きます。",
  "「承認する」を押します。担当の先生 2名の内容が同じなら、確定します。",
  "内容が違うときは、確定の欄が開きます。担当の先生どうしで相談して決め、「照合の結果を確定する」を押します。"]));
SRM.push(P("基準は「4.2 個別研究の評価の基準」です。"));
SRM.push(H2("手順8 エビデンス総体の評価(SR-8)"));
SRM.push(...steps(["メニューの「SR-8 エビデンス総体」を開き、「CQ」でご担当の項目を選びます。確定した SR-5 から作った AI の下書き(5 項目、上昇要因、エビデンスの確実性)が入っています。ないときは、「AI下書きを作る」を押してください。",
  "下書きを確かめ、違う欄を直します。",
  "「SR-5 の単純合計を入力」を押すと、対照群・介入群の人数が入ります。統合値と絶対効果は、ご自分で計算した値を入力してください(ポータルは計算しません)。",
  "「承認する」を押します。担当の先生 2名の内容が同じなら、確定します。違うときは、違う欄が表示されます。相談して、同じ内容で承認し直してください。"]));
SRM.push(P("基準は「4.3 エビデンス総体の評価の基準」です。"));
SRM.push(H1("4. 判断の基準"));
SRM.push(H2("4.1 文献を選ぶ基準"));
SRM.push(P("2023年版と同じ基準です。一次スクリーニングは、題名と抄録で、基準に当たらない文献を除外します。二次スクリーニングは、全文を読み、基準に合う論文を決めます。"));
["18歳以上を対象とする。", "英語で記載されている。", "がん患者を対象とする。", "国内で施行可能な方法・薬物を扱う(保険適応の有無は問わない)。",
 "原著は、メタアナリシス、無作為化比較試験、分析疫学的研究(コホート研究、症例対照研究、横断研究)、記述研究(症例報告、ケースシリーズ)のいずれか。",
 "記述研究と英語の総説の内容は、解説で紹介してよいが、推奨の根拠にしない。", "効果は、CIPN に限定する。"].forEach(t => SRM.push(B(t)));
SRM.push(P("予防は、被疑薬投与前から投与中の症状出現前の介入です。治療は、被疑薬投与後に CIPN 症状を認めた後での介入です。予防か治療かは、論文の Method を読んで判定してください。"));
SRM.push(H2("4.2 個別研究の評価の基準"));
["バイアスリスクと非直接性の各項目を、0(低)、-1(中/疑い)、-2(高)で評価します。",
 "盲検化の 2 項目は、二重盲検を 0、単盲検・非盲検・記載なしを -1 とし、-2 は使いません。",
 "アウトカムは「CIPN」の 1 つです。"].forEach(t => SRM.push(B(t)));
SRM.push(H2("4.3 エビデンス総体の評価の基準"));
["バイアスリスク、非一貫性、不精確性、非直接性、その他(出版バイアスなど)を、0(低)、-1(中/疑い)、-2(高)で評価します。上昇要因は、0、+1、+2 です。",
 "エビデンスの確実性は、A(強)、B(中)、C(弱)、D(非常に弱い)です。"].forEach(t => SRM.push(B(t)));
SRM.push(H2("4.4 AI の一次スクリーニングの規則"));
SRM.push(P("AI は、文献の題名と抄録に、次の語があるかを調べます。採用候補は、(A または (B かつ C)) かつ D に当たる文献です。"));
SRM.push(table([2400, 7200], [["群", "語"], ["A群(CIPN特異的用語)", TF.A.join("、")], ["B群(神経障害関連用語)", TF.B.join("、")], ["C群(抗がん薬関連用語)", TF.C.join("、")],
  ...ITEMS.filter(it => TF.D[it["id"]]).map(it => [`D群(介入関連用語) ${it["名称"]}`, TF.D[it["id"]].join("、")])], { size: 18 }));
["* が付いた語は、語の先頭が一致すれば当たりです(例: neuropath* は、neuropathy、neuropathic に当たります)。大文字と小文字は区別しません。ハイフンは空白と同じに扱います。",
 "保留は、抄録がなく、題名だけでは上の規則に当たらない文献です。除外は、抄録があり、上の規則に当たらない文献です。",
 "D群の表にない項目は、D群の語が決まっていないため、AI の一次スクリーニングがありません。担当の先生が、全ての文献を判定します。"].forEach(t => SRM.push(B(t)));

SRM.push(H1("5. お願い"));
[SECRET, "ご自分が筆頭著者の論文も、評価して構いません。その項目の推奨の投票には、加わりません。", ASK].forEach(t => SRM.push(B(t)));

// ==================================================================== 5 総説(総論)執筆者の手順書
const WR = head("総説(総論)執筆者の手順書", "総論をご執筆の先生方へ　／　" + REV);
WR.push(P("ご担当の総論について、2023年版の改訂原稿のご執筆をお願いします。依頼書(Word)に、2023年版の該当箇所の全文が入っています。その全文を直接修正したものが、原稿になります。"));
WR.push(H1("1. ご担当"));
WR.push(table([900, 5900, 2800], [["節", "題名", "ご担当"], ...Object.entries(plan["総論"]).map(([k, v]) => [k.replace("_", "-"), v.slice(0, v.lastIndexOf(":")), v.slice(v.lastIndexOf(":") + 1)])], { size: 17 }));
WR.push(P("K と N は、今回新設する節です(2023年版に該当する節がありません)。"));
WR.push(H1("2. はじめに(初回だけ)"));
WR.push(...steps(LOGIN));
WR.push(H1("3. 手順"));
WR.push(...steps(["メニューの「総論の執筆・査読」を開きます。ご担当の行が出ます。",
  "行の「依頼書・2023年版」を押し、「依頼書(Word)を開く」で依頼書を保存します。",
  "Word の「変更履歴の記録」をオンにして、依頼書の「2. 2023年版の全文」を直接修正します。依頼書の表(改訂の要点、追加・変更する表と図、追加する文献、2023年版から削除する記述)も記入してください。",
  "ポータルの行で、修正した Word のファイルを選び、「提出」を押します。状態を「査読中」にして、「保存」を押します。",
  "統括委員会の査読コメントが、行の「査読コメント」に出ます。修正した原稿を、同じ方法で提出してください。"]));
WR.push(P("共有ドライブ「CIPNガイドライン作成」をお使いの先生は、「ポータル出力/ガイドライン_Update版」にあるご担当の総論の Update 版(Word)を、直接編集しても構いません。編集した内容は、統括委員長がポータルに取り込みます(この場合、手順 4 のファイルの提出は要りません)。"));
WR.push(H1("4. 書き方"));
["追加する文献には、PMID を付けてください。",
 "表は、依頼書の編集できる表を直接修正してください。図を替えるときは、新しい図を挿入してください。",
 "新設の節(K、N)の依頼書には、2023年版の全文がありません。依頼書の表に、執筆の要点を記入してください。"].forEach(t => WR.push(B(t)));
WR.push(H1("5. お願い"));
[SECRET, ASK].forEach(t => WR.push(B(t)));

// ==================================================================== 6 論文PDFの入手と登録の手順
const PD = head("論文PDFの入手と登録の手順", "SR委員の先生方へ　／　" + REV);
PD.push(P("二次スクリーニングで全文を読む文献と、採用した論文の PDF を入手して、ポータルに登録する手順です(SR委員の手順書の手順3・手順5 の詳細)。"));
PD.push(H1("1. 手順"));
PD.push(...steps(["メニューの「スクリーニング・流れ図」で、文献の PMID を押します。PubMed のページが開きます。",
  "ページの「Full text links」から、出版社のページまたは PubMed Central を開き、PDF を保存します。購読誌は、ご所属の機関の図書館のサイトから入ってください。",
  "「スクリーニング・流れ図」で、その文献の「全文」を「入手済」にします。読み終えたら「読了」にします。",
  "二次スクリーニングで採用した論文は、メニューの「論文」で、「PMID」に番号を入力し、保存した PDF を選び、「登録する」を押します。",
  "行に「本文を抽出する」が出ているときは、押してください。"]));
PD.push(H1("2. 困ったとき"));
PD.push(table([3800, 5800], [["症状", "対応"],
 ["ご自分での入手が難しい", `監修の先生に相談のうえ、${CHAIR}に取り寄せを依頼してください`],
 ["「本文を抽出する」を押しても消えない", "文字を取り出せない PDF(画像の PDF)です。統括委員長に連絡してください"],
 ["PDF を登録できない", "PMID が半角の数字か、ファイルが PDF かを確認してください。ご担当でない項目には登録できません"]], { size: 18 }));
PD.push(H1("3. お願い"));
[SECRET, ASK].forEach(t => PD.push(B(t)));

(async () => {
  const save = async (name, d) => { fs.writeFileSync(__dirname + "/out/" + name, await Packer.toBuffer(d)); console.log(name); };
  await save("1_操作マニュアル.docx", doc([A], "操作マニュアル"));
  await save("2_統括委員会の検討事項.docx", doc([C], "統括委員会の検討事項"));
  await save("3_SR委員長の業務手順.docx", doc([SRC], "SR委員長の業務手順"));
  await save("4_SR委員の手順書.docx", doc([SRM], "SR委員の手順書"));
  await save("5_総説執筆者の手順書.docx", doc([WR], "総説執筆者の手順書"));
  await save("6_論文PDFの入手と配置の手順.docx", doc([PD], "論文PDFの入手と配置の手順"));
})();
