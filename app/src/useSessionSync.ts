import { useState } from "react";
import { api, formatSync } from "./api";
import { useAction } from "./useAction";

export function useSessionSync(onSynced: () => Promise<unknown>) {
  const [note, setNote] = useState("");
  const { busy, error, run } = useAction();
  const sync = () => run(async () => {
    setNote("");
    try {
      setNote(formatSync(await api.sync()));
    } finally {
      await onSynced();  // a crashed run is journaled before the error comes back
    }
  });
  return { note, busy, error, sync };
}
