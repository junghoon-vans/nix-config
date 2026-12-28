import { readFile } from 'node:fs/promises';

const owner = /^[a-z0-9](?:[a-z0-9-]{0,38})$/i;
const repository = /^[a-z0-9_.-]{1,100}$/i;
const sha = /^[a-f0-9]{40}$/;
const verdicts = new Map([['APPROVE', 'APPROVED'], ['REQUEST_CHANGES', 'CHANGES_REQUESTED']]);
const pending = new Map();

function repoKey(value, allowWildcard = false) {
  if (typeof value !== 'string') return null;
  const [org, repo, extra] = value.split('/');
  if (extra !== undefined || !owner.test(org) || !repo) return null;
  return ((allowWildcard && repo === '*') || (repository.test(repo) && !['.', '..'].includes(repo)))
    ? value.toLowerCase() : null;
}

export function publicationPolicy(raw) {
  if (typeof raw?.account !== 'string' || !owner.test(raw.account) ||
      !raw.routes || typeof raw.routes !== 'object' || Array.isArray(raw.routes)) {
    throw new Error('Invalid local publication policy');
  }
  const routes = new Map();
  for (const [rawKey, route] of Object.entries(raw.routes)) {
    const key = repoKey(rawKey, true);
    if (!key || routes.has(key) || (route !== null &&
        (typeof route !== 'object' || Array.isArray(route) ||
          Object.keys(route).some(field => !['workspace', 'channel'].includes(field)) ||
          (route.workspace !== undefined && (typeof route.workspace !== 'string' || !/^T[A-Z0-9]+$/.test(route.workspace))) ||
          (route.channel !== undefined && (typeof route.channel !== 'string' || !/^[CG][A-Z0-9]+$/.test(route.channel)))))) {
      throw new Error('Invalid local publication route');
    }
    routes.set(key, route);
  }
  return { account: raw.account.toLowerCase(), routes };
}

function routeFor(routes, repo) {
  const override = routes.get(repo);
  if (override === null) return null;
  const fallback = routes.get(`${repo.split('/')[0]}/*`);
  const workspace = override?.workspace ?? fallback?.workspace;
  const channel = override?.channel ?? fallback?.channel;
  return workspace && channel ? { workspace, channel } : null;
}

function parsePR(url) {
  const match = typeof url === 'string' && /^https:\/\/github\.com\/([^/]+\/[^/]+)\/pull\/([1-9]\d{0,14})$/.exec(url);
  const repo = match && repoKey(match[1]);
  if (!repo) return null;
  return `https://github.com/${repo}/pull/${match[2]}`;
}

function links(text) {
  const visible = text.replace(/```[\s\S]*?(?:```|$)|`[^`\n]*`|^\s*(?:>|&gt;).*$/gm, ' ');
  return new Set([...visible.matchAll(/(?:^|[\s<(])(?:https:\/\/github\.com\/([^/\s<>]+\/[^/\s<>]+)\/pull\/([1-9]\d{0,14}))(?=$|[\s>|),?#]|\.(?:\s|$)|\/(?:files|changes)\b)/g)]
    .map(([, repo, number]) => parsePR(`https://github.com/${repo}/pull/${number}`)).filter(Boolean));
}

function requestTargets(envelope) {
  const event = envelope.slack;
  if (envelope.type !== 'slack.message' || !event?.team_id || event.team_id !== envelope.identity?.team_id ||
      event.direct || typeof event.sender_id !== 'string' || !/^[UW][A-Z0-9]+$/.test(event.sender_id) ||
      event.sender_id === envelope.identity?.user_id || typeof event.text !== 'string') return new Set();
  const direct = links(event.text);
  if (!event.is_reply) return direct;
  const root = envelope.context?.find(message => message.ts === event.thread_ts);
  const fromRoot = root && !root.automated && /^[UW][A-Z0-9]+$/.test(root.user) && typeof root.text === 'string'
    ? links(root.text) : new Set();
  if (direct.size) return new Set([...direct].filter(url => fromRoot.has(url)));
  return fromRoot.size === 1 ? fromRoot : new Set();
}

function inRoute(url, event, policy) {
  const route = routeFor(policy.routes, url.split('/').slice(3, 5).join('/'));
  return route && route.workspace === event.team_id && route.channel === event.channel_id;
}

function validEvidence(value) {
  return typeof value === 'string' && value.trim().length > 0 && value.length <= 6000;
}

function validComments(review) {
  const comments = review.comments === undefined ? [] : review.comments;
  if (!Array.isArray(comments) || comments.length > 30 || !comments.every(comment =>
    typeof comment?.path === 'string' && comment.path.length > 0 &&
    Number.isSafeInteger(comment.line) && comment.line > 0 && ['LEFT', 'RIGHT'].includes(comment.side) &&
    typeof comment.blocking === 'boolean' && validEvidence(comment.body))) return false;
  return comments.some(comment => comment.blocking) === (review.event === 'REQUEST_CHANGES');
}

function patchLines(patch) {
  const left = new Set(), right = new Set();
  let oldLine, newLine;
  for (const row of (patch ?? '').split('\n')) {
    const header = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(row);
    if (header) {
      oldLine = Number(header[1]);
      newLine = Number(header[2]);
    } else if (oldLine !== undefined) {
      if (row[0] === '-') left.add(oldLine++);
      if (row[0] === '+') right.add(newLine++);
      if (row[0] === ' ') { oldLine++; right.add(newLine++); }
    }
  }
  return { LEFT: left, RIGHT: right };
}

async function inlineComments(api, endpoint, comments) {
  if (!comments?.length) return [];
  const files = await api(`${endpoint}/files`, { paginate: true });
  const paths = new Map();
  const result = [];
  for (const { path, line, side, body } of comments) {
    if (!paths.has(path)) {
      const file = files.find(item => item.filename === path);
      paths.set(path, typeof file?.patch === 'string' ? patchLines(file.patch) : null);
    }
    if (!paths.get(path)?.[side].has(line)) return null;
    result.push({ path, line, side, body: body.trim() });
  }
  return result;
}

async function graphql(api, query, variables) {
  const result = await api('graphql', { body: { query, variables } });
  if (result.errors?.length || !result.data) throw new Error('GitHub GraphQL request failed');
  return result.data;
}

const threadQuery = `query($id: ID!) {
  node(id: $id) {
    ... on PullRequestReviewThread {
      id isResolved viewerCanResolve
      pullRequest { url state headRefOid baseRefOid author { login } }
      comments(first: 1) { nodes { author { login } replyTo { id } } }
    }
  }
}`;

const resolveQuery = `mutation($id: ID!) {
  resolveReviewThread(input: {threadId: $id}) { thread { id isResolved } }
}`;

async function reconcileThreads(api, account, url, review, current) {
  if (!review.resolutions?.length) return '';
  let resolved = 0, pendingCount = 0;
  for (const id of new Set(review.resolutions.map(resolution => resolution.id))) {
    const read = async () => (await graphql(api, threadQuery, { id })).node;
    try {
      if (!current()) { pendingCount++; continue; }
      const thread = await read();
      const pr = thread?.pullRequest;
      const root = thread?.comments?.nodes?.[0];
      if (thread?.id !== id || parsePR(pr?.url) !== url || root?.replyTo !== null || login(root.author) !== account) {
        pendingCount++;
        continue;
      }
      if (thread.isResolved === true) continue;
      if (thread.isResolved !== false || !thread.viewerCanResolve || pr.state !== 'OPEN' ||
          !login(pr.author) || login(pr.author) === account || pr.headRefOid !== review.head ||
          pr.baseRefOid !== review.base || !current()) {
        pendingCount++;
        continue;
      }
      try { await graphql(api, resolveQuery, { id }); } catch { /* Check the remote thread, not the response, on timeout. */ }
      const checked = await read();
      if (checked?.id === id && checked.isResolved === true) resolved++;
      else pendingCount++;
    } catch {
      pendingCount++;
    }
  }
  return ` · 스레드 ${resolved}개 해결, ${pendingCount}개 미확인/보류`;
}

function login(user) {
  return typeof user?.login === 'string' ? user.login.toLowerCase() : null;
}

function confirms(entry, account, review) {
  return Number.isSafeInteger(entry?.id) && entry.id > 0 && login(entry.user) === account &&
    entry.commit_id === review.head && entry.state === verdicts.get(review.event);
}

async function publish(api, policy, url, review, current) {
  const endpoint = 'repos/' + url.slice('https://github.com/'.length).replace('/pull/', '/pulls/');
  const reviews = `${endpoint}/reviews`;
  if (login(await api('user')) !== policy.account) return '인증 계정 불일치로 미게시';
  const prior = () => api(reviews, { paginate: true });
  const before = await prior();
  const pr = await api(endpoint);
  if (!login(pr.user) || login(pr.user) === policy.account || pr.state !== 'open' || pr.merged ||
      repoKey(pr.base?.repo?.full_name) !== url.split('/').slice(3, 5).join('/')) return '게시 대상에서 제외';
  if (pr.head?.sha !== review.head || pr.base?.sha !== review.base) return 'PR 리비전이 변경되어 미게시';
  const verdict = before.findLast(entry => login(entry.user) === policy.account &&
    ['APPROVED', 'CHANGES_REQUESTED', 'DISMISSED'].includes(entry.state));
  if (confirms(verdict, policy.account, review)) {
    const threads = await reconcileThreads(api, policy.account, url, review, current);
    return `이미 게시됨: ${url}#pullrequestreview-${verdict.id}${threads}`;
  }
  const comments = await inlineComments(api, endpoint, review.comments);
  if (!comments) return '인라인 코멘트가 검토한 diff에 없어 미게시';
  if (comments.length) {
    const latest = await api(endpoint);
    if (latest.state !== 'open' || latest.head?.sha !== review.head || latest.base?.sha !== review.base) {
      return 'PR 리비전이 변경되어 미게시';
    }
  }
  if (!current()) return '요청이 취소되어 미게시';
  const payload = { event: review.event, commit_id: review.head };
  if (comments.length) payload.comments = comments;
  if (review.event === 'REQUEST_CHANGES') payload.body = 'Blocking findings are listed inline.';
  let created;
  try { created = await api(reviews, { body: payload }); } catch { /* Read back an ambiguous POST; never repeat it here. */ }
  const oldIds = new Set(before.map(entry => entry.id));
  const after = await prior().catch(() => []);
  const accepted = after.find(entry => !oldIds.has(entry.id) && (!created?.id || created.id === entry.id) &&
    confirms(entry, policy.account, review));
  if (!accepted) return 'GitHub 게시 확인 실패: 재시도 전 리뷰 기록 확인 필요';
  const threads = await reconcileThreads(api, policy.account, url, review, current);
  return `${accepted.state}: ${url}#pullrequestreview-${accepted.id}${threads}`;
}

export async function publishReviews(proposals, envelope, policy, api, current) {
  if (!Array.isArray(proposals) || !proposals.length || !current()) return [];
  const targets = requestTargets(envelope);
  const results = [];
  const seen = new Set();
  for (const review of proposals) {
    const url = parsePR(review?.url);
    if (!url || seen.has(url)) continue;
    seen.add(url);
    if (!targets.has(url) || !inRoute(url, envelope.slack, policy)) {
      results.push('요청 또는 허용 범위와 일치하지 않아 미게시');
      continue;
    }
    if (!verdicts.has(review.event) || typeof review.head !== 'string' || !sha.test(review.head) ||
        typeof review.base !== 'string' || !sha.test(review.base) ||
        !validComments(review) || (review.resolutions !== undefined && (!Array.isArray(review.resolutions) ||
          review.resolutions.length > 30 || !review.resolutions.every(resolution =>
            typeof resolution?.id === 'string' && /^[\w+/=-]{1,128}$/.test(resolution.id) && validEvidence(resolution.evidence))))) {
      results.push('게시 판단에 필요한 근거 또는 리비전 누락으로 미게시');
      continue;
    }
    if (!current()) break;
    const job = (pending.get(url) ?? Promise.resolve()).then(() => current()
      ? publish(api, policy, url, review, current).catch(() => 'GitHub 조회 또는 게시 확인 실패')
      : '요청이 취소되어 미게시');
    pending.set(url, job);
    try { results.push(await job); } finally { if (pending.get(url) === job) pending.delete(url); }
  }
  return results;
}

async function publishingClient(runProcess, signal) {
  const { SLACK_REVIEW_PUBLISH_CONFIG: path, SLACK_REVIEW_GH: gh } = process.env;
  if (!path || !gh) return null;
  const policy = publicationPolicy(JSON.parse(await readFile(path, 'utf8')));
  const api = async (endpoint, { paginate, body } = {}) => {
    const args = ['api', '--hostname', 'github.com', endpoint];
    if (paginate) args.push('--paginate', '--slurp');
    if (body) args.push('--method', 'POST', '--input', '-');
    const raw = await runProcess(gh, args, body ? JSON.stringify(body) : '', process.cwd(), signal, 30_000);
    const result = JSON.parse(raw);
    return paginate ? result.flat() : result;
  };
  return { policy, api };
}

const contextQuery = `query($owner: String!, $repo: String!, $number: Int!, $after: String) {
  viewer { login }
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      url state headRefOid baseRefOid author { login }
      reviewThreads(first: 50, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id path line isResolved viewerCanResolve
          root: comments(first: 1) { nodes { author { login } body url replyTo { id } } }
          recent: comments(last: 3) { nodes { author { login } body url } }
        }
      }
    }
  }
}`;

async function pullContext(api, account, url) {
  const [owner, repo, , number] = url.split('/').slice(3);
  const openThreads = [];
  let after = null, head, base, author;
  do {
    const data = await graphql(api, contextQuery, { owner, repo, number: Number(number), after });
    const pr = data.repository?.pullRequest;
    if (login(data.viewer) !== account || parsePR(pr?.url) !== url) throw new Error('Review context identity mismatch');
    author = login(pr.author);
    if (pr.state !== 'OPEN' || !author || author === account) return { url, author, status: 'skip' };
    if (head && (head !== pr.headRefOid || base !== pr.baseRefOid)) throw new Error('Review context revision changed');
    head = pr.headRefOid;
    base = pr.baseRefOid;
    const { nodes, pageInfo } = pr.reviewThreads;
    for (const thread of nodes) {
      if (thread?.isResolved !== false) continue;
      const root = thread.root.nodes[0];
      openThreads.push({ id: thread.id, path: thread.path, line: thread.line,
        own: root?.replyTo === null && login(root.author) === account, canResolve: thread.viewerCanResolve,
        root, recent: thread.recent.nodes.filter(comment => comment.url !== root?.url) });
    }
    if (pageInfo.hasNextPage && (!pageInfo.endCursor || pageInfo.endCursor === after)) throw new Error('Incomplete review thread pagination');
    after = pageInfo.hasNextPage ? pageInfo.endCursor : null;
  } while (after);
  return { url, author, head, base, status: 'ready', openThreads };
}

export async function publicationContext(envelope, runProcess, signal) {
  const targets = requestTargets(envelope);
  if (!targets.size) return null;
  const client = await publishingClient(runProcess, signal).catch(() => null);
  if (!client) return null;
  const { policy, api } = client;
  const prs = [];
  for (const url of targets) {
    if (signal?.aborted) break;
    if (!inRoute(url, envelope.slack, policy)) continue;
    prs.push(await pullContext(api, policy.account, url).catch(() => ({ url, status: 'unavailable' })));
  }
  return prs.length ? { account: policy.account, prs } : null;
}

export async function handlePublication(proposals, envelope, runProcess, signal, current) {
  if (!Array.isArray(proposals) || !proposals.length) return [];
  try {
    const client = await publishingClient(runProcess, signal);
    if (!client) return [];
    const snapshot = envelope.publication;
    if (snapshot?.account !== client.policy.account) return ['게시 계정 또는 리뷰 컨텍스트 불일치로 미게시'];
    const eligible = [];
    let withheld = 0;
    for (const review of proposals) {
      const url = parsePR(review?.url);
      const pr = snapshot.prs.find(pr => pr.url === url);
      if (!pr || pr.status !== 'ready' || pr.head !== review.head || pr.base !== review.base) {
        withheld++;
        continue;
      }
      const resolutions = Array.isArray(review.resolutions)
        ? review.resolutions.filter(item => pr.openThreads.some(thread => thread.id === item?.id && thread.own && thread.canResolve))
        : review.resolutions;
      eligible.push({ ...review, resolutions });
    }
    const results = await publishReviews(eligible, envelope, client.policy, client.api, current);
    if (withheld) results.push('리뷰 컨텍스트 또는 리비전을 확인하지 못해 미게시');
    return results;
  } catch (error) {
    return [error.code === 'ENOENT' ? 'GitHub 자동 게시 미설정' : 'GitHub 자동 게시 설정 오류'];
  }
}
