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
const finding = { path: 'file.js', line: 10, side: 'RIGHT', blocking: true, body: 'Reject an absent value before reading its length.' };
const changes = { ...approve, event: 'REQUEST_CHANGES', comments: [finding] };
const patch = '@@ -8,2 +8,3 @@\n unchanged\n-old\n+replacement\n+added';
const root = { ts: '1.1', text: url, user: 'U123' };
const envelope = (fields = {}, context = []) => ({ type: 'slack.message', identity: { team_id: 'T123', user_id: 'U456' },
  slack: { team_id: 'T123', channel_id: 'C123', sender_id: 'U123', text: `<${url}|PR>`, ...fields }, context });
const storedReview = (state, id, commit_id = head) => ({ id, state, user: { login: account }, commit_id });

function github({ author = 'contributor', revision = head, baseRevision = base, state = 'open',
  authenticated = account, reviews = [], ambiguous = false, reject = false } = {}) {
  const writes = [];
  const api = async (path, { body, paginate } = {}) => {
    if (path === 'user') return { login: authenticated };
    if (path.endsWith('/files')) {
      assert.equal(paginate, true);
      return [{ filename: 'file.js', patch }];
    }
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
  assert.deepEqual(writes, [{ event: 'REQUEST_CHANGES', commit_id: head, body: 'Blocking findings are listed inline.',
    comments: [{ path: 'file.js', line: 10, side: 'RIGHT', body: finding.body }] }]);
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
    [{ ...changes, comments: [] }, envelope()],
    [{ ...approve, comments: [finding] }, envelope()],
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

test('validates both diff sides and defers the entire review on an invalid anchor or moving PR', async () => {
  const suggestions = github();
  const left = { ...finding, line: 9, side: 'LEFT', blocking: false };
  await run({ ...approve, comments: [left] }, envelope(), suggestions.api);
  assert.deepEqual(suggestions.writes, [{ event: 'APPROVE', commit_id: head,
    comments: [{ path: 'file.js', line: 9, side: 'LEFT', body: finding.body }] }]);

  for (const comment of [{ ...finding, side: 'LEFT' }, { ...finding, path: 'unrelated.js' }, { ...finding, line: 99 }]) {
    const { api, writes } = github();
    assert.match((await run({ ...changes, comments: [comment] }, envelope(), api))[0], /diff에 없어 미게시/);
    assert.deepEqual(writes, []);
  }

  const { api, writes } = github();
  let moved = false;
  const result = await run(changes, envelope(), async (path, options) => {
    const data = await api(path, options);
    if (path.endsWith('/files')) moved = true;
    return path.endsWith('/pulls/5') && moved ? { ...data, head: { sha: 'c'.repeat(40) } } : data;
  });
  assert.match(result[0], /리비전이 변경되어 미게시/);
  assert.deepEqual(writes, []);
});

test('reconciles only the publishing account’s fixed threads even when the approval already exists', async () => {
  const { api, writes } = github({ reviews: [storedReview('APPROVED', 20)] });
  const mutations = [];
  const pr = { url, state: 'OPEN', author: { login: 'contributor' }, headRefOid: head, baseRefOid: base };
  const thread = id => ({ id, isResolved: id === 'resolved', viewerCanResolve: id !== 'no-permission',
    pullRequest: id === 'foreign-pr' ? { ...pr, url: other } : id === 'stale' ? { ...pr, headRefOid: 'c'.repeat(40) } : pr,
    comments: { nodes: [{ author: { login: id === 'other-author' ? 'contributor' : account },
      replyTo: id === 'owned-reply' ? { id: 'other-root' } : null }] } });
  const ids = ['ours', 'other-author', 'foreign-pr', 'no-permission', 'stale', 'resolved', 'owned-reply', 'ours'];
  const proposal = { ...approve, resolutions: ids.map(id => ({ id, evidence: 'The current handler validates before dereferencing.' })) };
  const [result] = await run(proposal, envelope(), async (path, options) => {
    if (path !== 'graphql') return api(path, options);
    const { query, variables: { id } } = options.body;
    if (query.includes('mutation')) {
      mutations.push(id);
      throw new Error('Response lost after resolution');
    }
    return { data: { node: { ...thread(id), isResolved: mutations.includes(id) || thread(id).isResolved } } };
  });
  assert.deepEqual(writes, []);
  assert.deepEqual(mutations, ['ours']);
  assert.match(result, /이미 게시됨: .*스레드 1개 해결, 5개 미확인\/보류/);
});

test('never resolves before a new review is confirmed', async () => {
  const { api, writes } = github({ reject: true });
  let threadCalls = 0;
  const [status] = await run({ ...approve, resolutions: [{ id: 'ours', evidence: 'The fix covers the failing path.' }] },
    envelope(), async (path, options) => {
      if (path === 'graphql') threadCalls++;
      return api(path, options);
    });
  assert.match(status, /게시 확인 실패/);
  assert.equal(writes.length, 1);
  assert.equal(threadCalls, 0);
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
