import { useQuery } from "@tanstack/react-query";

import { listWorkItems } from "./api";

export const workItemsQueryKey = (projectId?: string) =>
  projectId ? (["work-items", projectId] as const) : (["work-items"] as const);

export function useWorkItems(projectId: string | undefined, enabled: boolean) {
  return useQuery({
    queryKey: workItemsQueryKey(projectId),
    queryFn: () => listWorkItems(projectId),
    enabled,
  });
}
