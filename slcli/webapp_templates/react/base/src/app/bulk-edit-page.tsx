import { useEffect, useRef } from "react";
import { mountBulkEdit } from "./bulk-edit/mount";

export default function BulkEditPage(): React.JSX.Element {
  const host = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (host.current) {
      return mountBulkEdit(host.current);
    }
  }, []);
  return <div ref={host} />;
}
