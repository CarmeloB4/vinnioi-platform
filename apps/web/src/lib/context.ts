import { createHash, createHmac, timingSafeEqual } from 'node:crypto';
import { readFileSync, realpathSync } from 'node:fs';
import { relative, resolve } from 'node:path';
import { z } from 'zod';
import { canonical } from './adapter';
import { municipalities, reviewModeOf } from './model';

// Contesto: risorse, clima, investimenti, ordinanze e indicatori. Dataset, revisione e firma
// sono separati dal dataset operativo: nessuno dei due può autorizzare l'altro.
const code = z
  .string()
  .refine((v) => municipalities.some((m) => m.code === v), 'Comune ISTAT sconosciuto');
const id = z.string().regex(/^[a-f0-9]{64}$/);
const day = z.iso.date();
const amount = z.number().nonnegative().nullable();
const urlOn = (host?: string) =>
  z.url().refine((v) => {
    const u = new URL(v);
    return u.protocol === 'https:' && !u.username && !u.password && (!host || u.hostname === host);
  }, 'URL fuori dal canale della fonte');

const reservoir = z.strictObject({
  reading_id: id,
  reservoir_key: z.string().regex(/^[a-z0-9-]+$/),
  label_original: z.string().min(1),
  reference_date: day,
  capacity_mcm: amount,
  volume_mcm: z.number().nonnegative(),
  previous_month_volume_mcm: amount,
  previous_year_volume_mcm: amount,
  usage_original: z.string().nullable(),
  has_footnote: z.boolean(),
  volume_basis: z.literal('gross_declared'),
  source_url: urlOn('www.regione.sicilia.it'),
});
const climate = z.strictObject({
  observation_id: id,
  station: z.string().min(1),
  station_key: z.string().regex(/^[a-z0-9-]+$/),
  municipality_istat_code: code.nullable(),
  period: z.string().regex(/^\d{4}-(0[1-9]|1[0-2])$/),
  precipitation_mm: amount,
  mean_temperature_c: z.number().nullable(),
  estimated_by_source: z.boolean(),
  source_url: urlOn('www.sias.regione.sicilia.it'),
});
const investment = z.strictObject({
  project_id: id,
  source_project_id: z.string().min(1),
  cup: z.string().nullable(),
  title: z.string().min(1),
  theme_original: z.string().nullable(),
  programming_cycle: z.string().nullable(),
  municipality_istat_codes: z.array(code).min(1),
  declared_status: z.string().nullable(),
  public_cost_eur: amount,
  payments_eur: amount,
  start_date: day.nullable(),
  planned_end_date: day.nullable(),
  actual_end_date: day.nullable(),
  data_reference_date: day.nullable(),
  project_url: urlOn('opencoesione.gov.it').nullable(),
  source_url: urlOn('opencoesione.gov.it'),
});
const ordinance = z.strictObject({
  ordinance_id: id,
  municipality_istat_code: code,
  act_number: z.string().min(1),
  issued_on: day,
  kind: z.enum(['divieto_uso_potabile', 'limitazione_uso', 'revoca', 'altro']),
  title: z.string().min(1),
  scope_note: z.string().nullable(),
  revokes_ordinance_id: id.nullable(),
  health_judgement: z.literal(false),
  source_url: urlOn(),
});
const count = z.number().int().nonnegative();
const municipal = z.strictObject({
  municipality_istat_code: code,
  municipality: z.string(),
  technical_interventions: count,
  interventions_per_1000_residents: z.number().nonnegative().nullable(),
  recurring_locations: count,
  events: count,
  events_by_category: z.record(z.string(), count),
  confirmed_restorations: count,
  turnation_changes: count,
  documented_restoration_times: count,
  median_days_to_restoration: z.number().nonnegative().nullable(),
  investment_projects: count,
  investment_public_cost_eur: z.number().nonnegative(),
  investment_payments_eur: z.number().nonnegative(),
  ordinances: count,
  ordinances_without_known_revocation: count,
});
const indicators = z.strictObject({
  municipal: z.array(municipal),
  monthly: z.array(
    z.strictObject({
      month: z.string().regex(/^\d{4}-\d{2}$/),
      events: count,
      confirmed_restorations: count,
      interventions_first_seen: count,
    }),
  ),
  interventions_by_declared_status: z.record(z.string(), count),
  reservoir_series: z.array(
    z.strictObject({
      reference_date: day,
      reservoirs: count,
      volume_mcm: z.number().nonnegative(),
      capacity_mcm: z.number().nonnegative(),
      previous_year_volume_mcm: z.number().nonnegative(),
      fill_ratio: z.number().nonnegative().nullable(),
    }),
  ),
  basis: z.strictObject({
    validated_interventions: count,
    validated_events: count,
    population_municipalities: count,
    population_reference_date: day.nullable(),
    investment_projects: count,
    ordinances: count,
    reservoir_readings: count,
  }),
  caveats: z.array(z.string()).min(1),
});
export const contextSchema = z.strictObject({
  schema_name: z.literal('vinnioi-context'),
  schema_version: z.literal(1),
  generated_at: z.iso.datetime({ offset: true }),
  publication_approved: z.boolean(),
  data_origin: z.enum(['real', 'synthetic', 'empty']),
  reservoirs: z.array(reservoir),
  climate: z.array(climate),
  investments: z.array(investment),
  ordinances: z.array(ordinance),
  indicators: indicators.nullable(),
  indicator_channels: z.array(z.string()),
  quality: z.strictObject({
    last_success_at: z.iso.datetime({ offset: true }).nullable(),
    review_records: count,
    errors: count,
    excluded_needs_review: count,
  }),
});
export type ContextData = z.infer<typeof contextSchema>;
export type Reservoir = z.infer<typeof reservoir>;
export type Investment = z.infer<typeof investment>;
export type Ordinance = z.infer<typeof ordinance>;
export type MunicipalIndicators = z.infer<typeof municipal>;
export type ContextLicense = { channel: string; license_url: string; attribution: string };
export type Context = {
  mode: 'demo' | 'production';
  state: 'ready' | 'empty';
  data: ContextData;
  licenses: ContextLicense[];
  reviewMode?: 'human' | 'automatic';
};

export function emptyContext(): ContextData {
  return {
    schema_name: 'vinnioi-context',
    schema_version: 1,
    generated_at: new Date().toISOString(),
    publication_approved: false,
    data_origin: 'empty',
    reservoirs: [],
    climate: [],
    investments: [],
    ordinances: [],
    indicators: null,
    indicator_channels: [],
    quality: { last_success_at: null, review_records: 0, errors: 0, excluded_needs_review: 0 },
  };
}

const fixedChannels = {
  reservoirs: 'regione_invasi',
  climate: 'sias_climate',
  investments: 'opencoesione_projects',
} as const;

export function adaptContext(
  raw: unknown,
  mode: string,
  authorization?: unknown,
  originalBytes?: string,
  signingKey = process.env.VINNIOI_PUBLICATION_HMAC_KEY,
): Context {
  if (mode !== 'demo' && mode !== 'production')
    throw new Error('VINNIOI_MODE deve essere demo o production');
  const data = contextSchema.parse(raw);
  for (const ids of [
    data.reservoirs.map((r) => r.reading_id),
    data.climate.map((c) => c.observation_id),
    data.investments.map((i) => i.project_id),
    data.ordinances.map((o) => o.ordinance_id),
  ])
    if (new Set(ids).size !== ids.length) throw new Error('Identificativi duplicati nel contesto');
  let licenses: ContextLicense[] = [];
  let reviewMode: Context['reviewMode'];
  if (mode === 'demo') {
    if (data.data_origin !== 'synthetic' || data.publication_approved)
      throw new Error('La demo accetta solo fixture sintetiche');
  } else {
    if (data.data_origin !== 'real' || data.publication_approved !== true)
      throw new Error('Produzione: contesto reale autorizzato obbligatorio');
    const approval = z
      .looseObject({
        gateway_version: z.literal(1),
        dataset_kind: z.literal('context'),
        approved: z.literal(true),
        privacy_reviewed: z.boolean(),
        facts_reviewed: z.boolean(),
        review_mode: z.enum(['human', 'automatic']).optional(),
        dataset_sha256: z.string().regex(/^[a-f0-9]{64}$/),
        approved_by: z.string().min(1),
        approved_at: z.iso.datetime({ offset: true }),
        signature: z.string().regex(/^[a-f0-9]{64}$/),
        channels: z.record(
          z.string(),
          z.looseObject({
            valid_until: z.iso.date(),
            license_url: z.url().refine((url) => url.startsWith('https://')),
            attribution: z.string().min(1),
            host: z.string().optional(),
          }),
        ),
      })
      .parse(authorization);
    reviewMode = reviewModeOf(approval);
    if (reviewMode === 'human' && data.quality.errors)
      throw new Error('Produzione: contesto con errori di qualità');
    if (!signingKey || Buffer.byteLength(signingKey) < 32)
      throw new Error('Chiave del gateway mancante');
    const { signature, ...signed } = approval;
    const expected = createHmac('sha256', signingKey)
      .update(canonical(signed) + '\n')
      .digest();
    if (!timingSafeEqual(Buffer.from(signature, 'hex'), expected))
      throw new Error('Firma del gateway non verificata');
    const today = new Date().toISOString().slice(0, 10);
    if (
      Date.parse(approval.approved_at) > Date.now() ||
      Object.values(approval.channels).some((p) => p.valid_until < today)
    )
      throw new Error('Approvazione futura o permessi scaduti');
    if (
      !originalBytes ||
      createHash('sha256').update(originalBytes).digest('hex') !== approval.dataset_sha256
    )
      throw new Error('Hash autorizzazione non corrispondente');
    const required = new Set<string>(data.indicator_channels);
    if (data.indicators === null && required.size)
      throw new Error('Canali degli indicatori senza indicatori');
    for (const [section, channel] of Object.entries(fixedChannels))
      if (data[section as keyof typeof fixedChannels].length) required.add(channel);
    for (const o of data.ordinances) {
      const channel = `ordinances_${o.municipality_istat_code}`;
      required.add(channel);
      // L'host dell'albo è quello qualificato e firmato per quel Comune, non uno qualsiasi.
      if (new URL(o.source_url).hostname !== approval.channels[channel]?.host)
        throw new Error('Ordinanza da un host non qualificato per il Comune');
    }
    for (const channel of required)
      if (!approval.channels[channel]) throw new Error('Permesso del canale mancante');
    licenses = Object.entries(approval.channels).map(([channel, value]) => ({
      channel,
      license_url: value.license_url,
      attribution: value.attribution,
    }));
  }
  const ready =
    data.reservoirs.length ||
    data.climate.length ||
    data.investments.length ||
    data.ordinances.length ||
    data.indicators !== null;
  return { mode, state: ready ? 'ready' : 'empty', data, licenses, reviewMode };
}

export function loadContext(env: NodeJS.ProcessEnv = process.env): Context {
  const mode = env.VINNIOI_MODE || 'production';
  if (
    mode === 'demo' &&
    (env.VINNIOI_DEPLOYMENT === 'production' || env.CF_PAGES_BRANCH === 'main')
  )
    throw new Error('Demo vietata sulla destinazione di produzione');
  if (mode === 'demo')
    return adaptContext(
      JSON.parse(readFileSync(`${process.cwd()}/fixtures/context.synthetic.json`, 'utf8')),
      mode,
    );
  if (mode !== 'production') throw new Error('Modalità non riconosciuta');
  if (!env.VINNIOI_CONTEXT_PATH)
    return { mode, state: 'empty', data: emptyContext(), licenses: [] };
  if (!env.VINNIOI_CONTEXT_AUTHORIZATION_PATH)
    throw new Error('Autorizzazione di pubblicazione del contesto mancante');
  for (const file of [env.VINNIOI_CONTEXT_PATH, env.VINNIOI_CONTEXT_AUTHORIZATION_PATH]) {
    const location = realpathSync(file);
    for (const folder of ['public', 'fixtures']) {
      const rel = relative(resolve(process.cwd(), folder), location);
      if (rel === '' || (!rel.startsWith('..') && !rel.startsWith('/')))
        throw new Error('Input di produzione in directory pubblica o fixture');
    }
  }
  const bytes = readFileSync(env.VINNIOI_CONTEXT_PATH, 'utf8');
  return adaptContext(
    JSON.parse(bytes),
    mode,
    JSON.parse(readFileSync(env.VINNIOI_CONTEXT_AUTHORIZATION_PATH, 'utf8')),
    bytes,
    env.VINNIOI_PUBLICATION_HMAC_KEY,
  );
}
export const context = loadContext();

// --- Letture per le pagine: nessun valore viene stimato o completato. ---
const number = (digits: number) =>
  new Intl.NumberFormat('it-IT', { minimumFractionDigits: digits, maximumFractionDigits: digits });
export const formatNumber = (value: number | null | undefined, digits = 2) =>
  value === null || value === undefined ? 'Non disponibile' : number(digits).format(value);
export const formatEuro = (value: number | null | undefined) =>
  value === null || value === undefined
    ? 'Non disponibile'
    : new Intl.NumberFormat('it-IT', {
        style: 'currency',
        currency: 'EUR',
        maximumFractionDigits: 0,
      }).format(value);
export const formatMonth = (period: string) =>
  new Intl.DateTimeFormat('it-IT', { month: 'long', year: 'numeric', timeZone: 'UTC' }).format(
    new Date(period.slice(0, 7) + '-15T12:00:00Z'),
  );
export const percent = (value: number | null) =>
  value === null ? 'Non disponibile' : `${number(1).format(value * 100)}%`;
export const ordinanceKinds: Record<Ordinance['kind'], string> = {
  divieto_uso_potabile: 'Divieto di uso potabile',
  limitazione_uso: 'Limitazione d’uso',
  revoca: 'Revoca',
  altro: 'Altro provvedimento',
};
export const contextChannelName = (channel: string) =>
  channel === 'regione_invasi'
    ? 'Regione Siciliana, Autorità di Bacino'
    : channel === 'sias_climate'
      ? 'SIAS'
      : channel === 'opencoesione_projects'
        ? 'OpenCoesione'
        : channel.startsWith('ordinances_')
          ? `Comune di ${municipalities.find((m) => m.code === channel.slice(11))?.name ?? channel.slice(11)}`
          : channel.startsWith('siciliacque')
            ? 'Siciliacque'
            : 'AICA';
export function latestReservoirs(data: ContextData) {
  const latest = data.reservoirs
    .map((r) => r.reference_date)
    .sort()
    .at(-1);
  return {
    referenceDate: latest ?? null,
    rows: data.reservoirs
      .filter((r) => r.reference_date === latest)
      .sort((a, b) => a.label_original.localeCompare(b.label_original, 'it')),
  };
}
export const fillRatio = (r: Reservoir) =>
  r.capacity_mcm ? Math.min(r.volume_mcm / r.capacity_mcm, 1) : null;
export const revokedIds = (data: ContextData) =>
  new Set(data.ordinances.map((o) => o.revokes_ordinance_id).filter(Boolean));
export const municipalityName = (istat: string) =>
  municipalities.find((m) => m.code === istat)?.name ?? istat;
export const municipalitySlug = (istat: string) =>
  municipalities.find((m) => m.code === istat)?.slug ?? '';
