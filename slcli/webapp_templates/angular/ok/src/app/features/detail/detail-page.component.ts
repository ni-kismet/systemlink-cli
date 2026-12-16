import { CommonModule, formatDate, formatNumber, formatPercent } from '@angular/common';
import { AfterViewInit, Component, ElementRef, LOCALE_ID, NgZone, OnDestroy, QueryList, ViewChild, ViewChildren, inject } from '@angular/core';
import { NimbleBannerModule, NimbleButtonModule, NimbleTabModule, NimbleTabPanelModule, NimbleTabsModule } from '@ni/nimble-angular';
import { NimbleTableDirective, NimbleTableModule } from '@ni/nimble-angular/table';
import { NimbleTableColumnTextModule } from '@ni/nimble-angular/table-column/text';
import { NimbleTableColumnDateTextModule } from '@ni/nimble-angular/table-column/date-text';
import { NimbleRichTextEditorDirective, NimbleRichTextEditorModule } from '@ni/nimble-angular/rich-text/editor';
import { NimbleRichTextViewerModule } from '@ni/nimble-angular/rich-text/viewer';
import { OkFvSearchInputModule } from '@ni/ok-angular/fv/search-input';
import { OkFvDashboardCardModule } from '@ni/ok-angular/fv/dashboard-card';
import { OkFvToolbarModule } from '@ni/ok-angular/fv/toolbar';
import { FvSearchInput } from '@ni/ok-components/dist/esm/fv/search-input';
import { barY, defineChart, lineY } from '@tanstack/charts';
import { mountChart } from '@tanstack/charts/dom';
import { scaleBand } from '@tanstack/charts/scales/band';
import { scaleLinear } from '@tanstack/charts/scales/linear';
import { tooltip } from '@tanstack/charts/tooltip';

type Resource = { id: string; name: string; type: string; status: string; updated: number };
type Comment = { id: number; author: string; posted: number; markdown: string };
const now = Date.parse('2026-12-03T14:30:00Z');
const hour = 60 * 60 * 1000;
const resources: Resource[] = [
  ['PXIe-1092 chassis', 'System', 'Connected'],
  ['PXIe-4139 SMU', 'Asset', 'Calibrated'],
  ['PXIe-5171 oscilloscope', 'Asset', 'Calibration due'],
  ['Calibration sequence v4', 'Test program', 'Released'],
  ['Thermal fixture A', 'Fixture', 'In use'],
  ['Calibration report.pdf', 'File', 'Uploaded'],
  ['Nightly calibration', 'Routine', 'Enabled'],
  ['Reference DMM', 'Asset', 'Calibrated'],
].map(([name, type, status], index) => ({ id: String(index + 1), name, type, status, updated: now - index * 9 * hour }));

@Component({
  selector: 'sl-detail-page',
  standalone: true,
  imports: [CommonModule, NimbleBannerModule, NimbleButtonModule, NimbleTabModule,
    NimbleTabPanelModule, NimbleTabsModule, NimbleTableModule, NimbleTableColumnTextModule,
    NimbleTableColumnDateTextModule, NimbleRichTextEditorModule, NimbleRichTextViewerModule,
    OkFvSearchInputModule, OkFvDashboardCardModule, OkFvToolbarModule],
  templateUrl: './detail-page.component.html',
})
export class DetailPageComponent implements AfterViewInit, OnDestroy {
  @ViewChild(NimbleTableDirective) private table!: NimbleTableDirective<Resource>;
  @ViewChild(NimbleRichTextEditorDirective) private editor!: NimbleRichTextEditorDirective;
  @ViewChildren('chart') private charts!: QueryList<ElementRef<HTMLElement>>;
  readonly now = now;
  private readonly locale = inject(LOCALE_ID);
  readonly metadata = [
    ['Status', 'Active'], ['Owner', 'Alex Morgan'], ['Workspace', 'Validation'],
    ['Updated', formatDate(now, 'short', this.locale)],
  ];
  readonly metrics = [
    { title: $localize`Pass rate`, value: formatPercent(0.942, this.locale, '1.1-1'),
      caption: $localize`Up 1.8 points this week`, kind: 'line',
      values: [90.1, 91.4, 90.8, 92.6, 93.0, 92.4, 94.2],
      label: $localize`Pass rate trend: 90.1% to 94.2% over 7 days` },
    { title: $localize`Tests run`, value: formatNumber(1284, this.locale), caption: $localize`Last 7 days`, kind: 'bar',
      values: [152, 188, 171, 205, 196, 160, 212], label: $localize`Daily tests run: 152 to 212 over 7 days` },
    { title: $localize`Mean duration`, value: $localize`${4}:minutes:m ${12}:seconds:s`,
      caption: $localize`Down 18s from last week`, kind: 'line',
      values: [290, 284, 271, 268, 262, 259, 252],
      label: $localize`Mean duration trend: 4m 50s to 4m 12s over 7 days` },
    { title: $localize`Open issues`, value: formatNumber(7, this.locale), caption: $localize`3 high, 4 low severity`, kind: 'bar',
      values: [3, 4], label: $localize`Open issues by severity: 3 high, 4 low` },
  ];
  comments: Comment[] = [
    { id: 1, author: 'Alex Morgan', posted: now - 26 * hour,
      markdown: 'Kicked off the **nightly calibration** run on the PXIe-1092 chassis.' },
    { id: 2, author: 'Sam Rivera', posted: now - 3 * hour,
      markdown: 'The oscilloscope is due soon:\n\n1. Book the reference DMM\n2. Rerun *step 4*' },
  ];
  search = '';
  empty = true;
  error = '';
  visible = resources;
  private active = true;
  private revision = 0;
  private chartHosts: { destroy(): void }[] = [];

  constructor(private readonly zone: NgZone) {}

  ngAfterViewInit(): void {
    this.updateTable();
    this.charts.forEach((element, index) => {
      const metric = this.metrics[index];
      const labels = metric.values.length === 2
        ? [$localize`High`, $localize`Low`]
        : [$localize`Mon`, $localize`Tue`, $localize`Wed`, $localize`Thu`, $localize`Fri`, $localize`Sat`, $localize`Sun`];
      const rows = metric.values.map((value, day) => ({ day: labels[day], value }));
      const channels = { x: 'day', y: 'value', color: () => 'Value' } as const;
      this.chartHosts.push(mountChart(element.nativeElement, {
        ariaLabel: metric.label, height: 120,
        definition: defineChart({
          marks: [metric.kind === 'bar' ? barY(rows, { ...channels, inset: 8 }) : lineY(rows, { ...channels, points: true })],
          scales: { x: { scale: scaleBand }, y: { scale: scaleLinear, nice: true, grid: true } },
          focus: 'group-x', tooltip,
        }),
      }));
    });
  }

  filter(event: Event): void {
    if (event.target instanceof FvSearchInput) this.search = event.target.value;
    this.updateTable();
  }

  updateEditor(): void {
    this.empty = this.editor.empty;
  }

  post(): void {
    if (this.editor.empty) return;
    this.comments = [...this.comments, { id: Date.now(), author: 'Demo user',
      posted: Date.now(), markdown: this.editor.getMarkdown() }];
    this.editor.setMarkdown('');
    this.empty = true;
  }

  ngOnDestroy(): void {
    this.active = false;
    this.chartHosts.forEach(host => host.destroy());
  }

  private updateTable(): void {
    const query = this.search.trim().toLocaleLowerCase();
    this.visible = resources.filter(resource =>
      [resource.name, resource.type, resource.status, new Date(resource.updated).toLocaleString()]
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
