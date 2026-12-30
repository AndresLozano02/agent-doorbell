// Runs the exact expression stored in the n8n workflow, not a copy of it.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { DateTime } from 'luxon';

const flow = JSON.parse(readFileSync(new URL('../n8n/doorbell.json', import.meta.url), 'utf8'));
const node = (name) => flow.nodes.find((n) => n.name === name);
const config = JSON.parse(node('Tags').parameters.jsonOutput);
const code = node('Decide').parameters.jsonOutput.replace(/^=\{\{/, '').replace(/\}\}$/, '');

// n8n adds .hash() to strings
Object.defineProperty(String.prototype, 'hash', {
  value(kind) { return createHash(kind).update(String(this)).digest('hex'); },
});

const at = (time) => DateTime.fromISO(`2026-01-15T${time}`, { zone: config.timeZone });
const night = at('23:00');
const saved = (extra = {}) => config.tags.map((t) => ({ id: t.schedule, revision: 2, ...extra }));

function decide({ order = 'good-night', now = night, orders = saved() } = {}) {
  const data = { Tags: config, 'Tag scanned': { body: { order } }, 'Read orders': { body: orders } };
  const $ = (name) => ({ item: { json: data[name] } });
  return new Function('$', '$now', 'DateTime', `return (${code});`)($, now, DateTime);
}
const ran = (minutesAgo, status = 'succeeded') =>
  saved({ lastRun: { id: 'r1', status, createdAt: night.minus({ minutes: minutesAgo }).toISO() } });

test('runs a known order, ignoring case and spaces', () => {
  const result = decide({ order: ' Good-Night ' });
  assert.equal(result.run, true);
  assert.equal(result.revision, 2);
  assert.match(result.requestId, /^[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-a[0-9a-f]{3}-[0-9a-f]{12}$/);
});

test('refuses unknown and empty orders', () => {
  for (const order of ['open-the-door', '', null])
    assert.deepEqual([decide({ order }).run, decide({ order }).code], [false, 404]);
});

test('respects hours that cross midnight', () => {
  const open = (time) => decide({ now: at(time) }).run;
  assert.deepEqual(['19:59', '20:00', '23:59', '00:00', '03:59', '04:00', '12:00'].map(open),
    [false, true, true, true, true, false, false]);
});

test('converts the server clock to the tag time zone', () => {
  assert.equal(decide({ now: at('21:00').toUTC() }).run, true);
});

test('refuses when the order is missing, running or waiting', () => {
  assert.equal(decide({ orders: [] }).code, 404);
  for (const status of ['running', 'waiting'])
    assert.equal(decide({ orders: saved({ activeRun: { status } }) }).code, 409);
});

test('ignores a repeated scan but lets a failed run be retried', () => {
  assert.equal(decide({ orders: ran(5) }).run, false);
  assert.equal(decide({ orders: ran(11) }).run, true);
  assert.equal(decide({ orders: ran(5, 'failed') }).run, true);
});

test('simultaneous scans share an id; the next real one gets a new id', () => {
  assert.equal(decide().requestId, decide().requestId);
  assert.notEqual(decide().requestId, decide({ orders: ran(11) }).requestId);
});

test('every connection points to a node that exists, and no credential is included', () => {
  for (const [from, { main }] of Object.entries(flow.connections))
    for (const name of [from, ...main.flat().map((c) => c.node)]) assert.ok(node(name), name);
  assert.ok(flow.nodes.every((n) => !n.credentials));
});
