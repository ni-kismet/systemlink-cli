import { BulkEditState } from "@ni/ok-components/dist/esm/fv/bulk-edit-state";

export type InventoryRecord = {
  id: string;
  name: string;
  location: string;
  owner: string;
};

export const fields = [
  { key: "location", label: "Location" },
  { key: "owner", label: "Owner" },
] as const;
export type Field = (typeof fields)[number]["key"];

/** Application-owned demo data. BulkEditState owns field and selection semantics. */
export class BulkEditDemo {
  records: InventoryRecord[] = [
    { id: "scope", name: "Oscilloscope", location: "Lab A", owner: "Validation" },
    { id: "meter", name: "Multimeter", location: "Lab B", owner: "Validation" },
    { id: "supply", name: "Power supply", location: "Lab A", owner: "Production" },
  ];
  readonly state = new BulkEditState<InventoryRecord, Field>({
    records: this.records,
    id: (record) => record.id,
    read: (record, field) => record[field],
  });
  search = "";

  get visibleRecords(): InventoryRecord[] {
    const query = this.search.trim().toLowerCase();
    return this.records.filter((record) =>
      Object.values(record).some((value) => value.toLowerCase().includes(query)),
    );
  }

  get changeCount(): number {
    return Object.keys(this.state.changes).length;
  }

  /** Refuse a changed selection until the caller explicitly confirms discard. */
  select(ids: readonly string[], discard = false): boolean {
    if (this.state.isSelection(ids)) {
      return true;
    }
    if (this.changeCount > 0 && !discard) {
      return false;
    }
    this.state.select(ids);
    return true;
  }

  save(fail: boolean): number {
    const commit = this.state.createCommit();
    if (fail) {
      throw new Error("Demo save failed. Pending edits are retained; retry Save or Revert.");
    }
    // ponytail: atomic in-memory demo; reconcile per-record API results before using live saves.
    const selected = new Set(commit.selectedIds);
    this.records = this.records.map((record) =>
      selected.has(record.id) ? { ...record, ...commit.changes } : record,
    );
    this.state.commitSucceeded(this.records);
    return commit.affectedRecords.length;
  }
}
