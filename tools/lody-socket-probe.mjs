/**
 * @file Count the bytes that one measured Lody process moves over TCP.
 *
 * `tools/measure_lody_egress.py` loads this module with `NODE_OPTIONS`. It reads
 * the counters of the TCP handle beneath TLS, so its totals include encryption
 * overhead and handshakes but not TCP/IP headers or retransmitted segments.
 *
 * The report holds an operation name, destination classes and totals. It never
 * holds hosts, URLs, arguments or payloads.
 */
import {renameSync, writeFileSync} from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import process from 'node:process';

const REPORT_INTERVAL_MS = 250;
const OPERATIONS = new Set([
  'agent-config.list',
  'agent-config.show',
  'agent-role.list',
  'automation.list',
  'github.list',
  'machine.list',
  'project.list',
  'schedule.list',
  'session.history',
  'session.list',
  'session.observe',
  'session.show',
  'session.status'
]);
const DESTINATIONS = [
  [/(^|\.)loro\.dev$|-streams\.lody\.ai$/u, 'streams'],
  [/(^|\.)lody\.ai$/u, 'lody'],
  [/^(localhost|127\.0\.0\.1|::1)$/u, 'loopback']
];
const PARENT = 'ISHIBAN_EGRESS_OPERATION';

/** Name the command from a fixed list, so no argument can enter the report. */
function operationName() {
  const [, script, command, action] = process.argv;
  if (path.basename(script ?? '') !== 'lody') return process.env[PARENT] ?? 'other';
  const name = `${command}.${action}`;
  if (!OPERATIONS.has(name)) return 'other';
  const isFollowing = name === 'session.observe' && process.argv.includes('--follow');
  return isFollowing ? 'session.follow' : name;
}

/** Let Node read every `connect` form: options, a path, or a port and host. */
function connectOptions(args) {
  // `net.connect` passes one normalized array on; a direct call does not.
  return (Array.isArray(args[0]) ? args[0] : net._normalizeArgs(args))[0];
}

/** Reduce a destination to a class before anything stores it. */
function destination(options) {
  if (options.path) return 'local';
  const host = String(options.host ?? 'localhost').toLowerCase();
  return DESTINATIONS.find(([pattern]) => pattern.test(host))?.[1] ?? 'other';
}

const operation = operationName();
const totals = {};
const open = new Set();
// A helper that Lody starts belongs to the command that started it.
process.env[PARENT] = operation;

/** Move what a socket has transferred since the last look into its class. */
function collect(entry) {
  const handle = entry.socket._handle?._parent ?? entry.socket._handle;
  if (!handle) return;
  const received = handle.bytesRead ?? 0;
  const sent = handle.bytesWritten ?? 0;
  totals[entry.kind].received += Math.max(0, received - entry.received);
  totals[entry.kind].sent += Math.max(0, sent - entry.sent);
  entry.received = Math.max(received, entry.received);
  entry.sent = Math.max(sent, entry.sent);
}

/** Publish the totals whole, so an interrupted process leaves its last report. */
function report() {
  for (const entry of open) collect(entry);
  const file = path.join(process.env.ISHIBAN_EGRESS_DIR, `${process.pid}.json`);
  writeFileSync(`${file}.pending`, JSON.stringify({operation, totals}));
  renameSync(`${file}.pending`, file);
}

const connect = net.Socket.prototype.connect;
net.Socket.prototype.connect = function measuredConnect(...args) {
  const kind = destination(connectOptions(args));
  totals[kind] ??= {connections: 0, received: 0, sent: 0};
  totals[kind].connections += 1;
  const entry = {kind, received: 0, sent: 0, socket: this};
  open.add(entry);
  const destroy = this._destroy;
  this._destroy = function measuredDestroy(...rest) {
    // The handle disappears during destruction, so take its last count first.
    collect(entry);
    open.delete(entry);
    return destroy.apply(this, rest);
  };
  return connect.apply(this, args);
};

process.on('exit', report);
setInterval(report, REPORT_INTERVAL_MS).unref();
report();
