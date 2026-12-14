import "@ni/nimble-components/dist/esm/button";
import "@ni/nimble-components/dist/esm/dialog";
import "@ni/nimble-components/dist/esm/text-field";
import "@ni/nimble-components/dist/esm/table";
import "@ni/nimble-components/dist/esm/table-column/text";
import "@ni/nimble-components/dist/esm/table-column/mapping";
import "@ni/nimble-components/dist/esm/mapping/icon";
import "@ni/nimble-components/dist/esm/mapping/empty";
import "@ni/nimble-components/dist/esm/icons/circle-filled";
import "@ni/nimble-components/dist/esm/icons/arrow-left-two-rectangles";
import "@ni/nimble-components/dist/esm/icons/arrow-right-two-rectangles";
import "@ni/nimble-components/dist/esm/icons/arrow-partial-rotate-left";
import "@ni/nimble-components/dist/esm/icons/eye";
import "@ni/ok-components/dist/esm/fv/toolbar";
import "@ni/ok-components/dist/esm/fv/search-input";
import "@ni/ok-components/dist/esm/fv/split-layout";
import "@ni/ok-components/dist/esm/fv/bulk-edit-field";
import "@ni/ok-components/dist/esm/fv/edit-commit-bar";
import type { TableRowSelectionEventDetail } from "@ni/nimble-components/dist/esm/table/types";
import type { Dialog } from "@ni/nimble-components/dist/esm/dialog";
import type { Button } from "@ni/nimble-components/dist/esm/button";
import { BulkEditDemo, fields } from "./model";

/**
 * Mount the stock OK pattern without framework-specific bindings.
 * The Angular and React starters share this implementation and mount the same OK elements.
 */
export function mountBulkEdit(host: HTMLElement): () => void {
  const demo = new BulkEditDemo();
  const lifetime = new AbortController();
  const { signal } = lifetime;
  const root = document.createElement("section");
  root.className = "bulk-edit";
  // Static markup only. Record values and messages are assigned through DOM properties.
  root.innerHTML = `
    <header class="bulk-edit__heading">
      <div>
        <h1>Split-pane bulk edit</h1>
        <p>Demo records only. Saves stay in this page; no SystemLink assets are modified.</p>
      </div>
    </header>
    <ok-fv-toolbar class="bulk-edit__actions" aria-label="Bulk edit actions">
      <nimble-button slot="end" appearance="ghost" class="bulk-edit__deselect">Deselect all</nimble-button>
      <nimble-button slot="end" appearance="ghost" class="bulk-edit__revert">
        <nimble-icon-arrow-partial-rotate-left slot="start"></nimble-icon-arrow-partial-rotate-left>Revert
      </nimble-button>
      <nimble-button slot="end" appearance="block" appearance-variant="accent" class="bulk-edit__save">Save</nimble-button>
    </ok-fv-toolbar>
    <ok-fv-split-layout position="60" min="35" max="75" min-secondary-pixels="300">
      <section slot="primary" class="bulk-edit__primary" aria-label="Demo inventory">
        <ok-fv-toolbar class="bulk-edit__tools" aria-label="Inventory actions">
          <ok-fv-search-input slot="end" appearance="underline" aria-label="Search items" placeholder="Search items..."></ok-fv-search-input>
          <nimble-button slot="end" appearance="ghost" content-hidden class="bulk-edit__collapse" title="Collapse edit pane">
            <nimble-icon-arrow-right-two-rectangles slot="start"></nimble-icon-arrow-right-two-rectangles><span>Collapse edit pane</span>
          </nimble-button>
        </ok-fv-toolbar>
        <nimble-table id-field-name="id" selection-mode="multiple" aria-label="Demo records">
          <nimble-table-column-mapping field-name="hasChanges" key-type="boolean"
            width-mode="icon-size" sorting-disabled>
            <nimble-icon-circle-filled aria-label="Unsaved changes"></nimble-icon-circle-filled>
            <nimble-mapping-icon key="true" icon="nimble-icon-circle-filled"
              severity="information" text="Unsaved changes" text-hidden></nimble-mapping-icon>
            <nimble-mapping-empty key="false" text="No pending changes"></nimble-mapping-empty>
          </nimble-table-column-mapping>
          <nimble-table-column-text field-name="name">Name</nimble-table-column-text>
          <nimble-table-column-text field-name="location">Location</nimble-table-column-text>
          <nimble-table-column-text field-name="owner">Owner</nimble-table-column-text>
        </nimble-table>
        <p class="bulk-edit__empty" role="status" hidden>No records match the search.</p>
        <p class="bulk-edit__count" role="status"></p>
      </section>
      <section slot="secondary" class="bulk-edit__secondary" aria-label="Edit selected records">
        <ok-fv-edit-commit-bar>
          <nimble-button slot="heading-actions" appearance="ghost" content-hidden title="View selected records">
            <nimble-icon-eye slot="start"></nimble-icon-eye><span>View selected records</span>
          </nimble-button>
        </ok-fv-edit-commit-bar>
        <div class="bulk-edit__field-search">
          <ok-fv-search-input appearance="underline" aria-label="Search info" placeholder="Search info..."></ok-fv-search-input>
        </div>
        <p class="bulk-edit__prompt">Select one or more rows using their checkboxes.</p>
        <div class="bulk-edit__fields"></div>
        <dl class="bulk-edit__details" hidden></dl>
        <p class="bulk-edit__no-fields" role="status" hidden>No fields match the search.</p>
      </section>
    </ok-fv-split-layout>
    <nimble-dialog>
      <span slot="title">Discard unsaved changes?</span>
      Changing the selection discards the pending edits.
      <nimble-button slot="footer" appearance="ghost">Keep editing</nimble-button>
      <nimble-button slot="footer">Discard changes</nimble-button>
    </nimble-dialog>
  `;
  host.append(root);
  const layout = root.querySelector("ok-fv-split-layout")!;
  const table = root.querySelector("nimble-table")!;
  const bar = root.querySelector("ok-fv-edit-commit-bar")!;
  const dialog = root.querySelector<Dialog<boolean>>("nimble-dialog")!;
  const search = root.querySelector("ok-fv-search-input")!;
  const fieldSearch = root
    .querySelector(".bulk-edit__field-search")!
    .querySelector("ok-fv-search-input")!;
  const collapse = root.querySelector<Button>(".bulk-edit__tools nimble-button")!;
  const deselect = root.querySelector<Button>(".bulk-edit__deselect")!;
  const save = root.querySelector<Button>(".bulk-edit__save")!;
  const revert = root.querySelector<Button>(".bulk-edit__revert")!;
  const mode = bar.querySelector("nimble-button")!;
  const fieldContainer = root.querySelector<HTMLElement>(".bulk-edit__fields")!;
  const details = root.querySelector<HTMLElement>(".bulk-edit__details")!;
  let editing = true;
  let confirming = false;
  let syncing = false;
  let visibleIds: string[] = [];
  let updates = Promise.resolve();

  const controls = fields.map(({ key, label }) => {
    const shell = document.createElement("ok-fv-bulk-edit-field");
    const input = document.createElement("nimble-text-field");
    shell.label = label;
    shell.append(input);
    fieldContainer.append(shell);
    const term = document.createElement("dt");
    const value = document.createElement("dd");
    const row = document.createElement("div");
    term.textContent = label;
    row.append(term, value);
    details.append(row);
    input.addEventListener(
      "input",
      () => {
        demo.state.edit(key, input.value);
        bar.message = undefined;
        refresh();
      },
      { signal },
    );
    shell.addEventListener(
      "clear",
      () => {
        demo.state.clear(key);
        refresh();
      },
      { signal },
    );
    shell.addEventListener(
      "reset",
      () => {
        demo.state.resetField(key);
        refresh();
      },
      { signal },
    );
    return { key, label, shell, input, value, row };
  });

  function filterFields(): void {
    const query = fieldSearch.value.trim().toLowerCase();
    let matches = 0;
    for (const { label, shell, input, value, row } of controls) {
      const match = [label, input.value, value.textContent ?? ""].some((text) =>
        text.toLowerCase().includes(query),
      );
      shell.hidden = !match;
      row.hidden = !match;
      if (match) matches++;
    }
    root.querySelector<HTMLElement>(".bulk-edit__no-fields")!.hidden =
      demo.state.selectedIds.length === 0 || matches > 0;
  }
  fieldSearch.addEventListener("input", filterFields, { signal });

  function report(error: unknown): void {
    layout.collapsed = false;
    bar.message = {
      severity: "error",
      text: error instanceof Error ? error.message : String(error),
    };
    collapse.querySelector("span")!.textContent = "Collapse edit pane";
    collapse.title = "Collapse edit pane";
    collapse.querySelector("nimble-icon-arrow-left-two-rectangles")?.remove();
    if (!collapse.querySelector("nimble-icon-arrow-right-two-rectangles")) {
      const icon = document.createElement("nimble-icon-arrow-right-two-rectangles");
      icon.slot = "start";
      collapse.prepend(icon);
    }
    collapse.setAttribute("aria-expanded", "true");
  }

  function refresh(): void {
    if (signal.aborted) {
      return;
    }
    const commit = demo.state.createCommit();
    const affected = new Set(commit.affectedRecords.map((record) => record.id));
    const visible = demo.visibleRecords;
    const visibleSet = new Set(visible.map((record) => record.id));
    const selected = demo.state.selectedIds.length;
    bar.heading = `${editing ? "Edit" : "View"} - ${selected} selected`;
    bar.changeCount = demo.changeCount;
    bar.affectedRowCount = affected.size;
    bar.hiddenAffectedRowCount = [...affected].filter((id) => !visibleSet.has(id)).length;
    bar.actionsHidden = true;
    bar.hideEmptySummary = !editing;
    bar.saveDisabled = demo.changeCount === 0;
    bar.revertDisabled = demo.changeCount === 0;
    deselect.disabled = selected === 0;
    save.disabled = demo.changeCount === 0;
    revert.disabled = demo.changeCount === 0;
    fieldContainer.hidden = !editing || selected === 0;
    details.hidden = editing || selected === 0;
    root.querySelector<HTMLElement>(".bulk-edit__prompt")!.hidden = selected > 0;
    root.querySelector<HTMLElement>(".bulk-edit__empty")!.hidden = visible.length > 0;
    root.querySelector<HTMLElement>(".bulk-edit__count")!.textContent =
      `${visible.length} visible; ${selected} selected; ${affected.size} with pending changes`;
    for (const { key, shell, input, value } of controls) {
      const field = demo.state.field(key);
      shell.status = field.pending
        ? field.willClear
          ? "will-clear"
          : "changed"
        : field.mixed
          ? "mixed"
          : "unchanged";
      shell.clearDisabled = selected === 0;
      shell.resetDisabled = selected === 0;
      if (input.value !== field.value) {
        input.value = field.value;
      }
      input.placeholder = field.mixed ? "Enter a value for all selected rows" : "Leave unchanged";
      value.textContent = field.mixed ? "Multiple values" : field.value || "Not set";
    }
    filterFields();
    updates = updates
      .then(async () => {
        if (signal.aborted) {
          return;
        }
        syncing = true;
        visibleIds = visible.map((record) => record.id);
        try {
          await table.setData(
            visible.map((record) => ({ ...record, hasChanges: affected.has(record.id) })),
          );
          await table.setSelectedRecordIds([...demo.state.visibleSelection(visibleIds)]);
        } finally {
          syncing = false;
        }
      })
      .catch(report);
  }

  function changeSelection(next: readonly string[]): void {
    if (confirming) return;
    if (demo.select(next)) {
      refresh();
      return;
    }
    confirming = true;
    refresh();
    void dialog
      .show()
      .then((discard: unknown) => {
        if (!signal.aborted && discard === true) {
          demo.select(next, true);
        }
      })
      .catch(report)
      .finally(() => {
        confirming = false;
        refresh();
      });
  }
  table.addEventListener(
    "selection-change",
    (event: Event) => {
      if (syncing || confirming) {
        return;
      }
      const ids = (event as CustomEvent<TableRowSelectionEventDetail>).detail.selectedRecordIds;
      changeSelection(demo.state.mergeVisible(visibleIds, ids));
    },
    { signal },
  );
  deselect.addEventListener("click", () => changeSelection([]), { signal });
  const dialogButtons = dialog.querySelectorAll("nimble-button");
  dialogButtons[0]!.addEventListener("click", () => dialog.close(false), { signal });
  dialogButtons[1]!.addEventListener("click", () => dialog.close(true), { signal });
  search.addEventListener(
    "input",
    () => {
      demo.search = search.value;
      refresh();
    },
    { signal },
  );
  collapse.setAttribute("aria-expanded", "true");
  collapse.addEventListener(
    "click",
    () => {
      layout.collapsed = !layout.collapsed;
      const label = layout.collapsed ? "Expand edit pane" : "Collapse edit pane";
      collapse.querySelector("span")!.textContent = label;
      collapse.title = label;
      collapse.querySelector('[slot="start"]')!.remove();
      const icon = document.createElement(
        layout.collapsed
          ? "nimble-icon-arrow-left-two-rectangles"
          : "nimble-icon-arrow-right-two-rectangles",
      );
      icon.slot = "start";
      collapse.prepend(icon);
      collapse.setAttribute("aria-expanded", String(!layout.collapsed));
    },
    { signal },
  );
  mode.addEventListener(
    "click",
    () => {
      editing = !editing;
      const label = editing ? "View selected records" : "Edit selected records";
      mode.querySelector("span")!.textContent = label;
      mode.title = label;
      refresh();
    },
    { signal },
  );
  save.addEventListener(
    "click",
    () => {
      if (demo.changeCount === 0) {
        return;
      }
      try {
        const count = demo.save(false);
        bar.message = { severity: "information", text: `Saved ${count} demo records in memory.` };
      } catch (error) {
        report(error);
      }
      refresh();
    },
    { signal },
  );
  revert.addEventListener(
    "click",
    () => {
      demo.state.revert();
      bar.message = { severity: "information", text: "Pending changes reverted." };
      refresh();
    },
    { signal },
  );
  bar.addEventListener(
    "dismiss-message",
    () => {
      bar.message = undefined;
    },
    { signal },
  );
  refresh();
  return () => {
    lifetime.abort();
    root.remove();
  };
}
