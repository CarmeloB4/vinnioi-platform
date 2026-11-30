import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createHash, createHmac } from 'node:crypto';
import { canonical } from './adapter';
import {
  adaptContext,
  contextSchema,
  fillRatio,
  latestReservoirs,
  loadContext,
  revokedIds,
} from './context';

const raw = JSON.parse(readFileSync('fixtures/context.synthetic.json', 'utf8'));
const key = 'k'.repeat(32);
const channel = (extra = {}) => ({
  valid_until: '2099-01-01',
  license_url: 'https://example.org/licenza',
  attribution: 'Fonte sintetica',
  ...extra,
});
const allChannels = () => ({
  regione_invasi: channel(),
  sias_climate: channel(),
  opencoesione_projects: channel(),
  ordinances_084021: channel({ host: 'albo.comune-sintetico.example' }),
  aica: channel(),
  aica_communications: channel(),
});
function signed(data: unknown, channels: Record<string, unknown> = allChannels(), extra = {}) {
  const bytes = JSON.stringify(data);
  const manifest = {
    gateway_version: 1,
    dataset_kind: 'context',
    approved: true,
    privacy_reviewed: true,
    facts_reviewed: true,
    dataset_sha256: createHash('sha256').update(bytes).digest('hex'),
    approved_by: 'revisore-sintetico',
    approved_at: '2026-11-01T12:00:00+00:00',
    channels,
    ...extra,
  };
  const signature = createHmac('sha256', key)
    .update(canonical(manifest) + '\n')
    .digest('hex');
  return { bytes, authorization: { ...manifest, signature } };
}
const real = () => ({ ...structuredClone(raw), data_origin: 'real', publication_approved: true });
const production = (data: unknown, channels?: Record<string, unknown>, extra = {}) => {
  const { bytes, authorization } = signed(data, channels, extra);
  return adaptContext(JSON.parse(bytes), 'production', authorization, bytes, key);
};

test('la fixture di contesto rispetta il contratto ed è solo dimostrativa', () => {
  const context = adaptContext(raw, 'demo');
  assert.equal(context.state, 'ready');
  assert.equal(context.data.data_origin, 'synthetic');
  assert.equal(context.data.indicators?.municipal.length, 43);
  assert.deepEqual(context.licenses, []);
  assert.throws(() => adaptContext(real(), 'demo'), /solo fixture sintetiche/);
  assert.throws(() => adaptContext(raw, 'production'), /reale autorizzato/);
});
test('campi sconosciuti, comuni inesistenti e host estranei sono rifiutati', () => {
  const extra = structuredClone(raw);
  extra.reservoirs[0].document_hash = 'a'.repeat(64);
  assert.throws(() => contextSchema.parse(extra));
  const town = structuredClone(raw);
  town.investments[0].municipality_istat_codes = ['084999'];
  assert.throws(() => contextSchema.parse(town), /Comune ISTAT sconosciuto/);
  const host = structuredClone(raw);
  host.reservoirs[0].source_url = 'https://evil.example/Tabella_volumi_invasi.pdf';
  assert.throws(() => contextSchema.parse(host), /fuori dal canale/);
  const judgement = structuredClone(raw);
  judgement.ordinances[0].health_judgement = true;
  assert.throws(() => contextSchema.parse(judgement));
});
test('produzione senza contesto resta vuota, senza ripiego sulla demo', () => {
  const context = loadContext({ VINNIOI_MODE: 'production' });
  assert.equal(context.state, 'empty');
  assert.equal(context.data.indicators, null);
  assert.equal(context.data.reservoirs.length, 0);
  assert.throws(
    () => loadContext({ VINNIOI_MODE: 'production', VINNIOI_CONTEXT_PATH: '/tmp/x.json' }),
    /Autorizzazione/,
  );
  assert.throws(
    () => loadContext({ VINNIOI_MODE: 'demo', CF_PAGES_BRANCH: 'main' }),
    /Demo vietata/,
  );
});
test('produzione accetta solo contesto firmato, integro e con ogni canale qualificato', () => {
  const context = production(real());
  assert.equal(context.state, 'ready');
  assert.equal(context.licenses.length, 6);
  const { bytes, authorization } = signed(real());
  assert.throws(
    () => adaptContext(JSON.parse(bytes), 'production', authorization, bytes + ' ', key),
    /Hash/,
  );
  assert.throws(
    () => adaptContext(JSON.parse(bytes), 'production', authorization, bytes, 'x'.repeat(32)),
    /Firma/,
  );
  assert.throws(
    () =>
      adaptContext(
        JSON.parse(bytes),
        'production',
        { ...authorization, approved_by: 'altro' },
        bytes,
        key,
      ),
    /Firma/,
  );
  assert.throws(
    () => adaptContext(JSON.parse(bytes), 'production', authorization, bytes, ''),
    /Chiave/,
  );
  for (const missing of Object.keys(allChannels())) {
    const channels: Record<string, unknown> = allChannels();
    delete channels[missing];
    assert.throws(() => production(real(), channels), /Permesso del canale|host non qualificato/);
  }
  assert.throws(
    () =>
      production(real(), {
        ...allChannels(),
        sias_climate: channel({ valid_until: '2020-01-01' }),
      }),
    /scaduti/,
  );
  assert.throws(
    () => production(real(), allChannels(), { approved_at: '2099-01-01T00:00:00+00:00' }),
    /futura/,
  );
  assert.throws(() => production(real(), allChannels(), { dataset_kind: 'operational' }));
});
test('ordinanze: host firmato per il Comune; indicatori: canali operativi obbligatori', () => {
  assert.throws(
    () =>
      production(real(), {
        ...allChannels(),
        ordinances_084021: channel({ host: 'altro.example' }),
      }),
    /host non qualificato/,
  );
  const withoutIndicators = { ...real(), indicators: null, indicator_channels: [] };
  const channels: Record<string, unknown> = allChannels();
  delete channels.aica;
  delete channels.aica_communications;
  assert.equal(production(withoutIndicators, channels).data.indicators, null);
  assert.throws(
    () => production({ ...real(), indicators: null }, allChannels()),
    /senza indicatori/,
  );
  assert.throws(() => production({ ...real(), quality: { ...raw.quality, errors: 1 } }), /qualità/);
});
test('input di produzione mai da directory pubbliche o fixture', () => {
  const folder = mkdtempSync(join(tmpdir(), 'vinnioi-context-'));
  const { bytes, authorization } = signed(real());
  writeFileSync(join(folder, 'context.json'), bytes);
  writeFileSync(join(folder, 'authorization.json'), JSON.stringify(authorization));
  const env = {
    VINNIOI_MODE: 'production',
    VINNIOI_CONTEXT_PATH: join(folder, 'context.json'),
    VINNIOI_CONTEXT_AUTHORIZATION_PATH: join(folder, 'authorization.json'),
    VINNIOI_PUBLICATION_HMAC_KEY: key,
  };
  assert.equal(loadContext(env).state, 'ready');
  assert.throws(
    () => loadContext({ ...env, VINNIOI_CONTEXT_PATH: 'fixtures/context.synthetic.json' }),
    /directory pubblica o fixture/,
  );
});
test('letture: ultimo prospetto, riempimento e revoche senza stime', () => {
  const data = contextSchema.parse(raw);
  const latest = latestReservoirs(data);
  assert.equal(latest.referenceDate, '2026-11-01');
  assert.equal(latest.rows.length, 3);
  assert.equal(fillRatio(latest.rows[0]), 12.5 / 20);
  assert.equal(fillRatio({ ...latest.rows[0], capacity_mcm: null }), null);
  assert.equal(fillRatio({ ...latest.rows[0], volume_mcm: 99 }), 1);
  assert.equal(revokedIds(data).size, 1);
  const licata = data.indicators!.municipal.find((m) => m.municipality_istat_code === '084021')!;
  assert.equal(licata.interventions_per_1000_residents, 0.2);
  assert.equal(licata.median_days_to_restoration, null);
  const agrigento = data.indicators!.municipal.find((m) => m.municipality_istat_code === '084001')!;
  assert.equal(agrigento.interventions_per_1000_residents, null);
});
