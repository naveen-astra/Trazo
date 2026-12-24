import { useQuery } from "@tanstack/react-query";

import { getFork, listForks } from "../api/runApi";

/** The run's saved forks, newest first. No polling, as in useReplayReport:
 * one appears only when someone runs `trazo fork --save`. */
export function useForks(runId: string) {
  return useQuery({
    queryKey: ["forks", runId],
    queryFn: () => listForks(runId),
  });
}

/** One saved fork with its calls. A saved fork never changes. */
export function useFork(forkId: string) {
  return useQuery({
    queryKey: ["fork", forkId],
    queryFn: () => getFork(forkId),
    staleTime: Infinity,
  });
}
