import { Component } from '@angular/core';

@Component({
  selector: 'sl-home-page',
  standalone: true,
  template: `
    <section class="example-page">
      <h1 i18n>SystemLink WebApp</h1>
      <p i18n>Angular and Nimble, ready for a hosted SystemLink workflow.</p>
      <p i18n>The example pages use in-memory demo data and make no server calls.</p>
    </section>
  `,
})
export class HomePageComponent {}
