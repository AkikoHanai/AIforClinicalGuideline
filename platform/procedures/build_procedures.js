// 用語の定義を Word(.docx)で生成する。  node build_procedures.js  (docx パッケージが必要)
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

const TITLE = "がん薬物療法に伴う末梢神経障害診療ガイドライン2028年版";
const head = (name, sub) => [new Paragraph({ children: [T(TITLE, { size: 18 })] }),
  new Paragraph({ heading: HeadingLevel.TITLE, children: [new TextRun({ text: name, font: FONT, bold: true, size: 34 })], spacing: { before: 100, after: 80 } }),
  P(sub)];
// ============================================================ 6. 用語の定義
const W = head("6. 用語の定義", "この書類一式で使う用語の定義。書類では、ここにある定義の語を使う。");
W.push(table([2400, 7200], [["用語", "定義"],
 ["CIPN", "Chemotherapy-induced peripheral neuropathy。化学療法に伴う末梢神経障害"],
 ["CQ", "Clinical Question。推奨を作成する問い。PICO で表す"],
 ["FRQ", "Future Research Question。現在のエビデンスの要約と、研究課題を記載する問い。推奨の投票の対象外"],
 ["PICO", "P: 対象、I: 介入、C: 対照、O: アウトカム"],
 ["文献を選ぶ基準", "前回の Scope(2021年)の「文献の適格基準」: 18歳以上、がん患者、英語、国内で施行可能な方法・薬物、メタアナリシス・無作為化比較試験・分析疫学的研究・記述研究。記述研究と英語の総説は、解説(総論)で紹介する文献であり、スクリーニングで除外する。介入試験を優先し、観察研究は、介入試験がない場合に採用する。統括委員長の決定(2026年12月17日)の補足(対照、解説に記載する研究、急性神経障害、神経障害性疼痛の全般、合併例)は、手順書 時期①・時期②の「文献を選ぶ基準」に示す"],
 ["予防", "被疑薬投与前から投与中の症状出現前の介入。論文の Method を読んで判定する"],
 ["治療", "被疑薬投与後に CIPN 症状を認めた後での介入。論文の Method を読んで判定する"],
 ["AI の一次スクリーニング", "検索式で得た文献に、AI が付ける下書き。タイトルに、検索式の介入語、または CIPN の語がある文献を判定し、それ以外の文献と、タイトルから適格基準外であることが明確な文献を「除外」、タイトルに介入語があり、タイトルと抄録が規則 (A OR (B AND C)) AND D に当たる文献を「採用候補」とする。「採用候補」に当たる文献を含め、タイトルスクリーニングで残った文献のうち、PubMed の出版の種類が Editorial、Comment、News の文献は、「除外」とする。それ以外の文献は、AI が抄録を読み、「採用候補」または「除外」とする。AI の結果の記録が 0件の文献(抄録の記録が 0件の文献など)を「判定なし」とする。判定は、担当の委員が記録する"],
 ["SR-1", "Minds のデータベース検索結果(検索式、検索日、件数)の記録様式。ポータルの「検索の記録」"],
 ["SR-2", "Minds の文献検索フローチャート(PRISMA 声明のフローダイアグラムの改変)。ポータルの「文献選択の流れ図」"],
 ["SR-3", "Minds の二次スクリーニング後の一覧表。ポータルの別添の「二次の対象」「採用」の一覧が材料"],
 ["SR-5(旧称 様式4-5)", "Minds の個別研究評価シート(介入研究)。バイアスリスク 10項目、非直接性 5項目を 0 / -1 / -2 で評価する。盲検化の 2項目は、0 と -1 の 2段階で評価する"],
 ["SR-8", "Minds のエビデンス総体評価シート。アウトカムごとに、バイアスリスク・非一貫性・不精確性・非直接性・その他を 0 / -1 / -2、上昇要因を 0 / +1 / +2 で評価する"],
 ["エビデンスの確実性", "A(強)、B(中)、C(弱)、D(非常に弱い)の 4段階"],
 ["SoF表", "Summary of Findings。アウトカムごとの効果の大きさと確実性を 1つの表にまとめたもの"],
 ["統合値", "SR-8 の効果指標の統合値。ポータルが、SR-5 の分母・分子から、リスク比と 95%信頼区間を自動で計算する(逆分散法、ランダム効果モデル)。担当の委員が、確かめて、直す"],
 ["害のアウトカム", "CIPN の悪化。アウトカムは「CIPN」の 1つである"],
 ["協議の依頼", "担当の 2名の判定・内容が違うとき(スクリーニング、研究特性、SR-5、SR-8)に、ポータルが、その 2名のホームの「お知らせ」(赤い枠)に出す知らせ。統括委員長が、同じ内容を、メールで知らせる"],
 ["PDF の用意", "統括委員長が、AI のタイトルスクリーニングの後に残る文献と、「論文」に登録した文献の PDF を入手して、ポータルに付けること"],
 ["提出", "担当の委員が、「EtD・推奨」または総論の行で、「提出」を押すこと。状態が「提出済み」になる。提出の後も、修正を保存できる"],
 ["投票可能", "担当の委員が EtD を提出した CQ の状態。全ての CQ(10項目)が投票可能になると、統括委員会が投票を開始する"],
 ["推奨の強さ", "1 強く推奨、2 弱く推奨、3 推奨なし、4 行わないことを弱く推奨、5 行わないことを強く推奨"],
 ["推奨の投票", "ポータルの電子投票。全ての CQ を 1回で投票する。CQ ごとに、参加した委員(1〜5 のどれかに投票した委員。棄権は、参加の人数の外)が投票者の 75% 以上で、最多の推奨の強さが、棄権を除いた票の 80% 以上のとき、その強さに決まる。最大 3回。3回目も不成立の CQ は「推奨なし」とする"],
 ["投票者", "統括委員会が COI を確認した、統括委員会と診療ガイドライン作成グループの委員。CQ ごとに、投票除外の委員を除く"],
 ["投票除外", "直接評価した論文の筆頭著者など COI のある委員と、その CQ の SR を担当した委員を、その CQ の投票者から除くこと"],
 ["化学療法の分類", "白金製剤、タキサン系、ビンカアルカロイド、ボルテゾミブ等、混在、不明の 6区分"],
 ["2名独立", "2名が、相手の判定を見る前に、それぞれ判定し、後で照合すること"]], { size: 16 }));

(async () => {
  const save = async (name, d) => { fs.writeFileSync(__dirname + "/out/" + name, await Packer.toBuffer(d)); console.log(name); };
  await save("6_用語の定義.docx", doc([W], "6 用語の定義"));
})();
