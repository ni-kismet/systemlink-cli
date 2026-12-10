import { expect, test } from '@playwright/test';

const useHash: boolean = {{ROUTER_USE_HASH}};

test('master detail', async ({ page }) => {
  const errors: string[] = [];
  const onError = (error: Error) => errors.push(error.message);
  page.on('pageerror', onError);
  const assert = (condition: unknown, message: string) => expect(condition, message).toBeTruthy();
  try {
    await page.goto(useHash ? '/#/master-detail' : '/master-detail');
    const devices = page.getByRole('combobox', { name: 'Devices' });
    await devices.waitFor();
    assert(await page.getByRole('link', { name: 'Assets', exact: true }).count() === 0,
      'Assets navigation should be removed');
    await page.getByRole('heading', { name: 'NI-DAQ-001' }).waitFor();
    await devices.click();
    await page.getByRole('option', { name: /NI-SCOPE-002/ }).click();
    await page.getByRole('heading', { name: 'NI-SCOPE-002' }).waitFor();
    const location = page.getByRole('textbox', { name: 'Location' });
    assert(!(await location.isEditable()), 'Fields must start readonly');
    await page.getByRole('button', { name: 'Edit details' }).click();
    await location.fill('Review lab');
    await page.getByRole('button', { name: 'Save details' }).click();
    await page.getByRole('button', { name: 'Edit details' }).waitFor();
    await devices.click();
    await page.getByRole('option', { name: /NI-DMM-004/ }).click();
    await page.getByRole('heading', { name: 'NI-DMM-004' }).waitFor();
    await devices.click();
    await page.getByRole('option', { name: /NI-SCOPE-002/ }).click();
    await page.getByRole('heading', { name: 'NI-SCOPE-002' }).waitFor();
    await expect(location, 'Saved edits must survive selection changes').toHaveValue('Review lab');
    assert(errors.length === 0, errors.join('\n'));
  } finally {
    page.off('pageerror', onError);
  }
});
