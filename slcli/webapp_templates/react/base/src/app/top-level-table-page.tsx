import * as React from "react";
import { createComponent } from "@lit/react";
import { FvToolbar } from "@ni/ok-components/dist/esm/fv/toolbar";
import { FvSearchInput } from "@ni/ok-components/dist/esm/fv/search-input";
import { FvStickyHeader } from "@ni/ok-components/dist/esm/fv/sticky-header";
import { FvSummaryPanel } from "@ni/ok-components/dist/esm/fv/summary-panel";
import { FvSummaryPanelTile } from "@ni/ok-components/dist/esm/fv/summary-panel-tile";
import { NimbleBanner } from "@ni/nimble-react/banner";
import { NimbleButton } from "@ni/nimble-react/button";
import { NimbleIconAdd } from "@ni/nimble-react/icons/add";
import { NimbleIconArrowRotateRight } from "@ni/nimble-react/icons/arrow-rotate-right";
import { NimbleTable, fromTableRef } from "@ni/nimble-react/table";
import type { Table } from "@ni/nimble-react/table";
import { NimbleTableColumnText } from "@ni/nimble-react/table-column/text";
import { NimbleTableColumnDateText } from "@ni/nimble-react/table-column/date-text";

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
const StickyHeader = createComponent({
  react: React,
  tagName: "ok-fv-sticky-header",
  elementClass: FvStickyHeader,
});
const SummaryPanel = createComponent({
  react: React,
  tagName: "ok-fv-summary-panel",
  elementClass: FvSummaryPanel,
});

const SummaryTile = createComponent({
  react: React,
  tagName: "ok-fv-summary-panel-tile",
  elementClass: FvSummaryPanelTile,
});

type DemoRecord = {
  id: string;
  name: string;
  createdBy: string;
  workspace: string;
  updated: number;
};

const names = [
  "Calibration overview",
  "Production health",
  "Asset inventory",
  "Test station utilization",
  "Yield trend",
  "Fixture maintenance",
  "Firmware rollout",
  "Operator training",
];
const people = ["Alex Morgan", "Sam Rivera", "Jordan Lee", "Taylor Chen"];
const workspaces = ["Validation", "Manufacturing", "Operations"];
const demoRecords: DemoRecord[] = Array.from({ length: 48 }, (_, index) => ({
  id: String(index + 1),
  name:
    index < names.length
      ? names[index]
      : `${names[index % names.length]} ${Math.floor(index / names.length) + 1}`,
  createdBy: people[index % people.length],
  workspace: workspaces[index % workspaces.length],
  updated: Date.parse("2026-12-03T14:30:00Z") - index * 5.5 * 60 * 60 * 1000,
}));

/** A demo summary, toolbar, and table example; refresh restores the initial demo records. */
export default function TopLevelTablePage(): React.JSX.Element {
  const table = React.useRef<Table<DemoRecord>>(null);
  const [records, setRecords] = React.useState(demoRecords);
  const [search, setSearch] = React.useState("");
  const [workspace, setWorkspace] = React.useState("");
  const [message, setMessage] = React.useState("");
  const [error, setError] = React.useState("");
  const visible = React.useMemo(() => {
    const query = search.trim().toLocaleLowerCase();
    return records.filter(
      (record) =>
        (!workspace || record.workspace === workspace) &&
        [
          record.name,
          record.createdBy,
          record.workspace,
          new Date(record.updated).toLocaleString(),
        ].some((value) => value.toLocaleLowerCase().includes(query)),
    );
  }, [records, search, workspace]);

  React.useEffect(() => {
    let active = true;
    setError("");
    table.current?.setData(visible).catch((reason: unknown) => {
      if (active) setError(reason instanceof Error ? reason.message : String(reason));
    });
    return () => {
      active = false;
    };
  }, [visible]);

  const tiles = [
    ["", records.length, "All records"],
    ...workspaces.map(
      (name) => [name, records.filter((record) => record.workspace === name).length, name] as const,
    ),
  ] as const;
  const summary = (size: "default" | "compact", label: string) => (
    <SummaryPanel size={size} role="group" aria-label={label}>
      {tiles.map(([value, count, tileLabel]) => (
        <SummaryTile
          key={tileLabel}
          count={String(count)}
          label={tileLabel}
          textPosition="under"
          selected={workspace === value}
          onClick={() => setWorkspace(value)}
        />
      ))}
    </SummaryPanel>
  );

  const toolbar = (
    <Toolbar aria-label="Record actions">
      <NimbleButton
        slot="start"
        appearance="outline"
        appearanceVariant="accent"
        onClick={() => {
          const number = records.length + 1;
          setRecords([
            ...records,
            {
              id: String(number),
              name: `New record ${number}`,
              createdBy: "Demo user",
              workspace: "Validation",
              updated: Date.now(),
            },
          ]);
          setMessage(`Added New record ${number}.`);
        }}
      >
        <NimbleIconAdd slot="start" />
        New record
      </NimbleButton>
      <SearchInput
        slot="end"
        appearance="underline"
        aria-label="Search records"
        placeholder="Search records"
        value={search}
        onInput={(event) => {
          if (event.currentTarget instanceof FvSearchInput) {
            setSearch(event.currentTarget.value);
          }
        }}
      />
      <NimbleButton
        slot="end"
        appearance="ghost"
        contentHidden
        title="Refresh records"
        onClick={() => {
          setRecords([...demoRecords]);
          setMessage("Demo records reloaded.");
        }}
      >
        <NimbleIconArrowRotateRight slot="start" />
        Refresh records
      </NimbleButton>
    </Toolbar>
  );

  return (
    <section className="top-level-table" aria-labelledby="top-level-table-title">
      <StickyHeader>
        <header slot="header" className="top-level-table__header">
          <h1 id="top-level-table-title">Top-level table</h1>
          <p>Demo records only. Changes stay in this page; refresh restores the sample data.</p>
          {summary("default", "Record summary")}
        </header>
        {/* ok-fv-sticky-header keeps this copy display: none until the header scrolls away. */}
        <div slot="sticky-header" className="top-level-table__sticky">
          {summary("compact", "Compact record summary")}
        </div>
      </StickyHeader>
      {toolbar}
      {error && (
        <NimbleBanner open severity="error" role="alert">
          {error}
        </NimbleBanner>
      )}
      {visible.length === 0 && <p role="status">No records match the search.</p>}
      <span className="visually-hidden" role="status">
        {message}
      </span>
      <NimbleTable ref={fromTableRef(table)} idFieldName="id" aria-label="Demo records">
        <NimbleTableColumnText fieldName="name">Name</NimbleTableColumnText>
        <NimbleTableColumnText fieldName="createdBy">Created by</NimbleTableColumnText>
        <NimbleTableColumnText fieldName="workspace">Workspace</NimbleTableColumnText>
        <NimbleTableColumnDateText fieldName="updated">Updated</NimbleTableColumnDateText>
      </NimbleTable>
    </section>
  );
}
