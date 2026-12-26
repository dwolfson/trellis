/** Publish is kept in view at the top of Contents: a bar that copies the state of the commit panel at the foot of the
 *  section and presses the panel's own buttons. */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { baseView, setUp, flat, wait, calls } from './scope-test-kit.mjs';

const ARCHIVED = {
  node: 'schema', name: 'sales', archived_guid: 'ad2724e6-0', archived_at: '2026-10-09T01:28:08', date: '2026-10-09',
  words: 'archived · 2026-10-09', text: 'sales: archived in Egeria · re-including creates a new element',
};
const PREVIEW = (over = {}) => ({
  manifest: { lines: [{ id: 're_publishes', mechanism: 1, text: 'RE publishes the server and database assets.' }] },
  can_commit: true, button: 'Publish · 1 schema', blockers: [], leave_out: [], refused: [], collisions: [], needs_confirmation: [], ...over,
});
const declared = () => baseView({ declared: { declared: true, by: 'me', at: '2026-10-04T08:00:00', kind: 'declare', baseline_survey_at: '' } });
const q = (ctx, s) => ctx.document.querySelector(s);
const line = (ctx) => flat(q(ctx, '[data-publish-bar-line]'));
const top = (ctx) => q(ctx, '[data-publish-bar-btn]');
const commits = (ctx) => calls(ctx.server, 'POST', '/commit').filter((c) => c.url.endsWith('/commit'));
async function until(what, ok) {
  for (let i = 0; i < 100; i += 1) { if (ok()) return; await wait(20); }
  assert.fail(`never happened: ${what}`);
}
async function open(preview, opts = {}, view = declared()) {
  const ctx = await setUp(view, { ...opts, beforeOpen: ({ server }) => { server.preview = preview; } });
  const fold = q(ctx, '[data-scope-collapse]');
  if (fold.getAttribute('aria-expanded') === 'false') fold.click();
  await until('the panel is drawn', () => q(ctx, '[data-scope-commit-panel]'));
  await wait(20);
  return ctx;
}

test('the bar is the first thing in the section, above the list, and stays in view', async () => {
  const ctx = await open(PREVIEW());
  const bar = q(ctx, '[data-publish-bar]');
  assert.ok(bar.classList.contains('sticky') && bar.style.top === '-18px');
  const FOLLOWING = 4;
  assert.ok(bar.compareDocumentPosition(q(ctx, '[data-scope-tree]')) & FOLLOWING);
  assert.equal(bar, bar.parentElement.firstElementChild);
});

test('ready: the same words on the button as below, and one press sends one commit', async () => {
  const ctx = await open(PREVIEW());
  assert.equal(line(ctx), 'Ready to publish');
  assert.equal(flat(top(ctx)), 'Publish · 1 schema');
  assert.equal(top(ctx).disabled, false);
  let release; ctx.server.holdCommit = new Promise((r) => { release = r; });
  top(ctx).click();
  await until('the bar says it is sending', () => flat(top(ctx)) === 'sending…');
  assert.equal(top(ctx).disabled, true);
  top(ctx).click();
  release();
  await until('the bar says it was sent', () => line(ctx) === 'sent · waiting for Egeria');
  assert.equal(commits(ctx).length, 1);
  assert.ok(!(commits(ctx)[0].body.confirm_reinclude || []).length, 'Publish never confirms a re-include');
});

test('while Egeria is read the bar says so and Publish is off', async () => {
  const { commitCheckingHtml, publishBarState } = await import('/static/next/stages/curate-scope.js');
  const ctx = await open(PREVIEW());
  q(ctx, '[data-scope-commit]').innerHTML = commitCheckingHtml();
  await wait(20);
  assert.match(line(ctx), /^Checking in Egeria what Publish would do/);
  assert.equal(top(ctx).disabled, true);
  assert.equal(publishBarState(q(ctx, '[data-publish-bar]').parentElement).jump, false);
});

test('when Publish is off the bar gives the reason', async () => {
  const ctx = await open(PREVIEW({ can_commit: false, button: 'Publish · 0 schemas', blockers: ['nothing to commit: choose at least one schema to publish'] }));
  assert.match(line(ctx), /nothing chosen: include at least one schema/);
  assert.equal(top(ctx).disabled, true);
});

test('signed out: Publish and Re-include are both off in the bar', async () => {
  const ctx = await open(PREVIEW({ needs_confirmation: [ARCHIVED] }), { signedIn: false });
  assert.equal(top(ctx).disabled, true);
  assert.equal(q(ctx, '[data-publish-bar-reinclude-btn]').disabled, true);
});

test('an archived schema is named in the bar, and Re-include there confirms exactly that one', async () => {
  const other = { ...ARCHIVED, name: 'archive', archived_guid: 'bbbb-1', text: 'archive: archived in Egeria' };
  const ctx = await open(PREVIEW({ needs_confirmation: [ARCHIVED, other] }));
  const row = q(ctx, '[data-publish-bar-archived="archive"]');
  assert.equal(flat(row), 'archive is archived in Egeria, so Publish leaves it out. Re-include archive');
  assert.equal(row.querySelector('button').getAttribute('title'), other.text);
  row.querySelector('button').click();
  await until('one commit is sent', () => commits(ctx).length === 1);
  assert.deepEqual(commits(ctx)[0].body.confirm_reinclude, [{ node: 'schema', name: 'archive', archived_guid: 'bbbb-1' }]);
});

test('collapsed: the bar offers the check, reads nothing by itself, and opens the section', async () => {
  const ctx = await open(PREVIEW());
  const fold = q(ctx, '[data-scope-collapse]');
  q(ctx, '[data-scope-commit]').innerHTML = '';
  fold.click();
  await wait(20);
  assert.equal(flat(top(ctx)), 'Check what Publish would do');
  assert.equal(top(ctx).disabled, false);
  assert.equal(commits(ctx).length, 0);
  top(ctx).click();
  await until('the panel is drawn again', () => q(ctx, '[data-scope-commit-panel]') && line(ctx) === 'Ready to publish');
  assert.equal(q(ctx, '[data-scope-body]').hidden, false);
  assert.equal(commits(ctx).length, 0, 'opening is not publishing');
});

test('a preview that could not be read leaves Publish off and says so', async () => {
  const ctx = await open(PREVIEW());
  q(ctx, '[data-scope-commit]').innerHTML = '<div data-scope-commit-error>could not be read</div>';
  await wait(20);
  assert.equal(line(ctx), 'Egeria could not be checked, so Publish is off');
  assert.equal(top(ctx).disabled, true);
});
