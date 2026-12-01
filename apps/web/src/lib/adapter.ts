import { createHash, createHmac, timingSafeEqual } from 'node:crypto';
import { readFileSync, realpathSync } from 'node:fs';
import { resolve, relative } from 'node:path';
import { z } from 'zod';
import { emptyData, reviewModeOf, type Portal } from './model';
import { datasetSchema } from './contract';

export function canonical(value: unknown): string {
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']';
  if (value && typeof value === 'object')
    return (
      '{' +
      Object.keys(value)
        .sort()
        .map((k) => JSON.stringify(k) + ':' + canonical((value as Record<string, unknown>)[k]))
        .join(',') +
      '}'
    );
  return JSON.stringify(value);
}

export function adapt(
  raw: unknown,
  mode: string,
  authorization?: unknown,
  originalBytes?: string,
  signingKey = process.env.VINNIOI_PUBLICATION_HMAC_KEY,
): Portal {
  if (mode !== 'demo' && mode !== 'production')
    throw new Error('VINNIOI_MODE deve essere demo o production');
  const data = datasetSchema.parse(raw);
  let licenses: NonNullable<Portal['licenses']> = [];
  let reviewMode: Portal['reviewMode'];
  for (const ids of [
    data.recent_events.map((e) => e.event_id),
    data.technical_interventions.map((t) => t.intervention_id),
  ]) {
    if (new Set(ids).size !== ids.length) throw new Error('Permalink duplicati nel dataset');
  }
  if (mode === 'demo') {
    if (data.data_origin !== 'synthetic' || data.publication_approved)
      throw new Error('La demo accetta solo fixture sintetiche');
  } else {
    if (data.data_origin !== 'real' || data.publication_approved !== true)
      throw new Error('Produzione: dati reali autorizzati obbligatori');
    const approval = z
      .looseObject({
        gateway_version: z.literal(1),
        privacy_reviewed: z.boolean(),
        facts_reviewed: z.boolean(),
        review_mode: z.enum(['human', 'automatic']).optional(),
        channels: z.record(
          z.string(),
          z.looseObject({
            valid_until: z.iso.date(),
            license_url: z.url().refine((url) => url.startsWith('https://')),
            attribution: z.string().min(1),
          }),
        ),
        signature: z.string().regex(/^[a-f0-9]{64}$/),
        approved: z.literal(true),
        dataset_sha256: z.string().regex(/^[a-f0-9]{64}$/),
        approved_by: z.string().min(1),
        approved_at: z.iso.datetime({ offset: true }),
        source_permissions: z.record(
          z.string(),
          z.object({ redistribution_approved: z.literal(true), license_url: z.url() }),
        ),
      })
      .parse(authorization);
    if (!signingKey || Buffer.byteLength(signingKey) < 32)
      throw new Error('Chiave del gateway mancante');
    const { signature, ...signed } = approval;
    const expected = createHmac('sha256', signingKey)
      .update(canonical(signed) + '\n')
      .digest();
    if (!timingSafeEqual(Buffer.from(signature, 'hex'), expected))
      throw new Error('Firma del gateway non verificata');
    if (
      Date.parse(approval.approved_at) > Date.now() ||
      Object.values(approval.channels).some(
        (p) => p.valid_until < new Date().toISOString().slice(0, 10),
      )
    )
      throw new Error('Approvazione futura o permessi scaduti');
    if (
      !originalBytes ||
      createHash('sha256').update(originalBytes).digest('hex') !== approval.dataset_sha256
    )
      throw new Error('Hash autorizzazione non corrispondente');
    const sources = new Set([
      ...data.recent_events.map((e) => e.source_id),
      ...(data.technical_interventions.length || data.turnations.length ? ['aica'] : []),
    ]);
    for (const source of sources)
      if (!approval.source_permissions[source]) throw new Error('Permesso della fonte mancante');
    if (
      data.recent_events.some(
        (e) => e.validation_status !== 'validated' || e.reliability === 'needs_review',
      ) ||
      data.turnations.some((t) => t.validation_status !== 'validated' || !t.date)
    )
      throw new Error('Produzione: record non validati');
    reviewMode = reviewModeOf(approval);
    // Solo la pubblicazione automatica può escludere record in revisione, dichiarandone il numero.
    if (reviewMode === 'human' && (data.last_update.errors || data.last_update.review_records))
      throw new Error('Produzione: report di qualità non approvato');
    licenses = Object.entries(approval.channels).map(([channel, value]) => ({
      channel,
      license_url: value.license_url,
      attribution: value.attribution,
    }));
  }
  // Celle senza date complete non sono mai mostrate come turni operativi, neppure in demo.
  data.turnations = data.turnations.filter(
    (t) => t.validation_status === 'validated' && t.date !== null,
  );
  return {
    mode,
    state:
      data.recent_events.length || data.technical_interventions.length || data.turnations.length
        ? 'ready'
        : 'empty',
    data,
    licenses,
    reviewMode,
  };
}
export function loadPortal(env: NodeJS.ProcessEnv = process.env): Portal {
  const mode = env.VINNIOI_MODE || 'production';
  if (
    mode === 'demo' &&
    (env.VINNIOI_DEPLOYMENT === 'production' || env.CF_PAGES_BRANCH === 'main')
  )
    throw new Error('Demo vietata sulla destinazione di produzione');
  if (mode === 'demo')
    return adapt(
      JSON.parse(readFileSync(`${process.cwd()}/fixtures/portal.synthetic.json`, 'utf8')),
      mode,
    );
  if (mode !== 'production') throw new Error('Modalità non riconosciuta');
  if (!env.VINNIOI_DATA_PATH) return { mode, state: 'empty', data: emptyData() };
  if (!env.VINNIOI_AUTHORIZATION_PATH) throw new Error('Autorizzazione di pubblicazione mancante');
  for (const file of [env.VINNIOI_DATA_PATH, env.VINNIOI_AUTHORIZATION_PATH]) {
    const location = realpathSync(file);
    for (const folder of ['public', 'fixtures']) {
      const rel = relative(resolve(process.cwd(), folder), location);
      if (rel === '' || (!rel.startsWith('..') && !rel.startsWith('/')))
        throw new Error('Input di produzione in directory pubblica o fixture');
    }
  }
  const bytes = readFileSync(env.VINNIOI_DATA_PATH, 'utf8');
  return adapt(
    JSON.parse(bytes),
    mode,
    JSON.parse(readFileSync(env.VINNIOI_AUTHORIZATION_PATH, 'utf8')),
    bytes,
    env.VINNIOI_PUBLICATION_HMAC_KEY,
  );
}
export const portal = loadPortal();
