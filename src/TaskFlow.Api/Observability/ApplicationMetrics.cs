using Prometheus;

namespace TaskFlow.Api.Observability;

// Counters track completed operations, after their handlers have persisted changes.
// Avoid project, task and user IDs as labels: they would create unbounded series.
internal static class ApplicationMetrics
{
    internal static readonly Counter ProjectsCreated = Metrics.CreateCounter(
        "taskflow_projects_created_total", "Successfully created projects.");

    internal static readonly Counter ProjectsArchived = Metrics.CreateCounter(
        "taskflow_projects_archived_total", "Successfully archived projects.");

    internal static readonly Counter TasksCreated = Metrics.CreateCounter(
        "taskflow_tasks_created_total", "Successfully created tasks.");

    internal static readonly Counter TasksUpdated = Metrics.CreateCounter(
        "taskflow_tasks_updated_total", "Successfully updated tasks.");
}
