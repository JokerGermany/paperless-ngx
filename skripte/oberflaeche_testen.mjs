// Bedient die Löschberechtigungen in einem echten Browser, aufgerufen von paket_testen.sh:
//   node oberflaeche_testen.mjs URL DOKUMENT_ID ORDNER_MIT_PLAYWRIGHT
// Vorher: Schalter aus, das Dokument „Vertrag“ gehört anna, ben darf es nur bearbeiten.
import { createRequire } from 'node:module'

const [, , url, dokument, srcUi] = process.argv
const { chromium } = createRequire(`${srcUi}/package.json`)('@playwright/test')

const browser = await chromium.launch({ channel: 'chrome', args: ['--no-sandbox'] })
const fehler = []

function erwarte(name, ist, soll) {
  if (ist !== soll) throw new Error(`${name}: ${ist} statt ${soll}`)
  console.log(`ok  Browser: ${name}`)
}

async function anmelden(name) {
  const context = await browser.newContext({ locale: 'de-DE', viewport: { width: 1400, height: 1000 } })
  const page = await context.newPage()
  page.setDefaultTimeout(30000)
  page.on('pageerror', (e) => fehler.push(`${name}: ${e.message}`))
  page.on('response', (r) => r.status() >= 500 && fehler.push(`${name}: ${r.status()} ${r.url()}`))
  await page.goto(`${url}/accounts/login/`)
  await page.fill('input[name=login]', name)
  await page.fill('input[name=password]', name)
  await page.click('button[type=submit]')
  await page.waitForSelector('pngx-app-frame')
  return page
}

async function speichern(page, pfad, knopf) {
  const [antwort] = await Promise.all([
    page.waitForResponse((r) => r.url().includes(pfad) && ['PATCH', 'PUT'].includes(r.request().method())),
    knopf.click(),
  ])
  return antwort.status()
}

async function loeschenMoeglich(page) {
  const geladen = page.waitForResponse((r) => r.url().includes(`/api/documents/${dokument}/?`))
  await page.goto(`${url}/documents/${dokument}/details`)
  await geladen
  await page.getByRole('heading', { name: 'Vertrag' }).first().waitFor()
  await page.waitForTimeout(1000)
  return page.locator('pngx-page-header button.btn-outline-danger').first().isEnabled()
}

try {
  const admin = await anmelden('admin')
  await admin.goto(`${url}/config`)
  const karte = admin.locator('.card', { hasText: 'Löschberechtigungen aktivieren' }).last()
  await karte.locator('input[type=checkbox]').click()
  const speichernKnopf = admin.locator('pngx-config button[type=submit]').last()
  erwarte('Schalter in der Konfiguration', await speichern(admin, '/api/config/', speichernKnopf), 200)

  const ben = await anmelden('ben')
  erwarte('ohne Löschrecht ist der Knopf gesperrt', await loeschenMoeglich(ben), false)

  const anna = await anmelden('anna')
  await anna.goto(`${url}/documents/${dokument}/permissions`)
  await anna.locator('pngx-permissions-form [formgroupname="delete"] [formcontrolname="users"] ng-select').click()
  await anna.locator('ng-dropdown-panel .ng-option', { hasText: 'ben' }).first().click()
  await anna.keyboard.press('Escape')
  const knopf = anna.locator('pngx-document-detail form button[type=submit]').last()
  erwarte('Löschrecht vergeben', await speichern(anna, `/api/documents/${dokument}/`, knopf), 200)

  erwarte('mit Löschrecht ist der Knopf frei', await loeschenMoeglich(ben), true)
  erwarte('Fehler in der Oberfläche', fehler.join('; '), '')
} catch (e) {
  console.error(`FEHLER im Browser: ${e.message}`, fehler)
  process.exitCode = 1
} finally {
  await browser.close()
}
