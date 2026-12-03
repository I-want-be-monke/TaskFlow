using TaskFlow.Application.Common.Abstractions;
using TaskFlow.Application.Common.Results;
using TaskFlow.Domain.Projects;
using TaskFlow.Domain.Tasks;

namespace TaskFlow.Application.Tasks.Common;

internal static class TaskMutationTarget
{
    // Lock the project first, then recheck that the task still belongs to it.
    // The caller holds the transaction until the mutation completes.
    public static async Task<Result<TaskItem>> LockAsync(
        IProjectRepository projectRepository,
        ITaskRepository taskRepository,
        Guid ownerUserId,
        Guid projectId,
        Guid taskId,
        CancellationToken cancellationToken)
    {
        Project? project = await projectRepository.GetOwnedForUpdateAsync(
            ownerUserId,
            projectId,
            cancellationToken);

        if (project is null)
        {
            return Result.Failure<TaskItem>(TaskErrors.NotFound());
        }

        if (project.Status == ProjectStatus.Archived)
        {
            return Result.Failure<TaskItem>(TaskErrors.ProjectArchived());
        }

        TaskItem? task = await taskRepository.GetOwnedForUpdateAsync(
            ownerUserId,
            taskId,
            cancellationToken);

        return task is null || task.ProjectId != project.Id
            ? Result.Failure<TaskItem>(TaskErrors.NotFound())
            : Result.Success(task);
    }
}
