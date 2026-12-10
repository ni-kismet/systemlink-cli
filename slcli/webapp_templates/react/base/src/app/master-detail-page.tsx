import * as React from "react";
import { createComponent, type EventName } from "@lit/react";
import {
  FvMasterDetailList,
  type FvMasterDetailListChangeDetail,
} from "@ni/ok-components/dist/esm/fv/master-detail-list";
import { FvMasterDetailListItem } from "@ni/ok-components/dist/esm/fv/master-detail-list-item";
import { NimbleBanner } from "@ni/nimble-react/banner";
import { NimbleButton } from "@ni/nimble-react/button";
import { NimbleChip } from "@ni/nimble-react/chip";
import { NimbleSwitch } from "@ni/nimble-react/switch";
import { NimbleTextArea } from "@ni/nimble-react/text-area";
import { NimbleTextField } from "@ni/nimble-react/text-field";

const MasterDetailList = createComponent({
  react: React,
  tagName: "ok-fv-master-detail-list",
  elementClass: FvMasterDetailList,
  events: { onSelectionChange: "change" as EventName<CustomEvent<FvMasterDetailListChangeDetail>> },
});
const MasterDetailListItem = createComponent({
  react: React,
  tagName: "ok-fv-master-detail-list-item",
  elementClass: FvMasterDetailListItem,
});

type Device = {
  id: string;
  name: string;
  statusLabel?: string;
  statusColor?: string;
  model: string;
  location: string;
  ipAddress: string;
  firmwareVersion: string;
  notes: string;
  systemId: string;
  lastSeen: string;
  calibrationDue: string;
  monitorEnabled: boolean;
};

const devices: Device[] = [
  {
    id: "daq-001",
    name: "NI-DAQ-001",
    statusLabel: "Connected",
    statusColor: "var(--ni-nimble-pass-color)",
    model: "USB-6001",
    location: "Lab A",
    ipAddress: "192.168.1.101",
    firmwareVersion: "20.0.0",
    notes: "Primary data acquisition unit.",
    systemId: "d1",
    lastSeen: "2026-06-05T08:32:00Z",
    calibrationDue: "2026-12-01T00:00:00Z",
    monitorEnabled: true,
  },
  {
    id: "scope-002",
    name: "NI-SCOPE-002",
    statusLabel: "Connected",
    statusColor: "var(--ni-nimble-pass-color)",
    model: "PXIe-5162",
    location: "Lab B",
    ipAddress: "192.168.1.102",
    firmwareVersion: "19.8.4",
    notes: "Scope used for waveform capture on validation racks.",
    systemId: "d2",
    lastSeen: "2026-06-05T08:28:00Z",
    calibrationDue: "2026-11-15T00:00:00Z",
    monitorEnabled: true,
  },
  {
    id: "fgen-003",
    name: "NI-FGEN-003",
    model: "PXI-5421",
    location: "Storage",
    ipAddress: "192.168.1.121",
    firmwareVersion: "18.4.1",
    notes: "Reserved for system bring-up and factory debug workflows.",
    systemId: "d3",
    lastSeen: "2026-06-05T06:14:00Z",
    calibrationDue: "2026-10-09T00:00:00Z",
    monitorEnabled: false,
  },
  {
    id: "dmm-004",
    name: "NI-DMM-004",
    statusLabel: "Connected",
    statusColor: "var(--ni-nimble-pass-color)",
    model: "USB-4065",
    location: "Lab A",
    ipAddress: "192.168.1.140",
    firmwareVersion: "21.1.0",
    notes: "Bench meter for spot checks during hardware qualification.",
    systemId: "d4",
    lastSeen: "2026-06-05T08:20:00Z",
    calibrationDue: "2027-01-07T00:00:00Z",
    monitorEnabled: true,
  },
  {
    id: "switch-005",
    name: "NI-SWITCH-005",
    statusLabel: "Pending changes",
    statusColor: "var(--ni-nimble-warning-color)",
    model: "PXI-2527",
    location: "Rack 3",
    ipAddress: "192.168.1.180",
    firmwareVersion: "17.9.2",
    notes: "Investigate relay drift before the next production release.",
    systemId: "d5",
    lastSeen: "2026-06-04T23:19:00Z",
    calibrationDue: "2026-08-21T00:00:00Z",
    monitorEnabled: true,
  },
  {
    id: "serial-006",
    name: "NI-SERIAL-006",
    statusLabel: "Connected",
    statusColor: "var(--ni-nimble-pass-color)",
    model: "USB-485/2",
    location: "Lab C",
    ipAddress: "192.168.1.161",
    firmwareVersion: "16.7.3",
    notes: "Serial bridge for firmware provisioning and debug handshakes.",
    systemId: "d6",
    lastSeen: "2026-06-05T08:10:00Z",
    calibrationDue: "2026-09-30T00:00:00Z",
    monitorEnabled: false,
  },
];

export default function MasterDetailPage(): React.JSX.Element {
  const [records, setRecords] = React.useState(devices);
  const [selectedId, setSelectedId] = React.useState<string | null>(devices[0].id);
  const [editing, setEditing] = React.useState(false);
  const selected = records.find((device) => device.id === selectedId);

  function update(patch: Partial<Device>): void {
    setRecords((current) =>
      current.map((device) => (device.id === selectedId ? { ...device, ...patch } : device)),
    );
  }

  return (
    <section className="master-detail">
      <header className="master-detail__intro">
        <p className="master-detail__eyebrow">Starter Pattern: Master Detail</p>
        <h2>
          Use this sample layout when selection and lightweight editing need to stay side by side.
        </h2>
        <p>
          The list items, fields, and helper copy here are starter content. Replace them when the
          route is connected to the real records your app manages.
        </p>
      </header>
      <div className="master-detail__toolbar">
        <NimbleButton
          appearance="block"
          appearanceVariant="accent"
          disabled={!selected}
          onClick={() => setEditing(!editing)}
        >
          {editing ? "Save details" : "Edit details"}
        </NimbleButton>
      </div>
      <div className="master-detail__workspace">
        <aside className="master-detail__master">
          {/* ponytail: the list's built-in search replaces the duplicate outer filter. */}
          <MasterDetailList
            className="master-detail__list"
            placeholder="Filter devices..."
            onSelectionChange={(event) => {
              setSelectedId(event.detail.value);
              setEditing(false);
            }}
          >
            {records.map((device) => (
              <MasterDetailListItem
                key={device.id}
                value={device.id}
                titleText={device.name}
                subtitle={`${device.model} · ${device.location}`}
                statusColor={device.statusColor ?? ""}
                statusLabel={device.statusLabel ?? ""}
                selected={device.id === selectedId}
              />
            ))}
          </MasterDetailList>
        </aside>
        {selected ? (
          <section className="master-detail__detail">
            <div className="master-detail__detail-header">
              <div>
                <h3>{selected.name}</h3>
                {selected.statusLabel && <p>{selected.statusLabel}</p>}
              </div>
              {selected.statusLabel && <NimbleChip>{selected.statusLabel}</NimbleChip>}
            </div>
            <div className="master-detail__detail-grid">
              <div>
                <span>Device name</span>
                <strong>{selected.name}</strong>
              </div>
              <div>
                <span>Model</span>
                <strong>{selected.model}</strong>
              </div>
              <div>
                <span>IP address</span>
                <strong>{selected.ipAddress}</strong>
              </div>
              <div>
                <span>Firmware version</span>
                <strong>{selected.firmwareVersion}</strong>
              </div>
            </div>
            <div className="master-detail__edit-grid">
              <NimbleTextField
                value={selected.location}
                readOnly={!editing}
                onInput={(event) => update({ location: event.target.value })}
              >
                Location
              </NimbleTextField>
              <NimbleTextField
                value={selected.systemId}
                readOnly={!editing}
                onInput={(event) => update({ systemId: event.target.value })}
              >
                Device ID
              </NimbleTextField>
            </div>
            <NimbleTextArea
              value={selected.notes}
              readOnly={!editing}
              resize="vertical"
              onInput={(event) => update({ notes: event.target.value })}
            >
              Notes
            </NimbleTextArea>
            {/* Remount for each device: setting checked on the existing switch emits a change event. */}
            <NimbleSwitch
              key={selected.id}
              checked={selected.monitorEnabled}
              disabled={!editing}
              onChange={(event) => update({ monitorEnabled: event.target.checked })}
            >
              Include in monitor roster
            </NimbleSwitch>
            {selected.statusLabel === "Pending changes" && (
              <NimbleBanner open severity="warning">
                Review the pending changes before this device returns to the connected roster.
              </NimbleBanner>
            )}
            <dl className="master-detail__facts">
              <div>
                <dt>Last seen</dt>
                <dd>{new Date(selected.lastSeen).toLocaleString()}</dd>
              </div>
              <div>
                <dt>Calibration due</dt>
                <dd>
                  {new Date(selected.calibrationDue).toLocaleDateString(undefined, {
                    timeZone: "UTC",
                    year: "numeric",
                    month: "short",
                    day: "numeric",
                  })}
                </dd>
              </div>
            </dl>
          </section>
        ) : (
          <p role="status">
            Adjust the filter or add a real device query to populate this pattern.
          </p>
        )}
      </div>
    </section>
  );
}
