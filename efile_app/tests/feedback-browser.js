const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const {
    chromium,
    expect
} = require('@playwright/test');
const {
    default: AxeBuilder
} = require('@axe-core/playwright');

(async () => {
    const config = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
    fs.mkdirSync(config.evidence, {
        recursive: true
    });
    const browser = await chromium.launch();
    try {
        const context = await browser.newContext({
            viewport: {
                width: 1280,
                height: 1000
            }
        });
        await context.addCookies([{
            name: 'sessionid',
            value: config.cookie,
            url: config.baseUrl
        }]);
        const page = await context.newPage();
        const errors = [];
        page.on('pageerror', error => errors.push(error.message));
        const shot = name => page.screenshot({
            path: path.join(config.evidence, name + '.png'),
            fullPage: true
        });
        await page.goto(config.baseUrl + config.confirmation);
        const form = page.locator('[data-feedback-form]');
        await expect(form).toBeVisible();
        await expect(page.locator('select[name="page"]')).toHaveCount(0);
        assert.ok(await page.locator('.confirmation-actions').evaluate(el => Boolean(el.compareDocumentPosition(document.querySelector('[data-inline-feedback]')) & Node.DOCUMENT_POSITION_FOLLOWING)));
        for (const width of [1280, 390]) {
            await page.setViewportSize({
                width,
                height: 1000
            });
            assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
            const audit = await new AxeBuilder({
                page
            }).withTags(['wcag2a', 'wcag2aa', 'wcag21aa']).analyze();
            assert.deepEqual(audit.violations.map(v => v.id), []);
            await shot('confirmation-feedback-' + width);
        }
        await form.getByRole('radio', {
            name: 'Easy',
            exact: true
        }).check();
        await form.getByLabel('What worked well, or what could we improve?').fill('Synthetic feedback: clear next steps.');
        // A dropped request must preserve the form so the user can retry.
        await page.route('**/feedback/?source=filing_confirmation', route => route.abort(), {
            times: 1
        });
        await form.getByRole('button', {
            name: 'Send feedback'
        }).click();
        await expect(page.locator('[data-feedback-failure]')).toBeVisible();
        await expect(form.getByLabel('What worked well, or what could we improve?')).toHaveValue('Synthetic feedback: clear next steps.');
        await form.locator('[name="token"]').evaluate((el, token) => {
            el.value = token;
        }, config.expired);
        await form.getByRole('button', {
            name: 'Send feedback'
        }).click();
        await expect(form.locator('[data-feedback-errors]')).toBeVisible();
        await expect(form.getByRole('radio', {
            name: 'Easy',
            exact: true
        })).toBeChecked();
        await expect(form.getByLabel('What worked well, or what could we improve?')).toHaveValue('Synthetic feedback: clear next steps.');
        await shot('inline-feedback-expired');
        await form.getByRole('button', {
            name: 'Send feedback'
        }).click();
        await expect(page.locator('[data-feedback-success]')).toBeVisible();
        await expect(page).toHaveURL(config.baseUrl + config.confirmation);
        await expect(page.getByRole('link', {
            name: 'View filing status',
            exact: true
        })).toBeVisible();
        await shot('inline-feedback-saved');
        await page.goto(config.baseUrl + config.detail);
        await expect(form).toBeVisible();
        await form.getByRole('radio', {
            name: 'Very easy',
            exact: true
        }).check();
        await shot('status-feedback-mobile');
        await form.getByRole('button', {
            name: 'Send feedback'
        }).click();
        await expect(page.locator('[data-feedback-success]')).toBeVisible();
        await expect(page).toHaveURL(config.baseUrl + config.detail);
        await page.goto(config.baseUrl + config.about);
        const popup = context.waitForEvent('page');
        await page.getByRole('link', {
            name: 'Give feedback (opens a new tab)'
        }).click();
        const feedback = await popup;
        await expect(feedback.getByRole('heading', {
            name: 'Give feedback',
            exact: true
        })).toBeVisible();
        await expect(feedback.locator('select')).toHaveCount(0);
        await feedback.getByRole('radio', {
            name: 'Neither easy nor difficult',
            exact: true
        }).check();
        await feedback.getByLabel('What worked well, or what could we improve?').fill('Synthetic footer feedback.');
        await feedback.screenshot({
            path: path.join(config.evidence, 'footer-feedback-mobile.png'),
            fullPage: true
        });
        await feedback.getByRole('button', {
            name: 'Send feedback'
        }).click();
        await expect(feedback.getByRole('heading', {
            name: 'Thank you for your feedback'
        })).toBeVisible();
        await expect(page).toHaveURL(config.baseUrl + config.about);
        assert.deepEqual(errors, []);
        console.log('Confirmation and status inline feedback, network and expiry retry, footer popup, source attribution, and accessibility passed.');
    } finally {
        await browser.close();
    }
})().catch(error => {
    console.error(error);
    process.exit(1);
});