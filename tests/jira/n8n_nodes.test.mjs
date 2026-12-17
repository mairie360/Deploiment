// Rules of the n8n workflow « Recette Jira : synchro des promotions Deploiment » (MAIR-1458,
// MAIR-1459): the code of its two decision nodes, kept in n8n/recette-jira-sync/, run here with
// a stand-in for n8n's `$` and `$input`.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const load = (file) => readFileSync(new URL(`../../n8n/recette-jira-sync/${file}`, import.meta.url), 'utf8');
const ASSOC = load('associer-les-tickets-rec.js');
const PLAN = load('planifier-les-deplacements.js');

function run(code, input, nodes) {
  const $ = (name) => {
    const items = (nodes[name] || []).map((json) => ({ json }));
    return { all: () => items, first: () => items[0] };
  };
  const $input = { all: () => input.map((json, i) => ({ json, pairedItem: { item: i } })), first: () => ({ json: input[0] }) };
  return new Function('$', '$input', code)($, $input).map((item) => item.json);
}

const issue = (key, status, links = [], labels = []) => ({
  key, fields: { status: { name: status }, labels, issuelinks: links.map((k) => ({ outwardIssue: { key: k } })) },
});

function associate(keys, answers) {
  return run(ASSOC, answers, { 'Une ligne par clé': keys.map((key) => ({ key })) })[0];
}

function plan(env, entries, recs, { mode = 'sync', dryRun = false } = {}) {
  const promotion = { env, mode, dryRun, target: env === 'prod' ? 'En prod' : 'Staging', keys: entries.entries.map((e) => e.key), after: 'abc1234', runUrl: '' };
  return run(PLAN, recs, { 'Normaliser la promotion': [promotion], 'Associer les tickets REC': [entries] });
}

test('a ticket moved to REC is found through its former key', () => {
  const entries = associate(['MAIR-1411'], [issue('REC-50', 'A tester')]);
  assert.deepEqual(entries.entries, [{ key: 'MAIR-1411', found: true, labels: [], links: [],
    moved: { key: 'REC-50', status: 'A tester', labels: [] } }]);
  assert.deepEqual(entries.recKeys, []);
  const [out] = plan('staging', entries, []);
  assert.equal(out.noop, false);
  assert.equal(out.rec, 'REC-50');
  assert.equal(out.target, 'Staging');
  assert.match(out.comment, /MAIR-1411 déployé/);
});

test('a linked ticket moves like before', () => {
  const entries = associate(['MAIR-1235'], [issue('MAIR-1235', 'Terminé', ['REC-46', 'MAIR-9'])]);
  assert.deepEqual(entries.recKeys, ['REC-46']);
  const [out] = plan('staging', entries, [issue('REC-46', 'A tester')]);
  assert.equal(out.rec, 'REC-46');
});

test('prod only closes the tickets the acceptance validated', () => {
  const entries = associate(['MAIR-1', 'MAIR-2', 'MAIR-3'], [
    issue('MAIR-1', 'Terminé', ['REC-1']), issue('REC-2', 'Staging'), issue('MAIR-3', 'Terminé', ['REC-3'])]);
  const out = plan('prod', entries, [issue('REC-1', 'Prêt'), issue('REC-3', 'A tester')]);
  assert.deepEqual(out.map((o) => [o.rec, o.target]), [['REC-1', 'En prod']]);
  assert.deepEqual(out[0].summary.unvalidated, [
    { rec: 'REC-2', status: 'Staging', dev: ['MAIR-2'] }, { rec: 'REC-3', status: 'A tester', dev: ['MAIR-3'] }]);
});

test('staging never moves a ticket backwards nor an obsolete one', () => {
  const entries = associate(['MAIR-1', 'MAIR-2'], [issue('MAIR-1', 'Terminé', ['REC-1']), issue('MAIR-2', 'Terminé', ['REC-2'])]);
  const [out] = plan('staging', entries, [issue('REC-1', 'Prêt'), issue('REC-2', 'A tester', [], ['obsolete'])]);
  assert.equal(out.noop, true);
  assert.deepEqual(out.summary.ignored, [{ rec: 'REC-1', reason: 'déjà Prêt' }, { rec: 'REC-2', reason: 'obsolete' }]);
});

test('status mode and dry run move nothing and list every key', () => {
  const entries = associate(['MAIR-1', 'MAIR-4'], [issue('MAIR-1', 'Terminé', ['REC-1']), { error: 'Issue does not exist (404)' }]);
  for (const options of [{ mode: 'status' }, { dryRun: true }]) {
    const [out] = plan('prod', entries, [issue('REC-1', 'Prêt')], options);
    assert.equal(out.noop, true);
    assert.deepEqual(out.summary.plan.map((p) => p.rec), ['REC-1']);
    assert.deepEqual(out.summary.tickets, [
      { key: 'MAIR-1', found: true, labels: [], rec: [{ key: 'REC-1', status: 'Prêt', labels: [] }] },
      { key: 'MAIR-4', found: false, labels: [], rec: [] }]);
    assert.deepEqual(out.summary.unmatched, ['MAIR-4']);
  }
});

test('a Jira error other than not found fails the run', () => {
  assert.throws(() => associate(['MAIR-1'], [{ error: 'Service unavailable (503)' }]), /Jira en erreur pour 1 clé/);
});
