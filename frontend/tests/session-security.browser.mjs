import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';

const required = ['PLAYWRIGHT_MODULE', 'MDE_BROWSER_ORIGIN', 'MDE_TEST_EMAIL', 'MDE_TEST_PASSWORD'];
for (const key of required) assert.ok(process.env[key], `Set ${key} for a disposable synthetic workspace.`);
const { chromium } = await import(pathToFileURL(process.env.PLAYWRIGHT_MODULE).href);
const origin = process.env.MDE_BROWSER_ORIGIN;
const browser = await chromium.launch({
  executablePath: process.env.CHROMIUM_BINARY || undefined,
});

try {
  const page = await browser.newPage();
  const navigation = page.getByRole('navigation', { name: 'Examination workspace' });
  const signIn = page.getByRole('button', { name: 'Sign in', exact: true });
  const workspacePath = '/api/workspace';
  const matchedResponse = (path) => page.waitForResponse(response =>
    new URL(response.url()).pathname === path);
  let workspaceRequests = 0;
  let loginRequests = 0;
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (path === workspacePath) workspaceRequests++;
    if (path === '/api/auth/login') loginRequests++;
  });

  async function login(password) {
    await page.getByLabel('Email address').fill(process.env.MDE_TEST_EMAIL);
    await page.getByLabel('Password', { exact: true }).fill(password);
    const [response] = await Promise.all([matchedResponse('/api/auth/login'), signIn.click()]);
    assert.ok((await response.request().allHeaders())['x-csrf-token']);
    return response.status();
  }

  async function assertPollingStopped() {
    const afterSignInForm = workspaceRequests;
    await page.waitForTimeout(4300);
    assert.equal(workspaceRequests, afterSignInForm, 'workspace polling continued after session teardown');
    assert.equal(await navigation.count(), 0, 'protected workspace is still mounted');
  }

  await page.goto(origin + '/dashboard');
  await signIn.waitFor();
  assert.equal(await page.getByRole('button', { name: 'Create an account' }).count(), 0);
  assert.equal(await login('deliberately incorrect fixture password'), 401);
  await page.getByRole('alert').filter({ hasText: 'Email or password is incorrect.' }).waitFor();
  assert.equal(await login(process.env.MDE_TEST_PASSWORD), 200);
  await page.getByRole('heading', { name: 'Dashboard', exact: true }).waitFor();
  assert.equal(loginRequests, 2, 'failed sign-in caused an automatic authentication retry');
  const cookie = (await page.context().cookies()).find(item => item.name === 'mde_session');
  assert.ok(cookie?.httpOnly && cookie.sameSite === 'Strict');
  assert.equal(cookie.secure, origin.startsWith('https:'));
  assert.equal(await page.evaluate(() => document.cookie.includes('mde_session')), false);

  await page.reload();
  await page.getByRole('heading', { name: 'Dashboard', exact: true }).waitFor();
  const stages = [
    ['intake', 'Intake'], ['medical-triage', 'Medical Triage'], ['scheduling', 'Scheduling'],
    ['clinical-evaluation', 'Clinical Evaluation'], ['internal-qa', 'Internal QA'],
    ['va-delivery-review', 'VA Delivery & Review'],
  ];
  for (const [path, name] of stages) {
    await navigation.getByRole('link', { name, exact: true }).click();
    await page.waitForURL(`${origin}/${path}`);
    await page.getByRole('heading', { name: new RegExp(`^${name}$`, 'i'), level: 1 }).waitFor();
  }
  assert.equal(await page.evaluate(async () => {
    const response = await fetch('/api/auth/activity', { method: 'POST' });
    return response.status;
  }), 403, 'a direct write without CSRF succeeded');

  await page.waitForTimeout(1200);
  const [activity] = await Promise.all([
    matchedResponse('/api/auth/activity'),
    page.keyboard.press('Shift'),
  ]);
  assert.equal(activity.status(), 200);
  const pollsBeforeExpiry = workspaceRequests;
  await page.getByRole('status').filter({ hasText: 'Your session ended.' }).waitFor({ timeout: 25000 });
  await signIn.waitFor();
  assert.ok(workspaceRequests > pollsBeforeExpiry, 'normal passive polling was not exercised');
  await assertPollingStopped();
  assert.equal(loginRequests, 2, 'expired session caused an automatic login attempt');

  assert.equal(await login(process.env.MDE_TEST_PASSWORD), 200);
  await navigation.waitFor();
  await page.getByRole('button', { name: 'User account' }).click();
  const [logout] = await Promise.all([
    matchedResponse('/api/auth/logout'),
    page.getByRole('button', { name: 'Sign out' }).click(),
  ]);
  assert.equal(logout.status(), 200);
  await signIn.waitFor();
  assert.ok(!(await page.context().cookies()).some(item => ['mde_session', 'mde_csrf_nonce'].includes(item.name)));
  await assertPollingStopped();
  console.log('Passed browser checks for all six stages, sign-in, restoration, activity, idle expiry, CSRF, and sign-out.');
} finally {
  await browser.close();
}
