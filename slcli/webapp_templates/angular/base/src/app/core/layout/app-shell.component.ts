import { CommonModule } from '@angular/common';
import { Component } from '@angular/core';
import { RouterModule } from '@angular/router';
import { FormsModule } from '@angular/forms';
import { NimbleAnchorModule, NimbleSwitchModule } from '@ni/nimble-angular';
import { ThemeSyncService } from '../systemlink/theme-sync.service';

@Component({
  selector: 'sl-app-shell',
  standalone: true,
  imports: [CommonModule, RouterModule, FormsModule, NimbleAnchorModule, NimbleSwitchModule],
  templateUrl: './app-shell.component.html',
  styleUrl: './app-shell.component.scss',
})
export class AppShellComponent {
  readonly links = [
    { label: $localize`Overview`, route: '/' },
{{ANGULAR_OK_LINKS}}
    { label: $localize`Master Detail`, route: '/master-detail' },
  ];

  constructor(public readonly themeSync: ThemeSyncService) {}
}
