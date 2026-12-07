export default async function (page) {
  const errors = [];
  const onError = error => errors.push(error.message);
  page.on('pageerror', onError);
  const assert = (condition, message) => { if (!condition) throw new Error(message); };
  try {
    await page.goto(page.url().split(/[?#]/)[0] + '#/master-detail');
    const filter = page.getByRole('combobox', { name: 'Filter devices...' });
    await filter.waitFor();
    assert(await page.locator('.master-detail__master input').count() === 1,
      'Master Detail must have one search field');
    assert(await page.getByRole('link', { name: 'Assets', exact: true }).count() === 0,
      'Assets navigation should be removed');
    await page.getByRole('option', { name: /NI-SCOPE-002/ }).click();
    await page.getByRole('heading', { name: 'NI-SCOPE-002' }).waitFor();
    await page.getByRole('button', { name: 'Edit details' }).click();
    const location = page.getByRole('textbox', { name: 'Location' });
    await location.fill('Review lab');
    await page.getByRole('button', { name: 'Save details' }).click();
    await filter.fill('Review lab');
    await page.getByRole('heading', { name: 'NI-SCOPE-002' }).waitFor();
    assert(await page.getByRole('option').count() === 1, 'Search must include edited location');
    await filter.fill('no-match');
    await page.getByText('Adjust the filter or add a real device query to populate this pattern.').waitFor();
    await page.waitForFunction(() => document.querySelector('.master-detail__toolbar nimble-button')?.disabled);
    await filter.fill('Lab A');
    await page.getByRole('heading', { name: 'NI-DAQ-001' }).waitFor();
    await filter.press('ArrowDown');
    await page.getByRole('heading', { name: 'NI-DMM-004' }).waitFor();
    assert(errors.length === 0, errors.join('\n'));
    return 'Passed: one search field, no Assets link, selection, editing, search, empty state, and keyboard navigation.';
  } finally {
    page.off('pageerror', onError);
  }
}
