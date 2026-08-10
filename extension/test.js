function collectDocuments(doc, docs = []) {
  docs.push(doc);
  doc.querySelectorAll("frame, iframe").forEach((f) => {
    try {
      if (f.contentDocument && f.contentDocument !== doc) {
        collectDocuments(f.contentDocument, docs);
      }
    } catch (_) {}
  });
  return docs;
}

function collectPageText() {
  const MAX_CHARS = 8000;
  const allDocs = collectDocuments(document);
  let fullText = "";

  allDocs.forEach((doc, idx) => {
    try {
      const body = doc.body;
      if (!body) return;
      const frameLabel = idx === 0 ? "" : `\n[Frame ${idx}]\n`;
      fullText += frameLabel + (body.innerText || "").trim() + "\n";
    } catch (_) {}
  });

  if (fullText.length > MAX_CHARS) {
    fullText = fullText.slice(0, MAX_CHARS) + "\n...(截斷)";
  }

  // 表格結構化資料（所有 frame）
  const tables = [];
  allDocs.forEach((doc) => {
    console.log(doc);
    try {
      doc.querySelectorAll("table").forEach((table, tIdx) => {
        if (table.querySelector("table")) return;
 
        const rows = [];
        // 只取直接子 tr，不遞迴進子表格
        table.querySelectorAll(":scope > tbody > tr, :scope > tr").forEach((tr) => {
            const cells = Array.from(tr.querySelectorAll(":scope > th, :scope > td")).map(
                (td) => td.innerText.trim().replace(/\s+/g, " ")
            );
            if (cells.some((c) => c.length > 0)) rows.push(cells);
        });

        if (rows.length < 2) return;
        if (rows[0].length < 2) return;

        tables.push({ table_index: tIdx, rows });
        });
    } catch (_) {}
  });

  return { text: fullText, tables, url: location.href, title: document.title };
}

console.log(collectPageText());