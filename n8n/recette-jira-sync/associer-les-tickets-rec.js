const lines = $('Une ligne par clé').all();
const entries = [];
const failures = [];
const NOT_FOUND = /404|does not exist|could not be found|not found|n'existe pas/i;
$input.all().forEach((item, i) => {
  const paired = item.pairedItem;
  const idx = paired && typeof paired.item === 'number' ? paired.item : i;
  const key = lines[idx] ? lines[idx].json.key : null;
  if (!key) return;
  const j = item.json || {};
  if (j.error || !j.key) {
    const message = String((j.error && j.error.message) || j.error || '');
    if (!NOT_FOUND.test(message)) failures.push(key);
    entries.push({ key, found: false, labels: [], links: [] });
    return;
  }
  const f = j.fields || {};
  const labels = f.labels || [];
  // Jira resolves the former key of a ticket moved to REC (MAIR-1411 -> REC-50): it is its own REC ticket.
  if (/^REC-\d+$/.test(j.key)) {
    entries.push({ key, found: true, labels, links: [], moved: { key: j.key, status: f.status ? f.status.name : '', labels } });
    return;
  }
  const links = (f.issuelinks || []).map(l => (l.inwardIssue || l.outwardIssue || {}).key).filter(k => /^REC-\d+$/.test(k || ''));
  entries.push({ key, found: true, labels, links: [...new Set(links)] });
});
// Jira down is not "no ticket": fail the run, the caller (Deploiment) refuses the promotion.
if (failures.length) throw new Error('Jira en erreur pour ' + failures.length + ' clé(s) : ' + failures.slice(0, 5).join(', '));
return [{ json: { entries, recKeys: [...new Set(entries.flatMap(e => e.links))] } }];
