import assert from 'node:assert/strict';
import { test } from 'node:test';
import { publicationPolicy, publishReviews } from './publish.mjs';

const url = 'https://github.com/example-org/example-repo/pull/5';
const other = 'https://github.com/example-org/example-repo/pull/6';
const outside = 'https://github.com/example-org/unlisted/pull/5';
const head = 'a'.repeat(40), base = 'b'.repeat(40);
const account = 'reviewer';
const channel = { workspace: 'T123', channel: 'C123' };
const policy = publicationPolicy({ account, routes: { 'example-org/example-repo': channel } });
const approve = { url, head, base, event: 'APPROVE' };
const changes = { ...approve, event: 'REQUEST_CHANGES', body: 'file.js:10 — missing input check.' };
const root = { ts: '1.1', text: url, user: 'U123' };
const envelope = (fields = {}, context = []) => ({ type: 'slack.message', identity: { team_id: 'T123', user_id: 'U456' },
  slack: { team_id: 'T123', channel_id: 'C123', sender_id: 'U123', text: `<${url}|PR>`, ...fields }, context });
const storedReview = (state, id, commit_id = head) => ({ id, state, user: { login: account }, commit_id });

function github({ author = 'contributor', revision = head, baseRevision = base, state = 'open',
  authenticated = account, reviews = [], ambiguous = false, reject = false } = {}) {
  const writes = [];
  const api = async (path, { body, paginate } = {}) => {
    if (path === 'user') return { login: authenticated };
    if (path.endsWith('/reviews')) {
      if (!body) {
        assert.equal(paginate, true);
        return [...reviews];
      }
      writes.push(body);
      const result = storedReview(body.event === 'APPROVE' ? 'APPROVED' : 'CHANGES_REQUESTED', 100 + writes.length);
      if (!reject) reviews.push(result);
      if (reject || ambiguous) throw new Error('lost POST response');
      return result;
    }
    return { state, user: { login: author }, head: { sha: revision },
      base: { sha: baseRevision, repo: { full_name: 'example-org/example-repo' } } };
  };
  return { api, writes };
}

const run = async (proposal, source, api, current = () => true) => publishReviews([proposal], source, policy, api, current);

test('publishes an approval without a body and reports only the confirmed review', async () => {
  const { api, writes } = github();
  assert.deepEqual(await run({ ...approve, body: 'not part of an approval' }, envelope(), api),
    [`APPROVED: ${url}#pullrequestreview-101`]);
  assert.deepEqual(writes, [{ event: 'APPROVE', commit_id: head }]);
});

test('publishes change requests and supersedes its own earlier verdict on the same head', async () => {
  const { api, writes } = github({ reviews: [storedReview('APPROVED', 20)] });
  const source = envelope({ is_reply: true, thread_ts: '1.1', text: 'Please recheck the fix' }, [root]);
  assert.deepEqual(await run(changes, source, api), [`CHANGES_REQUESTED: ${url}#pullrequestreview-101`]);
  assert.deepEqual(writes, [{ event: 'REQUEST_CHANGES', commit_id: head, body: changes.body }]);
});

test('out-of-scope, quoted, alternate, bot, and ambiguous targets do not reach GitHub', async () => {
  const cases = [
    [approve, envelope({ team_id: 'T999' })],
    [approve, envelope({ channel_id: 'C999' })],
    [approve, envelope({ sender_id: 'B123' })],
    [approve, envelope({ sender_id: 'U456' })],
    [approve, envelope({ direct: true })],
    [{ ...approve, url: outside }, envelope({ text: outside })],
    [{ ...approve, url: other }, envelope()],
    [approve, envelope({ text: `> ${url}` })],
    [approve, envelope({ text: `\`${url}\`` })],
    [approve, envelope({ is_reply: true, thread_ts: '1.1', text: 'recheck' }, [{ ...root, text: `${url} ${other}` }])],
    [approve, envelope({ is_reply: true, thread_ts: '1.1', text: 'recheck' }, [{ ...root, automated: true }])],
    [changes, envelope({ is_reply: true, thread_ts: '1.1', text: url }, [{ ...root, text: other }])],
    [{ ...changes, body: '' }, envelope()],
  ];
  for (const [proposal, source] of cases) {
    const calls = [];
    await run(proposal, source, path => calls.push(path));
    assert.deepEqual(calls, [], source.slack.text);
  }
});

test('organization routes apply only within that owner, and exact routes override fields or deny publication', async () => {
  const check = async (routes, proposal, source, api) => {
    const calls = [];
    await publishReviews([proposal], source, publicationPolicy({ account, routes }),
      api ?? (async path => { calls.push(path); }), () => true);
    assert.deepEqual(calls, []);
  };
  const routes = { 'Example-Org/*': channel };
  const orgDefault = github();
  await check(routes, approve, envelope(), orgDefault.api);
  assert.equal(orgDefault.writes.length, 1);

  const overridden = { ...routes, 'example-org/example-repo': { channel: 'C456' } };
  await check(overridden, approve, envelope());
  const ownRoute = github();
  await check(overridden, approve, envelope({ channel_id: 'C456' }), ownRoute.api);
  assert.equal(ownRoute.writes.length, 1);

  await check({ ...routes, 'EXAMPLE-ORG/EXAMPLE-REPO': null }, approve, envelope());
  const foreign = 'https://github.com/another-org/example-repo/pull/5';
  await check(routes, { ...approve, url: foreign }, envelope({ text: foreign }));
  await check({ 'example-org/example-repo': { channel: 'C123' } }, approve, envelope());
});

test('invalid wildcard, duplicate canonical keys and mistyped routes fail closed', () => {
  for (const routes of [
    { '*/*': channel },
    { 'example-org/example-*': channel },
    { 'example-org/*': channel, 'Example-Org/*': null },
    { 'example-org/*': { workspace: ['T123'], channel: 'C123' } },
    { 'example-org/*': { ...channel, typo: true } },
  ]) {
    assert.throws(() => publicationPolicy({ account, routes }), /Invalid local publication route/);
  }
});

test('wrong account, self-authorship, closed PR, stale base/head and cancelled publication cannot write', async () => {
  for (const options of [{ authenticated: 'wrong' }, { author: account }, { state: 'closed' },
    { revision: 'c'.repeat(40) }, { baseRevision: 'd'.repeat(40) }]) {
    const { api, writes } = github(options);
    await run(approve, envelope(), api);
    assert.deepEqual(writes, [], JSON.stringify(options));
  }
  const { api, writes } = github();
  let current = true;
  await run(approve, envelope(), async (...args) => {
    const result = await api(...args);
    if (args[0].endsWith('/pulls/5')) current = false;
    return result;
  }, () => current);
  assert.deepEqual(writes, []);
});

test('concurrent requests serialize, and an ambiguous successful POST is reconciled without a duplicate', async () => {
  const { api, writes } = github({ ambiguous: true });
  const [first, second] = await Promise.all([run(approve, envelope(), api), run(approve, envelope(), api)]);
  assert.deepEqual(first, [`APPROVED: ${url}#pullrequestreview-101`]);
  assert.deepEqual(second, [`이미 게시됨: ${url}#pullrequestreview-101`]);
  assert.equal(writes.length, 1);
});

test('does not claim approval or retry when GitHub cannot confirm the write', async () => {
  const { api, writes } = github({ reject: true });
  const [status] = await run(approve, envelope(), api);
  assert.match(status, /게시 확인 실패/);
  assert.equal(writes.length, 1);
});
