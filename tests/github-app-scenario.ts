/** @file Simulacat script for the GitHub App behaviours exercised by Ishiban. */
import {parse, visit} from 'graphql';

interface Installation {
  id: number;
  account: {login: string};
}
const path = Bun.argv[2];
if (!path) throw new Error('Missing simulation seed');
const seed: {installations: Installation[]; issue: unknown; expires: string; rateLimitAfterRequests?: number | null} =
  await Bun.file(path).json();
const calls: {installation: number; owners: string[]; status: number}[] = [];
let limited = false;

/** Resolve only the installation IDs minted for this test. */
function installationFor(request: Request) {
  return seed.installations.find(({id}) => request.headers.get('authorization') === `Bearer ghs_bdd_secret_${id}`);
}

/** Build the aliases returned for a synthetic PR query. */
function pullRequestFacts(query: string) {
  const owners = new Set<string>();
  const data: Record<
    string,
    {defaultBranchRef: {name: string}; pullRequest: {title: string; state: string; isDraft: boolean}}
  > = {};
  visit(parse(query), {
    Field(node) {
      if (node.name.value !== 'repository' || !node.alias) return;
      const owner = node.arguments?.find((arg) => arg.name.value === 'owner')?.value;
      if (owner?.kind !== 'StringValue') return;
      owners.add(owner.value);
      data[node.alias.value] = {
        defaultBranchRef: {name: 'main'},
        pullRequest: {title: `PR for ${owner.value}`, state: 'OPEN', isDraft: false}
      };
    }
  });
  return {owners, data};
}

/** Use the same retry delay for the scripted PR and Studio refusals. */
function rateLimitResponse() {
  return new Response(null, {status: 429, headers: {'Retry-After': '60'}});
}

/** Record routing evidence without storing request headers or tokens. */
function pullRequests(query: string, installation: number) {
  const {owners, data} = pullRequestFacts(query);
  const status = calls.length >= (seed.rateLimitAfterRequests ?? Infinity) ? 429 : 200;
  calls.push({installation, owners: [...owners], status});
  if (status === 429) return rateLimitResponse();
  return Response.json({data});
}

/** Serve synthetic app discovery, installation grants and selected API calls. */
function respond(request: Request) {
  const route = `${request.method} ${new URL(request.url).pathname}`;
  if (route === 'GET /app/installations') return Response.json(seed.installations);
  if (route === 'GET /_simulation/calls') return Response.json(calls);
  if (route === 'POST /_simulation/limit') {
    limited = true;
    return new Response(null, {status: 204});
  }
  const grant = seed.installations.find(({id}) => route === `POST /app/installations/${id}/access_tokens`);
  if (grant) return Response.json({token: `ghs_bdd_secret_${grant.id}`, expires_at: seed.expires}, {status: 201});
  return repositoryResponse(request, route);
}

/** Require an installation before serving repository data. */
function repositoryResponse(request: Request, route: string) {
  const installation = installationFor(request);
  if (!installation) return new Response(null, {status: 401});
  if (limited) return rateLimitResponse();
  if (route === 'GET /repos/leynos/ishiban/issues') return Response.json([], {headers: {ETag: 'W/"bdd"'}});
  if (route !== 'POST /graphql') return new Response(null, {status: 404});
  return graphqlResponse(request, installation.id);
}

/** Select the seeded issue or a batch of pull requests. */
async function graphqlResponse(request: Request, installation: number) {
  const {query, variables}: {query: string; variables: {expression?: string}} = await request.json();
  if (query.includes('query Plan') || query.includes('query StudioDirectory'))
    return planResponse(variables.expression);
  if (query.includes('pullRequest(')) return pullRequests(query, installation);
  const repository = query.includes('issue(number:') ? {issue: seed.issue} : {issues: {nodes: [seed.issue]}};
  return Response.json({data: {repository}});
}
/** Include decoys so partial numeric matches cannot pass plan discovery. */
function planResponse(expression?: string) {
  // GitHub returns the canonical spelling, while the Studio asks in lower case.
  const nameWithOwner = 'Acme/Tools';
  const task = {name: '1-2-3-deliver', target: {oid: 'a'.repeat(40)}};
  const main = {name: 'main', target: {oid: 'b'.repeat(40)}};
  if (!expression) {
    const dashed = {nodes: [task, {...task, name: '1-2-4-empty'}]};
    return Response.json({data: {repository: {nameWithOwner, dashed, dotted: {nodes: []}, main}}});
  }
  const files =
    expression === `${task.target.oid}:docs/execplans`
      ? ['1-2-3-deliver.md', '1-2-40-wrong.md']
      : ['1.2.3-other.md', '1.2.4-plan.md', '1-2-50-wrong.md'];
  const entries = files.map((name) => ({type: 'blob', name, mode: 33_188}));
  return Response.json({data: {repository: {nameWithOwner, object: {entries}}}});
}
const server = Bun.serve({hostname: '127.0.0.1', port: 0, fetch: respond});
console.log(JSON.stringify({event: 'listening', port: server.port}));
