import { NgModule } from '@angular/core';
import { RouterModule, Routes } from '@angular/router';
import { MasterDetailPageComponent } from './features/master-detail/master-detail-page.component';

const routes: Routes = [
  { path: '', pathMatch: 'full', loadComponent: () => import('./features/home/home-page.component').then(m => m.HomePageComponent) },
{{ANGULAR_OK_ROUTES}}
  { path: 'master-detail', component: MasterDetailPageComponent },
];

@NgModule({
  imports: [RouterModule.forRoot(routes, { useHash: {{ROUTER_USE_HASH}} })],
  exports: [RouterModule],
})
export class AppRoutingModule {}
