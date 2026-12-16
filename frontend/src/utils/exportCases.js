// 用例导出纯函数（Excel / Markdown 复用，便于单元测试）
// 抽离自 TaskDetail.vue 的导出逻辑，保持行为完全一致。

// 将 <br>、<br/>、<br /> 等标签替换为换行符
export function formatTextForList(text) {
  if (!text) return "";
  return text.replace(/<br\s*\/?>/gi, "\n");
}

// 生成 Excel 二维数组（含表头）。headerLabels 由调用方按当前语言传入。
// 2026-12-16 提示词改造：追加第 7 列「设计方法」（designMethod）。
export function buildExcelRows(testCases, headerLabels) {
  const rows = [headerLabels];
  (testCases || []).forEach((tc, index) => {
    rows.push([
      tc.caseId || `TC${String(index + 1).padStart(3, "0")}`,
      tc.scenario || "",
      formatTextForList(tc.precondition || ""),
      formatTextForList(tc.steps || ""),
      formatTextForList(tc.expected || ""),
      tc.priority || "P2",
      tc.designMethod || "",
    ]);
  });
  return rows;
}

// 生成 Markdown 表格字符串
export function buildMarkdownTable(testCases, title) {
  const cleanBr = (text) =>
    text ? String(text).replace(/<br\s*\/?>/gi, "\n") : "";
  const lines = [];
  lines.push(`# ${title || ""}`);
  lines.push("");
  lines.push(
    "| 编号 | 标题 | 前置条件 | 执行步骤 | 预期结果 | 优先级 | 设计方法 |",
  );
  lines.push("| --- | --- | --- | --- | --- | --- | --- |");
  (testCases || []).forEach((tc, index) => {
    const cid = tc.caseId || `TC${String(index + 1).padStart(3, "0")}`;
    const scenario = (tc.scenario || "")
      .replace(/\n/g, " ")
      .replace(/\|/g, "\\|");
    const pre = cleanBr(tc.precondition)
      .replace(/\n/g, "<br>")
      .replace(/\|/g, "\\|");
    const steps = cleanBr(tc.steps)
      .replace(/\n/g, "<br>")
      .replace(/\|/g, "\\|");
    const expected = cleanBr(tc.expected)
      .replace(/\n/g, "<br>")
      .replace(/\|/g, "\\|");
    const pri = tc.priority || "P2";
    const dm = (tc.designMethod || "").replace(/\|/g, "\\|");
    lines.push(
      `| ${cid} | ${scenario} | ${pre} | ${steps} | ${expected} | ${pri} | ${dm} |`,
    );
  });
  lines.push("");
  return lines.join("\n");
}
