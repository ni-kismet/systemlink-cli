import { expect, it } from "{{TEST_IMPORT}}";
import { BulkEditDemo } from "./model";

it("keeps a failed save retryable and applies only pending fields to selected rows", () => {
  const demo = new BulkEditDemo();
  demo.select(["scope", "meter"]);
  expect(demo.state.field("location").mixed).toBe(true);
  demo.state.edit("location", "Lab C");
  expect(demo.select(["supply"])).toBe(false);
  expect(() => demo.save(true)).toThrow("Pending edits are retained");
  expect(demo.records[0]?.location).toBe("Lab A");
  expect(demo.changeCount).toBe(1);
  expect(demo.save(false)).toBe(2);
  expect(demo.records.map((row) => row.location)).toEqual(["Lab C", "Lab C", "Lab A"]);
  expect(demo.changeCount).toBe(0);
});

it("distinguishes blank, Clear, Reset and Revert without changing saved data", () => {
  const demo = new BulkEditDemo();
  demo.select(["scope", "meter"]);
  demo.state.edit("location", "   ");
  expect(demo.changeCount).toBe(0);
  demo.state.clear("location");
  expect(demo.state.field("location").willClear).toBe(true);
  demo.state.resetField("location");
  expect(demo.state.field("location").mixed).toBe(true);
  demo.state.edit("owner", "Production");
  demo.state.revert();
  expect(demo.changeCount).toBe(0);
  expect(demo.records[0]?.owner).toBe("Validation");
  demo.state.edit("owner", "Production");
  expect(demo.select(["supply"], true)).toBe(true);
  expect(demo.changeCount).toBe(0);
});

it("keeps hidden selections when filtering and saving", () => {
  const demo = new BulkEditDemo();
  demo.select(["scope", "meter"]);
  demo.search = "Oscilloscope";
  const visible = demo.visibleRecords.map((row) => row.id);
  expect(demo.state.mergeVisible(visible, ["scope"])).toEqual(["meter", "scope"]);
  demo.state.edit("owner", "Calibration");
  demo.save(false);
  expect(demo.records.map((row) => row.owner)).toEqual([
    "Calibration",
    "Calibration",
    "Production",
  ]);
});
