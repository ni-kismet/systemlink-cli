import { APP_BASE_HREF, CommonModule } from '@angular/common';
import { NgModule } from '@angular/core';
import { FormsModule } from '@angular/forms';
import {
  NimbleBannerModule,
  NimbleButtonModule,
  NimbleSwitchModule,
  NimbleTextAreaModule,
  NimbleTextFieldModule,
} from '@ni/nimble-angular';
import { NimbleChipModule } from '@ni/nimble-angular/chip';
{{ANGULAR_MASTER_IMPORTS}}
import { AppRoutingModule } from './app-routing.module';
import { MasterDetailPageComponent } from './features/master-detail/master-detail-page.component';
import { EmptyStateComponent } from './shared/components/empty-state.component';

@NgModule({
  declarations: [MasterDetailPageComponent, EmptyStateComponent],
  imports: [
    CommonModule, FormsModule, AppRoutingModule, NimbleBannerModule,
    NimbleButtonModule, NimbleSwitchModule, NimbleTextAreaModule, NimbleTextFieldModule,
    NimbleChipModule, {{ANGULAR_MASTER_MODULES}},
  ],
  providers: [{ provide: APP_BASE_HREF, useValue: '/' }],
})
export class AppModule {}
