import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createHash, createHmac } from 'node:crypto';
import { adapt, canonical } from './adapter';
import { AUTOMATIC_ACTOR, reviewModeOf } from './model';

const raw = JSON.parse(readFileSync('fixtures/water-data.synthetic.json', 'utf8'));
const key = 'test-key-with-at-least-32-bytes-not-for-real-use';
// Come il candidato automatico: solo record validati, con il numero degli esclusi dichiarato.
const partial = () => ({
  ...structuredClone(raw),
  data_origin: 'real',
  publication_approved: true,
  recent_events: raw.recent_events.filter(
    (e: { validation_status: string; reliability: string }) =>
      e.validation_status === 'validated' && e.reliability !== 'needs_review',
  ),
  turnations: raw.turnations.filter(
    (t: { validation_status: string; date: string | null }) =>
      t.validation_status === 'validated' && t.date,
  ),
  last_update: { ...raw.last_update, status: 'partial', errors: 1, review_records: 3 },
});
function production(data: unknown, manifest: Record<string, unknown>) {
  const bytes = JSON.stringify(data);
  const approval = {
    gateway_version: 1,
    channels: {
      aica_communications: {
        valid_until: '2099-12-31',
        license_url: 'https://example.org/test-license',
        attribution: 'Attribuzione di collaudo',
      },
    },
    approved: true,
    dataset_sha256: createHash('sha256').update(bytes).digest('hex'),
    approved_at: '2026-11-27T12:00:00Z',
    source_permissions: {
      aica: { redistribution_approved: true, license_url: 'https://example.org/license' },
      siciliacque: { redistribution_approved: true, license_url: 'https://example.org/license' },
    },
    ...manifest,
  };
  const signature = createHmac('sha256', key)
    .update(canonical(approval) + '\n')
    .digest('hex');
  return adapt(JSON.parse(bytes), 'production', { ...approval, signature }, bytes, key);
}
const automatic = {
  review_mode: 'automatic',
  privacy_reviewed: false,
  facts_reviewed: false,
  approved_by: AUTOMATIC_ACTOR,
  automatic_checks: ['validated_records_only'],
};
const human = { privacy_reviewed: true, facts_reviewed: true, approved_by: 'revisore-test' };

test('pubblicazione automatica: accettata, dichiarata e con record esclusi contati', () => {
  const portal = production(partial(), automatic);
  assert.equal(portal.reviewMode, 'automatic');
  assert.equal(portal.data.last_update.review_records, 3);
  assert.ok(portal.data.recent_events.every((e) => e.validation_status === 'validated'));
});
test('revisione umana: un dataset parziale resta rifiutato', () => {
  assert.throws(() => production(partial(), human), /report di qualità/);
  const clean = { ...partial(), last_update: { ...raw.last_update, errors: 0, review_records: 0 } };
  assert.equal(production(clean, human).reviewMode, 'human');
});
test('la modalità automatica non ammette record non validati', () => {
  const data = { ...partial(), recent_events: raw.recent_events, turnations: raw.turnations };
  if (
    raw.recent_events.some(
      (e: { validation_status: string }) => e.validation_status !== 'validated',
    )
  )
    assert.throws(() => production(data, automatic), /non validati/);
});
test('il manifest non può dichiarare una revisione che non c’è stata', () => {
  for (const manifest of [
    { ...automatic, privacy_reviewed: true, facts_reviewed: true },
    { ...automatic, approved_by: 'qualcun-altro' },
    { ...automatic, review_mode: 'human' },
    { ...human, privacy_reviewed: false },
    { ...automatic, review_mode: undefined },
  ])
    assert.throws(() => production(partial(), manifest), /incoerente|autore non previsto/);
  assert.equal(reviewModeOf({ ...human }), 'human');
  assert.equal(reviewModeOf(automatic), 'automatic');
});
