import { useCallback, useEffect, useState } from "react";
import { api, errorText } from "./api";
import type { MemoryFile } from "./types";

/** One Vault file as it is on disk now, with the revision a save must match; re-read whenever `stamp` changes (each overview reload). */
export function useMemoryFile(path: string, stamp?: unknown) {
  const [file, setFile] = useState<MemoryFile | null>(null);
  const [error, setError] = useState("");
  const reload = useCallback(async () => {
    try {
      setFile(await api.file(path));
      setError("");
    } catch (reason) {
      setError(errorText(reason));
    }
  }, [path]);
  useEffect(() => { void reload(); }, [reload, stamp]);
  return { file, error, reload };
}
