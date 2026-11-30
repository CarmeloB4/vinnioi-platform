import { test, expect } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { readFileSync, existsSync, mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
const towns = JSON.parse(readFileSync('src/data/municipalities.json', 'utf8'));
const slug = (s: string) =>
  s
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-');
test('navigazione, ricerca comune e filtri', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByText('Modalità demo.', { exact: true })).toBeVisible();
  await page.getByLabel('Cerca un comune', { exact: true }).fill('Canicattì');
  await page.getByRole('button', { name: 'Cerca', exact: true }).click();
  await expect(page.locator('#town-list a:visible')).toHaveCount(1);
  await page.locator('#town-list a:visible').click();
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Canicattì');
  await page.goto('/dashboard/');
  await page.getByLabel('Comune', { exact: true }).selectOption('084041');
  await expect(page.locator('[data-event-id]:visible')).toHaveCount(1);
  await page.getByLabel('Fonte', { exact: true }).selectOption('siciliacque');
  await expect(page.locator('#filter-empty')).toBeVisible();
  await page.getByRole('button', { name: 'Azzera filtri' }).click();
  await expect(page.locator('[data-event-id]:visible')).toHaveCount(3);
});
test('tutti i 43 percorsi comunali sono presenti nella build', async ({ request }) => {
  for (const town of towns) {
    const response = await request.get('/comuni/' + slug(town.municipality) + '/');
    expect(response.status()).toBe(200);
    expect(await response.text()).toContain(town.municipality_istat_code);
  }
});
test('schede distinguono previsti, lavori completati e ripristini dichiarati', async ({ page }) => {
  await page.goto('/eventi/demo-programmato-sciacca/');
  await expect(page.getByText('Ripristino previsto', { exact: true })).toBeVisible();
  await page.goto('/interventi/demo-lavoro-completato-agrigento/');
  await expect(page.getByText(/Stato del lavoro: COMPLETATO/)).toBeVisible();
});
test('produzione senza dati non include fixture o download demo', async ({ page, request }) => {
  await page.goto('http://127.0.0.1:4174/');
  await expect(page.locator('body')).toHaveAttribute('data-mode', 'production');
  await expect(page.getByText('Stiamo preparando i primi dati pubblicabili')).toBeVisible();
  expect(await page.content()).not.toContain('Ripristino sintetico');
  expect(existsSync('dist/api/demo-events.json')).toBe(false);
  expect(existsSync('dist/eventi/demo-programmato-sciacca/index.html')).toBe(false);
  const sitemap = await request.get('http://127.0.0.1:4174/sitemap.xml');
  expect((await sitemap.text()).match(/\/comuni\//g)?.length).toBe(44);
});
test('contesto demo: invasi, clima, investimenti, ordinanze e indicatori sintetici', async ({
  page,
}) => {
  const sections = page.getByRole('navigation', { name: 'Sezioni di contesto' });
  await page.goto('/');
  await page.getByRole('link', { name: 'Risorse', exact: true }).click();
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Invasi e clima');
  await expect(page.getByText('Valori sintetici.', { exact: true })).toBeVisible();
  const reservoirs = page.locator('table').first().locator('tbody tr');
  await expect(reservoirs).toHaveCount(3);
  await expect(reservoirs.first()).toContainText('INVASO SINTETICO ALFA');
  await expect(reservoirs.first()).toContainText('62,5%');
  await expect(page.getByText('al lordo', { exact: true })).toBeVisible();
  await expect(page.getByText('58,0 (stima)')).toBeVisible();
  await sections.getByRole('link', { name: 'Investimenti', exact: true }).click();
  await expect(page.locator('article.panel')).toHaveCount(2);
  await expect(page.getByText('100% pagato')).toBeVisible();
  await sections.getByRole('link', { name: 'Ordinanze', exact: true }).click();
  await expect(page.locator('tbody tr')).toHaveCount(2);
  await expect(page.getByText('Revoca l’atto n. FIXTURE-1')).toBeVisible();
  await expect(page.getByText('Revoca presente nel registro')).toBeVisible();
  await sections.getByRole('link', { name: 'Indicatori', exact: true }).click();
  const licata = page.locator('tbody tr', { hasText: 'Licata' });
  await expect(licata).toContainText('0,20');
  // Senza popolazione il tasso resta vuoto, non zero.
  await expect(page.locator('tbody tr', { hasText: 'Agrigento' }).locator('td').nth(1)).toHaveText(
    '—',
  );
  await page.goto('/comuni/licata/');
  await expect(page.getByRole('heading', { name: 'Contesto del comune' })).toBeVisible();
  await expect(page.getByText('revoca presente nel registro')).toBeVisible();
});
test('contesto in produzione: stato vuoto, nessun valore sintetico o download demo', async ({
  page,
  request,
}) => {
  for (const path of ['/risorse/', '/investimenti/', '/ordinanze/', '/indicatori/']) {
    await page.goto('http://127.0.0.1:4174' + path);
    await expect(page.locator('.empty').first()).toBeVisible();
    const html = await page.content();
    expect(html).not.toContain('SINTETIC');
    expect(html).not.toContain('sintetic');
    expect(html).not.toContain('FIXTURE');
  }
  await page.goto('http://127.0.0.1:4174/comuni/licata/');
  await expect(page.getByText('Nessuna ordinanza nel registro.')).toBeVisible();
  expect(existsSync('dist/api/demo-context.json')).toBe(false);
  expect(existsSync('dist/api/context.json')).toBe(false);
  const sitemap = await (await request.get('http://127.0.0.1:4174/sitemap.xml')).text();
  for (const path of ['/risorse/', '/investimenti/', '/ordinanze/', '/indicatori/'])
    expect(sitemap).toContain(`https://vinnioi.it${path}`);
});
test('mappa: selezione accessibile e caricamento senza servizi esterni', async ({
  page,
  browserName,
}) => {
  await page.goto('/mappa/');
  await page.getByLabel('Seleziona un comune').selectOption('084021');
  await expect(page.locator('#map-status')).toContainText('Licata');
  await page.getByRole('button', { name: 'Attiva mappa interattiva' }).click();
  await expect(page.locator('#map-status')).not.toContainText('Caricamento della mappa…', {
    timeout: 15000,
  });
  if (browserName !== 'chromium' && (await page.locator('#activate-map').isVisible())) {
    await expect(page.locator('#map-status')).toContainText('non è disponibile');
  } else {
    await expect(page.locator('#map canvas')).toBeVisible();
    await expect(page.locator('#map-status')).toContainText('Licata');
  }
  await expect(page.locator('#map-alternative a')).toHaveCount(43);
});
test('accessibilità automatica sui percorsi principali', async ({ page }) => {
  for (const path of [
    '/',
    '/dashboard/',
    '/comuni/',
    '/comuni/licata/',
    '/mappa/',
    '/opendata/',
    '/metodologia/',
    '/risorse/',
    '/investimenti/',
    '/ordinanze/',
    '/indicatori/',
  ]) {
    await page.goto(path);
    const result = await new AxeBuilder({ page })
      .withTags(['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa'])
      .analyze();
    expect(result.violations, JSON.stringify(result.violations, null, 2)).toEqual([]);
  }
});
test('mobile, tastiera e screenshot', async ({ page, browserName }) => {
  const folder = resolve('../../docs/screenshots');
  mkdirSync(folder, { recursive: true });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto('/');
  if (browserName === 'chromium')
    await page.screenshot({ path: resolve(folder, 'phase4-demo-desktop.png'), fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/');
  await expect(page.getByRole('button', { name: 'Menu', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Menu', exact: true }).click();
  await expect(page.getByRole('link', { name: 'Dashboard', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Menu', exact: true }).click();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  if (browserName === 'chromium')
    await page.screenshot({ path: resolve(folder, 'phase4-demo-mobile.png'), fullPage: true });
  await page.goto('http://127.0.0.1:4174/');
  if (browserName === 'chromium')
    await page.screenshot({
      path: resolve(folder, 'phase4-production-mobile.png'),
      fullPage: true,
    });
  await page.setViewportSize({ width: 1440, height: 1000 });
  if (browserName === 'chromium')
    await page.screenshot({
      path: resolve(folder, 'phase4-production-desktop.png'),
      fullPage: true,
    });
  await page.goto('/');
  await page.keyboard.press(browserName === 'webkit' ? 'Alt+Tab' : 'Tab');
  await expect(page.getByRole('link', { name: 'Vai al contenuto' })).toBeFocused();
});

test('errore geometrie conserva elenco e possibilità di riprovare', async ({ page }) => {
  await page.route('**/data/municipalities.geojson', (route) =>
    route.fulfill({ status: 503, body: '' }),
  );
  await page.goto('/mappa/');
  await page.getByRole('button', { name: 'Attiva mappa interattiva' }).click();
  await expect(page.locator('#map-status')).toContainText('non è disponibile');
  await expect(page.getByRole('button', { name: 'Riprova a caricare la mappa' })).toBeEnabled();
  await expect(page.locator('#map-alternative a')).toHaveCount(43);
});

test('CSP di produzione consente navigazione e mappa senza script inline eseguibili', async ({
  page,
}) => {
  const headers = readFileSync('public/_headers', 'utf8');
  const policy = headers
    .split('Content-Security-Policy: ')[1]
    .split('\n')[0]
    .replace('; upgrade-insecure-requests', '');
  const violations: string[] = [];
  await page.addInitScript(() => {
    (window as any).__csp = [];
    document.addEventListener('securitypolicyviolation', (e) =>
      (window as any).__csp.push(e.violatedDirective),
    );
  });
  await page.route('**/*', async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      headers: { ...response.headers(), 'Content-Security-Policy': policy },
    });
  });
  await page.goto('/dashboard/');
  await page.getByLabel('Comune', { exact: true }).selectOption('084041');
  await expect(page.locator('[data-event-id]:visible')).toHaveCount(1);
  await page.goto('/mappa/');
  await page.getByRole('button', { name: 'Attiva mappa interattiva' }).click();
  await expect(page.locator('#map-status')).not.toContainText('Caricamento della mappa…', {
    timeout: 15000,
  });
  violations.push(...(await page.evaluate(() => (window as any).__csp)));
  expect(violations).toEqual([]);
});
