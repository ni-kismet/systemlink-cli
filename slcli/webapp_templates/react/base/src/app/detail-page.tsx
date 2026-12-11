import * as React from "react";
import { createComponent } from "@lit/react";
import { FvDashboardCard } from "@ni/ok-components/dist/esm/fv/dashboard-card";
import { FvToolbar } from "@ni/ok-components/dist/esm/fv/toolbar";
import { FvSearchInput } from "@ni/ok-components/dist/esm/fv/search-input";
import { barY, defineChart, lineY } from "@tanstack/charts";
import { Chart } from "@tanstack/charts/react";
import { scaleBand } from "@tanstack/charts/scales/band";
import { scaleLinear } from "@tanstack/charts/scales/linear";
import { tooltip } from "@tanstack/charts/tooltip";
import { NimbleBanner } from "@ni/nimble-react/banner";
import { NimbleButton } from "@ni/nimble-react/button";
import { NimbleRichTextEditor } from "@ni/nimble-react/rich-text/editor";
import type { RichTextEditor } from "@ni/nimble-react/rich-text/editor";
import { NimbleRichTextViewer } from "@ni/nimble-react/rich-text/viewer";
import { NimbleTab } from "@ni/nimble-react/tab";
import { NimbleTabPanel } from "@ni/nimble-react/tab-panel";
import { NimbleTabs } from "@ni/nimble-react/tabs";
import { NimbleTable, fromTableRef } from "@ni/nimble-react/table";
import type { Table } from "@ni/nimble-react/table";
import { NimbleTableColumnText } from "@ni/nimble-react/table-column/text";
import { NimbleTableColumnDateText } from "@ni/nimble-react/table-column/date-text";

const DashboardCard = createComponent({
  react: React,
  tagName: "ok-fv-dashboard-card",
  elementClass: FvDashboardCard,
});
const Toolbar = createComponent({
  react: React,
  tagName: "ok-fv-toolbar",
  elementClass: FvToolbar,
});
const SearchInput = createComponent({
  react: React,
  tagName: "ok-fv-search-input",
  elementClass: FvSearchInput,
});

type Resource = { id: string; name: string; type: string; status: string; updated: number };
type Comment = { id: number; author: string; posted: number; markdown: string };

const now = Date.parse("2026-12-03T14:30:00Z");
const hour = 60 * 60 * 1000;
const resources: Resource[] = [
  ["PXIe-1092 chassis", "System", "Connected"],
  ["PXIe-4139 SMU", "Asset", "Calibrated"],
  ["PXIe-5171 oscilloscope", "Asset", "Calibration due"],
  ["Calibration sequence v4", "Test program", "Released"],
  ["Thermal fixture A", "Fixture", "In use"],
  ["Calibration report.pdf", "File", "Uploaded"],
  ["Nightly calibration", "Routine", "Enabled"],
  ["Reference DMM", "Asset", "Calibrated"],
].map(([name, type, status], index) => ({
  id: String(index + 1),
  name,
  type,
  status,
  updated: now - index * 9 * hour,
}));
const initialComments: Comment[] = [
  {
    id: 1,
    author: "Alex Morgan",
    posted: now - 26 * hour,
    markdown: "Kicked off the **nightly calibration** run on the PXIe-1092 chassis.",
  },
  {
    id: 2,
    author: "Sam Rivera",
    posted: now - 3 * hour,
    markdown: "The oscilloscope is due soon:\n\n1. Book the reference DMM\n2. Rerun *step 4*",
  },
];

const days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const series = (values: number[], labels = days): ChartRow[] =>
  values.map((value, index) => ({ day: labels[index], value }));
type ChartRow = { day: string; value: number };

function MetricChart({
  rows,
  kind,
  label,
}: {
  rows: ChartRow[];
  kind: "line" | "bar";
  label: string;
}): React.JSX.Element {
  const channels = { x: "day", y: "value", color: () => "Value" } as const;
  return (
    <Chart
      className="nimble-tanstack-chart detail__chart"
      ariaLabel={label}
      height={120}
      definition={defineChart({
        marks: [
          kind === "bar"
            ? barY(rows, { ...channels, inset: 8 })
            : lineY(rows, { ...channels, points: true }),
        ],
        scales: { x: { scale: scaleBand }, y: { scale: scaleLinear, nice: true, grid: true } },
        focus: "group-x",
        tooltip,
      })}
    />
  );
}

const metrics = [
  {
    title: "Pass rate",
    value: "94.2%",
    caption: "Up 1.8 points this week",
    chart: (
      <MetricChart
        kind="line"
        rows={series([90.1, 91.4, 90.8, 92.6, 93.0, 92.4, 94.2])}
        label="Pass rate trend: 90.1% to 94.2% over 7 days"
      />
    ),
  },
  {
    title: "Tests run",
    value: "1,284",
    caption: "Last 7 days",
    chart: (
      <MetricChart
        kind="bar"
        rows={series([152, 188, 171, 205, 196, 160, 212])}
        label="Daily tests run: 152 to 212 over 7 days"
      />
    ),
  },
  {
    title: "Mean duration",
    value: "4m 12s",
    caption: "Down 18s from last week",
    chart: (
      <MetricChart
        kind="line"
        rows={series([290, 284, 271, 268, 262, 259, 252])}
        label="Mean duration trend: 4m 50s to 4m 12s over 7 days"
      />
    ),
  },
  {
    title: "Open issues",
    value: "7",
    caption: "3 high, 4 low severity",
    chart: (
      <MetricChart
        kind="bar"
        rows={series([3, 4], ["High", "Low"])}
        label="Open issues by severity: 3 high, 4 low"
      />
    ),
  },
];

/** A demo detail page with a hero card, overview charts, resources, and comments. */
export default function DetailPage(): React.JSX.Element {
  const table = React.useRef<Table<Resource>>(null);
  const editor = React.useRef<RichTextEditor>(null);
  const [comments, setComments] = React.useState(initialComments);
  const [empty, setEmpty] = React.useState(true);
  const [error, setError] = React.useState("");
  const [search, setSearch] = React.useState("");
  const visibleResources = React.useMemo(() => {
    const query = search.trim().toLocaleLowerCase();
    return resources.filter((resource) =>
      [
        resource.name,
        resource.type,
        resource.status,
        new Date(resource.updated).toLocaleString(),
      ].some((value) => value.toLocaleLowerCase().includes(query)),
    );
  }, [search]);

  React.useEffect(() => {
    let active = true;
    setError("");
    table.current?.setData(visibleResources).catch((reason: unknown) => {
      if (active) setError(reason instanceof Error ? reason.message : String(reason));
    });
    return () => {
      active = false;
    };
  }, [visibleResources]);

  const post = (): void => {
    const current = editor.current;
    if (!current || current.empty) return;
    setComments([
      ...comments,
      { id: Date.now(), author: "Demo user", posted: Date.now(), markdown: current.getMarkdown() },
    ]);
    current.setMarkdown("");
    setEmpty(true);
  };

  return (
    <section className="detail">
      <DashboardCard
        className="detail__hero"
        layout="hero"
        corners="square"
        role="region"
        aria-labelledby="detail-title"
      >
        <span slot="context">Calibration</span>
        <h1 slot="title" id="detail-title">
          Calibration overview
        </h1>
        <p slot="subtitle">
          Demo data only. Tracks calibration runs, resources, and team notes for the Validation lab.
        </p>
        <dl>
          {[
            ["Status", "Active"],
            ["Owner", "Alex Morgan"],
            ["Workspace", "Validation"],
            ["Updated", new Date(now).toLocaleString()],
          ].map(([term, value]) => (
            <div key={term}>
              <dt>{term}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
      </DashboardCard>
      <NimbleTabs>
        <NimbleTab>Overview</NimbleTab>
        <NimbleTab>Resources</NimbleTab>
        <NimbleTab>Comments ({comments.length})</NimbleTab>
        <NimbleTabPanel>
          <div className="detail__metrics">
            {metrics.map(({ title, value, caption, chart }) => (
              <DashboardCard key={title}>
                <h2 slot="context">{title}</h2>
                <p slot="title" className="detail__metric">
                  {value}
                </p>
                <p slot="subtitle" className="detail__caption">
                  {caption}
                </p>
                {chart}
              </DashboardCard>
            ))}
          </div>
        </NimbleTabPanel>
        <NimbleTabPanel>
          <Toolbar aria-label="Resource actions">
            <SearchInput
              slot="end"
              appearance="underline"
              aria-label="Search resources"
              placeholder="Search resources"
              value={search}
              onInput={(event) => {
                if (event.currentTarget instanceof FvSearchInput) {
                  setSearch(event.currentTarget.value);
                }
              }}
            />
          </Toolbar>
          {error && (
            <NimbleBanner open severity="error" role="alert">
              {error}
            </NimbleBanner>
          )}
          {visibleResources.length === 0 && <p role="status">No resources match the search.</p>}
          <NimbleTable ref={fromTableRef(table)} idFieldName="id" aria-label="Resources">
            <NimbleTableColumnText fieldName="name">Name</NimbleTableColumnText>
            <NimbleTableColumnText fieldName="type">Type</NimbleTableColumnText>
            <NimbleTableColumnText fieldName="status">Status</NimbleTableColumnText>
            <NimbleTableColumnDateText fieldName="updated">Updated</NimbleTableColumnDateText>
          </NimbleTable>
        </NimbleTabPanel>
        <NimbleTabPanel>
          <ol className="detail__comments" aria-label="Comments">
            {comments.map((comment) => (
              <li key={comment.id}>
                <header>
                  <strong>{comment.author}</strong>
                  <time dateTime={new Date(comment.posted).toISOString()}>
                    {new Date(comment.posted).toLocaleString()}
                  </time>
                </header>
                <NimbleRichTextViewer markdown={comment.markdown} />
              </li>
            ))}
          </ol>
          <NimbleRichTextEditor
            ref={editor}
            aria-label="New comment"
            placeholder="Add a comment"
            onInput={(event) => setEmpty(event.target.empty)}
          >
            <NimbleButton
              slot="footer-actions"
              appearance="outline"
              appearanceVariant="accent"
              disabled={empty}
              onClick={post}
            >
              Post comment
            </NimbleButton>
          </NimbleRichTextEditor>
        </NimbleTabPanel>
      </NimbleTabs>
    </section>
  );
}
