import { readFileSync } from "node:fs";

const MAT = "D:/risk-sentinel/.sheet-materials/20261230_115522/t4_source_table.json";
const data = JSON.parse(readFileSync(MAT, "utf-8"));
const [factorId, factorName, covered, primary, extra, queryKind, example, api, note] = data.headers;

const headerRow = data.headers.map((h) => ({ v: h, style: "th" }));
const bodyRows = data.rows.map((r, i) => {
  const rowNo = 2 + i;
  return r.map((cell, c) => {
    if (c === 0) return { v: cell, style: "id" };
    if (c === 2) return { v: cell, style: "status" };
    return { v: cell, style: "td" };
  });
});
const lastDataRow = 1 + data.rows.length; // 36
const totalRow = lastDataRow + 1; // 37

const summaryRow = [
  { v: "合计", style: "sum" },
  { f: `=COUNTA(A2:A${lastDataRow})&" 个因子"`, style: "sum" },
  { f: `=COUNTIF(C2:C${lastDataRow},"是")&" 是 / "&COUNTIF(C2:C${lastDataRow},"部分")&" 部分 / "&COUNTIF(C2:C${lastDataRow},"否")&" 否"`, style: "sum" },
  { v: `示例主体：朗基地产集团有限公司（数据截至 2026-12-30）`, style: "sumNote" },
  { v: null },
  { v: null },
  { v: null },
  { v: null },
  { v: null },
];

export default {
  sheets: [
    {
      name: "T4数据源信息",
      rows: [headerRow, ...bodyRows, summaryRow],
      styles: {
        th: { bold: true, fill: "#4472C4", color: "#FFFFFF", align: "center", valign: "center", wrap: true, border: "thin" },
        td: { valign: "center", wrap: true, border: "thin", align: "left" },
        id: { valign: "center", align: "center", border: "thin", bold: true },
        status: { valign: "center", align: "center", border: "thin" },
        sum: { bold: true, fill: "#D9E2F3", color: "#1F3864", align: "center", valign: "center", border: "thin" },
        sumNote: { fill: "#D9E2F3", color: "#1F3864", align: "left", valign: "center", border: "thin" },
      },
      columns: { A: 8, B: 20, C: 12, D: 18, E: 24, F: 22, G: 62, H: 36, I: 34 },
      freeze: { rows: 1, cols: 1 },
      filter: `A1:I${lastDataRow}`,
      validations: [{ range: `C2:C${lastDataRow}`, list: ["是", "部分", "否"] }],
      conditionalFormats: [
        { range: `C2:C${lastDataRow}`, op: "==", value: "是", style: { fill: "#C6EFCE", color: "#006100", bold: true } },
        { range: `C2:C${lastDataRow}`, op: "==", value: "部分", style: { fill: "#FFEB9C", color: "#9C6500", bold: true } },
        { range: `C2:C${lastDataRow}`, op: "==", value: "否", style: { fill: "#FFC7CE", color: "#9C0006", bold: true } },
      ],
    },
  ],
};
