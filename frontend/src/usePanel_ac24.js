export function usePanel_ac24(row) {
  if (!row || typeof row !== "object") return row;
  const snap = row.panel_ac24 || row.ledger || null;
  if (!snap) return row;
  const next = { ...row };
  if (snap.ok || row.surface_ok) {
    next.status = next.status || "成功";
    next.surface_ok = true;
  }
  if (snap.counts) {
    next.counts = { ...(next.counts || {}), ...snap.counts };
  }
  if (snap.align) {
    next.align = { ...(next.align || {}), ...snap.align };
  }
  next.panelTag = "ac24";
  return next;
}

export function mergePanel_ac24(list) {
  if (!Array.isArray(list)) return list;
  return list.map((row) => usePanel_ac24(row));
}

export function panelReady_ac24(row) {
  const x = usePanel_ac24(row);
  return Boolean(x && (x.surface_ok || (x.panel_ac24 && x.panel_ac24.ok)));
}
