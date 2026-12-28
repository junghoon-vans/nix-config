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
  if (confirms(verdict, policy.account, review)) return `이미 게시됨: ${url}#pullrequestreview-${verdict.id}`;
  if (!current()) return '요청이 취소되어 미게시';
  const payload = { event: review.event, commit_id: review.head };
  if (review.event === 'REQUEST_CHANGES') payload.body = review.body.trim();
  let created;
  try { created = await api(reviews, { body: payload }); } catch { /* Read back an ambiguous POST; never repeat it here. */ }
  const oldIds = new Set(before.map(entry => entry.id));
  const after = await prior().catch(() => []);
  const accepted = after.find(entry => !oldIds.has(entry.id) && (!created?.id || created.id === entry.id) &&
    confirms(entry, policy.account, review));
  if (!accepted) return 'GitHub 게시 확인 실패: 재시도 전 리뷰 기록 확인 필요';
  return `${accepted.state}: ${url}#pullrequestreview-${accepted.id}`;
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
    const route = routeFor(policy.routes, url.split('/').slice(3, 5).join('/'));
    if (!targets.has(url) || !route || route.workspace !== envelope.slack.team_id || route.channel !== envelope.slack.channel_id) {
      results.push('요청 또는 허용 범위와 일치하지 않아 미게시');
      continue;
    }
    if (!verdicts.has(review.event) || typeof review.head !== 'string' || !sha.test(review.head) ||
        typeof review.base !== 'string' || !sha.test(review.base) ||
        (review.event === 'REQUEST_CHANGES' && (typeof review.body !== 'string' || !review.body.trim() || review.body.length > 6000))) {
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

export async function handlePublication(proposals, envelope, runProcess, signal, current) {
  const { SLACK_REVIEW_PUBLISH_CONFIG: path, SLACK_REVIEW_GH: gh } = process.env;
  if (!Array.isArray(proposals) || !proposals.length || !path || !gh) return [];
  let policy;
  try { policy = publicationPolicy(JSON.parse(await readFile(path, 'utf8'))); }
  catch (error) { return [error.code === 'ENOENT' ? 'GitHub 자동 게시 미설정' : 'GitHub 자동 게시 설정 오류']; }
  const api = async (endpoint, { paginate, body } = {}) => {
    const args = ['api', '--hostname', 'github.com', endpoint];
    if (paginate) args.push('--paginate', '--slurp');
    if (body) args.push('--method', 'POST', '--input', '-');
    const raw = await runProcess(gh, args, body ? JSON.stringify(body) : '', process.cwd(), signal, 30_000);
    const result = JSON.parse(raw);
    return paginate ? result.flat() : result;
  };
  return publishReviews(proposals, envelope, policy, api, current);
}
