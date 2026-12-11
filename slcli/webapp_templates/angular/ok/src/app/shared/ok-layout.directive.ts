import { Directive } from '@angular/core';
import '@ni/ok-components/dist/esm/fv/toolbar';
import '@ni/ok-components/dist/esm/fv/sticky-header';
import '@ni/ok-components/dist/esm/fv/dashboard-card';

// Angular 20's OK package has no bindings for these layout-only elements.
@Directive({
  selector: 'ok-fv-toolbar, ok-fv-sticky-header, ok-fv-dashboard-card',
  standalone: true,
})
export class OkLayoutDirective {}
