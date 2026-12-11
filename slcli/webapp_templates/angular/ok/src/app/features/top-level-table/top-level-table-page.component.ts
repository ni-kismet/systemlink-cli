import { CommonModule } from '@angular/common';
import { AfterViewInit, Component, NgZone, OnDestroy, ViewChild } from '@angular/core';
import { NimbleBannerModule, NimbleButtonModule } from '@ni/nimble-angular';
import { NimbleIconAddModule, NimbleIconArrowRotateRightModule } from '@ni/nimble-angular';
import { NimbleTableDirective, NimbleTableModule } from '@ni/nimble-angular/table';
import { NimbleTableColumnTextModule } from '@ni/nimble-angular/table-column/text';
import { NimbleTableColumnDateTextModule } from '@ni/nimble-angular/table-column/date-text';
import { OkFvSearchInputModule } from '@ni/ok-angular/fv/search-input';
import { OkFvStickyHeaderModule } from '@ni/ok-angular/fv/sticky-header';
import { OkFvToolbarModule } from '@ni/ok-angular/fv/toolbar';
import { FvSearchInput } from '@ni/ok-components/dist/esm/fv/search-input';
import { OkFvSummaryPanelModule } from '@ni/ok-angular/fv/summary-panel';
import { OkFvSummaryPanelTileModule } from '@ni/ok-angular/fv/summary-panel-tile';

type DemoRecord = { id: string; name: string; createdBy: string; workspace: string; updated: number };
const names = ['Calibration overview', 'Production health', 'Asset inventory',
  'Test station utilization', 'Yield trend', 'Fixture maintenance', 'Firmware rollout', 'Operator training'];
const people = ['Alex Morgan', 'Sam Rivera', 'Jordan Lee', 'Taylor Chen'];
const workspaces = ['Validation', 'Manufacturing', 'Operations'];
const demoRecords: DemoRecord[] = Array.from({ length: 48 }, (_, index) => ({
  id: String(index + 1),
  name: index < names.length ? names[index] : `${names[index % names.length]} ${Math.floor(index / names.length) + 1}`,
  createdBy: people[index % people.length],
  workspace: workspaces[index % workspaces.length],
  updated: Date.parse('2026-12-03T14:30:00Z') - index * 5.5 * 60 * 60 * 1000,
}));

@Component({
  selector: 'sl-top-level-table-page',
  standalone: true,
  imports: [CommonModule, NimbleBannerModule, NimbleButtonModule, NimbleIconAddModule,
    NimbleIconArrowRotateRightModule, NimbleTableModule, NimbleTableColumnTextModule,
    NimbleTableColumnDateTextModule, OkFvSearchInputModule, OkFvSummaryPanelModule,
    OkFvSummaryPanelTileModule, OkFvStickyHeaderModule, OkFvToolbarModule],
  templateUrl: './top-level-table-page.component.html',
})
export class TopLevelTablePageComponent implements AfterViewInit, OnDestroy {
  @ViewChild(NimbleTableDirective) private table!: NimbleTableDirective<DemoRecord>;
  records = [...demoRecords];
  search = '';
  workspace = '';
  message = '';
  error = '';
  visible: DemoRecord[] = this.records;
  private active = true;
  private revision = 0;

  constructor(private readonly zone: NgZone) {}

  get tiles(): { value: string; label: string; count: string }[] {
    return [
      { value: '', label: $localize`All records`, count: String(this.records.length) },
      ...workspaces.map(name => ({
        value: name, label: name,
        count: String(this.records.filter(record => record.workspace === name).length),
      })),
    ];
  }

  ngAfterViewInit(): void { this.updateTable(); }
  trackTile(_: number, tile: { value: string }): string { return tile.value; }
  ngOnDestroy(): void { this.active = false; }

  filter(event: Event): void {
    if (event.target instanceof FvSearchInput) this.search = event.target.value;
    this.updateTable();
  }

  selectWorkspace(value: string): void {
    this.workspace = value;
    this.updateTable();
  }

  add(): void {
    const number = this.records.length + 1;
    this.records = [...this.records, {
      id: String(number), name: `New record ${number}`, createdBy: 'Demo user',
      workspace: 'Validation', updated: Date.now(),
    }];
    this.message = `Added New record ${number}.`;
    this.updateTable();
  }

  refresh(): void {
    this.records = [...demoRecords];
    this.message = $localize`Demo records reloaded.`;
    this.updateTable();
  }

  private updateTable(): void {
    const query = this.search.trim().toLocaleLowerCase();
    this.visible = this.records.filter(record =>
      (!this.workspace || record.workspace === this.workspace) &&
      [record.name, record.createdBy, record.workspace, new Date(record.updated).toLocaleString()]
        .some(value => value.toLocaleLowerCase().includes(query)));
    this.error = '';
    const revision = ++this.revision;
    void this.table.setData(this.visible).catch((error: unknown) => {
      if (this.active && revision === this.revision) {
        this.zone.run(() => { this.error = error instanceof Error ? error.message : String(error); });
      }
    });
  }
}
