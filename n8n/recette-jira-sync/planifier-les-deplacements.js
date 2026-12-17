const p = $('Normaliser la promotion').first().json;
const a = $('Associer les tickets REC').first().json;
const num = k => Number(String(k).split('-')[1]);
const byNum = (x, y) => num(x) - num(y);
const recInfo = {};
for (const item of $input.all()) {
  const j = item.json || {};
  if (j.key && j.fields && /^REC-\d+$/.test(j.key)) {
    recInfo[j.key] = { status: j.fields.status ? j.fields.status.name : '', labels: j.fields.labels || [] };
  }
}
for (const e of a.entries) if (e.moved) recInfo[e.moved.key] = { status: e.moved.status, labels: e.moved.labels };
// Every MAIR key with its REC tickets: a ticket moved to REC is its own REC ticket (MAIR-1458).
const tickets = a.entries.map(e => ({
  key: e.key, found: e.found, labels: e.labels,
  rec: (e.moved ? [e.moved.key] : e.links).map(k => ({ key: k, status: (recInfo[k] || {}).status || '', labels: (recInfo[k] || {}).labels || [] })),
}));
const recDev = {};
for (const t of tickets) for (const r of t.rec) (recDev[r.key] = recDev[r.key] || []).push(t.key);
const STAGING_ORDER = ['A tester', 'Staging', 'Prêt', 'En prod'];
const plan = [];
const ignored = [];
const unvalidated = [];
for (const rec of Object.keys(recDev).sort(byNum)) {
  const info = recInfo[rec] || { status: '', labels: [] };
  const dev = [...new Set(recDev[rec])].sort(byNum);
  const s = info.status;
  if (info.labels.includes('obsolete')) { ignored.push({ rec, reason: 'obsolete' }); continue; }
  if (p.target === 'En prod') {
    // A prod promotion only closes what the acceptance validated (MAIR-1458).
    if (s === 'Prêt') plan.push({ rec, from: s, to: 'En prod', dev });
    else if (s === 'En prod') ignored.push({ rec, reason: 'déjà En prod' });
    else if (s === 'A tester' || s === 'Staging') unvalidated.push({ rec, status: s, dev });
    else ignored.push({ rec, reason: 'statut inconnu : ' + s });
  } else {
    const from = STAGING_ORDER.indexOf(s);
    if (from < 0) ignored.push({ rec, reason: 'statut inconnu : ' + s });
    else if (from >= STAGING_ORDER.indexOf('Staging')) ignored.push({ rec, reason: 'déjà ' + s });
    else plan.push({ rec, from: s, to: 'Staging', dev });
  }
}
const summary = { mode: p.mode, env: p.env, target: p.target, dryRun: p.dryRun, keys: p.keys.length,
  unmatched: tickets.filter(t => !t.rec.length).map(t => t.key), plan, ignored, unvalidated, tickets };
if (!plan.length || p.dryRun || p.mode === 'status') return [{ json: { noop: true, summary } }];
const origin = p.runUrl ? ' (' + p.runUrl + ')' : '';
return plan.map(m => ({ json: { noop: false, rec: m.rec, target: m.to,
  comment: 'Passé en « ' + m.to + ' » : ' + m.dev.join(', ') + ' déployé' + (m.dev.length > 1 ? 's' : '') +
    ' par la promotion de Deploiment ' + p.after + origin + '.', summary } }));
