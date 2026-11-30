import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { listProjects, verifyProjectGitHub } from "./api";

export const projectQueryKey = ["projects"] as const;

export function useProjects(enabled: boolean) {
  return useQuery({
    queryKey: projectQueryKey,
    queryFn: listProjects,
    enabled,
  });
}

export function useVerifyProjectGitHub() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (projectId: string) => verifyProjectGitHub(projectId),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: projectQueryKey });
    },
  });
}
