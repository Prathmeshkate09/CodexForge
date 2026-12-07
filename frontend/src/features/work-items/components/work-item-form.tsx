import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { useNavigate } from "react-router-dom";

import { createIdempotencyKey } from "../../../shared/api/client";
import type { Project, WorkItemKind } from "../../../shared/api/contracts";
import { AlertTriangleIcon } from "../../../shared/ui/icons";
import { createWorkItem } from "../api";
import { workItemsQueryKey } from "../hooks";
import { workItemFormSchema, type WorkItemFormValues } from "../schema";

interface WorkItemFormProps {
  project: Project;
}

const REQUEST_KIND_OPTIONS: ReadonlyArray<{
  value: WorkItemKind;
  label: string;
  hint: string;
}> = [
  {
    value: "feature",
    label: "Feature request",
    hint: "Add a helper, endpoint, or capability",
  },
  {
    value: "bug",
    label: "Bug report",
    hint: "Diagnose and fix broken behavior",
  },
  {
    value: "failed_ci",
    label: "Failed CI run",
    hint: "Analyze failing GitHub Actions logs",
  },
];

export function WorkItemForm({ project }: WorkItemFormProps) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const form = useForm<WorkItemFormValues>({
    resolver: zodResolver(workItemFormSchema),
    defaultValues: {
      kind: "feature",
      title: "",
      description: "",
      failedCiUrl: "",
    },
  });
  const kind = form.watch("kind");
  const submitMutation = useMutation({
    mutationFn: createWorkItem,
    onSuccess: ({ run }) => {
      void queryClient.invalidateQueries({ queryKey: workItemsQueryKey(project.id) });
      navigate(`/runs/${run.id}`);
    },
  });

  const onSubmit = (values: WorkItemFormValues) => {
    submitMutation.mutate({
      project_id: project.id,
      kind: values.kind,
      title: values.title.trim(),
      description: values.description.trim(),
      failed_ci_url: values.failedCiUrl?.trim() || undefined,
      idempotency_key: createIdempotencyKey(),
    });
  };

  if (project.connection_status !== "active") {
    const isPending = project.connection_status === "pending";

    return (
      <section
        className="tone-warning rounded-xl p-5 sm:p-6"
        aria-labelledby="repository-verification-title"
      >
        <div className="flex items-start gap-3">
          <AlertTriangleIcon className="mt-0.5 h-5 w-5 shrink-0" />
          <div>
            <p className="eyebrow">Repository protection</p>
            <h2 id="repository-verification-title" className="mt-1 text-lg font-semibold text-body">
              {isPending
                ? "GitHub App verification is pending"
                : "This repository connection is no longer active"}
            </h2>
            <p className="mt-2 max-w-2xl text-sm leading-6 opacity-90" role="alert">
              {isPending
                ? "CodexForge cannot start repository analysis or create a work item until the GitHub App verifies access and the server marks this connection active."
                : "CodexForge cannot start repository analysis or create a work item while this connection is revoked. Reconnect and verify the GitHub App first."}
            </p>
          </div>
        </div>
      </section>
    );
  }

  const activeHint =
    REQUEST_KIND_OPTIONS.find((option) => option.value === kind)?.hint ??
    REQUEST_KIND_OPTIONS[0].hint;

  return (
    <section className="panel" aria-labelledby="new-work-item-title">
      <div className="flex items-baseline justify-between gap-2">
        <h2 id="new-work-item-title" className="text-base font-semibold text-body">
          New work item
        </h2>
        <span className="text-xs text-muted">Plan first, gated PR</span>
      </div>

      <form
        className="mt-4 grid gap-4"
        aria-labelledby="new-work-item-title"
        onSubmit={form.handleSubmit(onSubmit)}
        noValidate
      >
        <fieldset className="space-y-1.5">
          <legend className="field-label">Request type</legend>
          <div className="segmented-track">
            {REQUEST_KIND_OPTIONS.map((option) => (
              <label key={option.value} className="segmented-option">
                <input
                  type="radio"
                  value={option.value}
                  className="sr-only"
                  {...form.register("kind")}
                />
                <span>{option.label}</span>
              </label>
            ))}
          </div>
          <p className="field-help">{activeHint}</p>
        </fieldset>

        <div>
          <label className="field-label" htmlFor="work-item-title">
            Title
          </label>
          <input
            id="work-item-title"
            className="field-control mt-1"
            aria-describedby="work-item-title-error"
            placeholder="e.g. Add format_order_summary helper in formatter.py"
            {...form.register("title")}
          />
          {form.formState.errors.title ? (
            <p id="work-item-title-error" className="field-error" role="alert">
              {form.formState.errors.title.message}
            </p>
          ) : null}
        </div>

        <div>
          <label className="field-label" htmlFor="work-item-description">
            Details &amp; acceptance criteria
          </label>
          <textarea
            id="work-item-description"
            className="field-control mt-1 min-h-32 resize-y"
            aria-describedby="work-item-description-help work-item-description-error"
            placeholder="Describe current behavior, expected outcome, and affected files."
            {...form.register("description")}
          />
          <p id="work-item-description-help" className="field-help">
            Repository content is treated as untrusted evidence.
          </p>
          {form.formState.errors.description ? (
            <p id="work-item-description-error" className="field-error" role="alert">
              {form.formState.errors.description.message}
            </p>
          ) : null}
        </div>

        {kind === "failed_ci" ? (
          <div>
            <label className="field-label" htmlFor="failed-ci-url">
              Failed CI run URL
            </label>
            <input
              id="failed-ci-url"
              className="field-control mt-1"
              inputMode="url"
              autoCorrect="off"
              autoCapitalize="none"
              spellCheck={false}
              placeholder="https://github.com/owner/repository/actions/runs/..."
              {...form.register("failedCiUrl")}
            />
            {form.formState.errors.failedCiUrl ? (
              <p className="field-error" role="alert">
                {form.formState.errors.failedCiUrl.message}
              </p>
            ) : null}
          </div>
        ) : null}

        {submitMutation.isError ? (
          <p className="tone-danger rounded-md px-3.5 py-2.5 text-sm" role="alert">
            {submitMutation.error instanceof Error
              ? submitMutation.error.message
              : "The work item could not be created. Please retry."}
          </p>
        ) : null}

        <div className="surface-divider flex items-center justify-between gap-3 border-t pt-3.5">
          <span className="text-xs text-muted">Queues Gate 1 plan approval</span>
          <button
            type="submit"
            className="button-primary shrink-0"
            disabled={submitMutation.isPending}
          >
            {submitMutation.isPending ? "Creating work item…" : "Create work item"}
          </button>
        </div>
      </form>
    </section>
  );
}
